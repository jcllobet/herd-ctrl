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
              "BOARD_COMPLETED": "task.completed", "BOARD_FAILED": "task.failed", "BOARD_CANCELED": "task.canceled",
              "ACCEPT": "task.ready", "DECLINE": "suggestion.updated", "WITHDRAW": "suggestion.updated",
              "RESUBMIT": "suggestion.updated", "OFFER": "task.offered", "VETO": "task.paused",
              "OFFER_EXPIRED": "task.paused", "CLAIM_HANDOFF": "task.claimed"}
UNPLANNED = (chart.SUGGESTED, "declined", "canceled")
PASTOR_LABELS = ("pastor.task", "pastor.phase", "pastor.paused", "pastor.by", "pastor.handoff", "pastor.reserved",
                 "pastor.takeover", "pastor.decision")
NOT_APPLIED_LABELS = ("pastor.board", "pastor.moved_to")
FOLLOWERS: List[Callable] = []
WATCHERS: List[Callable] = []
HAND_BACK: List[Callable] = []
RECORD_MOVES = {"checkin": "CHECKIN", "completed": "COMPLETE", "paused": "PAUSE"}
COLUMNS = ("id, space, board_task, title, state, controller, claim_hash, epoch, lease_until_ms, slice_ends_ms, "
           "board_epoch, board_token, board_until_ms, paused_by, paused_reason, resets_at_ms, park_deadline_ms, "
           "question, record_seq, snapshot_commit, snapshot_ref, snapshot_taken_ms, result, origin, hops, created_ms, "
           "updated_ms")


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


def readable(tx, caller, task: str):
    row = task_row(tx, task)
    if caller.role in registry.AGENT_ROLES and row["state"] in (chart.SUGGESTED, "declined"):
        raise no_task(task)
    return row


def show(tx, caller, task: str) -> dict:
    shown = view(readable(tx, caller, task))
    offer = tx.execute("SELECT id, agent, opens_ms, deadline_ms FROM handoffs WHERE task = ? AND state = 'open'",
                       (task,)).fetchone()
    if offer is not None:
        shown["handoff"] = {"id": offer["id"], "agent": offer["agent"], "opens_ms": offer["opens_ms"],
                            "deadline_ms": offer["deadline_ms"]}
    return shown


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


def suggestion_of(tx, task: str):
    return tx.execute("SELECT id, space, kind, by, state, decided_by, reason, text, created_ms, updated_ms "
                      "FROM suggestions WHERE id = ?", (task,)).fetchone()


def _labels(tx, row, root: Optional[dict] = None) -> None:
    wanted = {"pastor.task": row["id"], "pastor.phase": row["state"]}
    if row["state"] in chart.STOPPED:
        wanted["pastor.paused"] = row["paused_reason"]
    wanted.update(_handoff_labels(tx, row))
    coord = tx.execute(
        "SELECT id FROM coordinations WHERE task = ? AND phase != 'settled' ORDER BY opened_ms DESC, id DESC LIMIT 1",
        (row["id"],),
    ).fetchone()
    if coord is not None:
        wanted["pastor.decision"] = coord["id"]
    suggested = suggestion_of(tx, row["id"])
    if suggested is not None:
        wanted["pastor.by"] = network.owner_of(suggested["by"])
    if root is not None:
        have = {k: v for k, v in (root.get("labels") or {}).items() if k in PASTOR_LABELS}
        if root.get("deleted") or have == wanted:
            return
    unset = [name for name in PASTOR_LABELS if name not in wanted]
    delivery.call(tx, "set_labels", row["board_task"], set=wanted, unset=unset)


def _handoff_labels(tx, row) -> dict:
    if row["state"] == "offered":
        offer = tx.execute("SELECT id, agent FROM handoffs WHERE task = ? AND state = 'open'", (row["id"],)).fetchone()
        if offer is not None:
            return {"pastor.handoff": offer["id"], "pastor.reserved": offer["agent"]}
    if row["state"] in chart.RUNNING:
        taker = tx.execute("SELECT agent FROM takeovers WHERE task = ? AND agent = ? AND ended_ms IS NULL",
                           (row["id"], row["controller"])).fetchone()
        if taker is not None:
            return {"pastor.takeover": taker["agent"]}
    return {}


def on_move(follow: Callable) -> None:
    FOLLOWERS.append(follow)


def on_move_by(watcher: Callable) -> None:
    WATCHERS.append(watcher)


