import threading
import traceback
from typing import Optional

import boardlink
from contract.platform import PastorError, log_event
from hub import delivery, network, registry
from hub.board import tasks
from hub.board.tasks import (RENEW_BEFORE_MS, claim, create, due, end_slice, held_by, keep_board_claim, lapse, park,
                             post_record, records, renew, resume, show)
from hub.db import transaction

NETWORK_CHANNEL = network.channel_of(network.SPACE)
HANDLERS = {"message.posted": delivery.ingest, "task.created": tasks.index_board_task}


def dispatch(tx, event: dict) -> None:
    handler = HANDLERS.get(event.get("type"))
    if handler is None:
        return
    tx.execute("SAVEPOINT board_event")
    try:
        handler(tx, event)
    except PastorError as exc:
        tx.execute("ROLLBACK TO board_event")
        log_event("board.event_failed", cursor=event.get("cursor"), type=event.get("type"), error=exc.code,
                  message=exc.message)
    tx.execute("RELEASE board_event")


def follow_step(db, wait_s: float = 0.0) -> int:
    linked = db.board
    with transaction(db, write=False) as tx:
        after = delivery.follow_cursor(tx)
    if after is None:
        linked.ensure_channel(NETWORK_CHANNEL)
        head = linked.head()
        with transaction(db) as tx:
            if delivery.follow_cursor(tx) is None:
                tx.execute("INSERT INTO board_follow(id, cursor) VALUES (1, ?)", (head,))
        log_event("board.follow_started", cursor=head)
        return 0
    events, cursor = linked.events(after=after, wait=wait_s)
    with transaction(db) as tx:
        if delivery.follow_cursor(tx) != after:
            return 0
        for event in events:
            dispatch(tx, event)
        tx.execute("UPDATE board_follow SET cursor = ? WHERE id = 1", (cursor,))
    return len(events)


def follow(db, stop: threading.Event, wait_s: float = 5.0) -> None:
    while not stop.is_set():
        try:
            follow_step(db, wait_s)
        except (boardlink.BoardError, PastorError, OSError) as exc:
            log_event("board.follow_backing_off", error=repr(exc))
            stop.wait(1.0)
        except Exception as exc:
            log_event("board.follow_failed", error=repr(exc), trace=traceback.format_exc())
            stop.wait(1.0)


def _task(ctx) -> str:
    return ctx.query["id"]


def _task_space(tx, ctx, body) -> str:
    row = tx.execute("SELECT space FROM tasks WHERE id = ?", (_task(ctx),)).fetchone()
    if row is None:
        raise PastorError("not_found", f"no task {_task(ctx)}", "Use a task id from GET /v1/tasks/{id} or task.ready.")
    return row["space"]


def _new_task_space(tx, ctx, body: dict) -> str:
    return registry.normalize_space(body["space"]) if body.get("space") else ctx.caller.space or network.SPACE


def _in_transaction(fn):
    def handler(ctx, body: Optional[dict] = None):
        with transaction(ctx.db) as tx:
            return fn(tx, ctx, body)
    return handler


ROUTES = [
    {"method": "POST", "path": "/v1/tasks", "scope": _new_task_space, "roles": ("agent", "hosted", "owner"),
     "schema": "task_create@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.create(tx, ctx.caller, body["text"], ctx.repo))},
    {"method": "GET", "path": "/v1/tasks/{id}", "scope": _task_space, "roles": ("owner", "agent", "hosted", "frontend"),
     "handler": _in_transaction(lambda tx, ctx, body: tasks.show(tx, ctx.caller, _task(ctx)))},
    {"method": "GET", "path": "/v1/tasks/{id}/records", "scope": _task_space,
     "roles": ("owner", "agent", "hosted", "frontend"),
     "handler": _in_transaction(lambda tx, ctx, body: {"records": tasks.records(tx, ctx.caller, _task(ctx))})},
    {"method": "POST", "path": "/v1/tasks/{id}/claim", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_take@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.claim(tx, ctx.caller, _task(ctx)))},
    {"method": "POST", "path": "/v1/tasks/{id}/renew", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_renew@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.renew(tx, ctx.caller, _task(ctx), body["claim"]))},
    {"method": "POST", "path": "/v1/tasks/{id}/records", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_records@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.post_record(tx, ctx.caller, _task(ctx), body["claim"],
                                                              body.get("record"), body.get("result")))},
    {"method": "POST", "path": "/v1/tasks/{id}/pause", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_pause@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.pause(tx, ctx.caller, _task(ctx), body))},
    {"method": "POST", "path": "/v1/tasks/{id}/resume", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_take@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.resume(tx, ctx.caller, _task(ctx)))},
    {"method": "POST", "path": "/v1/tasks/{id}/ask", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_ask@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.ask(tx, ctx.caller, _task(ctx), body["claim"], body["question"]))},
    {"method": "POST", "path": "/v1/tasks/{id}/answer", "scope": _task_space,
     "roles": ("owner", "frontend"), "schema": "task_answer@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.answer(tx, ctx.caller, _task(ctx), body["text"]))},
]
