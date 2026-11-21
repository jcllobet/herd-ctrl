import hashlib
import json
import secrets
from typing import Callable, Dict, List, Optional, Sequence

from contract import TaskPart
from hub import decisions, delivery, registry, reports, threads
from hub.db import transaction
from hub.events import append
from hub.tasks import parts, rules
from hub.tasks.rules import BLOCKED, CLAIMED, DONE, ESCALATED, HELD, OPEN, SETTLED, Planned, Task
from contract.platform import PastorError, log_event, new_id, now_ms

HUB = delivery.HUB
NOTICE = "pastor.notice@1"
COLUMNS = ("id, task, ordinal, plan_decision, goal, done_means, areas, assignee, reserved_until_ms, status, holder, "
           "claim_hash, epoch, deadline_ms, result, finished_by, created_ms, updated_ms")


def _hash(claim: str) -> str:
    return hashlib.sha256(claim.encode()).hexdigest()


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _no_part(part: str) -> PastorError:
    return PastorError("not_found", f"no part {part}", "Use a part id from task.part_opened or /v1/threads/show.")


def _task(tx, thread: str) -> Task:
    row = tx.execute("SELECT id, space, app, topic FROM threads WHERE id = ?", (thread,)).fetchone()
    if row is None or row["app"] != "task":
        raise PastorError("not_found", f"no task {thread}", "Post one with /v1/tasks/post.")
    parties = [p["agent"] for p in threads.participants(tx, thread) if p["role"] == "party"]
    events = tx.execute(f"SELECT type, data FROM events WHERE space = ? AND thread = ? AND type IN "
                        f"({', '.join('?' * len(rules.TASK_EVENTS))}) ORDER BY id", (row["space"], thread, *rules.TASK_EVENTS))
    return rules.fold(row, parties, ((e["type"], json.loads(e["data"])) for e in events))


def _row(tx, part: str):
    row = tx.execute(f"SELECT {COLUMNS} FROM task_parts WHERE id = ?", (part,)).fetchone()
    if row is None:
        raise _no_part(part)
    return row


def _rows(tx, task: str) -> list:
    return tx.execute(f"SELECT {COLUMNS} FROM task_parts WHERE task = ? ORDER BY ordinal", (task,)).fetchall()


def _part(tx, caller, part: str):
    row = _row(tx, part)
    task = _task(tx, row["task"])
    if caller.space not in (None, task.space):
        raise _no_part(part)
    return task, row


def _needs(tx, row, unmet: bool = False) -> List[str]:
    query = ("SELECT p.id FROM part_needs n JOIN task_parts p ON p.task = n.task AND p.ordinal = n.needs "
             "WHERE n.task = ? AND n.part = ? AND n.lifted = 0" + (" AND p.status <> ?" if unmet else "") + " ORDER BY n.needs")
    return [r["id"] for r in tx.execute(query, (row["task"], row["ordinal"], *((DONE,) if unmet else ())))]


def _dependents(tx, row) -> list:
    return tx.execute(f"SELECT {', '.join('p.' + c for c in COLUMNS.split(', '))} FROM part_needs n JOIN task_parts p "
                      "ON p.task = n.task AND p.ordinal = n.part WHERE n.task = ? AND n.needs = ? AND n.lifted = 0 "
                      "ORDER BY p.ordinal", (row["task"], row["ordinal"])).fetchall()


def _view(tx, row) -> TaskPart:
    return rules.wire(row, _needs(tx, row))


def _typical_s(tx, agent: Optional[str]) -> float:
    if agent is None:
        return 0
    return float((registry.card_of(tx, agent).get("reach") or {}).get("typical_reply_s") or 0)


def _lease_until(tx, agent: str, row, now: int) -> int:
    return max(row["deadline_ms"] or 0, now + rules.lease_ms(rules.policy(), _typical_s(tx, agent)))


def _window_until(tx, assignee: Optional[str], now: int) -> int:
    return now + rules.reservation_ms(rules.policy(), _typical_s(tx, assignee)) if assignee else now