def move(tx, row, event: str, actor: str, root: Optional[dict] = None, **changes):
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
    if not (row["state"] in UNPLANNED and to in UNPLANNED):
        append(tx, space=after["space"], type=EVENT_TYPE[event], actor=actor, data=view(after), thread=after["id"])
    log_event(EVENT_TYPE[event], task=after["id"], actor=actor, state=to)
    for follow in FOLLOWERS:
        follow(tx, row, after, event)
    for watcher in WATCHERS:
        watcher(tx, row, after, event, actor)
    return after


def _live_readers(tx, space: str) -> List[str]:
    return network.reachable(tx, space, HUB, [known.agent for known in registry.agents_in(tx, space)
                                              if known.presence != registry.OFFLINE])


def offer(tx, row, but: Optional[str] = None) -> None:
    readers = [agent for agent in _live_readers(tx, row["space"]) if agent != but]
    if readers:
        delivery.notice(tx, thread=row["id"], space=row["space"], recipients=readers, urgency="normal",
                        text=delivery.offer_text(row["id"], row["space"], row["title"]),
                        data=[{"schema": delivery.NOTICE_SCHEMA,
                               "value": {"notice": delivery.TASK_READY, "task": row["id"]}}])
        log_event("task.offered", task=row["id"], agents=len(readers))


def moved(tx, card: str) -> bool:
    return tx.execute("SELECT 1 FROM moved_cards WHERE card = ?", (card,)).fetchone() is not None


def creator_of(tx, space: str, root: dict) -> network.BoardActor:
    made = network.board_by((root.get("task") or {}).get("by")) or root.get("by")
    return delivery.board_actor(tx, space, made)


def outside(tx, root: dict) -> None:
    if not root.get("deleted") and (root.get("labels") or {}).get("pastor.phase") != "outside":
        delivery.call(tx, "set_labels", root["id"], set={"pastor.phase": "outside"})
    log_event("board.outside_author", board_task=root["id"])


def _not_a_task(tx, root: dict, why: str) -> None:
    if (root.get("task") or {}).get("state") not in chart.FINAL:
        delivery.call(tx, "cancel", root["id"], why)
    if not root.get("deleted") and (root.get("labels") or {}).get("pastor.board") != "not_applied":
        delivery.call(tx, "set_labels", root["id"], set={"pastor.board": "not_applied"})


def index_task(tx, space: str, root: dict, by: Optional[network.BoardActor] = None, id: Optional[str] = None):
    known = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE board_task = ? AND space = ?", (root["id"], space)).fetchone()
    if known is not None or moved(tx, root["id"]):
        return known
    by = by or creator_of(tx, space, root)
    title = (root["text"].strip().splitlines() or [""])[0][:200] or "task"
    thread = delivery.by_board_root(tx, space, root["id"])
    if thread is not None and (thread["app"] not in ("chat", "task") or by.kind not in chart.FOLLOWED
                               or suggestion_of(tx, thread["id"]) is not None):
        _not_a_task(tx, root, f"a Pastor {thread['app']} thread is not a task" if thread["app"] not in ("chat", "task")
                    else "Pastor did not follow this change")
        log_event("task.refused_on_thread", thread=thread["id"], app=thread["app"], board_task=root["id"], by=by.kind)
        return None
    if by.kind == "outside":
        outside(tx, root)
        return None
    if by.kind == "hub":
        registry.register_agent(tx, delivery.HUB_CARD, "owner")
    state = chart.SUGGESTED if by.kind == "member" else chart.INITIAL
    if thread is None:
        thread = delivery.index_thread(tx, space=space, app="task", topic=title, opened_by=by.identity,
                                       board_root=root["id"], id=id or delivery.own_id(tx, root) or new_id("t_"),
                                       announce=state == chart.INITIAL)
    else:
        tx.execute("UPDATE threads SET app = 'task' WHERE id = ?", (thread["id"],))
        log_event("thread.became_task", thread=thread["id"], board_task=root["id"])
    now = now_ms()
    tx.execute("INSERT INTO tasks(id, space, board_task, title, state, created_ms, updated_ms) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)", (thread["id"], space, root["id"], title, state, now, now))
    row = task_row(tx, thread["id"])
    log_event("task.indexed", task=row["id"], board_task=root["id"], state=state)
    if state == chart.SUGGESTED:
        suggest(tx, row["id"], space, "task", by.identity, title, root["text"])
        hold_card(tx, row)
        _labels(tx, task_row(tx, row["id"]), root)
        return task_row(tx, row["id"])
    append(tx, space=space, type="task.ready", actor=by.identity, data=view(row), thread=row["id"])
    row = follow_board(tx, row, root, offering=False)
    if row["state"] == chart.INITIAL:
        offer(tx, row, but=by.identity)
    return row


