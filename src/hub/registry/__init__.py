import hashlib
import json
import re
import secrets
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from contract import AgentCard
from hub.db import transaction
from hub.events import append
from hub.registry import presence
from contract.platform import PastorError, log_event, now_ms


class Caller(NamedTuple):
    agent: str
    owner: str
    role: str
    space: Optional[str]


class AgentSummary(NamedTuple):
    agent: str
    owner: str
    kind: str
    presence: str


AGENT_ROLES = ("agent", "hosted")
OFFLINE = "offline"
OFFLINE_AFTER_MS = 60 * 1000
TIMEOUT: presence.Event = "NO_HEARTBEAT_60S"
VIEW = {"offline": "offline", "idle": "idle", "asleep": "closed", "busy_interruptible": "busy",
        "busy_uninterruptible": "busy"}
REASONS = ("busy", "no_session", "limited", "offline")
WAITING = {"busy": "busy", "closed": "no_session", "limited": "limited", "offline": "offline"}
Watcher = Callable[[Any, str, str, str], None]
_watchers: List[Watcher] = []
_register_rules: List[Callable[[Any, dict], None]] = []

SIGNALS: Dict[str, Optional[presence.Event]] = {
    "session_start": "SESSION_START", "prompt": "PROMPT", "tool_start": "TOOL_START", "tool_end": "TOOL_END",
    "turn_end": "TURN_END", "session_end": "SESSION_END",
    "waiter_open": None, "waiter_closed": None,
    "webhook_healthy": "WEBHOOK_HEALTHY", "wake": "WAKE", "run_end": "RUN_END", "webhook_fails_3x": "WEBHOOK_FAILS_3X",
    "heartbeat": "HEARTBEAT",
}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_space(remote: str) -> str:
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", remote.strip(), flags=re.I)
    text = re.sub(r"^[^@/]+@", "", text)
    text = re.sub(r"^([^/:]+):\d+/", r"\1/", text)
    text = re.sub(r"^([^/:]+):", r"\1/", text)
    return re.sub(r"\.git$", "", text.rstrip("/")).rstrip("/").lower()


def authenticate(tx, token: str) -> Optional[Caller]:
    row = tx.execute("SELECT id, owner, role, space FROM agents WHERE token_hash = ? AND revoked_ms IS NULL",
                     (_token_hash(token),)).fetchone()
    return Caller(row["id"], row["owner"], row["role"], row["space"]) if row else None


def register_agent(tx, card: dict, role: str, token: Optional[str] = None) -> str:
    token = token or "pst_" + secrets.token_urlsafe(32)
    now = now_ms()
    before = tx.execute("SELECT role, space, card FROM agents WHERE id = ?", (card["agent"],)).fetchone()
    if before is not None and (before["role"] in AGENT_ROLES) != (role in AGENT_ROLES):
        raise PastorError("forbidden", f"{card['agent']} belongs to a {before['role']} token",
                          "Register the agent under another id.")
    tx.execute(
        """INSERT INTO agents(id, owner, space, role, card, token_hash, created_ms, updated_ms)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET owner = excluded.owner, space = excluded.space, role = excluded.role,
               card = excluded.card, token_hash = excluded.token_hash, updated_ms = excluded.updated_ms,
               revoked_ms = NULL""",
        (card["agent"], card["owner"], card.get("space"), role, json.dumps(card, ensure_ascii=False),
         _token_hash(token), now, now))
    space, old_space = card.get("space"), before["space"] if before is not None else None
    if old_space and old_space != space:
        append(tx, space=old_space, type="agent.left", actor=card["agent"], data=json.loads(before["card"]))
    if space and space != old_space:
        append(tx, space=space, type="agent.joined", actor=card["agent"], data=card)
    return token


def profile_name(identity: str) -> str:
    if identity == "hub":
        return "pastor"
    name = re.sub(r"[^a-z0-9]+", "-", identity.lower()).strip("-") or "agent"
    return (name if name[0].isalpha() else "p" + name)[:32].rstrip("-")


