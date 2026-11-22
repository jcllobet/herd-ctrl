import hashlib
import hmac
import json
import os
import secrets
from typing import List, Optional

import boardlink
from contract import BLOCK_SCHEMA, SCHEMAS, check_work_record, diff_sha256
from contract.platform import PastorError, log_event, now_ms
from hub import delivery, network, registry
from hub.board import chart
from hub.events import append

HUB = delivery.HUB
BOARD_TEXT = 10000
BOARD_LEASE_S = 300
RENEW_BEFORE_MS = 150 * 1000
EVENT_TYPE = {"CLAIM": "task.claimed", "SLICE_END": "task.slice_ended", "CHECKIN": "task.checkin",
              "COMPLETE": "task.completed", "ASK_HUMAN": "task.blocked", "ANSWERED": "task.ready",
              "PAUSE": "task.paused", "LEASE_LAPSED": "task.paused", "MEMBER_REMOVED": "task.paused",
              "RESUME": "task.resumed", "PARK_DEADLINE": "task.ready"}
RECORD_MOVES = {"checkin": "CHECKIN", "completed": "COMPLETE", "paused": "PAUSE"}
COLUMNS = ("id, space, board_task, title, state, controller, claim_hash, epoch, lease_until_ms, slice_ends_ms, "
           "board_epoch, board_token, board_until_ms, paused_by, paused_reason, resets_at_ms, park_deadline_ms, "
           "question, record_seq, snapshot_commit, result, created_ms, updated_ms")


def _seconds(name: str, default: int) -> int:
    text = os.environ.get(name, "")
    try:
        value = float(text) if text else float(default)
    except ValueError:
        value = -1.0
    if value <= 0:
        raise PastorError("invalid_input", f"{name} must be more than 0 seconds, got {text!r}",
                          f"Unset {name} for the default of {default}.")
    return int(value * 1000)


def lease_ms() -> int:
    return _seconds("PASTOR_TASK_LEASE_S", 300)


def slice_ms() -> int:
    return _seconds("PASTOR_SLICE_S", 900)


def park_ms() -> int:
    return _seconds("PASTOR_PARK_S", 7200)


def _hash(claim: str) -> str:
    return hashlib.sha256(claim.encode()).hexdigest()


def _row(tx, task: str):
    row = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE id = ?", (task,)).fetchone()
    if row is None:
        raise PastorError("not_found", f"no task {task}", "Use a task id from GET /v1/tasks/{id} or task.ready.")
    return row


def show(tx, caller, task: str) -> dict:
    row = _row(tx, task)
    _check_reader(tx, caller, row)
    return view(row)


def held_by(tx, caller) -> List[dict]:
    rows = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE controller = ? OR paused_by = ? ORDER BY created_ms",
                      (caller.agent, caller.agent)).fetchall()
    return [view(row) for row in rows if network.refusal(tx, [caller.owner], row["space"]) is None]


def view(row) -> dict:
    paused = None
    if row["state"] in chart.STOPPED:
        paused = {"by": row["paused_by"], "reason": row["paused_reason"], "resets_at_ms": row["resets_at_ms"],
                  "park_deadline_ms": row["park_deadline_ms"]}
    return {"id": row["id"], "space": row["space"], "board_task": row["board_task"], "title": row["title"],
            "state": row["state"], "controller": row["controller"], "epoch": row["epoch"],
            "lease_until_ms": row["lease_until_ms"], "slice_ends_ms": row["slice_ends_ms"],
            "record_seq": row["record_seq"], "snapshot_commit": row["snapshot_commit"], "result": row["result"],
            "question": row["question"], "paused": paused, "handoff": None}


def _labels(tx, row) -> None:
    labels = {"pastor.task": row["id"], "pastor.phase": row["state"]}
    if row["state"] in chart.STOPPED:
        delivery.call(tx, "set_labels", row["board_task"], set={**labels, "pastor.paused": row["paused_reason"]})
    else:
        delivery.call(tx, "set_labels", row["board_task"], set=labels, unset=["pastor.paused"])