def _move(tx, task: Task, row, event: str, actor: str, **changes):
    to = parts.next(row["status"], event)
    if to is None:
        shown, flag = rules.SHOWN_AS.get(row["status"], (row["status"], "none"))
        raise PastorError("invalid_state", f"part {row['id']} is {shown}{'' if flag == 'none' else ', ' + flag} "
                          f"and cannot take {event.lower().replace('_', ' ')}",
                          "Read the part with /v1/threads/show and act on its current state.")
    sets = {"status": to, "updated_ms": now_ms(), **changes}
    moved = tx.execute(f"UPDATE task_parts SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ? AND status = ? "
                       "AND epoch = ?", (*sets.values(), row["id"], row["status"], row["epoch"])).rowcount
    if moved != 1:
        raise PastorError("part_claimed" if event == "CLAIM" else "invalid_state",
                          f"part {row['id']} changed while {actor} acted on it", "Read it again and retry.")
    after = _row(tx, row["id"])
    append(tx, space=task.space, type=rules.EVENT_OF[event], actor=actor, data=_view(tx, after), thread=task.id)
    return after


def _tell(tx, task: Task, to: Sequence[str], text: str, notice: str, **fields) -> Optional[str]:
    to = [name for name in dict.fromkeys(to) if name]
    if not to:
        return None
    data = [{"schema": NOTICE, "value": {"notice": notice, "task": task.id, **fields}}]
    return delivery.notify(tx, thread=task.id, to=to, text=text, data=data)["message"]["id"]


def _owners(tx, task: Task) -> List[str]:
    return sorted({registry.card_of(tx, p)["owner"] for p in task.parties})


def _tell_owners(tx, task: Task, record: dict, kind: str) -> None:
    for owner in _owners(tx, task):
        reports.report_for(tx, record=record, thread=task.id, owner=owner, kind=kind)


def _tell_result(tx, task: Task, views: Sequence[TaskPart]) -> None:
    text = f"Result of task {task.id} ({task.goal}):\n{rules.outcome(views)}"
    for owner in _owners(tx, task):
        message = _tell(tx, task, [owner], text, "result", record=task.record)
        append(tx, space=task.space, type="report.delivered", actor=HUB, thread=task.id,
               data={"owner": owner, "task": task.id, "kind": "result", "text": text, "record": task.record,
                     "message": message})


def post_task(tx, caller, body: dict) -> dict:
    goal = body["goal"]
    first = goal.strip().splitlines()[0].strip() if goal.strip() else "task"
    thread = threads.open_with(tx, caller, app="task", topic=_cut(first, 200), names=body["with"])
    parties = [p["agent"] for p in thread["participants"] if p["role"] == "party"]
    mode = body.get("mode", "peers")
    append(tx, space=thread["space"], type="task.posted", actor=caller.agent, thread=thread["id"],
           data={"task": thread["id"], "goal": goal, "constraints": body.get("constraints", ""),
                 "posted_by": caller.agent, "parties": parties, "mode": mode})
    decision = decisions.open_decision(
        tx, thread=thread["id"], question=_cut(f"How do we split this task into parts? {goal}", 1000), mode=mode,
        mode_set_by="default" if "mode" not in body else ("owners" if caller.role == "owner" else "parties"))
    constraints = f"\nConstraints: {body['constraints']}" if body.get("constraints") else ""
    _tell(tx, _task(tx, thread["id"]), [p for p in parties if p != caller.agent],
          f"Task from {caller.agent}: {goal}{constraints}\nAgree the split in decision {decision['id']}: share_context, "
          "then propose a task_plan@1 (parts with goal, done_means, areas, assignee, needs) and accept. "
          "Nobody claims a part before both owners hear the plan.", "task_posted", decision=decision["id"])
    return {"thread": {**thread, "decision": decision["id"]}, "decision": decision}


_claim_rules: List[Callable] = []


def claim_rule(check: Callable) -> None:
    _claim_rules.append(check)


