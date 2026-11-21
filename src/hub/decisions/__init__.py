import json
import math
import os
from typing import Callable, Dict, Mapping, NamedTuple, Optional, Sequence, Tuple

from contract import ACTS_BY_MODE, Decision, DecisionRecord, Envelope, Thread, parse
from hub import delivery, registry, threads
from hub.db import transaction
from hub.decisions import engine, rules
from hub.decisions.rules import Act, DecisionState, Facts
from hub.events import append
from contract.platform import PastorError, new_id, now_ms

DECISION_ACTS = frozenset(act for acts in ACTS_BY_MODE.values() for act in acts) | {"step_done"}
DECISION_CHOICES = ("decide", "veto", "reopen", "mode")
PART_CHOICES = ("unblock", "drop", "lift")
SLOW_REPLIES = 10
COLUMNS = ("id, thread, question, mode, mode_set_by, controller, phase, per_party_messages, rounds, deadline_ms, "
           "quota_used, standing, vetoes, mode_changes, escalated_ms, state")

Subscriber = Callable[[object, dict], None]
_subscribers: Dict[str, Subscriber] = {}
_part_choices: Dict[str, Callable[[object, object, dict], dict]] = {}


class Policy(NamedTuple):
    per_party_messages: int
    rounds: int
    deadline_ms: int
    veto_window_ms: int
    owner_silence_ms: int


SETTINGS = (
    ("per_party_messages", "PASTOR_DECISION_QUOTA", 3, None),
    ("rounds", "PASTOR_DEBATE_ROUNDS", 2, None),
    ("deadline_ms", "PASTOR_DECISION_DEADLINE_S", 600, 1000),
    ("veto_window_ms", "PASTOR_VETO_WINDOW_S", 10, 1000),
    ("owner_silence_ms", "PASTOR_OWNER_SILENCE_S", 1800, 1000),
)


def policy(env: Optional[Mapping[str, str]] = None) -> Policy:
    env = os.environ if env is None else env
    values = {}
    for field, name, default, unit in SETTINGS:
        text = env.get(name, "")
        try:
            number = float(text) if text else float(default)
        except ValueError:
            number = -1.0
        if not math.isfinite(number) or number < 0 or (unit is None and (number != int(number) or number < 1)):
            kind = "whole number of at least 1" if unit is None else "number of seconds"
            raise PastorError("invalid_input", f"{name} must be a {kind}, got {text!r}",
                              f"Unset {name} for the default of {default}.")
        values[field] = int(number * unit) if unit else int(number)
    return Policy(**values)


def subscribe(name: str, callback: Subscriber) -> None:
    _subscribers[name] = callback


def handle_part_choices(handler: Callable[[object, object, dict], dict]) -> None:
    _part_choices["handler"] = handler


def _state(row) -> DecisionState:
    return rules.from_row(row, json.loads(row["quota_used"]), json.loads(row["standing"]), json.loads(row["state"]))


def _get(tx, decision: str) -> DecisionState:
    row = tx.execute(f"SELECT {COLUMNS} FROM decisions WHERE id = ?", (decision,)).fetchone()
    if row is None:
        raise PastorError("not_found", f"no decision {decision}", "Use a decision id from decision.opened.")
    return _state(row)


def _current(tx, thread: str, *, recorded: bool = False) -> Optional[DecisionState]:
    query = (f"SELECT {COLUMNS} FROM decisions d WHERE thread = ?"
             + (" AND EXISTS (SELECT 1 FROM decision_records r WHERE r.decision = d.id)" if recorded else "")
             + " ORDER BY opened_ms DESC, rowid DESC LIMIT 1")
    row = tx.execute(query, (thread,)).fetchone()
    return _state(row) if row else None


def _parties(tx, thread: str) -> Tuple[str, ...]:
    return tuple(p["agent"] for p in threads.participants(tx, thread) if p["role"] == "party")


def _deadline(tx, parties: Tuple[str, ...], now: int, pol: Policy) -> int:
    slowest = max((registry.card_of(tx, p).get("reach", {}).get("typical_reply_s", 0) for p in parties), default=0)
    return now + max(pol.deadline_ms, SLOW_REPLIES * int(slowest) * 1000)