def _move(tx, row, event: str, actor: str, **changes):
    to = chart.next(row["state"], event)
    if to is None:
        raise PastorError("invalid_state", f"task {row['id']} is {row['state']} and cannot take "
                          f"{event.lower().replace('_', ' ')}", "Read it with GET /v1/tasks/{id} and act on its state.")
    sets = {"state": to, "updated_ms": now_ms(), **changes}
    if to not in chart.RUNNING:
        sets.setdefault("controller", None)
    if to not in chart.STOPPED:
        sets.update({k: None for k in ("paused_by", "paused_reason", "resets_at_ms", "park_deadline_ms")
                     if k not in changes})
    moved = tx.execute(f"UPDATE tasks SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ? AND state = ? "
                       "AND epoch = ?", (*sets.values(), row["id"], row["state"], row["epoch"])).rowcount
    if moved != 1:
        raise PastorError("invalid_state", f"task {row['id']} changed while {actor} acted on it", "Read it and retry.")
    after = _row(tx, row["id"])
    _labels(tx, after)
    append(tx, space=after["space"], type=EVENT_TYPE[event], actor=actor, data=view(after), thread=after["id"])
    log_event(EVENT_TYPE[event], task=after["id"], actor=actor, state=to)
    return after


def _live_readers(tx, space: str) -> List[str]:
    return [known.agent for known in registry.agents_in(tx, space)
            if known.presence != registry.OFFLINE and network.refusal(tx, [known.owner], space) is None]


def _index(tx, root: dict, space: str, author: str):
    thread = delivery.index_thread(tx, space=space, app="task", topic=(root["text"].strip().splitlines() or [""])[0][:200]
                                   or "task", opened_by=author, board_root=root["id"])
    now = now_ms()
    tx.execute(f"INSERT INTO tasks(id, space, board_task, title, state, created_ms, updated_ms) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)", (thread["id"], space, root["id"], thread["topic"], chart.INITIAL, now, now))
    row = _row(tx, thread["id"])
    _labels(tx, row)
    append(tx, space=space, type="task.ready", actor=author, data=view(row), thread=row["id"])
    log_event("task.ready", task=row["id"], board_task=root["id"])
    readers = [agent for agent in _live_readers(tx, space) if agent != author]
    if readers:
        delivery.notify(tx, thread=row["id"], to=readers, urgency="normal",
                        text=f"Task {row['id']} is ready in {space}: {row['title']}. Claim it with "
                             f"pastor_task(action=\"claim\", task=\"{row['id']}\").",
                        data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "task_ready", "task": row["id"]}}])
        log_event("task.offered", task=row["id"], agents=len(readers))
    return row


def index_board_task(tx, event: dict) -> None:
    root = event.get("message") or {}
    if not root.get("id") or tx.execute("SELECT 1 FROM tasks WHERE board_task = ?", (root["id"],)).fetchone():
        return
    space = delivery.space_of(tx, root.get("channel", ""))
    if space is None or space == network.SPACE:
        return
    author = delivery.identity_of_actor(tx, (root.get("by") or {}).get("actor"))
    if author is None:
        registry.register_agent(tx, delivery.HUB_CARD, "owner")
        author = HUB
    _index(tx, root, space, author)


def create(tx, caller, text: str, space: Optional[str] = None) -> dict:
    space = space or caller.space
    if space is None or space == network.SPACE:
        raise PastorError("invalid_input", "$.space: a task belongs to one repository",
                          "Name the repository's space, or create it from an agent registered there.")
    reason = network.refusal(tx, [caller.owner], space)
    if reason:
        raise PastorError("forbidden", f"cannot add a task to {space}: {reason}", "Ask an owner to fix access.")
    root = delivery.call(tx, "create_task", channel=network.channel_of(space), text=text,
                         profile=registry.board_profile(tx, caller.agent))
    return view(_index(tx, root, space, caller.agent))


def _check_reader(tx, caller, row) -> None:
    reason = network.refusal(tx, [caller.owner], row["space"])
    if reason:
        raise PastorError("forbidden", f"{caller.agent} cannot read task {row['id']}: {reason}",
                          "Only members who can read the repository, and their agents, read and take its tasks.")


def _new_claim(caller, row, now: int) -> dict:
    token = "tc_" + secrets.token_urlsafe(32)
    return {"token": token, "changes": {"controller": caller.agent, "claim_hash": _hash(token), "epoch": row["epoch"] + 1,
                                        "lease_until_ms": now + lease_ms(), "slice_ends_ms": now + slice_ms(),
                                        "question": None}}


def _claimed(tx, row, token: str) -> dict:
    delivery.join(tx, thread=row["id"], agent=row["controller"], role="party")
    return {"task": view(row), "claim": token, "epoch": row["epoch"], "lease_until_ms": row["lease_until_ms"],
            "slice_ends_ms": row["slice_ends_ms"]}


