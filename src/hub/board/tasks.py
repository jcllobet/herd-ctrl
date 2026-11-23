import base64
import hashlib
import hmac
import json
import os
import secrets
from typing import Callable, List, Optional, Tuple

import boardlink
from contract import BLOCK_SCHEMA, SCHEMAS, check_work_record, diff_sha256, summary
from contract.platform import PastorError, log_event, new_id, now_ms, reset_at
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
              "ACCESS_LOST": "task.paused", "RESUME": "task.resumed", "PARK_DEADLINE": "task.ready",
              "BOARD_READY": "task.ready", "BOARD_TAKEN": "task.taken", "BOARD_BLOCKED": "task.blocked",
              "BOARD_COMPLETED": "task.completed", "BOARD_FAILED": "task.failed", "BOARD_CANCELED": "task.canceled"}
PASTOR_LABELS = ("pastor.task", "pastor.phase", "pastor.paused")
FOLLOWERS: List[Callable] = []
RECORD_MOVES = {"checkin": "CHECKIN", "completed": "COMPLETE", "paused": "PAUSE"}
COLUMNS = ("id, space, board_task, title, state, controller, claim_hash, epoch, lease_until_ms, slice_ends_ms, "
           "board_epoch, board_token, board_until_ms, paused_by, paused_reason, resets_at_ms, park_deadline_ms, "
           "question, record_seq, snapshot_commit, snapshot_ref, snapshot_taken_ms, result, created_ms, updated_ms")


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


def no_task(task: str) -> PastorError:
    return PastorError("not_found", f"no task {task}", "Use a task id from GET /v1/tasks/{id} or task.ready.")


def task_row(tx, task: str):
    row = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE id = ?", (task,)).fetchone()
    if row is None:
        raise no_task(task)
    return row


def show(tx, task: str) -> dict:
    return view(task_row(tx, task))


def held_by(tx, caller) -> List[dict]:
    rows = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE controller = ? OR paused_by = ? ORDER BY created_ms",
                      (caller.agent, caller.agent)).fetchall()
    return [view(row) for row in rows]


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


def _labels(tx, row, root: Optional[dict] = None) -> None:
    wanted = {"pastor.task": row["id"], "pastor.phase": row["state"]}
    if row["state"] in chart.STOPPED:
        wanted["pastor.paused"] = row["paused_reason"]
    if root is not None:
        have = {k: v for k, v in (root.get("labels") or {}).items() if k in PASTOR_LABELS}
        if root.get("deleted") or have == wanted:
            return
    delivery.call(tx, "set_labels", row["board_task"], set=wanted,
                  unset=None if "pastor.paused" in wanted else ["pastor.paused"])


def on_move(follow: Callable) -> None:
    FOLLOWERS.append(follow)


def _move(tx, row, event: str, actor: str, root: Optional[dict] = None, **changes):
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
    after = task_row(tx, row["id"])
    _labels(tx, after, root)
    append(tx, space=after["space"], type=EVENT_TYPE[event], actor=actor, data=view(after), thread=after["id"])
    log_event(EVENT_TYPE[event], task=after["id"], actor=actor, state=to)
    for follow in FOLLOWERS:
        follow(tx, row, after, event)
    return after


def _live_readers(tx, space: str) -> List[str]:
    return network.reachable(tx, space, HUB, [known.agent for known in registry.agents_in(tx, space)
                                              if known.presence != registry.OFFLINE])


def _offer(tx, row, but: Optional[str] = None) -> None:
    readers = [agent for agent in _live_readers(tx, row["space"]) if agent != but]
    if readers:
        delivery.notify(tx, thread=row["id"], space=row["space"], to=readers, urgency="normal",
                        text=f"Task {row['id']} is ready in {row['space']}: {row['title']}. Claim it with "
                             f"pastor_task(action=\"claim\", task=\"{row['id']}\").",
                        data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "task_ready", "task": row["id"]}}])
        log_event("task.offered", task=row["id"], agents=len(readers))


