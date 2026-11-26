import threading
import traceback
from typing import Optional, Tuple

import boardlink
from contract.platform import PastorError, log_event, now_ms
from hub import delivery, network, registry
from hub.board import chart, suggestions, tasks
from hub.db import transaction

TASK_EVENTS = ("task.created", "task.claimed", "task.released", "task.expired", "task.completed", "task.failed",
               "task.reopened", "task.canceled", "task.blocked", "task.unblocked", "task.ready", "task.needs_changed",
               "task.assigned", "labels.changed")


MOVES = frozenset({"task.claimed", "task.released", "task.expired", "task.completed", "task.failed", "task.reopened",
                   "task.canceled", "task.blocked", "task.unblocked", "task.ready", "task.needs_changed"})


def _root(tx, space: str, root_id: str) -> None:
    if delivery.by_board_root(tx, space, root_id) is not None or tasks.moved(tx, root_id):
        return
    root = delivery.call(tx, "message", root_id)
    if root.get("task"):
        tasks.index_task(tx, space, root)
        return
    if delivery.own_id(tx, root) is not None:
        return
    suggestions.index_root(tx, space, root, delivery.board_actor(tx, space, root.get("by")))


def _posted(tx, space: str, event: dict) -> None:
    message = event["message"]
    if message["id"] not in tx.board_pending and space != network.SPACE:
        _root(tx, space, message.get("re") or message["id"])
        if suggestions.waiting(tx, space, message):
            return
    delivery.ingest(tx, space, message)


def _task(tx, space: str, event: dict) -> None:
    if event["message"].get("re") or tasks.moved(tx, event["message"]["id"]):
        return
    root = delivery.call(tx, "message", event["message"]["id"])
    row = tx.execute(f"SELECT {tasks.COLUMNS} FROM tasks WHERE board_task = ? AND space = ?",
                     (root["id"], space)).fetchone()
    if row is None:
        if root.get("task") and space != network.SPACE:
            tasks.index_task(tx, space, root)
        return
    if event["type"] not in MOVES:
        tasks.relabel(tx, row, root)
        return
    then, now = event["message"].get("task") or {}, root.get("task") or {}
    if (then.get("state"), then.get("epoch")) != (now.get("state"), now.get("epoch")):
        log_event("board.move_superseded", cursor=event["cursor"], board_task=root["id"])
        return
    tasks.follow_board(tx, row, root, by=delivery.board_actor(tx, space, event["payload"].get("by")))


def _amended(tx, space: str, event: dict) -> None:
    message = event["message"]
    if delivery.board_actor(tx, space, event["payload"].get("by")).kind in chart.FOLLOWED:
        delivery.amend(tx, space, message)


HANDLERS = {"message.posted": _posted, "message.edited": _amended, "message.deleted": _amended,
            **{kind: _task for kind in TASK_EVENTS}}


def follow_cursor(tx) -> Optional[str]:
    row = tx.execute("SELECT cursor FROM board_follow WHERE id = 1").fetchone()
    return row["cursor"] if row else None


def _park(tx, event: dict, exc: Exception) -> None:
    message = event.get("message") or {}
    error = f"{type(exc).__name__}: {exc}"[:500]
    tx.execute("INSERT OR REPLACE INTO board_parked(cursor, type, board_message, channel, error, parked_ms) "
               "VALUES (?, ?, ?, ?, ?, ?)", (event["cursor"], event["type"], message.get("id"), message.get("channel"),
                                             error, now_ms()))
    log_event("board.event_parked", cursor=event["cursor"], type=event["type"], board_message=message.get("id"),
              error=error)


def dispatch(tx, event: dict) -> None:
    handler = HANDLERS.get(event.get("type"))
    if handler is None or not event.get("message"):
        return
    space = registry.space_of_channel(tx, event["message"].get("channel") or "")
    if space is None:
        log_event("board.event_skipped", cursor=event["cursor"], type=event["type"], why="a channel no repository holds")
        return
    pending = set(tx.board_pending)
    tx.execute("SAVEPOINT board_event")
    try:
        handler(tx, space, event)
    except Exception as exc:
        if isinstance(exc, PastorError) and exc.code == "board_unavailable":
            raise
        tx.execute("ROLLBACK TO board_event")
        for board_id in set(tx.board_pending) - pending:
            del tx.board_pending[board_id]
        _park(tx, event, exc)
    tx.execute("RELEASE board_event")