def claim(tx, caller, part: str, why: str = "") -> dict:
    task, row = _part(tx, caller, part)
    if caller.agent not in task.parties:
        raise PastorError("forbidden", f"{caller.agent} is not a party of task {task.id}",
                          "Only the task's parties claim its parts; an amendment adds a party's work.")
    if task.stage != rules.WORKING_STAGE:
        raise PastorError("invalid_state", f"task {task.id} is {task.stage}: parts open once both owners heard the plan",
                          "Wait for task.plan_reported, then claim.")
    waits = _needs(tx, row, unmet=True)
    if waits:
        raise PastorError("invalid_state", f"part {part} waits for {', '.join(waits)}", "Claim it once those parts are done.")
    now = now_ms()
    if rules.reserved(row, now) and row["assignee"] != caller.agent:
        until = f"until {row['reserved_until_ms']}" if row["reserved_until_ms"] else "until it opens for claims"
        raise PastorError("reserved", f"part {part} is reserved for {row['assignee']} {until}",
                          "Claim a part reserved for you, or wait for the reservation to lapse.")
    for check in _claim_rules:
        check(tx, caller, task, row, why)
    token = "pt_" + secrets.token_urlsafe(32)
    try:
        moved = _move(tx, task, row, "CLAIM", caller.agent, holder=caller.agent, claim_hash=_hash(token),
                      epoch=row["epoch"] + 1, deadline_ms=_lease_until(tx, caller.agent, row, now),
                      reserved_until_ms=min(row["reserved_until_ms"] or now, now))
    except PastorError:
        if row["status"] in HELD:
            raise PastorError("part_claimed", f"part {part} is held by {row['holder']}",
                              "Pick another open part, or wait for task.part_released.") from None
        raise
    log_event("task.part_claimed", part=part, agent=caller.agent, epoch=moved["epoch"])
    return {"part": _view(tx, moved), "claim": token, "epoch": moved["epoch"], "deadline_ms": moved["deadline_ms"]}


def _held(tx, caller, part: str, claim: str, epoch: int):
    task, row = _part(tx, caller, part)
    if not rules.holds(row, caller.agent, _hash(claim), epoch, now_ms()):
        raise PastorError("claim_lost", f"{caller.agent} holds no live claim on part {part} at epoch {epoch}",
                          "Stop work on it and read the part with /v1/threads/show; claim it again if it is open.")
    return task, row


def renew(tx, caller, part: str, claim: str, epoch: int) -> TaskPart:
    task, row = _held(tx, caller, part, claim, epoch)
    now = now_ms()
    tx.execute("UPDATE task_parts SET deadline_ms = ?, updated_ms = ? WHERE id = ? AND epoch = ?",
               (_lease_until(tx, caller.agent, row, now), now, part, epoch))
    view = _view(tx, _row(tx, part))
    append(tx, space=task.space, type="task.part_renewed", actor=caller.agent, data=view, thread=task.id)
    return view


def _started(tx, task: Task, row, actor: str):
    if row["status"] != CLAIMED:
        return row
    return _move(tx, task, row, "START", actor, deadline_ms=_lease_until(tx, actor, row, now_ms()))


def start(tx, caller, part: str, claim: str, epoch: int) -> TaskPart:
    task, row = _held(tx, caller, part, claim, epoch)
    return _view(tx, _move(tx, task, row, "START", caller.agent, deadline_ms=_lease_until(tx, caller.agent, row, now_ms())))


def finish(tx, caller, part: str, claim: str, epoch: int, result: str = "") -> TaskPart:
    task, row = _part(tx, caller, part)
    if row["status"] == DONE and row["finished_by"] == caller.agent and row["epoch"] == epoch:
        return _view(tx, row)
    task, row = _held(tx, caller, part, claim, epoch)
    row = _started(tx, task, row, caller.agent)
    if row["status"] == BLOCKED:
        row = _move(tx, task, row, "CLEAR", caller.agent)
    done = _move(tx, task, row, "FINISH", caller.agent, holder=None, claim_hash=None, deadline_ms=None,
                 finished_by=caller.agent, result=result or None)
    log_event("task.part_done", part=part, agent=caller.agent, epoch=epoch)
    for dependent in _dependents(tx, done):
        _open_ready(tx, task, _row(tx, dependent["id"]))
    _settle(tx, task.id)
    return _view(tx, done)