def _facts(tx, d: DecisionState, pol: Policy) -> Facts:
    parties, now = _parties(tx, d.thread), now_ms()
    present = frozenset(p for p in parties if registry.presence_of(tx, p) != registry.OFFLINE)
    return Facts(parties, present, now, _deadline(tx, parties, now, pol))


def _wire(d: DecisionState, parties: Tuple[str, ...]) -> Decision:
    standing = [p for p in parties if p in d.standing]
    return {"id": d.id, "thread": d.thread, "question": d.question, "mode": d.mode, "mode_set_by": d.mode_set_by,
            "controller": d.controller, "phase": rules.wire_phase(d.phase),
            "budget": {"per_party_messages": d.per_party_messages, "deadline_ms": d.deadline_ms, "rounds": d.rounds},
            "quota_used": dict(d.quota_used), "standing": standing, "vetoes": d.vetoes, "mode_changes": d.mode_changes}


def _record(row) -> DecisionRecord:
    return {"id": row["id"], "decision": row["decision"], "decided_by": row["decided_by"],
            "provisional": bool(row["provisional"]), "at_ms": row["at_ms"], "plan": json.loads(row["plan"]),
            "steps_done": json.loads(row["steps_done"])}


def _append(tx, d: DecisionState, kind: str, actor: str, data: dict) -> None:
    event = append(tx, space=d.space, type=kind, actor=actor, data=data, thread=d.thread)
    for callback in list(_subscribers.values()):
        callback(tx, event)


PHASE_EVENTS = {rules.ESCALATED: "decision.escalated", rules.VETOED: "decision.vetoed",
                rules.TIMED_OUT: "decision.timed_out"}
AGREED_BY = {
    "owners": "{decider} decided for the owners",
    "rule": "the owners were silent, so the policy rule decided, provisionally",
    "controller": "the deadline passed with nothing pending, so the controller's plan stands",
}


def _commit(tx, before: DecisionState, after: DecisionState, facts: Facts, *, actor: str,
            act: Optional[Act] = None, envelope: Optional[Envelope] = None, choice: Optional[str] = None) -> None:
    tx.execute("UPDATE decisions SET mode = ?, mode_set_by = ?, controller = ?, phase = ?, deadline_ms = ?, "
               "quota_used = ?, standing = ?, vetoes = ?, mode_changes = ?, escalated_ms = ?, state = ?, updated_ms = ? "
               "WHERE id = ?",
               (after.mode, after.mode_set_by, after.controller, after.phase, after.deadline_ms,
                json.dumps(dict(after.quota_used)), json.dumps(sorted(after.standing)), after.vetoes,
                after.mode_changes, after.escalated_ms, json.dumps(rules.to_state(after)), facts.now, after.id))
    data = _wire(after, facts.parties)
    if act is not None and envelope is not None:
        tx.execute("INSERT INTO decision_acts(id, decision, actor, act, body, at_ms) VALUES (?, ?, ?, ?, ?, ?)",
                   (act.id, after.id, act.actor, act.name, json.dumps(envelope, ensure_ascii=False), facts.now))
        extra = {"data": envelope["data"]} if envelope.get("data") else {}
        _append(tx, after, "decision.act", act.actor,
                {**data, "act": act.name, "message": act.id, "text": act.text, **extra})
    if choice is not None:
        _append(tx, after, "owner.decision", actor, {"decision": after.id, "owner": actor, "choice": choice})
    if after.mode != before.mode:
        _append(tx, after, "decision.mode_changed", actor, data)
    if after.phase == before.phase:
        return
    if after.phase == rules.CONTEXT and before.phase != rules.OPEN:
        _append(tx, after, "decision.reopened", actor, data)
    elif after.phase in PHASE_EVENTS:
        _append(tx, after, PHASE_EVENTS[after.phase], actor, data)
    elif after.phase == rules.AGREED and act is None:
        text = AGREED_BY[after.outcome.decided_by].format(decider=after.outcome.decider)
        _append(tx, after, "decision.act", actor, {**data, "act": "decide", "message": None, "text": text})
    elif after.phase == rules.CLOSED:
        if after.closed_as == "record":
            _write_record(tx, after, facts.now, actor)
        _append(tx, after, "decision.closed", actor, data)