def index_task(tx, space: str, root: dict, author: Optional[str] = None, id: Optional[str] = None):
    known = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE board_task = ? AND space = ?", (root["id"], space)).fetchone()
    if known is not None:
        return known
    title = (root["text"].strip().splitlines() or [""])[0][:200] or "task"
    thread = delivery.by_board_root(tx, space, root["id"])
    if thread is not None and thread["app"] not in ("chat", "task"):
        if (root.get("task") or {}).get("state") not in chart.FINAL:
            delivery.call(tx, "cancel", root["id"], f"a Pastor {thread['app']} thread is not a task")
        log_event("task.refused_on_thread", thread=thread["id"], app=thread["app"], board_task=root["id"])
        return None
    if thread is None:
        author = author or network.board_author(tx, space, (root.get("by") or {}).get("actor"))
        if author is None:
            registry.register_agent(tx, delivery.HUB_CARD, "owner")
            author = HUB
        thread = delivery.index_thread(tx, space=space, app="task", topic=title, opened_by=author, board_root=root["id"],
                                       id=id or delivery.own_id(tx, root) or new_id("t_"))
    else:
        tx.execute("UPDATE threads SET app = 'task' WHERE id = ?", (thread["id"],))
        log_event("thread.became_task", thread=thread["id"], board_task=root["id"])
    now = now_ms()
    tx.execute("INSERT INTO tasks(id, space, board_task, title, state, created_ms, updated_ms) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)", (thread["id"], space, root["id"], title, chart.INITIAL, now, now))
    row = task_row(tx, thread["id"])
    append(tx, space=space, type="task.ready", actor=author or HUB, data=view(row), thread=row["id"])
    log_event("task.indexed", task=row["id"], board_task=root["id"])
    row = follow_board(tx, row, root, offer=False)
    if row["state"] == chart.INITIAL:
        _offer(tx, row, but=author)
    return row


def create(tx, caller, text: str, space: str, client_id: Optional[str] = None) -> dict:
    if space == network.SPACE:
        raise PastorError("invalid_input", "$.space: a task belongs to one repository",
                          "Name the repository's space, or create it from an agent registered there.")
    id = delivery.derived_id(tx, "t_", space, caller.agent, client_id) if client_id else new_id("t_")
    known = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE id = ?", (id,)).fetchone()
    if known is not None:
        return view(known)
    root = delivery.call(tx, "create_task", channel=registry.channel(tx, space), text=text,
                         profile=registry.board_profile(tx, caller.agent), **delivery.own_post(tx, id))
    return view(index_task(tx, space, root, author=caller.agent, id=id))


def _claim_token(tx, task: str, epoch: int) -> str:
    return base64.urlsafe_b64encode(delivery.digest(tx, f"claim|{task}|{epoch}")).decode().rstrip("=")


def _new_claim(caller, row, now: int) -> dict:
    token = "tc_" + secrets.token_urlsafe(32)
    return {"token": token, "changes": {"controller": caller.agent, "claim_hash": _hash(token), "epoch": row["epoch"] + 1,
                                        "lease_until_ms": now + lease_ms(), "slice_ends_ms": now + slice_ms(),
                                        "question": None}}


def _claimed(tx, row, token: str) -> dict:
    delivery.join(tx, thread=row["id"], space=row["space"], agent=row["controller"], role="party")
    return {"task": view(row), "claim": token, "epoch": row["epoch"], "lease_until_ms": row["lease_until_ms"],
            "slice_ends_ms": row["slice_ends_ms"]}


