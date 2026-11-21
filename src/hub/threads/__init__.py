import json
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence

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


class Activity(NamedTuple):
    decision: Optional[Decision]
    record: Optional[DecisionRecord]
    messages: List[dict]
    parts: List[dict]


def _no_thread(thread: str) -> PastorError:
    return PastorError("not_found", f"no thread {thread}", "Use a thread id from thread.opened or /v1/threads/open.")


def _thread_row(tx, thread: str):
    row = tx.execute("SELECT id, space, app, topic, created_ms FROM threads WHERE id = ?", (thread,)).fetchone()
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
    decision, record, messages, parts = None, None, [], {}
    rows = tx.execute("SELECT type, data FROM events WHERE space = ? AND thread = ? "
                      "AND (type = 'message.sent' OR type LIKE 'decision.%' OR type LIKE 'task.part_%') ORDER BY id",
                      (space, thread))
    for row in rows:
        kind, data = row["type"], json.loads(row["data"])
        if kind == "message.sent":
            messages.append(data)
        elif kind.startswith("task.part_"):
            parts[data["id"]] = data
        elif kind == "decision.opened":
            decision, record = _decision(data), None
        elif decision is None:
            continue
        elif kind in DECISION_STATE_EVENTS and data.get("id") == decision["id"]:
            decision = _decision(data)
        elif kind in RECORD_EVENTS and data.get("decision") == decision["id"]:
            record = data
    return Activity(decision, record, messages, list(parts.values()))


def participants(tx, thread: str) -> List[dict]:
    rows = tx.execute("SELECT agent, role FROM participants WHERE thread = ? AND left_ms IS NULL "
                      "ORDER BY joined_ms, rowid", (thread,))
    return [{"agent": row["agent"], "role": row["role"]} for row in rows]


def _view(tx, row, decision: Optional[Decision]) -> Thread:
    return {"id": row["id"], "space": row["space"], "app": row["app"], "topic": row["topic"],
            "participants": participants(tx, row["id"]), "decision": decision["id"] if decision else None,
            "created_ms": row["created_ms"]}


def thread_view(tx, thread: str) -> Thread:
    row = _thread_row(tx, thread)
    return _view(tx, row, _activity(tx, thread, row["space"]).decision)


def open_thread(tx, *, space: str, app: str, topic: str, opened_by: str, parties: Sequence[str],
                observers: Sequence[str] = ()) -> Thread:
    members = [{"agent": a, "role": "party"} for a in parties] + [{"agent": a, "role": "observer"} for a in observers]
    names = [m["agent"] for m in members]
    if not parties or len(set(names)) != len(names):
        raise PastorError("invalid_input", "a thread needs a party and names each agent once",
                          "Pass each agent once, as a party or as an observer.")
    _require_in_space(tx, space, names)
    thread: Thread = {"id": new_id("t_"), "space": space, "app": app, "topic": topic, "participants": members,
                      "decision": None, "created_ms": now_ms()}
    tx.execute("INSERT INTO threads(id, space, app, topic, opened_by, created_ms) VALUES (?, ?, ?, ?, ?, ?)",
               (thread["id"], space, app, topic, opened_by, thread["created_ms"]))
    tx.executemany("INSERT INTO participants(thread, agent, role, joined_ms) VALUES (?, ?, ?, ?)",
                   [(thread["id"], m["agent"], m["role"], thread["created_ms"]) for m in members])
    append(tx, space=space, type="thread.opened", actor=opened_by, data=thread, thread=thread["id"])
    return thread


def open_with(tx, caller, *, app: str, topic: str, names: Sequence[str]) -> Thread:
    space = caller.space
    if space is None:
        first = next((name for name in names if "/" in name), None)
        if first is None:
            raise PastorError("invalid_input", "$.with: an owner names at least one agent",
                              "The thread goes in that agent's space.")
        space = registry.card_of(tx, first)["space"]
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
        reason = network.refusal(tx, [caller.owner, network.owner_of(party)], space)
        if reason:
            raise PastorError("forbidden", f"cannot open a thread with {party}: {reason}",
                              "Open it with someone who can read this repository, or ask an owner to fix access.")
    return open_thread(tx, space=space, app=app, topic=topic, opened_by=caller.agent, parties=parties)


def join_rule(phase: Optional[str], role: str) -> str:
    return "free" if role == "observer" else JOIN_RULES[phase]


def join(tx, *, thread: str, agent: str, role: str, consenting: Iterable[str] = ()) -> Thread:
    row = _thread_row(tx, thread)
    _require_in_space(tx, row["space"], [agent])
    current = participants(tx, thread)
    activity = _activity(tx, thread, row["space"])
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
    append(tx, space=row["space"], type="thread.participant_joined", actor="hub", data={"agent": agent, "role": role},
           thread=thread)
    return _view(tx, row, activity.decision)


def _show(ctx, body: dict) -> dict:
    with transaction(ctx.db, write=False) as tx:
        row = _thread_row(tx, body["thread"])
        if ctx.caller.space not in (None, row["space"]):
            raise _no_thread(body["thread"])
        activity = _activity(tx, row["id"], row["space"])
        shown = {"thread": _view(tx, row, activity.decision), "decision": activity.decision,
                 "messages": activity.messages, "record": activity.record}
        return {**shown, "parts": activity.parts} if row["app"] == "task" else shown


ROUTES = [
    {"method": "POST", "path": "/v1/threads/show", "roles": ("owner", "agent", "hosted", "frontend"),
     "schema": "thread_show@1", "handler": _show},
]