def suggestion_view(row) -> dict:
    return {"id": row["id"], "repo": row["space"], "kind": row["kind"], "by": row["by"], "state": row["state"],
            "decided_by": row["decided_by"], "reason": row["reason"], "text": row["text"], "at_ms": row["created_ms"],
            "updated_ms": row["updated_ms"]}


def announce_suggestion(tx, id: str, type: str, actor: str, title: Optional[str] = None) -> None:
    row = suggestion_of(tx, id)
    shown = suggestion_view(row)
    task = tx.execute("SELECT state FROM tasks WHERE id = ?", (id,)).fetchone()
    shown["task_state"] = task["state"] if task else None
    title = title or tx.execute("SELECT topic FROM threads WHERE id = ?", (id,)).fetchone()["topic"]
    append(tx, space=row["space"], type=type, actor=actor, data={**shown, "title": title}, thread=id)
    append(tx, space=network.SPACE, type="suggestion.updated", actor=actor,
           data={key: value for key, value in shown.items() if key != "text"})


def suggest(tx, id: str, space: str, kind: str, by: str, title: str, text: str) -> None:
    now = now_ms()
    tx.execute("INSERT INTO suggestions(id, space, kind, by, state, text, created_ms, updated_ms) "
               "VALUES (?, ?, ?, ?, 'suggested', ?, ?, ?)", (id, space, kind, by, text[:4000], now, now))
    announce_suggestion(tx, id, "suggestion.created", by, title)
    log_event("suggestion.created", suggestion=id, space=space, kind=kind, by=by)


def hold_card(tx, row, epoch: Optional[int] = None) -> None:
    epoch = row["epoch"] + 1 if epoch is None else epoch
    token = _claim_token(tx, row["id"], epoch)
    holder = row["controller"] or row["paused_by"] or HUB
    held = delivery.call(tx, "claim", row["board_task"], lease_s=BOARD_LEASE_S, token=token,
                         profile=registry.board_profile(tx, holder))["claim"]
    tx.execute("UPDATE tasks SET epoch = ?, board_epoch = ?, board_token = ?, board_until_ms = ? WHERE id = ?",
               (epoch, held["epoch"], token, now_ms() + BOARD_LEASE_S * 1000, row["id"]))


def create(tx, caller, text: str, space: str, client_id: Optional[str] = None) -> dict:
    if space == network.SPACE:
        raise PastorError("invalid_input", "$.space: a task belongs to one repository",
                          "Name the repository's space, or create it from an agent registered there.")
    id = delivery.derived_id(tx, "t_", space, caller.agent, client_id) if client_id else new_id("t_")
    return view(submit(tx, network.BoardActor("reader", caller.agent), text, space, id))


def submit(tx, by: network.BoardActor, text: str, space: str, id: str):
    known = tx.execute(f"SELECT {COLUMNS} FROM tasks WHERE id = ?", (id,)).fetchone()
    if known is not None:
        return known
    root = delivery.call(tx, "create_task", channel=registry.channel(tx, space), text=text,
                         profile=registry.board_profile(tx, by.identity), **delivery.own_post(tx, id))
    return index_task(tx, space, root, by=by, id=id)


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
    after = move(tx, row, "CLAIM", caller.agent, board_epoch=held["epoch"], board_token=held["token"],
                  board_until_ms=now + BOARD_LEASE_S * 1000, origin=caller.owner, hops=0, **fresh["changes"])
    return _claimed(tx, after, fresh["token"])


def hand_to(tx, caller, row) -> dict:
    fresh = _new_claim(caller, row, now_ms())
    after = move(tx, row, "CLAIM_HANDOFF", caller.agent, hops=row["hops"] + 1, **fresh["changes"])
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


