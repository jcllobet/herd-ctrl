import hashlib
import json
import re
import secrets
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from contract import AgentCard
from hub.db import transaction
from hub.events import append
from hub.registry import presence
from contract.platform import PastorError, log_event, now_ms, reset_at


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
    shown: str


AGENT_ROLES = ("agent", "hosted")
NETWORK = "network"
OFFLINE = "offline"
LIMITED = "limited"
USAGE = ("ok", LIMITED)
OFFLINE_AFTER_MS = 60 * 1000
TIMEOUT: presence.Event = "NO_HEARTBEAT_60S"
VIEW = {"offline": "offline", "idle": "idle", "asleep": "closed", "busy_interruptible": "busy",
        "busy_uninterruptible": "busy"}
REASONS = ("busy", "no_session", "limited", "offline")
WAITING = {"busy": "busy", "closed": "no_session", "limited": "limited", "offline": "offline"}
Watcher = Callable[[Any, str, str, str], None]
_watchers: List[Watcher] = []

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
    before = tx.execute("SELECT role, space FROM agents WHERE id = ?", (card["agent"],)).fetchone()
    if before is not None and (before["role"] in AGENT_ROLES) != (role in AGENT_ROLES):
        raise PastorError("forbidden", f"{card['agent']} belongs to a {before['role']} token",
                          "Register the agent under another id.")
    if before is not None and before["space"] != card.get("space"):
        raise PastorError("invalid_state", f"{card['agent']} is bound to {before['space']}",
                          "An agent id stays in the repository it first registered in; register a new id there.")
    if card.get("space"):
        channel(tx, card["space"])
    tx.execute(
        """INSERT INTO agents(id, owner, space, role, card, token_hash, created_ms, updated_ms)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET owner = excluded.owner, space = excluded.space, role = excluded.role,
               card = excluded.card, token_hash = excluded.token_hash, updated_ms = excluded.updated_ms,
               revoked_ms = NULL""",
        (card["agent"], card["owner"], card.get("space"), role, json.dumps(card, ensure_ascii=False),
         _token_hash(token), now, now))
    if before is None and card.get("space"):
        append(tx, space=card["space"], type="agent.joined", actor=card["agent"], data=card)
    return token


def add_identity(tx, card: dict) -> None:
    now = now_ms()
    tx.execute("INSERT INTO agents(id, owner, space, role, card, token_hash, created_ms, updated_ms) "
               "VALUES (?, ?, NULL, 'owner', ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
               (card["agent"], card["owner"], json.dumps(card, ensure_ascii=False), "none:" + card["agent"], now, now))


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


def natural_channel(space: str) -> str:
    if space == NETWORK:
        return NETWORK
    parts = space.split("/")
    if len(parts) > 1 and "." in parts[0]:
        parts = parts[1:]
    segments = [re.sub(r"[^a-z0-9_-]+", "-", part.lower()).strip("-") or "x" for part in parts]
    return "repo/" + "/".join(s if s[0].isalnum() else "x" + s for s in segments)


def channel(tx, space: str) -> str:
    if space == NETWORK:
        return NETWORK
    row = tx.execute("SELECT channel FROM channels WHERE space = ?", (space,)).fetchone()
    if row is not None:
        return row["channel"]
    natural, digest, length = natural_channel(space), hashlib.sha256(space.encode()).hexdigest(), 0
    name = natural
    while tx.execute("SELECT 1 FROM channels WHERE channel = ?", (name,)).fetchone() is not None:
        length += 8 if length == 0 else 4
        name = f"{natural}-{digest[:length]}"
    tx.execute("INSERT INTO channels(space, channel, bound_ms) VALUES (?, ?, ?)", (space, name, now_ms()))
    log_event("registry.channel_bound", space=space, channel=name)
    return name


def space_of_channel(tx, name: str) -> Optional[str]:
    if name == NETWORK:
        return NETWORK
    row = tx.execute("SELECT space FROM channels WHERE channel = ?", (name,)).fetchone()
    return row["space"] if row else None


def bind_known(tx) -> None:
    rows = tx.execute("SELECT DISTINCT space FROM agents WHERE space IS NOT NULL AND space NOT IN "
                      "(SELECT space FROM channels) UNION SELECT DISTINCT space FROM threads WHERE space <> ? "
                      "AND space NOT IN (SELECT space FROM channels) ORDER BY 1", (NETWORK,)).fetchall()
    for row in rows:
        channel(tx, row["space"])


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