def claim(tx, caller, task: str) -> dict:
    row = _row(tx, task)
    _check_reader(tx, caller, row)
    if row["state"] != chart.INITIAL:
        raise PastorError("task_claimed" if row["state"] in chart.RUNNING else "invalid_state",
                          f"task {task} is {row['state']}" + (f", held by {row['controller']}" if row["controller"] else ""),
                          "Claim a ready task, or wait for this one to be ready again.")
    held = delivery.call(tx, "claim", row["board_task"], lease_s=BOARD_LEASE_S,
                         profile=registry.board_profile(tx, caller.agent))["claim"]
    now = now_ms()
    fresh = _new_claim(caller, row, now)
    after = _move(tx, row, "CLAIM", caller.agent, board_epoch=held["epoch"], board_token=held["token"],
                  board_until_ms=now + BOARD_LEASE_S * 1000, **fresh["changes"])
    return _claimed(tx, after, fresh["token"])


def holds(row, agent: str, claim: str) -> bool:
    return (row["state"] in chart.RUNNING and row["controller"] == agent and row["claim_hash"] is not None
            and hmac.compare_digest(row["claim_hash"], _hash(claim)))


def _held(tx, caller, task: str, claim: str):
    row = _row(tx, task)
    _check_reader(tx, caller, row)
    if not holds(row, caller.agent, claim):
        raise PastorError("claim_lost", f"{caller.agent} holds no live claim on task {task}, which is {row['state']}",
                          "Stop writing to it; read it with GET /v1/tasks/{id} and claim or resume it if you may.")
    return row


def renew(tx, caller, task: str, claim: str) -> dict:
    row = _held(tx, caller, task, claim)
    tx.execute("UPDATE tasks SET lease_until_ms = ?, updated_ms = ? WHERE id = ?",
               (now_ms() + lease_ms(), now_ms(), task))
    log_event("task.renewed", task=task, agent=caller.agent)
    return view(_row(tx, task))


def _board_schema(tx) -> None:
    database = tx.database
    if database.board_schema_ready:
        return
    definition = {k: v for k, v in SCHEMAS["work_record@1"].items() if k != "$id"}
    name, version = BLOCK_SCHEMA.rsplit("@", 1)
    delivery.call(tx, "register_schema", name, int(version), definition)
    database.board_schema_ready = True


def _summary(record: dict) -> str:
    added = sum(f["added"] for f in record["files"])
    removed = sum(f["removed"] for f in record["files"])
    note = (record["note"].strip().splitlines() or [""])[0][:300]
    return (f"Work record {record['seq']} ({record['kind']}) by {record['agent']}: {len(record['files'])} files, "
            f"+{added} -{removed}. {note}").strip()


def _board_text(record: dict) -> str:
    return _summary(record) + "\n\n" + boardlink.block(BLOCK_SCHEMA, record)


def _fit(record: dict) -> dict:
    if len(_board_text(record)) <= BOARD_TEXT:
        return record
    shown = {**record, "diff": "", "diff_truncated": True}
    keep = BOARD_TEXT - len(_board_text(shown))
    while keep > 0:
        cut = {**shown, "diff": record["diff"][:keep]}
        over = len(_board_text(cut)) - BOARD_TEXT
        if over <= 0:
            return cut
        keep -= over
    return shown


def _post_record(tx, row, record: dict, author: str) -> dict:
    _board_schema(tx)
    shown = _fit(record)
    attachments = None
    if shown is not record:
        attachment = delivery.call(tx, "upload", f"work_record-{record['seq']}.json", "application/json",
                                   json.dumps(record, ensure_ascii=False).encode())
        attachments = [attachment["id"]]
    thread = delivery.thread_view(tx, row["id"])
    posted = delivery.call(tx, "post", re=thread["board_root"], text=_board_text(shown), attachments=attachments,
                           id=f"wr-{row['id']}-{record['seq']}", labels={"pastor.task": row["id"]},
                           profile=registry.board_profile(tx, author))
    tx.execute("UPDATE tasks SET record_seq = ?, snapshot_commit = coalesce(?, snapshot_commit), updated_ms = ? "
               "WHERE id = ?", (record["seq"], (record.get("snapshot") or {}).get("commit"), now_ms(), row["id"]))
    append(tx, space=row["space"], type="record.posted", actor=author, thread=row["id"],
           data={"task": row["id"], "seq": record["seq"], "kind": record["kind"], "board_message": posted["id"],
                 "snapshot": record.get("snapshot")})
    log_event("record.posted", task=row["id"], seq=record["seq"], kind=record["kind"], board_message=posted["id"])
    log_event("record.indexed", task=row["id"], seq=record["seq"])
    return {"seq": record["seq"], "kind": record["kind"], "board_message": posted["id"]}