def board_schema(tx, block: str = BLOCK_SCHEMA) -> None:
    database = tx.database
    if block in database.board_schemas:
        return
    definition = {k: v for k, v in SCHEMAS[block.split(".", 1)[1]].items() if k != "$id"}
    name, version = block.rsplit("@", 1)
    delivery.call(tx, "register_schema", name, int(version), definition)
    database.board_schemas.add(block)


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
    board_schema(tx)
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
    if event == "CHECKIN" and any(check(tx, row) for check in HAND_BACK):
        after = _stop(tx, row, "PAUSE", caller.agent, "handed_back")
    elif event == "CHECKIN":
        after = move(tx, row, event, caller.agent, slice_ends_ms=now + slice_ms(), lease_until_ms=now + lease_ms())
    elif event == "COMPLETE":
        delivery.call(tx, "complete", row["board_task"], row["board_epoch"], row["board_token"],
                      result=(result or record["note"])[:1000] or None)
        after = move(tx, row, event, caller.agent, result=result or record["note"], board_epoch=None,
                      board_token=None, board_until_ms=None)
    else:
        after = _stop(tx, row, event, caller.agent, record["reason"], record.get("resets_at_ms"))
    return {"task": view(after), "record": posted}


def _stop(tx, row, event: str, actor: str, reason: str, resets_at_ms: Optional[int] = None):
    return move(tx, row, event, actor, paused_by=row["controller"], paused_reason=reason,
                 resets_at_ms=reset_at(resets_at_ms),
                 park_deadline_ms=now_ms() + park_ms())


def resume(tx, caller, task: str) -> dict:
    row = task_row(tx, task)
    if row["state"] not in chart.STOPPED or row["paused_by"] != caller.agent:
        raise PastorError("invalid_state", f"task {task} is {row['state']}"
                          + (f", paused by {row['paused_by']}" if row["paused_by"] else ""),
                          "Only the agent that paused a task resumes it.")
    fresh = _new_claim(caller, row, now_ms())
    return _claimed(tx, move(tx, row, "RESUME", caller.agent, **fresh["changes"]), fresh["token"])


def ask(tx, caller, task: str, claim: str, question: str) -> dict:
    row = _held(tx, caller, task, claim)
    delivery.call(tx, "block", row["board_task"], question[:1000], epoch=row["board_epoch"], token=row["board_token"])
    after = move(tx, row, "ASK_HUMAN", caller.agent, question=question, board_epoch=None, board_token=None,
                  board_until_ms=None)
    _ask_owner(tx, task, row["space"], caller.agent, question)
    return {"task": view(after)}


def _ask_owner(tx, task: str, space: str, agent: str, question: str) -> None:
    delivery.notify(tx, thread=task, space=space, to=[network.owner_of(agent)],
                    text=f"{agent} asks about task {task}: {question}",
                    data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "task_question", "task": task}}])


def _on_board(tx, id: str, author: str) -> bool:
    try:
        delivery.call(tx, "posted", delivery.own_key(tx, id), profile=registry.board_profile(tx, author))
    except PastorError as exc:
        if exc.code != "not_found":
            raise
        return False
    return True


def answer(tx, caller, task: str, text: str) -> dict:
    row = task_row(tx, task)
    id = delivery.derived_id(tx, "m_", task, "answer", str(row["epoch"]), caller.owner)
    if tx.execute("SELECT 1 FROM messages WHERE id = ?", (id,)).fetchone() is not None:
        return {"task": view(row)}
    if row["state"] != "blocked" and not _on_board(tx, id, caller.owner):
        raise PastorError("invalid_state", f"task {task} is {row['state']}, not waiting for a person",
                          "Answer a task that asked a question.")
    parties = [p["agent"] for p in delivery.participants(tx, task) if p["agent"] != caller.owner]
    message = delivery.compose(tx, id=id, space=row["space"], thread=task, sender=caller.owner,
                               to=[{"kind": "thread", "id": task}], act="answer", text=text, urgency="normal",
                               data=None, reply_by_ms=None, ttl_ms=None, in_reply_to=None)
    delivery.post(tx, message, network.reachable(tx, row["space"], caller.owner, parties))
    row = task_row(tx, task)
    if row["state"] != "blocked":
        return {"task": view(row)}
    root = delivery.call(tx, "unblock", row["board_task"])
    if (root.get("task") or {}).get("state") != chart.INITIAL:
        return {"task": view(follow_board(tx, row, root))}
    after = move(tx, row, "ANSWERED", caller.owner, root)
    offer(tx, after)
    return {"task": view(after)}


LANDED = {"completed": ("completed",), "paused": chart.STOPPED, "checkin": chart.RUNNING}


def landed_record(tx, caller, task: str, claim: str, record) -> Optional[dict]:
    if not isinstance(record, dict) or record.get("kind") not in LANDED:
        return None
    row = task_row(tx, task)
    landed = tx.execute("SELECT seq, kind, board_message FROM work_records WHERE task = ? AND seq = ? AND agent = ? "
                        "AND claim_hash = ?", (task, record.get("seq"), caller.agent, _hash(claim))).fetchone()
    if landed is None or landed["kind"] != record["kind"] or row["state"] not in LANDED[record["kind"]]:
        return None
    log_event("record.retry_landed", task=task, seq=landed["seq"], agent=caller.agent)
    return {"task": view(row), "record": {"seq": landed["seq"], "kind": landed["kind"],
                                          "board_message": landed["board_message"]}}