def claim(tx, caller, task: str) -> dict:
    row = task_row(tx, task)
    if row["state"] != chart.INITIAL:
        raise PastorError("task_claimed" if row["state"] in chart.RUNNING else "invalid_state",
                          f"task {task} is {row['state']}" + (f", held by {row['controller']}" if row["controller"] else ""),
                          "Claim a ready task, or wait for this one to be ready again.")
    held = delivery.call(tx, "claim", row["board_task"], lease_s=BOARD_LEASE_S,
                         token=_claim_token(tx, row["id"], row["epoch"] + 1),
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
    row = task_row(tx, task)
    if not holds(row, caller.agent, claim):
        raise PastorError("claim_lost", f"{caller.agent} holds no live claim on task {task}, which is {row['state']}",
                          "Stop writing to it; read it with GET /v1/tasks/{id} and claim or resume it if you may.")
    return row


def renew(tx, caller, task: str, claim: str) -> dict:
    row = _held(tx, caller, task, claim)
    tx.execute("UPDATE tasks SET lease_until_ms = ?, updated_ms = ? WHERE id = ?",
               (now_ms() + lease_ms(), now_ms(), task))
    log_event("task.renewed", task=task, agent=caller.agent)
    return view(task_row(tx, task))


def snapshot(tx, caller, task: str, claim: str, snap: Optional[dict]) -> dict:
    _held(tx, caller, task, claim)
    if snap:
        _keep_snapshot(tx, task, snap)
        log_event("task.snapshot", task=task, agent=caller.agent, commit=snap["commit"])
    return view(task_row(tx, task))


def _keep_snapshot(tx, task: str, snap: dict) -> None:
    tx.execute("UPDATE tasks SET snapshot_commit = ?, snapshot_ref = ?, snapshot_taken_ms = ?, updated_ms = ? "
               "WHERE id = ? AND coalesce(snapshot_taken_ms, -1) <= ?",
               (snap["commit"], snap["ref"], snap["taken_at_ms"], now_ms(), task, snap["taken_at_ms"]))


def _board_schema(tx) -> None:
    database = tx.database
    if database.board_schema_ready:
        return
    definition = {k: v for k, v in SCHEMAS[BLOCK_SCHEMA.split(".", 1)[1]].items() if k != "$id"}
    name, version = BLOCK_SCHEMA.rsplit("@", 1)
    delivery.call(tx, "register_schema", name, int(version), definition)
    database.board_schema_ready = True


def _board_text(shown: dict) -> str:
    note = (shown["note"].strip().splitlines() or [""])[0][:300]
    head = (f"Work record {shown['seq']} ({shown['kind']}) by {shown['agent']}: {shown['files_total']} files, "
            f"+{shown['added']} -{shown['removed']}. {note}").strip()
    return head + "\n\n" + boardlink.block(BLOCK_SCHEMA, shown)


def _fitted(record: dict, attachment: str) -> str:
    shown = summary(record, attachment)
    while len(_board_text(shown)) > BOARD_TEXT and shown["files"]:
        shown["files"].pop()
    return _board_text(shown)


def _record_id(row, seq: int) -> str:
    key = hashlib.sha256(f"{row['id']}|{seq}|{row['claim_hash']}".encode()).hexdigest()[:32]
    return f"wr-{row['id']}-{seq}-{key}"


def _post_record(tx, row, record: dict, author: str) -> Tuple[dict, dict]:
    _board_schema(tx)
    content = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()
    name = f"work_record-{record['seq']}.json"
    uploaded = delivery.call(tx, "upload", name, "application/json", content)
    posted = delivery.call(tx, "post", re=delivery.thread_view(tx, row["id"], row["space"])["board_root"],
                           text=_fitted(record, name), attachments=[uploaded["id"]],
                           profile=registry.board_profile(tx, author),
                           **delivery.own_post(tx, _record_id(row, record["seq"]), {"pastor.task": row["id"]}))
    landed = posted["attachments"][0]["id"]
    if landed != uploaded["id"]:
        record = json.loads(delivery.call(tx, "attachment", landed))
        log_event("record.landed_earlier", task=row["id"], seq=record["seq"], board_message=posted["id"])
    return record, _index_record(tx, row, record, posted["id"], landed, author)


def _index_record(tx, row, record: dict, board_message: str, landed: str, author: str) -> dict:
    tx.execute("INSERT INTO work_records(task, seq, kind, agent, board_message, attachment, posted_ms, claim_hash) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (row["id"], record["seq"], record["kind"], record["agent"],
                                                   board_message, landed, now_ms(), row["claim_hash"]))
    tx.execute("UPDATE tasks SET record_seq = ?, updated_ms = ? WHERE id = ?", (record["seq"], now_ms(), row["id"]))
    if record.get("snapshot"):
        _keep_snapshot(tx, row["id"], record["snapshot"])
    append(tx, space=row["space"], type="record.posted", actor=author, thread=row["id"],
           data={"task": row["id"], "seq": record["seq"], "kind": record["kind"], "board_message": board_message,
                 "snapshot": record.get("snapshot")})
    log_event("record.indexed", task=row["id"], seq=record["seq"], kind=record["kind"], board_message=board_message)
    return {"seq": record["seq"], "kind": record["kind"], "board_message": board_message}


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
    if record.get("kind") == "late_work":
        return late_work(tx, caller, task, claim, record)
    row = _held(tx, caller, task, claim)
    record = _check_record(row, caller, record)
    if record["kind"] not in RECORD_MOVES:
        raise NotImplementedError(f"{record['kind']} records come with handoff in phase 6")
    try:
        return _apply_record(tx, caller, row, record, result)
    except PastorError as exc:
        if exc.code != "board_unavailable":
            raise
        raise PastorError("board_unavailable", exc.message,
                          "Nothing was saved and your claim stands. Keep this record, renew the lease with "
                          "POST /v1/tasks/{id}/renew, which works while Board is down, and send the same request "
                          "again.") from None