def board_profile(tx, identity: str) -> str:
    row = tx.execute("SELECT board_profile FROM agents WHERE id = ?", (identity,)).fetchone()
    if row is not None and row["board_profile"]:
        return row["board_profile"]
    name = profile_name(identity)
    taken = {other["board_profile"] or profile_name(other["id"])
             for other in tx.execute("SELECT id, board_profile FROM agents WHERE id <> ?", (identity,))}
    if name in taken:
        name = f"{name[:23]}-{hashlib.sha256(identity.encode()).hexdigest()[:8]}"
    if row is not None:
        tx.execute("UPDATE agents SET board_profile = ? WHERE id = ?", (name, identity))
    return name


def identity_of_profile(tx, profile: str) -> Optional[str]:
    row = tx.execute("SELECT id FROM agents WHERE board_profile = ? AND revoked_ms IS NULL ORDER BY created_ms LIMIT 1",
                     (profile,)).fetchone()
    if row is not None:
        return row["id"]
    for row in tx.execute("SELECT id FROM agents WHERE board_profile IS NULL AND revoked_ms IS NULL ORDER BY created_ms"):
        if profile_name(row["id"]) == profile:
            return row["id"]
    return None


def revoke(tx, owner: str) -> List[str]:
    rows = tx.execute("SELECT id, role FROM agents WHERE owner = ? AND revoked_ms IS NULL ORDER BY id",
                      (owner,)).fetchall()
    tx.execute("UPDATE agents SET revoked_ms = ? WHERE owner = ? AND revoked_ms IS NULL", (now_ms(), owner))
    return [row["id"] for row in rows if row["role"] in AGENT_ROLES]


def register_rule(check: Callable[[Any, dict], None]) -> None:
    _register_rules.append(check)


def _agent_row(tx, agent: str):
    row = tx.execute("SELECT id, space, presence, card FROM agents WHERE id = ? AND role IN (?, ?)",
                     (agent, *AGENT_ROLES)).fetchone()
    if row is None:
        raise PastorError("not_found", f"no agent {agent}", "Register it with POST /v1/agents/register first.")
    return row


def record_signal(tx, agent: str, signal: str) -> str:
    if signal not in SIGNALS:
        raise PastorError("invalid_input", f"$.signal: unknown signal {signal!r}", f"Use one of {', '.join(SIGNALS)}.")
    row = _agent_row(tx, agent)
    tx.execute("UPDATE agents SET seen_ms = ? WHERE id = ?", (now_ms(), agent))
    event = SIGNALS[signal]
    moved = presence.next(row["presence"], event) if event else None
    if moved is None:
        log_event("presence.unchanged", agent=agent, presence=row["presence"], signal=signal)
        return row["presence"]
    _move(tx, row, moved, actor=agent)
    log_event("presence.changed", agent=agent, presence=moved, signal=signal)
    return moved


def _move(tx, row, moved: str, actor: str) -> None:
    tx.execute("UPDATE agents SET presence = ?, presence_ms = ? WHERE id = ?", (moved, now_ms(), row["id"]))
    append(tx, space=row["space"], type="agent.presence", actor=actor, data={"agent": row["id"], "presence": moved})
    for watcher in _watchers:
        watcher(tx, row["id"], row["presence"], moved)


def on_presence(watcher: Watcher) -> None:
    _watchers.append(watcher)


def waiting_reason(state: str) -> Optional[str]:
    return WAITING.get(VIEW[state])


def expire_presence(db) -> None:
    timed_out = [state for state, moves in presence.TRANSITIONS.items() if TIMEOUT in moves]
    with transaction(db) as tx:
        rows = tx.execute(f"SELECT id, space, presence FROM agents WHERE role = 'agent' AND presence IN "
                          f"({', '.join('?' * len(timed_out))}) AND coalesce(seen_ms, 0) <= ?",
                          (*timed_out, now_ms() - OFFLINE_AFTER_MS)).fetchall()
        for row in rows:
            _move(tx, row, presence.next(row["presence"], TIMEOUT), actor="hub")
            log_event("presence.timed_out", agent=row["id"], was=row["presence"])


