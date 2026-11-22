import threading
import traceback
from typing import Optional, Tuple

import boardlink
from contract.platform import PastorError, log_event, now_ms
from hub import delivery, network, registry
from hub.board import tasks
from hub.board.tasks import (RENEW_BEFORE_MS, claim, create, due, end_slice, held_by, keep_board_claim, lapse, park,
                             post_record, records, renew, resume, show)
from hub.db import transaction

NETWORK_CHANNEL = network.channel_of(network.SPACE)
def _posted(tx, event: dict) -> None:
    message = event["message"]
    root = message.get("re") or message["id"]
    if (message["id"] not in tx.board_pending and delivery.by_board_root(tx, root) is None
            and delivery.space_of(tx, message.get("channel", "")) not in (None, network.SPACE)):
        tasks.index_board_task(tx, {"message": delivery.call(tx, "message", root)})
    delivery.ingest(tx, event)


HANDLERS = {"message.posted": _posted, "task.created": tasks.index_board_task}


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
    if handler is None:
        return
    tx.execute("SAVEPOINT board_event")
    try:
        handler(tx, event)
    except Exception as exc:
        if isinstance(exc, PastorError) and exc.code == "board_unavailable":
            raise
        tx.execute("ROLLBACK TO board_event")
        _park(tx, event, exc)
    tx.execute("RELEASE board_event")


def drain(tx, until: Optional[str] = None, page: Optional[Tuple[str, list, str]] = None) -> int:
    after, taken = follow_cursor(tx), 0
    while after is not None and (until is None or until in tx.board_pending):
        events, cursor = page[1:] if page and page[0] == after else delivery.call(tx, "events", after=after)
        page = None
        for event in events:
            tx.execute("UPDATE board_follow SET cursor = ? WHERE id = 1", (event["cursor"],))
            dispatch(tx, event)
            taken += 1
            if follow_cursor(tx) != event["cursor"] or (until is not None and until not in tx.board_pending):
                break
        else:
            if cursor != after:
                tx.execute("UPDATE board_follow SET cursor = ? WHERE id = 1", (cursor,))
            if until is None or not events or cursor == after:
                return taken
        after = follow_cursor(tx)
    return taken


def follow_step(db, wait_s: float = 0.0) -> int:
    linked = db.board
    with transaction(db, write=False) as tx:
        after = follow_cursor(tx)
    if after is None:
        linked.ensure_channel(NETWORK_CHANNEL)
        head = linked.head()
        with transaction(db) as tx:
            if follow_cursor(tx) is None:
                tx.execute("INSERT INTO board_follow(id, cursor) VALUES (1, ?)", (head,))
        log_event("board.follow_started", cursor=head)
        return 0
    events, cursor = linked.events(after=after, wait=wait_s)
    if not events and cursor == after:
        return 0
    with transaction(db) as tx:
        return drain(tx, page=(after, events, cursor))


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


def _task_space(tx, ctx, body) -> network.Located:
    row = tx.execute("SELECT space FROM tasks WHERE id = ?", (_task(ctx),)).fetchone()
    return network.located(row["space"] if row else None, tasks.no_task(_task(ctx)))


def _new_task_space(tx, ctx, body: dict) -> str:
    return registry.normalize_space(body["space"]) if body.get("space") else ctx.caller.space or network.SPACE


def parked(tx, caller) -> dict:
    rows = tx.execute("SELECT cursor, type, board_message, channel, error, parked_ms FROM board_parked "
                      "ORDER BY parked_ms, cursor").fetchall()
    shown = []
    for row in rows:
        space = delivery.space_of(tx, row["channel"] or "")
        if space is not None and network.refusal(tx, [caller.owner], space) is None:
            shown.append({"cursor": row["cursor"], "type": row["type"], "board_message": row["board_message"],
                          "space": space, "error": row["error"], "parked_ms": row["parked_ms"]})
    return {"parked": shown}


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
     "handler": _in_transaction(lambda tx, ctx, body: tasks.show(tx, _task(ctx)))},
    {"method": "GET", "path": "/v1/tasks/{id}/records", "scope": _task_space,
     "roles": ("owner", "agent", "hosted", "frontend"),
     "handler": _in_transaction(lambda tx, ctx, body: {"records": tasks.records(tx, _task(ctx))})},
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
    {"method": "POST", "path": "/v1/tasks/{id}/resume", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_take@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.resume(tx, ctx.caller, _task(ctx)))},
    {"method": "POST", "path": "/v1/tasks/{id}/ask", "scope": _task_space,
     "roles": ("agent", "hosted"), "schema": "task_ask@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.ask(tx, ctx.caller, _task(ctx), body["claim"], body["question"]))},
    {"method": "POST", "path": "/v1/tasks/{id}/answer", "scope": _task_space,
     "roles": ("owner", "frontend"), "schema": "task_answer@1",
     "handler": _in_transaction(lambda tx, ctx, body: tasks.answer(tx, ctx.caller, _task(ctx), body["text"]))},
    {"method": "GET", "path": "/v1/board/parked", "scope": network.SPACE, "roles": ("owner", "frontend"),
     "handler": _in_transaction(lambda tx, ctx, body: parked(tx, ctx.caller))},
]


delivery.on_post(drain)