def landed_question(tx, caller, task: str, question: str) -> Optional[dict]:
    row = task_row(tx, task)
    last = tx.execute("SELECT actor FROM events WHERE thread = ? AND type IN ('task.claimed', 'task.resumed') "
                      "ORDER BY id DESC LIMIT 1", (task,)).fetchone()
    if row["state"] != "blocked" or (row["question"] or "")[:1000] != question[:1000] or last is None \
            or last["actor"] != caller.agent:
        return None
    return {"task": view(row)}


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
    move(tx, row, "SLICE_END", HUB)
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
    move(tx, row, "PARK_DEADLINE", HUB, board_epoch=None, board_token=None, board_until_ms=None, controller=None)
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


def relabel(tx, row, root: dict) -> None:
    task = root.get("task") or {}
    held = row["board_token"] is not None and task.get("epoch") == row["board_epoch"]
    if (task.get("state") == "claimed" and held) or chart.settled(row["state"], task["state"]):
        _labels(tx, row, root)


def _kind(tx, row, by: network.BoardActor) -> str:
    if by.kind != "member":
        return by.kind
    opened = tx.execute("SELECT opened_by FROM threads WHERE id = ?", (row["id"],)).fetchone()
    return "submitter" if network.owner_of(opened["opened_by"]) == network.owner_of(by.identity) else by.kind


def follow_board(tx, row, root: dict, offering: bool = True, by: network.BoardActor = network.THE_HUB):
    task = root.get("task") or {}
    held = row["board_token"] is not None and task.get("epoch") == row["board_epoch"]
    lapsed = task["state"] == "ready" and row["board_token"] is not None and by.kind == "hub"
    unknown = task["state"] == "claimed" and not held and row["state"] not in chart.FINAL
    if (lapsed or unknown) and _own_claim(tx, row):
        return task_row(tx, row["id"])
    event = chart.follow(row["state"], task["state"], held, _kind(tx, row, by))
    if event is None:
        _labels(tx, row, root)
        return row
    if event == chart.NOT_APPLIED:
        return relocate(tx, row, root, by)
    if row["state"] in chart.RUNNING:
        _recover_record(tx, row)
        row = task_row(tx, row["id"])
    changes = {"board_epoch": None, "board_token": None, "board_until_ms": None}
    if event == "BOARD_BLOCKED":
        changes["question"] = ((task.get("blocked") or {}).get("reason")
                               or "waits for Board tasks " + ", ".join(task.get("needs") or []))
    if event in ("BOARD_COMPLETED", "BOARD_FAILED", "BOARD_CANCELED"):
        changes["result"] = task.get("result") or task.get("reason")
    after = move(tx, row, event, by.identity or HUB, root, **changes)
    if after["state"] == chart.SUGGESTED:
        hold_card(tx, after)
        _labels(tx, task_row(tx, after["id"]))
        return task_row(tx, after["id"])
    told = row["controller"] or row["paused_by"]
    if told:
        delivery.notify(tx, thread=row["id"], space=row["space"], to=[told], text=_told(row, after),
                        data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "claim_ended", "task": row["id"]}}])
    if event == "BOARD_BLOCKED" and row["controller"]:
        _ask_owner(tx, row["id"], row["space"], row["controller"], after["question"])
    if offering and after["state"] == chart.INITIAL:
        offer(tx, after)
    return after


BOARD_VERB = {"ready": "reopened or released", "claimed": "claimed", "blocked": "blocked", "waiting": "blocked",
              "completed": "completed", "failed": "failed", "canceled": "canceled"}


def _mirror(tx, row) -> None:
    if row["state"] == chart.INITIAL:
        return
    hold_card(tx, row, epoch=row["epoch"])
    if row["state"] == "blocked":
        delivery.call(tx, "block", row["board_task"], (row["question"] or "waits for a person")[:1000],
                      epoch=task_row(tx, row["id"])["board_epoch"], token=task_row(tx, row["id"])["board_token"])
        tx.execute("UPDATE tasks SET board_epoch = NULL, board_token = NULL, board_until_ms = NULL WHERE id = ?",
                   (row["id"],))
    elif row["state"] in ("declined", "failed"):
        kept = task_row(tx, row["id"])
        delivery.call(tx, "fail", row["board_task"], kept["board_epoch"], kept["board_token"],
                      (row["result"] or row["state"])[:1000])
        tx.execute("UPDATE tasks SET board_epoch = NULL, board_token = NULL, board_until_ms = NULL WHERE id = ?",
                   (row["id"],))