def late_work(tx, caller, task: str, claim: str, record: dict) -> dict:
    row = task_row(tx, task)
    named = _hash(claim)
    held = (row["claim_hash"] is not None and hmac.compare_digest(row["claim_hash"], named)) or tx.execute(
        "SELECT 1 FROM work_records WHERE task = ? AND claim_hash = ? LIMIT 1", (task, named)).fetchone() is not None
    if not held or holds(row, caller.agent, claim):
        raise PastorError("forbidden", f"late work on task {task} names a claim {caller.agent} held before",
                          "Post late work with the claim your agent held when it made those edits; a live "
                          "controller checks in instead.")
    record = _check_record(row, caller, record)
    record, posted = _post_record(tx, row, record, caller.agent)
    log_event("record.late_work", task=task, agent=caller.agent, seq=record["seq"])
    return {"task": view(task_row(tx, task)), "record": posted}


def _apply_record(tx, caller, row, record: dict, result: Optional[str]) -> dict:
    task = row["id"]
    keep_board_claim(tx, row, now_ms())
    record, posted = _post_record(tx, row, record, caller.agent)
    event = RECORD_MOVES[record["kind"]]
    row = task_row(tx, task)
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
    return _move(tx, row, event, actor, paused_by=row["controller"], paused_reason=reason,
                 resets_at_ms=reset_at(resets_at_ms),
                 park_deadline_ms=now_ms() + park_ms())


def resume(tx, caller, task: str) -> dict:
    row = task_row(tx, task)
    if row["state"] not in chart.STOPPED or row["paused_by"] != caller.agent:
        raise PastorError("invalid_state", f"task {task} is {row['state']}"
                          + (f", paused by {row['paused_by']}" if row["paused_by"] else ""),
                          "Only the agent that paused a task resumes it.")
    fresh = _new_claim(caller, row, now_ms())
    return _claimed(tx, _move(tx, row, "RESUME", caller.agent, **fresh["changes"]), fresh["token"])


def ask(tx, caller, task: str, claim: str, question: str) -> dict:
    row = _held(tx, caller, task, claim)
    delivery.call(tx, "block", row["board_task"], question[:1000], epoch=row["board_epoch"], token=row["board_token"])
    after = _move(tx, row, "ASK_HUMAN", caller.agent, question=question, board_epoch=None, board_token=None,
                  board_until_ms=None)
    _ask_owner(tx, task, row["space"], caller.agent, question)
    return {"task": view(after)}


def _ask_owner(tx, task: str, space: str, agent: str, question: str) -> None:
    delivery.notify(tx, thread=task, space=space, to=[network.owner_of(agent)],
                    text=f"{agent} asks about task {task}: {question}",
                    data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "task_question", "task": task}}])