def _check_record(row, caller, record) -> dict:
    record = check_work_record(record)
    wrong = [(field, want) for field, want in (("task", row["id"]), ("repo", row["space"]), ("agent", caller.agent),
                                               ("seq", row["record_seq"] + 1)) if record[field] != want]
    if wrong:
        field, want = wrong[0]
        raise PastorError("invalid_input", f"$.record.{field}: must be {want!r}, got {record[field]!r}",
                          "A record names its task, repository and writer, and its seq grows by one per record.")
    return record


def post_record(tx, caller, task: str, claim: str, record, result: Optional[str] = None) -> dict:
    if not isinstance(record, dict):
        raise PastorError("record_required", "a check-in, completion or pause needs a work record",
                          "Send {\"claim\", \"record\"} with a pastor.work_record@1 record.")
    row = _held(tx, caller, task, claim)
    record = _check_record(row, caller, record)
    event = RECORD_MOVES.get(record["kind"])
    if event is None:
        raise NotImplementedError(f"{record['kind']} records come with handoff and late work in phase 6")
    posted = _post_record(tx, row, record, caller.agent)
    row = _row(tx, task)
    now = now_ms()
    if event == "CHECKIN":
        after = _move(tx, row, event, caller.agent, slice_ends_ms=now + slice_ms(), lease_until_ms=now + lease_ms())
    elif event == "COMPLETE":
        delivery.call(tx, "complete", row["board_task"], row["board_epoch"], row["board_token"],
                      result=(result or record["note"])[:1000] or None)
        after = _move(tx, row, event, caller.agent, result=result or record["note"], board_epoch=None,
                      board_token=None, board_until_ms=None)
    else:
        after = _stop(tx, row, event, caller.agent, record["reason"], record.get("resets_at_ms"))
    return {"task": view(after), "record": posted}


def _stop(tx, row, event: str, actor: str, reason: str, resets_at_ms: Optional[int] = None):
    return _move(tx, row, event, actor, paused_by=row["controller"], paused_reason=reason, resets_at_ms=resets_at_ms,
                 park_deadline_ms=now_ms() + park_ms())


def pause(tx, caller, task: str, body: dict) -> dict:
    row = _held(tx, caller, task, body["claim"])
    if row["record_seq"] < 1 or body["record_seq"] != row["record_seq"]:
        raise PastorError("record_required", f"a pause names the task's latest work record, {row['record_seq']}",
                          "Post the paused record with POST /v1/tasks/{id}/records, or name its seq here.")
    return {"task": view(_stop(tx, row, "PAUSE", caller.agent, body["reason"], body.get("resets_at_ms")))}


def resume(tx, caller, task: str) -> dict:
    row = _row(tx, task)
    if row["state"] not in chart.STOPPED or row["paused_by"] != caller.agent:
        raise PastorError("invalid_state", f"task {task} is {row['state']}"
                          + (f", paused by {row['paused_by']}" if row["paused_by"] else ""),
                          "Only the agent that paused a task resumes it.")
    _check_reader(tx, caller, row)
    fresh = _new_claim(caller, row, now_ms())
    return _claimed(tx, _move(tx, row, "RESUME", caller.agent, **fresh["changes"]), fresh["token"])


def ask(tx, caller, task: str, claim: str, question: str) -> dict:
    row = _held(tx, caller, task, claim)
    delivery.call(tx, "block", row["board_task"], question[:1000], epoch=row["board_epoch"], token=row["board_token"])
    after = _move(tx, row, "ASK_HUMAN", caller.agent, question=question, board_epoch=None, board_token=None,
                  board_until_ms=None)
    delivery.notify(tx, thread=task, to=[caller.owner], text=f"{caller.agent} asks about task {task}: {question}",
                    data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "task_question", "task": task}}])
    return {"task": view(after)}