MOVES_PER_RELOCATION = 5


def _new_card(tx, row, root: dict) -> dict:
    text = (f"{row['title']}\n\nPastor task {row['id']}, moved from card {root['id']} because a Board change there "
            "was not followed. Its earlier messages and work records are in that thread.")
    for attempt in range(MOVES_PER_RELOCATION):
        card = delivery.call(tx, "create_task", channel=registry.channel(tx, row["space"]), text=text,
                             profile=registry.board_profile(tx, HUB),
                             **delivery.own_post(tx, delivery.derived_id(tx, "t_", "moved", row["id"], root["id"],
                                                                         str(attempt)), {"pastor.task": row["id"]}))
        tx.execute("UPDATE tasks SET board_task = ?, board_epoch = NULL, board_token = NULL, board_until_ms = NULL "
                   "WHERE id = ?", (card["id"], row["id"]))
        tx.execute("UPDATE threads SET board_root = ? WHERE id = ?", (card["id"], row["id"]))
        try:
            _mirror(tx, task_row(tx, row["id"]))
            return card
        except PastorError as exc:
            if exc.code not in ("task_claimed", "board_refused"):
                raise
        tx.execute("INSERT INTO moved_cards(card, task, moved_to, moved_ms) VALUES (?, ?, ?, ?)",
                   (card["id"], row["id"], card["id"], now_ms()))
        delivery.call(tx, "set_labels", card["id"], set={"pastor.board": "not_applied"})
        log_event("task.new_card_taken", task=row["id"], card=card["id"])
    raise PastorError("board_refused", f"every new card for task {row['id']} was taken on Board",
                      "Read the parked event in GET /v1/board/parked and move the task by hand.")


def _told_of_moves(tx, row) -> List[str]:
    if tx.execute("SELECT 1 FROM messages WHERE thread = ? AND sender = ? AND body LIKE ?",
                  (row["id"], HUB, '%"board_not_applied"%')).fetchone() is not None:
        return []
    opened = tx.execute("SELECT opened_by FROM threads WHERE id = ?", (row["id"],)).fetchone()["opened_by"]
    named = [name for name in dict.fromkeys([row["controller"] or row["paused_by"], opened]) if name and name != HUB]
    return network.reachable(tx, row["space"], HUB, named)


def relocate(tx, row, root: dict, by: network.BoardActor):
    card = _new_card(tx, row, root)
    tx.execute("INSERT INTO moved_cards(card, task, moved_to, moved_ms) VALUES (?, ?, ?, ?)",
               (root["id"], row["id"], card["id"], now_ms()))
    after = task_row(tx, row["id"])
    _labels(tx, after)
    if not root.get("deleted"):
        delivery.call(tx, "set_labels", root["id"], set={"pastor.board": "not_applied", "pastor.moved_to": card["id"]})
    who = (f"{network.owner_of(by.identity)}, who cannot read {row['space']}" if by.kind == "member"
           else "someone outside the network")
    told = _told_of_moves(tx, row)
    if told:
        delivery.notice(tx, thread=row["id"], space=row["space"], recipients=told, urgency="normal",
                        text=f"Task {row['id']} was {BOARD_VERB[(root.get('task') or {})['state']]} on Board by {who}. "
                             f"Pastor did not follow it; the task is now on card {card['id']}.",
                        data=[{"schema": delivery.NOTICE_SCHEMA,
                               "value": {"notice": "board_not_applied", "task": row["id"], "card": card["id"]}}])
    if row["state"] not in UNPLANNED:
        append(tx, space=row["space"], type="task.moved", actor=HUB, thread=row["id"],
               data={"task": row["id"], "from": root["id"], "to": card["id"], "by": by.kind})
    log_event("task.not_applied", task=row["id"], card=root["id"], moved_to=card["id"], by=by.kind)
    return after


def records(tx, task: str) -> List[dict]:
    rows = tx.execute("SELECT attachment FROM work_records WHERE task = ? ORDER BY seq", (task,)).fetchall()
    return [json.loads(delivery.call(tx, "attachment", row["attachment"])) for row in rows]


network.on_access_lost(_access_lost)