def _write_record(tx, d: DecisionState, now: int, actor: str) -> None:
    outcome = d.outcome
    record: DecisionRecord = {"id": new_id("r_"), "decision": d.id, "decided_by": outcome.decided_by,
                              "provisional": outcome.provisional, "at_ms": now, "plan": list(outcome.plan),
                              "steps_done": []}
    tx.execute("INSERT INTO decision_records(id, decision, decided_by, provisional, plan, steps_done, at_ms) "
               "VALUES (?, ?, ?, ?, ?, '[]', ?)",
               (record["id"], d.id, record["decided_by"], int(record["provisional"]), json.dumps(record["plan"]), now))
    _append(tx, d, "decision.made", actor, record)


def _synced(tx, d: DecisionState, facts: Facts) -> DecisionState:
    after = rules.sync(d, facts)
    if after is not d:
        _commit(tx, d, after, facts, actor="hub")
    return after


def open_decision(tx, *, thread: str, question: str, mode: str = "peers", mode_set_by: str = "default",
                  controller: Optional[str] = None, shared: Sequence[str] = ()) -> Decision:
    view = threads.thread_view(tx, thread)
    current = _current(tx, thread)
    if current is not None and current.phase not in engine.FINAL:
        raise PastorError("invalid_state", f"{thread} already has the decision {current.id} in progress",
                          "Act in that decision, or open the new one after it ends.")
    if len(question) > 1000:
        raise PastorError("invalid_input", "$.question: at most 1000 characters", "Shorten the question.")
    parties = tuple(p["agent"] for p in view["participants"] if p["role"] == "party")
    pol, now = policy(), now_ms()
    d = rules.opened(decision=new_id("d_"), thread=thread, space=view["space"], question=question, mode=mode,
                     mode_set_by=mode_set_by, controller=controller, parties=parties,
                     per_party_messages=pol.per_party_messages, rounds=pol.rounds,
                     deadline_ms=_deadline(tx, parties, now, pol))._replace(ctx=frozenset(shared) & set(parties))
    tx.execute(f"INSERT INTO decisions({COLUMNS}, opened_ms, updated_ms) VALUES ({', '.join('?' * 18)})",
               (d.id, d.thread, d.question, d.mode, d.mode_set_by, d.controller, d.phase, d.per_party_messages,
                d.rounds, d.deadline_ms, "{}", json.dumps(sorted(d.standing)), 0, 0, None,
                json.dumps(rules.to_state(d)), now, now))
    data = _wire(d, parties)
    _append(tx, d, "decision.opened", "hub", data)
    return data


def _plan_from(value: dict, where: str) -> Optional[rules.Plan]:
    try:
        if "steps" in value:
            return tuple(parse("plan@1", value)["steps"])
        if "parts" in value:
            parts = parse("task_plan@1", value)["parts"]
            return tuple({"step": i, "agent": part.get("assignee") or "unassigned", "does": part["goal"],
                          **({"refs": part["areas"]} if part.get("areas") else {})} for i, part in enumerate(parts, 1))
    except PastorError as exc:
        raise PastorError("invalid_input", where + exc.message[1:], exc.hint) from None
    return None


def _parse_act(caller, envelope: Envelope) -> Act:
    if envelope["from"] != caller.agent:
        raise PastorError("forbidden", f"{caller.agent} cannot act as {envelope['from']}", "Set from to your own agent id.")
    if not envelope.get("thread"):
        raise PastorError("invalid_input", "$.thread: a decision act names its thread", "Use the thread id of the decision.")
    if envelope["act"] not in DECISION_ACTS:
        raise PastorError("act_not_allowed", f"{envelope['act']} is not a decision act",
                          "Send say, ask and answer with /v1/send, and task part acts with /v1/tasks/act.")
    plan, mode, step = None, None, None
    for i, item in enumerate(envelope.get("data", [])):
        value, where = item["value"], f"$.data[{i}].value"
        plan = plan or _plan_from(value, where)
        if isinstance(value.get("mode"), str):
            mode = value["mode"]
        if "step" in value and "steps" not in value:
            if not isinstance(value["step"], int) or isinstance(value["step"], bool) or value["step"] < 1:
                raise PastorError("invalid_input", f"{where}.step: a plan step number from 1", "Name the step you finished.")
            step = value["step"]
    return Act(envelope["id"], caller.agent, envelope["act"], envelope["text"], plan, mode, step,
               envelope.get("in_reply_to"), bool(envelope.get("data")))