def set_webhook(tx, agent: str, url: str, secret: str) -> str:
    row = _agent_row(tx, agent)
    state = presence.next(row["presence"], SIGNALS["webhook_healthy"]) or row["presence"]
    tx.execute("UPDATE agents SET webhook_url = ?, webhook_secret = ?, presence = ?, presence_ms = ? WHERE id = ?",
               (url, secret, state, now_ms(), agent))
    append(tx, space=row["space"], type="agent.presence", actor=agent, data={"agent": agent, "presence": state})
    return state


def webhook_of(tx, agent: str) -> Optional[Tuple[str, str]]:
    row = tx.execute("SELECT webhook_url, webhook_secret FROM agents WHERE id = ?", (agent,)).fetchone()
    return (row["webhook_url"], row["webhook_secret"]) if row and row["webhook_url"] else None


def presence_of(tx, agent: str) -> str:
    return _agent_row(tx, agent)["presence"]


def card_of(tx, agent: str) -> AgentCard:
    return json.loads(_agent_row(tx, agent)["card"])


def live_sessions(tx, *, owner: str, space: str) -> List[str]:
    rows = tx.execute("SELECT id FROM agents WHERE owner = ? AND space = ? AND role = 'agent' AND presence <> ? "
                      "AND revoked_ms IS NULL ORDER BY presence_ms DESC, id", (owner, space, OFFLINE))
    return [row["id"] for row in rows]


def agents_in(tx, space: str) -> List[AgentSummary]:
    rows = tx.execute("SELECT id, owner, card, presence FROM agents WHERE space = ? AND revoked_ms IS NULL "
                      "ORDER BY id", (space,))
    return [AgentSummary(row["id"], row["owner"], json.loads(row["card"])["kind"], row["presence"]) for row in rows]


def _register(ctx, card: dict) -> dict:
    owner = card["owner"]
    if owner != ctx.caller.owner:
        raise PastorError("forbidden", f"{ctx.caller.agent} cannot register agents for {owner}",
                          "Register agents under your own owner name.")
    if not re.fullmatch(re.escape(owner) + r"/[A-Za-z0-9][A-Za-z0-9._-]*(#[A-Za-z0-9._-]+)?", card["agent"]):
        raise PastorError("invalid_input", "$.agent: must be owner/harness#session or owner/name",
                          f"Use an id such as {owner}/codex#<session> or {owner}/grok.")
    card = {**card, "space": normalize_space(card["space"])}
    if not card["space"]:
        raise PastorError("invalid_input", "$.space: empty once normalized", "Send the project's git remote.")
    with transaction(ctx.db) as tx:
        for check in _register_rules:
            check(tx, card)
        token = register_agent(tx, card, "hosted" if card["kind"] == "hosted_agent" else "agent")
    return {**card, "token": token}


def _presence(ctx, _body) -> List[dict]:
    space = normalize_space(ctx.query.get("space") or ctx.caller.space or "")
    if ctx.caller.space is not None and space != ctx.caller.space:
        raise PastorError("forbidden", f"{ctx.caller.agent} reads only space {ctx.caller.space}",
                          "Leave out space, or name your own.")
    if not space:
        raise PastorError("invalid_input", "space: required", "Name the space, such as ?space=github.com/org/repo.")
    with transaction(ctx.db, write=False) as tx:
        rows = tx.execute("SELECT id, owner, card, presence, seen_ms FROM agents WHERE space = ? AND role IN (?, ?) "
                          "AND revoked_ms IS NULL ORDER BY id", (space, *AGENT_ROLES)).fetchall()
    return [{"handle": row["id"], "owner": row["owner"], "harness": json.loads(row["card"]).get("harness"),
             "state": VIEW[row["presence"]], "last_seen_ms": row["seen_ms"]} for row in rows]


def _signal(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        state = record_signal(tx, ctx.caller.agent, body["signal"])
    return {"agent": ctx.caller.agent, "presence": state}


ROUTES = [
    {"method": "POST", "path": "/v1/agents/register", "roles": ("owner",), "schema": "agent_card@1", "handler": _register},
    {"method": "POST", "path": "/v1/agents/signal", "roles": ("agent",), "schema": "signal@1", "handler": _signal},
    {"method": "GET", "path": "/v1/presence", "roles": ("owner", "frontend", "agent", "hosted"), "handler": _presence},
]