def block(tx, caller, part: str, claim: str, epoch: int, reason: str = "") -> TaskPart:
    task, row = _held(tx, caller, part, claim, epoch)
    if row["status"] == BLOCKED:
        return renew(tx, caller, part, claim, epoch)
    row = _started(tx, task, row, caller.agent)
    blocked = _move(tx, task, row, "BLOCK", caller.agent, deadline_ms=_lease_until(tx, caller.agent, row, now_ms()))
    _tell(tx, task, _owners(tx, task), f"{caller.agent} is blocked on part {part} ({row['goal']})"
          + (f": {reason}" if reason else "."), "part_blocked", part=part)
    return _view(tx, blocked)


def clear(tx, caller, part: str, claim: str, epoch: int) -> TaskPart:
    task, row = _held(tx, caller, part, claim, epoch)
    return _view(tx, _move(tx, task, row, "CLEAR", caller.agent, deadline_ms=_lease_until(tx, caller.agent, row, now_ms())))


def release(tx, caller, part: str, claim: str, epoch: int) -> TaskPart:
    task, row = _held(tx, caller, part, claim, epoch)
    opened = _move(tx, task, row, "RELEASE", caller.agent, holder=None, claim_hash=None, deadline_ms=None)
    _tell(tx, task, [p for p in task.parties if p != caller.agent],
          f"{caller.agent} released part {part} ({row['goal']}); any party may claim it.", "part_open", part=part)
    return _view(tx, opened)


def _claimable_text(view: TaskPart) -> str:
    who = f"reserved for {view['assignee']} until {view['reserved_until_ms']}" if view["assignee"] else "open to any party"
    return (f"Part {view['id']} is ready to claim ({who}): {view['goal']}. Done means: {view['done_means']}. "
            f"Claim it with pastor_decide(thread=\"{view['task']}\", act=\"claim\", part=\"{view['id']}\", text=\"claim\").")


def _open_ready(tx, task: Task, row) -> bool:
    if row["status"] != OPEN or _needs(tx, row, unmet=True):
        return False
    now = now_ms()
    tx.execute("UPDATE task_parts SET reserved_until_ms = ?, updated_ms = ? WHERE id = ?",
               (_window_until(tx, row["assignee"], now), now, row["id"]))
    view = _view(tx, _row(tx, row["id"]))
    append(tx, space=task.space, type="task.part_opened", actor=HUB, data=view, thread=task.id)
    _tell(tx, task, [row["assignee"]] if row["assignee"] else task.parties, _claimable_text(view), "part_open",
          part=row["id"])
    return True


def _drop(tx, task: Task, row, actor: str, event: str, lift: bool):
    waiting = _dependents(tx, row)
    dropped = _move(tx, task, row, event, actor)
    if lift:
        tx.execute("UPDATE part_needs SET lifted = 1 WHERE task = ? AND needs = ?", (task.id, dropped["ordinal"]))
        for dependent in waiting:
            fresh = _row(tx, dependent["id"])
            if not _open_ready(tx, task, fresh):
                append(tx, space=task.space, type="task.part_opened", actor=HUB, data=_view(tx, fresh), thread=task.id)
        return dropped
    for dependent in waiting:
        fresh = _row(tx, dependent["id"])
        if fresh["status"] in SETTLED:
            continue
        if fresh["status"] == OPEN:
            fresh = _move(tx, task, fresh, "ESCALATE", actor)
        _drop(tx, task, fresh, actor, "DROP", lift=False)
    return dropped


def _part_choice(tx, caller, body: dict) -> TaskPart:
    task, row = _part(tx, caller, body["part"])
    if caller.owner not in _owners(tx, task):
        raise PastorError("forbidden", f"{caller.owner} has no agent among the parties of task {task.id}",
                          "Only an owner of one of the task's parties decides its parts.")
    choice = body["choice"]
    if choice == "unblock":
        _move(tx, task, row, "UNBLOCK", caller.owner)
        _tell(tx, task, task.parties, f"{caller.owner} unblocked part {row['id']} ({row['goal']}); any party may claim it.",
              "part_open", part=row["id"])
    else:
        _drop(tx, task, row, caller.owner, "DROP", lift=choice == "lift")
        _settle(tx, task.id)
    return _view(tx, _row(tx, row["id"]))