def _party(tx, caller, d: Optional[DecisionState], thread: str) -> DecisionState:
    if d is None or d.space != caller.space:
        raise PastorError("not_found", f"no decision on thread {thread}",
                          "Open one with /v1/threads/open, or read the thread with /v1/threads/show.")
    role = next((p["role"] for p in threads.participants(tx, thread) if p["agent"] == caller.agent), None)
    if role != "party":
        raise PastorError("forbidden", f"{caller.agent} is {'an observer' if role else 'not a participant'} of {thread}",
                          "Only the thread's parties act in its decision; observers never decide.")
    return d


def _seen(tx, act_id: str) -> Optional[str]:
    row = tx.execute("SELECT decision FROM decision_acts WHERE id = ?", (act_id,)).fetchone()
    return row["decision"] if row else None


def _send(tx, caller, envelope: Envelope, thread: str) -> None:
    delivery.send(tx, caller, {**envelope, "thread": thread, "to": [{"kind": "thread", "id": thread}]})


def act(tx, caller, envelope: Envelope) -> Decision:
    a = _parse_act(caller, envelope)
    thread = envelope["thread"]
    if a.name == "step_done":
        return _step_done(tx, caller, envelope, a, thread)
    d = _party(tx, caller, _current(tx, thread), thread)
    seen = _seen(tx, a.id)
    if seen is not None:
        d = _get(tx, seen)
        return _wire(d, _parties(tx, d.thread))
    facts = _facts(tx, d, policy())
    d = _synced(tx, d, facts)
    after = rules.act(d, facts, a)
    _commit(tx, d, after, facts, actor=a.actor, act=a, envelope=envelope)
    _send(tx, caller, envelope, thread)
    return _wire(after, facts.parties)


def _step_done(tx, caller, envelope: Envelope, a: Act, thread: str) -> Decision:
    d = _party(tx, caller, _current(tx, thread, recorded=True), thread)
    if _seen(tx, a.id) is None:
        record = record_of(tx, d.id)
        step = rules.next_step(tuple(record["plan"]), tuple(record["steps_done"]), a.actor, a.step)
        record = {**record, "steps_done": sorted(record["steps_done"] + [step])}
        tx.execute("UPDATE decision_records SET steps_done = ? WHERE id = ?", (json.dumps(record["steps_done"]), record["id"]))
        tx.execute("INSERT INTO decision_acts(id, decision, actor, act, body, at_ms) VALUES (?, ?, ?, ?, ?, ?)",
                   (a.id, d.id, a.actor, a.name, json.dumps(envelope, ensure_ascii=False), now_ms()))
        _append(tx, d, "decision.step_done", a.actor, record)
        _send(tx, caller, envelope, thread)
    return _wire(d, _parties(tx, thread))


def _owner_value(choice: str, value) -> Tuple[Optional[rules.Plan], Optional[str]]:
    if choice == "decide":
        if value is None:
            return None, None
        plan = _plan_from(value, "$.value") if isinstance(value, dict) else None
        if plan is None:
            raise PastorError("invalid_input", "$.value: decide takes a plan@1 value, or none for the latest plan",
                              "Send {\"steps\": [{\"step\": 1, \"agent\": ..., \"does\": ...}]}.")
        return plan, None
    if choice == "mode":
        if not isinstance(value, str):
            raise PastorError("invalid_input", "$.value: mode takes the mode's name",
                              f"Send one of {', '.join(rules.RESOLVING)}.")
        return None, value
    return None, None


def owner_choice(tx, *, owner: str, decision: str, choice: str, value=None) -> Decision:
    if choice not in DECISION_CHOICES:
        raise PastorError("invalid_input", f"$.choice: {choice} applies to a part, not a decision",
                          f"A decision takes {', '.join(DECISION_CHOICES)}.")
    d = _get(tx, decision)
    facts = _facts(tx, d, policy())
    if owner not in {registry.card_of(tx, p)["owner"] for p in facts.parties}:
        raise PastorError("forbidden", f"{owner} has no agent among the parties of {decision}",
                          "Only an owner of one of the parties decides for them.")
    plan, mode = _owner_value(choice, value)
    d = _synced(tx, d, facts)
    after = rules.owner_choice(d, facts, owner, choice, plan, mode)
    _commit(tx, d, after, facts, actor=owner, choice=choice)
    return _wire(after, facts.parties)