def drain(tx, page: Optional[Tuple[str, list, str]] = None) -> int:
    tx.draining, after, taken = True, follow_cursor(tx), 0
    try:
        while after is not None:
            events, cursor = page[1:] if page and page[0] == after else delivery.call(tx, "events", after=after)
            page = None
            for event in events:
                tx.execute("UPDATE board_follow SET cursor = ? WHERE id = 1", (event["cursor"],))
                dispatch(tx, event)
                taken += 1
            if cursor != after:
                tx.execute("UPDATE board_follow SET cursor = ? WHERE id = 1", (cursor,))
            if not tx.board_pending or not events or cursor == after:
                break
            after = cursor
        for board_id in list(tx.board_pending):
            delivery.store_pending(tx, board_id)
    finally:
        tx.draining = False
    return taken


def _backfill(db) -> None:
    with transaction(db, write=False) as tx:
        waiting = tx.execute("SELECT space, channel FROM channels WHERE backfilled_ms IS NULL "
                             "ORDER BY bound_ms, space").fetchall()
    for space, channel in waiting:
        after, found = None, 0
        while True:
            roots, after = db.board.tasks(channel, state="all", after=after)
            for root in roots:
                with transaction(db) as tx:
                    tasks.index_task(tx, space, root)
            found += len(roots)
            if not after:
                break
        with transaction(db) as tx:
            tx.execute("UPDATE channels SET backfilled_ms = ? WHERE space = ?", (now_ms(), space))
        log_event("board.backfilled", space=space, tasks=found)


def follow_step(db, wait_s: float = 0.0) -> int:
    linked = db.board
    with transaction(db, write=False) as tx:
        after = follow_cursor(tx)
    if after is None:
        linked.ensure_channel(network.SPACE)
        head = linked.head()
        with transaction(db) as tx:
            if follow_cursor(tx) is None:
                tx.execute("INSERT INTO board_follow(id, cursor) VALUES (1, ?)", (head,))
        log_event("board.follow_started", cursor=head)
        return 0
    _backfill(db)
    events, cursor = linked.events(after=after, wait=wait_s)
    if not events and cursor == after:
        return 0
    with transaction(db) as tx:
        return drain(tx, page=(after, events, cursor))


def follow(db, stop: threading.Event, wait_s: float = 5.0) -> None:
    with transaction(db) as tx:
        registry.bind_known(tx)
    while not stop.is_set():
        try:
            follow_step(db, wait_s)
        except (boardlink.BoardError, PastorError, OSError) as exc:
            log_event("board.follow_backing_off", error=repr(exc))
            stop.wait(1.0)
        except Exception as exc:
            log_event("board.follow_failed", error=repr(exc), trace=traceback.format_exc())
            stop.wait(1.0)


def _task_id(ctx) -> str:
    return ctx.query["id"]


def _task_space(tx, ctx, body) -> network.Located:
    row = tx.execute("SELECT space FROM tasks WHERE id = ?", (_task_id(ctx),)).fetchone()
    return network.located(row["space"] if row else None, tasks.no_task(_task_id(ctx)))


def _new_task_space(tx, ctx, body: dict) -> str:
    return registry.normalize_space(body["space"]) if body.get("space") else ctx.caller.space or network.SPACE


def parked(tx, caller) -> dict:
    rows = tx.execute("SELECT cursor, type, board_message, channel, error, parked_ms FROM board_parked "
                      "ORDER BY parked_ms, cursor").fetchall()
    shown = []
    for row in rows:
        space = registry.space_of_channel(tx, row["channel"] or "")
        if space is not None and network.refusal(tx, space, [caller.owner]) is None:
            shown.append({"cursor": row["cursor"], "type": row["type"], "board_message": row["board_message"],
                          "space": space, "error": row["error"], "parked_ms": row["parked_ms"]})
    return {"parked": shown}