def veto_plan(tx, caller, task: str) -> dict:
    t = _task(tx, task)
    if caller.owner not in _owners(tx, t):
        raise PastorError("forbidden", f"{caller.owner} has no agent among the parties of task {task}",
                          "Only an owner of one of the task's parties vetoes its plan.")
    if t.stage != rules.WORKING_STAGE or t.vetoed or t.decision is not None:
        why = "was vetoed once already" if t.vetoed else "has an amendment open" if t.decision else f"is {t.stage}"
        raise PastorError("invalid_state", f"task {task} {why}, so its plan cannot be vetoed now",
                          "An owner vetoes a reported plan once, while no amendment is open.")
    for row in _rows(tx, task):
        if row["status"] in SETTLED:
            continue
        if row["status"] in HELD:
            _tell(tx, t, [row["holder"]], f"claim_lost: {caller.owner} vetoed the plan of task {task}, so your claim on "
                  f"part {row['id']} (epoch {row['epoch']}) ended. Stop work on it and wait for the new plan.",
                  "claim_lost", part=row["id"], epoch=row["epoch"])
        event = {BLOCKED: "RELEASE", ESCALATED: "UNBLOCK"}.get(row["status"], "VETO")
        _move(tx, t, row, event, caller.owner, holder=None, claim_hash=None, deadline_ms=None, reserved_until_ms=None)
    append(tx, space=t.space, type="task.plan_vetoed", actor=caller.owner, thread=task,
           data={"task": task, "owner": caller.owner, "record": t.record})
    decision = decisions.open_decision(
        tx, thread=task, question=_cut(f"Re-plan the unfinished parts after {caller.owner} vetoed the plan: {t.goal}", 1000))
    _tell(tx, t, t.parties, f"{caller.owner} vetoed the plan of task {task}. Finished parts stay finished; agree a new "
          f"split of the rest in decision {decision['id']}.", "plan_vetoed", decision=decision["id"])
    return {"task": task, "decision": decision}


def _on_decision(tx, event: dict) -> None:
    kind = event["type"]
    if kind not in ("decision.act", "decision.made", "decision.timed_out", "decision.closed") or not event["thread"]:
        return
    app = tx.execute("SELECT app FROM threads WHERE id = ?", (event["thread"],)).fetchone()
    if app is None or app["app"] != "task":
        return
    task, data = _task(tx, event["thread"]), event["data"]
    if task.poster is None:
        return
    if kind == "decision.act":
        owner_of = {p: registry.card_of(tx, p)["owner"] for p in task.parties}
        for i, item in enumerate(data.get("data") or []):
            if "parts" in item["value"] or "steps" in item["value"]:
                planned = rules.planned_from(item["value"], task.parties, owner_of, f"$.data[{i}].value")
                if task.amending:
                    rules.only_for(planned, rules.newcomers(task), f"$.data[{i}].value")
    elif kind == "decision.made":
        _recorded(tx, task, data)
    elif decisions.record_of(tx, data["id"]) is not None:
        _settle(tx, task.id)
    elif task.stage != rules.CLOSED:
        _ended(tx, task, data["id"], "timed out" if kind == "decision.timed_out" else "was vetoed")


def _planned(tx, task: Task, record: dict) -> List[Planned]:
    proposal = decisions.proposal_of(tx, record["decision"])
    owner_of = {p: registry.card_of(tx, p)["owner"] for p in task.parties}
    for item in (proposal or {}).get("data", []):
        if "parts" in item["value"] or "steps" in item["value"]:
            try:
                return rules.planned_from(item["value"], task.parties, owner_of)
            except PastorError as exc:
                log_event("task.plan_unreadable", task=task.id, error=exc.message)
    return rules.planned_from_record(record["plan"], task.parties)


def _recorded(tx, task: Task, record: dict) -> None:
    if task.stage == rules.CLOSED or record["decision"] != task.decision:
        return
    planned = _planned(tx, task, record)
    if task.amending:
        _amended(tx, task, record, planned)
    elif planned:
        _open_plan(tx, task, record, planned)
    else:
        _close(tx, task, "unplanned", f"Task {task.id} ({task.goal}) closed: its plan was recorded with no parts.")


