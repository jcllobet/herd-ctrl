import hashlib
import hmac
import json
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence

import boardlink
from contract import SCHEMAS, Decision, DecisionRecord, Thread
from hub import network, registry
from hub.db import transaction
from hub.events import append
from contract.platform import PastorError, new_id, now_ms

JOIN_RULES: Dict[Optional[str], str] = {
    None: "free", "open": "free", "context": "free", "resolving": "consent",
    "escalated": "refused", "agreed": "refused", "vetoed": "refused", "closed": "free", "timed_out": "free",
}

DECISION_STATE_EVENTS = frozenset({"decision.opened", "decision.act", "decision.mode_changed", "decision.escalated",
                                   "decision.vetoed", "decision.reopened", "decision.timed_out", "decision.closed"})
RECORD_EVENTS = frozenset({"decision.made", "decision.step_done"})
DECISION_FIELDS = tuple(SCHEMAS["decision@1"]["properties"])
OWN_LABEL = "pastor.id"


class Activity(NamedTuple):
    decision: Optional[Decision]
    record: Optional[DecisionRecord]
    messages: List[dict]


def board(tx) -> boardlink.Board:
    linked = tx.database.board
    if linked is None:
        raise PastorError("board_unavailable", "the hub has no Board server",
                          "Start the hub with PASTOR_BOARD_URL and PASTOR_BOARD_TOKEN_FILE.")
    return linked


BOARD_CODES = {"claim_lost": "claim_lost", "task_claimed": "task_claimed", "task_assigned": "task_claimed",
               "post_not_found": "not_found"}


def board_error(exc: boardlink.BoardError) -> PastorError:
    if exc.code in ("board_unavailable", "unexpected_response") or exc.status == 429 or exc.status >= 500:
        return PastorError("board_unavailable", f"the Board server cannot serve it now: {exc.code}: {exc.message}",
                           "Retry shortly; nothing was written in the hub.")
    return PastorError(BOARD_CODES.get(exc.code, "board_refused"), f"Board refused it: {exc.code}: {exc.message}",
                       exc.hint or "Read Board's answer and retry.")


def call(tx, method: str, *args, **kwargs):
    try:
        return getattr(board(tx), method)(*args, **kwargs)
    except boardlink.BoardError as exc:
        raise board_error(exc) from None


def own_principal(tx) -> str:
    database = tx.database
    if database.board_principal is None:
        database.board_principal = call(tx, "me")["principal"]
    return database.board_principal


def board_actor(tx, space: str, by: Optional[dict]) -> "network.BoardActor":
    return network.board_actor(tx, space, by, own_principal(tx))


def digest(tx, text: str) -> bytes:
    secret = bytes.fromhex(tx.execute("SELECT secret FROM hub_secret").fetchone()["secret"])
    return hmac.new(secret, text.encode(), hashlib.sha256).digest()


def _mac(tx, text: str) -> str:
    return digest(tx, text).hex()


def derived_id(tx, prefix: str, *parts: str) -> str:
    return prefix + _mac(tx, "id|" + "|".join(parts))[:26]


def own_key(tx, id: str) -> str:
    return "p-" + _mac(tx, "key|" + id)[:40]


def own_post(tx, id: str, labels: Optional[Dict[str, str]] = None) -> dict:
    return {"id": own_key(tx, id), "labels": {**(labels or {}), OWN_LABEL: id}}


def own_id(tx, message: dict) -> Optional[str]:
    id = (message.get("labels") or {}).get(OWN_LABEL)
    if not id:
        return None
    if message.get("re") is None:
        return id if message.get("thread") == own_key(tx, id) else None
    try:
        posted = call(tx, "posted", own_key(tx, id), profile=(message.get("by") or {}).get("profile"))
    except PastorError as exc:
        if exc.code != "not_found":
            raise
        return None
    return id if posted["id"] == message["id"] else None


def _no_thread(thread: str) -> PastorError:
    return PastorError("not_found", f"no thread {thread}", "Use a thread id from thread.opened or /v1/threads/open.")


def thread_row(tx, thread: str, space: str):
    row = tx.execute("SELECT id, space, app, topic, created_ms, board_root FROM threads WHERE id = ? AND space = ?",
                     (thread, space)).fetchone()
    if row is None:
        raise _no_thread(thread)
    return row