def follow_task(db, task: str) -> None:
    try:
        with transaction(db) as tx:
            if follow_cursor(tx) is not None:
                drain(tx)
                return
            row = tx.execute(f"SELECT {tasks.COLUMNS} FROM tasks WHERE id = ?", (task,)).fetchone()
            if row is not None:
                tasks.follow_board(tx, row, delivery.call(tx, "message", row["board_task"]))
    except PastorError as exc:
        log_event("task.follow_failed", task=task, error=exc.code)


BOARD_SAYS_IT_CHANGED = ("claim_lost", "task_claimed", "board_refused")


def _in_transaction(fn, landed=None):
    def handler(ctx, body: Optional[dict] = None):
        try:
            with transaction(ctx.db) as tx:
                return fn(tx, ctx, body)
        except PastorError as exc:
            if exc.code not in BOARD_SAYS_IT_CHANGED or not ctx.query.get("id"):
                raise
            follow_task(ctx.db, ctx.query["id"])
            if landed is not None:
                with transaction(ctx.db) as tx:
                    result = landed(tx, ctx, body)
                if result is not None:
                    return result
            raise
    return handler


ROUTES = [
    {"method": "POST", "path": "/v1/tasks", "scope": _new_task_space, "roles": ("agent", "hosted", "owner"),
     "schema": "task_create@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.create(tx, ctx.caller, body["text"], ctx.repo, body.get("id")))},
    {"method": "GET", "path": "/v1/tasks/{id}", "scope": _task_space, "roles": ("owner", "agent", "hosted", "frontend"),
     "handler": _in_transaction(lambda tx, ctx, body: tasks.show(tx, ctx.caller, _task_id(ctx)))},
    {"method": "GET", "path": "/v1/tasks/{id}/records", "scope": _task_space,
     "roles": ("owner", "agent", "hosted", "frontend"),
     "handler": _in_transaction(lambda tx, ctx, body: {"records": tasks.records(
         tx, tasks.readable(tx, ctx.caller, _task_id(ctx))["id"])})},
    {"method": "POST", "path": "/v1/tasks/{id}/claim", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_take@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.claim(tx, ctx.caller, _task_id(ctx)))},
    {"method": "POST", "path": "/v1/tasks/{id}/renew", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_renew@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.renew(tx, ctx.caller, _task_id(ctx), body["claim"]))},
    {"method": "POST", "path": "/v1/tasks/{id}/snapshot", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_snapshot@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.snapshot(tx, ctx.caller, _task_id(ctx), body["claim"],
                                                           body.get("snapshot")))},
    {"method": "POST", "path": "/v1/tasks/{id}/records", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_records@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.post_record(tx, ctx.caller, _task_id(ctx), body["claim"],
                                                              body.get("record"), body.get("result")),
                                landed=lambda tx, ctx, body: tasks.landed_record(tx, ctx.caller, _task_id(ctx),
                                                                                 body["claim"], body.get("record")))},
    {"method": "POST", "path": "/v1/tasks/{id}/resume", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_take@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.resume(tx, ctx.caller, _task_id(ctx)))},
    {"method": "POST", "path": "/v1/tasks/{id}/ask", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_ask@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.ask(tx, ctx.caller, _task_id(ctx), body["claim"], body["question"]),
                                landed=lambda tx, ctx, body: tasks.landed_question(tx, ctx.caller, _task_id(ctx),
                                                                                   body["question"]))},
    {"method": "POST", "path": "/v1/tasks/{id}/answer", "scope": _task_space,
     "roles": ("owner", "frontend"), "schema": "task_answer@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.answer(tx, ctx.caller, _task_id(ctx), body["text"]))},
    *suggestions.ROUTES,
    {"method": "GET", "path": "/v1/board/parked", "scope": network.SPACE, "roles": ("owner", "frontend"),
     "handler": _in_transaction(lambda tx, ctx, body: parked(tx, ctx.caller))},
]


delivery.on_post(drain)