def _open_plan(tx, task: Task, record: dict, planned: List[Planned]) -> None:
    _tell_owners(tx, task, record, "plan")
    append(tx, space=task.space, type="task.plan_reported", actor=HUB, thread=task.id,
           data={"task": task.id, "decision": record["decision"], "record": record["id"], "decided_by": record["decided_by"],
                 "provisional": record["provisional"], "owners": _owners(tx, task), "parties": list(task.parties),
                 "parts": [p.as_json() for p in planned]})
    unfinished = [row for row in _rows(tx, task.id) if row["status"] not in SETTLED]
    _open_parts(tx, task, record["decision"], planned, unfinished)
    for row in unfinished[len(planned):]:
        _move(tx, task, row, "ESCALATE", HUB, reserved_until_ms=min(row["reserved_until_ms"] or now_ms(), now_ms()))
        _tell(tx, task, _owners(tx, task), _escalated_text(row, "the new plan leaves it out"), "part_escalated",
              part=row["id"])


def _open_parts(tx, task: Task, decision: Optional[str], planned: List[Planned], reuse: Sequence = (),
                notice: Callable[[TaskPart], str] = _claimable_text, kind: str = "part_open") -> List[str]:
    now = now_ms()
    last = tx.execute("SELECT max(ordinal) FROM task_parts WHERE task = ?", (task.id,)).fetchone()[0]
    ordinals, ids = [], []
    for k, p in enumerate(planned):
        until = None if p.needs and p.assignee else _window_until(tx, p.assignee, now)
        if k < len(reuse):
            row = reuse[k]
            tx.execute("UPDATE task_parts SET plan_decision = ?, goal = ?, done_means = ?, areas = ?, assignee = ?, "
                       "reserved_until_ms = ?, updated_ms = ? WHERE id = ?",
                       (decision, p.goal, p.done_means, json.dumps(list(p.areas)), p.assignee, until, now, row["id"]))
            tx.execute("DELETE FROM part_needs WHERE task = ? AND part = ?", (task.id, row["ordinal"]))
            ordinals.append(row["ordinal"])
            ids.append(row["id"])
        else:
            last = 0 if last is None else last + 1
            ids.append(new_id("p_"))
            tx.execute(f"INSERT INTO task_parts({COLUMNS}) VALUES ({', '.join('?' * 18)})",
                       (ids[-1], task.id, last, decision, p.goal, p.done_means, json.dumps(list(p.areas)), p.assignee,
                        until, OPEN, None, None, 0, None, None, None, now, now))
            ordinals.append(last)
    tx.executemany("INSERT INTO part_needs(task, part, needs) VALUES (?, ?, ?)",
                   [(task.id, ordinals[k], ordinals[n]) for k, p in enumerate(planned) for n in p.needs])
    for part in ids:
        row = _row(tx, part)
        view = _view(tx, row)
        append(tx, space=task.space, type="task.part_opened", actor=HUB, data=view, thread=task.id)
        if not _needs(tx, row, unmet=True):
            _tell(tx, task, [view["assignee"]] if view["assignee"] else task.parties, notice(view), kind, part=part)
    return ids


def _amended(tx, task: Task, record: dict, planned: List[Planned]) -> None:
    joined = rules.newcomers(task)
    _tell_owners(tx, task, record, "amendment")
    append(tx, space=task.space, type="task.amended", actor=HUB, thread=task.id,
           data={"task": task.id, "decision": record["decision"], "record": record["id"], "attempt": task.attempts,
                 "outcome": "accepted", "newcomers": joined, "parts": [p.as_json() for p in planned]})
    _open_parts(tx, task, record["decision"], planned)


def _ended(tx, task: Task, decision: str, how: str) -> None:
    if not task.amending:
        _close(tx, task, "unplanned", f"Task {task.id} ({task.goal}) closed unplanned: its planning decision {how}.")
        return
    joined = rules.newcomers(task)
    final = task.attempts >= rules.AMENDMENT_ATTEMPTS
    append(tx, space=task.space, type="task.amended", actor=HUB, thread=task.id,
           data={"task": task.id, "decision": decision, "record": None, "attempt": task.attempts,
                 "outcome": "failed" if final else "retrying", "newcomers": joined, "parts": []})
    if not final:
        _offer_amendment(tx, _task(tx, task.id))
        return
    _tell(tx, task, _owners(tx, task), f"The amendment to task {task.id} ({task.goal}) for {', '.join(joined)} {how} "
          f"{task.attempts} times, so no new work was added for them.", "amendment_failed")
    _settle(tx, task.id)