def answer(tx, caller, task: str, text: str) -> dict:
    row = task_row(tx, task)
    if row["state"] != "blocked":
        raise PastorError("invalid_state", f"task {task} is {row['state']}, not waiting for a person",
                          "Answer a task that asked a question.")
    root = delivery.call(tx, "unblock", row["board_task"])
    if (root.get("task") or {}).get("state") != chart.INITIAL:
        return {"task": view(follow_board(tx, row, root))}
    after = _move(tx, row, "ANSWERED", caller.agent, root)
    readers = _live_readers(tx, row["space"])
    if readers:
        delivery.notify(tx, thread=task, space=row["space"], to=readers, urgency="normal",
                        text=f"{caller.owner} answered task {task}: {text}. It is ready to claim again.")
    return {"task": view(after)}


def _hub_record(row, reason: str) -> dict:
    saved, snap = row["record_seq"], None
    if row["snapshot_commit"] and row["snapshot_ref"]:
        snap = {"ref": row["snapshot_ref"], "commit": row["snapshot_commit"], "taken_at_ms": row["snapshot_taken_ms"]}
    newest = f" The newest snapshot is {snap['commit'][:12]} on {snap['ref']}." if snap else " No snapshot was pushed."
    note = (f"Paused by the hub: {reason}. The latest work record is {saved}." if saved
            else f"Paused by the hub: {reason}. No work record was saved before the pause.") + newest
    return {"task": row["id"], "repo": row["space"], "seq": saved + 1, "kind": "paused", "agent": HUB,
            "harness": None, "at_ms": now_ms(), "reason": reason, "resets_at_ms": None, "base": None, "on_main": [],
            "snapshot": snap, "files": [], "diff": "", "diff_truncated": False, "diff_sha256": diff_sha256(""),
            "withheld": [], "note": note}


def stop_by_hub(tx, row, event: str, reason: str):
    record = check_work_record(_hub_record(row, reason))
    registry.register_agent(tx, delivery.HUB_CARD, "owner")
    _post_record(tx, row, record, HUB)
    return _stop(tx, task_row(tx, row["id"]), event, HUB, reason)


def _access_lost(tx, login: str) -> None:
    event = "ACCESS_LOST" if network.member_of(tx, login) else "MEMBER_REMOVED"
    rows = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE state IN (?, ?) AND controller IN "
                      "(SELECT id FROM agents WHERE owner = ?)", (*chart.RUNNING, login)).fetchall()
    for row in rows:
        if not network.can_read(tx, login, row["space"]):
            stop_by_hub(tx, row, event, event.lower())


def due(tx, where: str, args: tuple) -> list:
    return tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE {where} ORDER BY updated_ms", args).fetchall()


def lapse(tx, row) -> None:
    stop_by_hub(tx, row, "LEASE_LAPSED", "lease_lapsed")


def end_slice(tx, row) -> None:
    _move(tx, row, "SLICE_END", HUB)
    delivery.notify(tx, thread=row["id"], space=row["space"], to=[row["controller"]],
                    text=f"Your slice on task {row['id']} is used up. Check in with a work record: continue or complete.",
                    data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "slice_used_up", "task": row["id"]}}])


def park(tx, row) -> None:
    if row["board_token"]:
        try:
            delivery.call(tx, "release", row["board_task"], row["board_epoch"], row["board_token"])
        except PastorError as exc:
            if exc.code != "claim_lost":
                raise
    owner = network.owner_of(row["paused_by"])
    _move(tx, row, "PARK_DEADLINE", HUB, board_epoch=None, board_token=None, board_until_ms=None, controller=None)
    if owner != HUB and network.member_of(tx, owner):
        delivery.notify(tx, thread=row["id"], space=row["space"], to=[owner], urgency="normal",
                        text=f"Task {row['id']} sat paused past its park deadline and is back on the board as ready. "
                             "The parts of files it held are free for other tasks; its work records stay in the "
                             "thread.")