def answer(tx, caller, task: str, text: str) -> dict:
    row = _row(tx, task)
    _check_reader(tx, caller, row)
    if row["state"] != "blocked":
        raise PastorError("invalid_state", f"task {task} is {row['state']}, not waiting for a person",
                          "Answer a task that asked a question.")
    delivery.call(tx, "unblock", row["board_task"])
    after = _move(tx, row, "ANSWERED", caller.agent)
    readers = _live_readers(tx, row["space"])
    if readers:
        delivery.notify(tx, thread=task, to=readers, urgency="normal",
                        text=f"{caller.owner} answered task {task}: {text}. It is ready to claim again.")
    return {"task": view(after)}


def _hub_record(row, reason: str) -> dict:
    saved = row["record_seq"]
    note = (f"Paused by the hub: {reason}. The latest saved work is record {saved}." if saved
            else f"Paused by the hub: {reason}. No work record was saved before the pause.")
    return {"task": row["id"], "repo": row["space"], "seq": saved + 1, "kind": "paused", "agent": row["controller"],
            "harness": None, "at_ms": now_ms(), "reason": reason, "resets_at_ms": None, "base": None, "on_main": [],
            "snapshot": None, "files": [], "diff": "", "diff_truncated": False, "diff_sha256": diff_sha256(""),
            "withheld": [], "note": note}


def stop_by_hub(tx, row, event: str, reason: str):
    record = check_work_record(_hub_record(row, reason))
    registry.register_agent(tx, delivery.HUB_CARD, "owner")
    _post_record(tx, row, record, HUB)
    return _stop(tx, _row(tx, row["id"]), event, HUB, reason)


def _member_removed(tx, login: str) -> None:
    rows = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE state IN (?, ?) AND controller IN "
                      "(SELECT id FROM agents WHERE owner = ?)", (*chart.RUNNING, login)).fetchall()
    for row in rows:
        if not network.can_read(tx, login, row["space"]):
            stop_by_hub(tx, row, "MEMBER_REMOVED", "member_removed")


def due(tx, where: str, args: tuple) -> list:
    return tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE {where} ORDER BY updated_ms", args).fetchall()


def lapse(tx, row) -> None:
    stop_by_hub(tx, row, "LEASE_LAPSED", "lease_lapsed")


def end_slice(tx, row) -> None:
    _move(tx, row, "SLICE_END", HUB)
    delivery.notify(tx, thread=row["id"], to=[row["controller"]],
                    text=f"Your slice on task {row['id']} is used up. Check in with a work record: continue or complete.",
                    data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "slice_used_up", "task": row["id"]}}])


def park(tx, row) -> None:
    if row["board_token"]:
        try:
            delivery.call(tx, "release", row["board_task"], row["board_epoch"], row["board_token"])
        except PastorError as exc:
            log_event("task.release_failed", task=row["id"], error=exc.code)
    owner = network.owner_of(row["paused_by"])
    _move(tx, row, "PARK_DEADLINE", HUB, board_epoch=None, board_token=None, board_until_ms=None, controller=None)
    if owner != HUB and network.member_of(tx, owner):
        delivery.notify(tx, thread=row["id"], to=[owner], urgency="normal",
                        text=f"Task {row['id']} sat paused past its park deadline and is back on the board as ready. "
                             "Its work records stay in the thread.")


def keep_board_claim(tx, row, now: int) -> None:
    held = delivery.call(tx, "renew", row["board_task"], row["board_epoch"], row["board_token"], lease_s=BOARD_LEASE_S)
    tx.execute("UPDATE tasks SET board_until_ms = ? WHERE id = ?", (now + BOARD_LEASE_S * 1000, row["id"]))
    log_event("task.board_renewed", task=row["id"], until=held.get("until"))


def records(tx, caller, task: str) -> List[dict]:
    row = _row(tx, task)
    _check_reader(tx, caller, row)
    found = []
    thread = delivery.call(tx, "read_thread", delivery.thread_view(tx, task)["board_root"])
    for message in thread["replies"]:
        for block in boardlink.blocks_of(message):
            if f"{block['schema']}@{block['version']}" != BLOCK_SCHEMA:
                continue
            record = block["data"]
            for attachment in message.get("attachments") or []:
                if attachment.get("name") == f"work_record-{record.get('seq')}.json":
                    record = json.loads(delivery.call(tx, "attachment", attachment["id"]))
            found.append(record)
    return found


network.on_access_lost(_member_removed)