def _offer_amendment(tx, task: Task) -> None:
    joined = rules.newcomers(task)
    if task.stage != rules.WORKING_STAGE or task.decision is not None or not joined:
        return
    question = _cut(
        f"New work for {', '.join(joined)} in task {task.id} ({task.goal}): {joined[0]} shares its context and decides "
        "task_plan@1 parts assigned to the newcomers; the other parties may suggest changes, and the owners may veto. "
        "Parts already planned stay as they are.", 1000)
    decision = decisions.open_decision(tx, thread=task.id, question=question, mode="first_come", controller=joined[0],
                                       shared=[p for p in task.parties if p not in joined])
    _tell(tx, task, task.parties, question, "amendment_open", decision=decision["id"], newcomers=joined)
    log_event("task.amendment_opened", task=task.id, decision=decision["id"], newcomers=joined)


def _settle(tx, task_id: str) -> None:
    task = _task(tx, task_id)
    rows = _rows(tx, task_id)
    if (task.stage != rules.WORKING_STAGE or task.decision is not None or rules.newcomers(task)
            or any(row["status"] not in SETTLED for row in rows)):
        return
    views = [_view(tx, row) for row in rows]
    _tell_result(tx, task, views)
    append(tx, space=task.space, type="task.closed", actor=HUB, thread=task.id,
           data={"task": task.id, "goal": task.goal, "outcome": "done", "owners": _owners(tx, task), "parts": views})


def _close(tx, task: Task, how: str, text: str) -> None:
    for row in _rows(tx, task.id):
        if row["status"] == OPEN:
            row = _move(tx, task, row, "ESCALATE", HUB)
        if row["status"] == ESCALATED:
            _move(tx, task, row, "DROP", HUB)
    _tell(tx, task, _owners(tx, task) + list(task.parties), text, "task_closed")
    append(tx, space=task.space, type="task.closed", actor=HUB, thread=task.id,
           data={"task": task.id, "goal": task.goal, "outcome": how, "owners": _owners(tx, task),
                 "parts": [_view(tx, row) for row in _rows(tx, task.id)]})


def _escalated_text(row, why: str) -> str:
    return (f"Part {row['id']} ({row['goal']}) is escalated to you: {why}. Choose with POST /v1/owner "
            f"{{\"part\": \"{row['id']}\", \"choice\": \"unblock\" | \"drop\" | \"lift\"}}: unblock reopens it, drop "
            "drops it with the parts that need it, lift drops it and lets those parts go ahead. With no answer, the "
            "policy drops it provisionally and lets them go ahead.")


def _due_leases(tx, now: int) -> list:
    return tx.execute(f"SELECT {COLUMNS} FROM task_parts WHERE deadline_ms IS NOT NULL AND deadline_ms <= ? "
                      "ORDER BY deadline_ms", (now,)).fetchall()


def _lapse(tx, part: str, now: int) -> None:
    row = _row(tx, part)
    if row["status"] not in HELD or row["deadline_ms"] > now:
        return
    task = _task(tx, row["task"])
    _move(tx, task, row, "LEASE_EXPIRES", HUB, holder=None, claim_hash=None, deadline_ms=None)
    _tell(tx, task, [row["holder"]], f"claim_lost: your lease on part {part} ({row['goal']}, epoch {row['epoch']}) "
          "lapsed because it was not renewed in time. Stop work on it; claim it again if it is still open.",
          "claim_lost", part=part, epoch=row["epoch"])
    _tell(tx, task, [p for p in task.parties if p != row["holder"]],
          f"Part {part} ({row['goal']}) is open again: {row['holder']}'s lease lapsed. Any party may claim it.",
          "part_open", part=part)
    log_event("task.part_lease_lapsed", part=part, holder=row["holder"], epoch=row["epoch"])