def _who_is_in(tx, space: str) -> str:
    known = registry.agents_in(tx, space)
    return f"Agents in {space}: " + (", ".join(f"{k.agent} ({k.presence})" for k in known) or "none yet") + "."


def _require_in_space(tx, space: str, agents: Sequence[str]) -> None:
    known = {k.agent for k in registry.agents_in(tx, space)}
    missing = [agent for agent in agents if agent not in known]
    if missing:
        raise PastorError("not_found", f"no agent {', '.join(missing)} in {space}", _who_is_in(tx, space))


def _decision(data: dict) -> Decision:
    return {key: data[key] for key in DECISION_FIELDS if key in data}


def _activity(tx, thread: str, space: str) -> Activity:
    decision, record, messages = None, None, []
    rows = tx.execute("SELECT type, data FROM events WHERE space = ? AND thread = ? "
                      "AND (type = 'message.sent' OR type LIKE 'decision.%') ORDER BY id",
                      (space, thread))
    for row in rows:
        kind, data = row["type"], json.loads(row["data"])
        if kind == "message.sent":
            messages.append(data)
        elif kind == "decision.opened":
            decision, record = _decision(data), None
        elif decision is None:
            continue
        elif kind in DECISION_STATE_EVENTS and data.get("id") == decision["id"]:
            decision = _decision(data)
        elif kind in RECORD_EVENTS and data.get("decision") == decision["id"]:
            record = data
    return Activity(decision, record, messages)


def participants(tx, thread: str) -> List[dict]:
    rows = tx.execute("SELECT agent, role FROM participants WHERE thread = ? AND left_ms IS NULL "
                      "ORDER BY joined_ms, rowid", (thread,))
    return [{"agent": row["agent"], "role": row["role"]} for row in rows]


def _view(tx, row, decision: Optional[Decision]) -> Thread:
    return {"id": row["id"], "space": row["space"], "app": row["app"], "topic": row["topic"],
            "participants": participants(tx, row["id"]), "decision": decision["id"] if decision else None,
            "board_root": row["board_root"], "created_ms": row["created_ms"]}


def thread_view(tx, thread: str, space: str) -> Thread:
    row = thread_row(tx, thread, space)
    return _view(tx, row, _activity(tx, thread, space).decision)


def open_thread(tx, *, space: str, app: str, topic: str, opened_by: str, parties: Sequence[str],
                observers: Sequence[str] = (), id: Optional[str] = None) -> Thread:
    members = [{"agent": a, "role": "party"} for a in parties] + [{"agent": a, "role": "observer"} for a in observers]
    names = [m["agent"] for m in members]
    if not parties or len(set(names)) != len(names):
        raise PastorError("invalid_input", "a thread needs a party and names each agent once",
                          "Pass each agent once, as a party or as an observer.")
    _require_in_space(tx, space, names)
    id = id or new_id("t_")
    if tx.execute("SELECT 1 FROM threads WHERE id = ? AND space = ?", (id, space)).fetchone():
        for member in members:
            join(tx, thread=id, space=space, agent=member["agent"], role=member["role"])
        return thread_view(tx, id, space)
    root = call(tx, "post", channel=registry.channel(tx, space), text=topic or app,
                profile=registry.board_profile(tx, opened_by), **own_post(tx, id))
    return index_thread(tx, space=space, app=app, topic=topic, opened_by=opened_by, board_root=root["id"],
                        members=members, id=id)


def index_thread(tx, *, space: str, app: str, topic: str, opened_by: str, board_root: str, id: str,
                 members: Sequence[dict] = (), announce: bool = True) -> Thread:
    thread: Thread = {"id": id, "space": space, "app": app, "topic": topic,
                      "participants": list(members), "decision": None, "board_root": board_root,
                      "created_ms": now_ms()}
    tx.execute("INSERT INTO threads(id, space, app, topic, opened_by, created_ms, board_root) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)",
               (thread["id"], space, app, topic, opened_by, thread["created_ms"], board_root))
    tx.executemany("INSERT INTO participants(thread, agent, role, joined_ms) VALUES (?, ?, ?, ?)",
                   [(thread["id"], m["agent"], m["role"], thread["created_ms"]) for m in thread["participants"]])
    if announce:
        append(tx, space=space, type="thread.opened", actor=opened_by, data=thread, thread=thread["id"])
    return thread