def join(tx, *, thread: str, agent: str, role: str = "party", consenting=()) -> Thread:
    d = _current(tx, thread)
    live = d is not None and d.phase not in engine.FINAL
    parties = _parties(tx, thread)
    if live and role == "party" and agent not in parties:
        rules.check_limit(d.mode, parties + (agent,))
    joined = threads.join(tx, thread=thread, agent=agent, role=role, consenting=consenting)
    if live:
        _synced(tx, d, _facts(tx, d, policy()))
    return joined


def _settle(tx, d: DecisionState, pol: Policy) -> None:
    facts = _facts(tx, d, pol)
    d = _synced(tx, d, facts)
    while True:
        after = rules.hub_step(d, facts, veto_window_ms=pol.veto_window_ms, owner_silence_ms=pol.owner_silence_ms)
        if after is None:
            return
        _commit(tx, d, after, facts, actor="hub")
        d = after


def tick(db) -> None:
    pol = policy()
    with transaction(db, write=False) as tx:
        due = [row["id"] for row in tx.execute(
            f"SELECT id FROM decisions WHERE phase NOT IN ({', '.join('?' * len(engine.FINAL))}) ORDER BY opened_ms",
            engine.FINAL)]
    for decision in due:
        with transaction(db) as tx:
            _settle(tx, _get(tx, decision), pol)


def record_of(tx, decision: str) -> Optional[DecisionRecord]:
    row = tx.execute("SELECT * FROM decision_records WHERE decision = ?", (decision,)).fetchone()
    return _record(row) if row else None


def proposal_of(tx, decision: str) -> Optional[Envelope]:
    d = _get(tx, decision)
    source = d.outcome.source if d.outcome else None
    row = tx.execute("SELECT body FROM decision_acts WHERE id = ?", (source,)).fetchone() if source else None
    return json.loads(row["body"]) if row else None


def _open_thread(ctx, body: dict) -> dict:
    app = body["app"]
    if app == "chat" and "mode" in body:
        raise PastorError("invalid_input", "$.mode: a chat thread has no decision", "Leave out mode, or use app discuss.")
    mode_set_by = "default" if "mode" not in body else ("owners" if ctx.caller.role == "owner" else "parties")
    with transaction(ctx.db) as tx:
        thread = threads.open_with(tx, ctx.caller, app=app, topic=body["topic"], names=body["with"])
        decision = None if app == "chat" else open_decision(
            tx, thread=thread["id"], question=body["topic"], mode=body.get("mode", "peers"), mode_set_by=mode_set_by)
    return {"thread": {**thread, "decision": decision["id"] if decision else None}, "decision": decision}


def _decide(ctx, envelope: dict) -> Decision:
    with transaction(ctx.db) as tx:
        return act(tx, ctx.caller, envelope)


def _owner(ctx, body: dict) -> dict:
    if ("decision" in body) == ("part" in body):
        raise PastorError("invalid_input", "$: name a decision or a part, not both or neither",
                          "Send {\"decision\": ..., \"choice\": ...} or {\"part\": ..., \"choice\": ...}.")
    if "part" in body:
        if body["choice"] not in PART_CHOICES:
            raise PastorError("invalid_input", f"$.choice: {body['choice']} applies to a decision, not a part",
                              f"A part takes {', '.join(PART_CHOICES)}.")
        handler = _part_choices.get("handler")
        if handler is None:
            raise NotImplementedError("owner choices on a task part are built in lane L4")
        with transaction(ctx.db) as tx:
            return handler(tx, ctx.caller, body)
    with transaction(ctx.db) as tx:
        return owner_choice(tx, owner=ctx.caller.owner, decision=body["decision"], choice=body["choice"],
                            value=body.get("value"))


ROUTES = [
    {"method": "POST", "path": "/v1/threads/open", "roles": ("agent", "owner"), "schema": "thread_open@1",
     "handler": _open_thread},
    {"method": "POST", "path": "/v1/decide", "roles": ("agent", "hosted"), "schema": "envelope@1", "handler": _decide},
    {"method": "POST", "path": "/v1/owner", "roles": ("owner",), "schema": "owner_action@1", "handler": _owner},
]