def no_agent(agent: str) -> PastorError:
    return PastorError("not_found", f"no agent {agent}", "Register it with POST /v1/agents/register first.")


def _agent_row(tx, agent: str):
    row = tx.execute("SELECT id, space, presence, usage, usage_resets_ms, card FROM agents WHERE id = ? AND role IN (?, ?)",
                     (agent, *AGENT_ROLES)).fetchone()
    if row is None:
        raise no_agent(agent)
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


def shown(presence_state: str, usage: str) -> str:
    return LIMITED if usage == LIMITED and presence_state != OFFLINE else VIEW[presence_state]


def _move(tx, row, moved: str, actor: str) -> None:
    tx.execute("UPDATE agents SET presence = ?, presence_ms = ? WHERE id = ?", (moved, now_ms(), row["id"]))
    _tell(tx, row, actor, shown(row["presence"], row["usage"]), shown(moved, row["usage"]), presence=moved)


def _tell(tx, row, actor: str, before: str, after: str, **data) -> None:
    append(tx, space=row["space"], type="agent.presence", actor=actor, data={"agent": row["id"], **data})
    for watcher in _watchers:
        watcher(tx, row["id"], before, after)


def set_usage(tx, agent: str, state: str, resets_at_ms: Optional[int], source: str,
              utilization: Optional[float] = None, window: Optional[str] = None) -> dict:
    row = _agent_row(tx, agent)
    usage = LIMITED if state == LIMITED else "ok"
    resets = reset_at(resets_at_ms) if state != "ok" else None
    if (row["usage"], row["usage_resets_ms"]) != (usage, resets if usage == LIMITED else None):
        tx.execute("UPDATE agents SET usage = ?, usage_resets_ms = ?, usage_source = ? WHERE id = ?",
                   (usage, resets if usage == LIMITED else None, source, agent))
        _tell(tx, row, agent, shown(row["presence"], row["usage"]), shown(row["presence"], usage),
              presence=row["presence"], usage=usage, resets_at_ms=resets, source=source)
    card = json.loads(row["card"])
    tx.execute("INSERT INTO usage_accounts(owner, harness, state, utilization, window, resets_at_ms, source, at_ms) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(owner, harness) DO UPDATE SET state = excluded.state, "
               "utilization = excluded.utilization, window = excluded.window, resets_at_ms = excluded.resets_at_ms, "
               "source = excluded.source, at_ms = excluded.at_ms WHERE NOT (excluded.state = 'ok' AND "
               "excluded.utilization IS NULL AND usage_accounts.state = 'low')",
               (card["owner"], card.get("harness") or "none", state, utilization, window, resets, source, now_ms()))
    log_event("presence.usage", agent=agent, usage=state, utilization=utilization, resets_at_ms=resets, source=source)
    return {"agent": agent, "state": shown(row["presence"], usage), "usage": state, "utilization": utilization,
            "resets_at_ms": resets}


def on_presence(watcher: Watcher) -> None:
    _watchers.append(watcher)


def waiting_reason(state: str) -> Optional[str]:
    return WAITING.get(state)