def opening_space(tx, ctx, body: dict):
    if ctx.caller.space is not None:
        return ctx.caller.space
    first = next((name for name in body["with"] if "/" in name), None)
    if first is None:
        raise PastorError("invalid_input", "$.with: an owner names at least one agent",
                          "The thread goes in that agent's space.")
    return network.located(registry.agent_space(tx, first), registry.no_agent(first))


def open_with(tx, caller, *, space: str, app: str, topic: str, names: Sequence[str],
              client_id: Optional[str] = None) -> Thread:
    parties = [caller.agent] if caller.space else []
    for name in names:
        found = [name] if "/" in name else registry.live_sessions(tx, owner=name, space=space)
        if not found:
            raise PastorError("not_found", f"{name} has no live session in {space}", _who_is_in(tx, space))
        parties += [agent for agent in found if agent not in parties]
    if len(parties) < 2:
        raise PastorError("invalid_input", "$.with: a thread needs two agents, counting an agent caller",
                          "Name a teammate's agent or owner.")
    known = {found.agent for found in registry.agents_in(tx, space)}
    for party in (party for party in parties if party in known):
        reason = network.refusal(tx, space, [party])
        if reason:
            raise PastorError("forbidden", f"cannot open a thread with {party}: {reason}",
                              "Open it with someone who can read this repository, or ask an owner to fix access.")
    return open_thread(tx, space=space, app=app, topic=topic, opened_by=caller.agent, parties=parties,
                       id=derived_id(tx, "t_", space, caller.agent, client_id) if client_id else None)


def join_rule(phase: Optional[str], role: str) -> str:
    return "free" if role == "observer" else JOIN_RULES[phase]


def join(tx, *, thread: str, space: str, agent: str, role: str, consenting: Iterable[str] = ()) -> Thread:
    row = thread_row(tx, thread, space)
    _require_in_space(tx, space, [agent])
    current = participants(tx, thread)
    activity = _activity(tx, thread, space)
    if {"agent": agent, "role": role} in current:
        return _view(tx, row, activity.decision)
    phase = activity.decision["phase"] if activity.decision else None
    rule = join_rule(phase, role)
    if rule == "refused":
        raise PastorError("invalid_state", f"{agent} cannot join {thread} as a party while its decision is {phase}",
                          "Join after the decision closes or an owner reopens it.")
    if rule == "consent":
        agreed = set(consenting)
        missing = [p["agent"] for p in current if p["role"] == "party"
                   and (p["agent"] not in agreed or registry.presence_of(tx, p["agent"]) == registry.OFFLINE)]
        if missing:
            raise PastorError("invalid_state", f"{agent} joins {thread} mid-decision only with every party's consent, "
                              f"and {', '.join(missing)} has not given it or is offline",
                              "Collect every present party's consent first (D33).")
    tx.execute("INSERT INTO participants(thread, agent, role, joined_ms) VALUES (?, ?, ?, ?) "
               "ON CONFLICT(thread, agent) DO UPDATE SET role = excluded.role, left_ms = NULL",
               (thread, agent, role, now_ms()))
    append(tx, space=space, type="thread.participant_joined", actor="hub", data={"agent": agent, "role": role},
           thread=thread)
    return _view(tx, row, activity.decision)


def by_board_root(tx, space: str, root: str):
    return tx.execute("SELECT id, space, app, topic, created_ms, board_root FROM threads WHERE space = ? "
                      "AND board_root = ?", (space, root)).fetchone()


def _thread_space(tx, ctx, body: dict) -> network.Located:
    row = tx.execute("SELECT space FROM threads WHERE id = ?", (body["thread"],)).fetchone()
    return network.located(row["space"] if row else None, _no_thread(body["thread"]))


def _show(ctx, body: dict) -> dict:
    with transaction(ctx.db, write=False) as tx:
        row = thread_row(tx, body["thread"], ctx.repo)
        waiting = tx.execute("SELECT 1 FROM suggestions WHERE id = ? AND state <> 'accepted'", (row["id"],)).fetchone()
        if waiting is not None and ctx.caller.role in registry.AGENT_ROLES:
            raise _no_thread(row["id"])
        activity = _activity(tx, row["id"], ctx.repo)
        return {"thread": _view(tx, row, activity.decision), "decision": activity.decision,
                "messages": activity.messages, "record": activity.record}


ROUTES = [
    {"method": "POST", "path": "/v1/threads/show", "scope": _thread_space,
     "roles": ("owner", "agent", "hosted", "frontend"), "schema": "thread_show@1", "handler": _show},
]