def keep_board_claim(tx, row, now: int) -> None:
    held = delivery.call(tx, "renew", row["board_task"], row["board_epoch"], row["board_token"], lease_s=BOARD_LEASE_S)
    tx.execute("UPDATE tasks SET board_until_ms = ? WHERE id = ?", (now + BOARD_LEASE_S * 1000, row["id"]))
    log_event("task.board_renewed", task=row["id"], until=held.get("until"))


def _own_claim(tx, row) -> bool:
    keeps = row["board_token"] is not None
    token = _claim_token(tx, row["id"], row["epoch"] + (0 if keeps else 1))
    holder = row["controller"] or row["paused_by"] or HUB
    try:
        held = delivery.call(tx, "claim", row["board_task"], lease_s=BOARD_LEASE_S, token=token,
                             profile=registry.board_profile(tx, holder))["claim"]
    except PastorError as exc:
        if exc.code in ("task_claimed", "board_refused"):
            return False
        raise
    if keeps:
        tx.execute("UPDATE tasks SET board_epoch = ?, board_token = ?, board_until_ms = ? WHERE id = ?",
                   (held["epoch"], token, now_ms() + BOARD_LEASE_S * 1000, row["id"]))
        log_event("task.board_claim_kept", task=row["id"], board_task=row["board_task"])
    else:
        delivery.call(tx, "release", row["board_task"], held["epoch"], token)
        log_event("task.orphan_claim_released", task=row["id"], board_task=row["board_task"])
    return True


def _recover_record(tx, row) -> None:
    seq = row["record_seq"] + 1
    try:
        posted = delivery.call(tx, "posted", delivery.own_key(tx, _record_id(row, seq)),
                               profile=registry.board_profile(tx, row["controller"]))
    except PastorError as exc:
        if exc.code != "not_found":
            raise
        return
    landed = posted["attachments"][0]["id"]
    _index_record(tx, row, json.loads(delivery.call(tx, "attachment", landed)), posted["id"], landed, row["controller"])


def _told(row, after) -> str:
    reason = after["result"] or after["question"]
    return (f"Task {row['id']} is {after['state']} on Board" + (f" ({reason})" if reason else "")
            + ". Your claim on it ended; its work records stay in the thread.")


def follow_board(tx, row, root: dict, offer: bool = True):
    task = root.get("task") or {}
    held = row["board_token"] is not None and task.get("epoch") == row["board_epoch"]
    lapsed = task["state"] == "ready" and row["board_token"] is not None
    unknown = task["state"] == "claimed" and not held and row["state"] not in chart.FINAL
    if (lapsed or unknown) and _own_claim(tx, row):
        return task_row(tx, row["id"])
    event = chart.follow(row["state"], task["state"], held)
    if event is None:
        _labels(tx, row, root)
        return row
    if row["state"] in chart.RUNNING:
        _recover_record(tx, row)
        row = task_row(tx, row["id"])
    changes = {"board_epoch": None, "board_token": None, "board_until_ms": None}
    if event == "BOARD_BLOCKED":
        changes["question"] = ((task.get("blocked") or {}).get("reason")
                               or "waits for Board tasks " + ", ".join(task.get("needs") or []))
    if event in ("BOARD_COMPLETED", "BOARD_FAILED", "BOARD_CANCELED"):
        changes["result"] = task.get("result") or task.get("reason")
    after = _move(tx, row, event, HUB, root, **changes)
    told = row["controller"] or row["paused_by"]
    if told:
        delivery.notify(tx, thread=row["id"], space=row["space"], to=[told], text=_told(row, after),
                        data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "claim_ended", "task": row["id"]}}])
    if event == "BOARD_BLOCKED" and row["controller"]:
        _ask_owner(tx, row["id"], row["space"], row["controller"], after["question"])
    if offer and after["state"] == chart.INITIAL:
        _offer(tx, after)
    return after


def records(tx, task: str) -> List[dict]:
    rows = tx.execute("SELECT attachment FROM work_records WHERE task = ? ORDER BY seq", (task,)).fetchall()
    return [json.loads(delivery.call(tx, "attachment", row["attachment"])) for row in rows]


network.on_access_lost(_access_lost)