def expire_presence(db) -> None:
    timed_out = [state for state, moves in presence.TRANSITIONS.items() if TIMEOUT in moves]
    with transaction(db) as tx:
        rows = tx.execute(f"SELECT id, space, presence, usage FROM agents WHERE role = 'agent' AND presence IN "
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
    _tell(tx, row, agent, shown(row["presence"], row["usage"]), shown(state, row["usage"]), presence=state)
    return state


def webhook_of(tx, agent: str) -> Optional[Tuple[str, str]]:
    row = tx.execute("SELECT webhook_url, webhook_secret FROM agents WHERE id = ?", (agent,)).fetchone()
    return (row["webhook_url"], row["webhook_secret"]) if row and row["webhook_url"] else None


def presence_of(tx, agent: str) -> str:
    return _agent_row(tx, agent)["presence"]


def shown_of(tx, agent: str) -> str:
    row = _agent_row(tx, agent)
    return shown(row["presence"], row["usage"])


def card_of(tx, agent: str) -> AgentCard:
    return json.loads(_agent_row(tx, agent)["card"])


def live_sessions(tx, *, owner: str, space: str) -> List[str]:
    rows = tx.execute("SELECT id FROM agents WHERE owner = ? AND space = ? AND role = 'agent' AND presence <> ? "
                      "AND revoked_ms IS NULL ORDER BY presence_ms DESC, id", (owner, space, OFFLINE))
    return [row["id"] for row in rows]


def agents_in(tx, space: str) -> List[AgentSummary]:
    rows = tx.execute("SELECT id, owner, card, presence, usage FROM agents WHERE space = ? AND revoked_ms IS NULL "
                      "ORDER BY id", (space,))
    return [AgentSummary(row["id"], row["owner"], json.loads(row["card"])["kind"], row["presence"],
                         shown(row["presence"], row["usage"])) for row in rows]


def _register(ctx, card: dict) -> dict:
    owner = card["owner"]
    if owner != ctx.caller.owner:
        raise PastorError("forbidden", f"{ctx.caller.agent} cannot register agents for {owner}",
                          "Register agents under your own owner name.")
    if not re.fullmatch(re.escape(owner) + r"/[A-Za-z0-9][A-Za-z0-9._-]*(#[A-Za-z0-9._-]+)?", card["agent"]):
        raise PastorError("invalid_input", "$.agent: must be owner/harness#session or owner/name",
                          f"Use an id such as {owner}/codex#<session> or {owner}/grok.")
    card = {**card, "space": ctx.repo}
    with transaction(ctx.db) as tx:
        token = register_agent(tx, card, "hosted" if card["kind"] == "hosted_agent" else "agent")
    return {**card, "token": token}


def _card_space(tx, ctx, card: dict) -> str:
    space = normalize_space(card["space"])
    if not space or space == NETWORK:
        raise PastorError("invalid_input", f"$.space: {'empty once normalized' if not space else 'not a repository'}",
                          "Send the project's git remote; the network space holds talk, not agents.")
    return space


def registered_in(tx, identity: str, space: str) -> bool:
    column = "id" if "/" in identity else "owner"
    return tx.execute(f"SELECT 1 FROM agents WHERE {column} = ? AND space = ? AND role IN (?, ?) "
                      "AND revoked_ms IS NULL LIMIT 1", (identity, space, *AGENT_ROLES)).fetchone() is not None


def agent_space(tx, agent: str) -> Optional[str]:
    row = tx.execute("SELECT space FROM agents WHERE id = ? AND role IN (?, ?)", (agent, *AGENT_ROLES)).fetchone()
    return row["space"] if row else None


def _presence_space(tx, ctx, _body) -> str:
    space = normalize_space(ctx.query.get("space") or ctx.caller.space or "")
    if not space:
        raise PastorError("invalid_input", "space: required", "Name the space, such as ?space=github.com/org/repo.")
    return space


def _presence(ctx, _body) -> List[dict]:
    with transaction(ctx.db, write=False) as tx:
        rows = tx.execute("SELECT id, owner, card, presence, usage, usage_resets_ms, seen_ms FROM agents WHERE space = ? "
                          "AND role IN (?, ?) AND revoked_ms IS NULL ORDER BY id", (ctx.repo, *AGENT_ROLES)).fetchall()
    return [{"handle": row["id"], "owner": row["owner"], "harness": json.loads(row["card"]).get("harness"),
             "state": shown(row["presence"], row["usage"]), "last_seen_ms": row["seen_ms"],
             **({"resets_at_ms": row["usage_resets_ms"]} if row["usage"] == LIMITED else {})} for row in rows]


def _signal(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        state = record_signal(tx, ctx.caller.agent, body["signal"])
    return {"agent": ctx.caller.agent, "presence": state}


def _usage(ctx, body: dict) -> dict:
    if ctx.query["handle"] != ctx.caller.agent:
        raise PastorError("forbidden", f"{ctx.caller.agent} reports usage only for itself",
                          "Post to /v1/agents/{your own handle}/usage.")
    with transaction(ctx.db) as tx:
        return set_usage(tx, ctx.caller.agent, body["state"], body.get("resets_at_ms"), body["source"],
                         body.get("utilization"), body.get("window"))


ROUTES = [
    {"method": "POST", "path": "/v1/agents/{handle}/usage", "scope": "own", "roles": ("agent", "hosted"),
     "schema": "usage@1", "handler": _usage},
    {"method": "POST", "path": "/v1/agents/register", "scope": _card_space,
     "roles": ("owner",), "schema": "agent_card@1", "handler": _register},
    {"method": "POST", "path": "/v1/agents/signal", "scope": "own", "roles": ("agent",), "schema": "signal@1",
     "handler": _signal},
    {"method": "GET", "path": "/v1/presence", "scope": _presence_space,
     "roles": ("owner", "frontend", "agent", "hosted"), "handler": _presence},
]