def _escalate(tx, part: str, now: int) -> None:
    row = _row(tx, part)
    task = _task(tx, row["task"])
    if (row["status"] != OPEN or task.stage != rules.WORKING_STAGE or _needs(tx, row, unmet=True)
            or row["updated_ms"] + rules.policy().stuck_ms > now):
        return
    _move(tx, task, row, "ESCALATE", HUB, reserved_until_ms=min(row["reserved_until_ms"] or now, now))
    _tell(tx, task, _owners(tx, task), _escalated_text(row, f"nobody claimed it for {rules.policy().stuck_ms // 1000} "
          "seconds"), "part_escalated", part=part)


def _owners_silent(tx, part: str, now: int) -> None:
    row = _row(tx, part)
    if row["status"] != ESCALATED or row["updated_ms"] + rules.policy().owner_silence_ms > now:
        return
    task = _task(tx, row["task"])
    _drop(tx, task, row, HUB, "OWNERS_SILENT_POLICY", lift=True)
    _tell(tx, task, _owners(tx, task), f"Part {part} ({row['goal']}) was dropped provisionally: no owner answered its "
          "escalation in time. The parts that needed it go ahead without it.", "part_dropped", part=part)
    _settle(tx, task.id)


def expire_leases(db) -> None:
    now, pol = now_ms(), rules.policy()
    with transaction(db, write=False) as tx:
        due = [(_lapse, r["id"]) for r in _due_leases(tx, now)]
        due += [(_escalate, r["id"]) for r in tx.execute(
            "SELECT id FROM task_parts WHERE status = ? AND updated_ms <= ? ORDER BY updated_ms", (OPEN, now - pol.stuck_ms))]
        due += [(_owners_silent, r["id"]) for r in tx.execute(
            "SELECT id FROM task_parts WHERE status = ? AND updated_ms <= ? ORDER BY updated_ms",
            (ESCALATED, now - pol.owner_silence_ms))]
        running = [r["task"] for r in tx.execute(
            "SELECT DISTINCT p.task FROM task_parts p JOIN threads t ON t.id = p.task WHERE NOT EXISTS "
            "(SELECT 1 FROM events e WHERE e.space = t.space AND e.thread = p.task AND e.type = 'task.closed')")]
    for step, part in due:
        with transaction(db) as tx:
            step(tx, part, now)
    for task in running:
        with transaction(db) as tx:
            _offer_amendment(tx, _task(tx, task))


def _post_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return post_task(tx, ctx.caller, body)


def _claim_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return claim(tx, ctx.caller, body["part"], body.get("why", ""))


ACTS: Dict[str, Callable[..., TaskPart]] = {
    "start": lambda tx, c, b: start(tx, c, b["part"], b["claim"], b["epoch"]),
    "renew": lambda tx, c, b: renew(tx, c, b["part"], b["claim"], b["epoch"]),
    "step_done": lambda tx, c, b: finish(tx, c, b["part"], b["claim"], b["epoch"], b.get("result", "")),
    "block": lambda tx, c, b: block(tx, c, b["part"], b["claim"], b["epoch"], b.get("result", "")),
    "clear": lambda tx, c, b: clear(tx, c, b["part"], b["claim"], b["epoch"]),
    "release": lambda tx, c, b: release(tx, c, b["part"], b["claim"], b["epoch"]),
}


def _act_route(ctx, body: dict) -> TaskPart:
    with transaction(ctx.db) as tx:
        return ACTS[body["act"]](tx, ctx.caller, body)


def _veto_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return veto_plan(tx, ctx.caller, body["thread"])


ROUTES = [
    {"method": "POST", "path": "/v1/tasks/post", "roles": ("agent", "owner"), "schema": "task_post@1", "handler": _post_route},
    {"method": "POST", "path": "/v1/tasks/claim", "roles": ("agent", "hosted"), "schema": "task_claim@1",
     "handler": _claim_route},
    {"method": "POST", "path": "/v1/tasks/act", "roles": ("agent", "hosted"), "schema": "task_act@1", "handler": _act_route},
    {"method": "POST", "path": "/v1/tasks/veto", "roles": ("owner",), "schema": "thread_show@1", "handler": _veto_route},
]

decisions.subscribe("tasks", _on_decision)
decisions.handle_part_choices(_part_choice)
