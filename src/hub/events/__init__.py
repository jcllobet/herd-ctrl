import json
import re
import threading
import time
from typing import Callable, Dict, Iterator, List, Optional

from contract import PastorEvent, parse
from hub.db import transaction
from contract.platform import PastorError, log_event, new_id, now_ms

CURSOR = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")
BATCH = 500
STOP_CHECK_S = 1.0


class _Signal:
    def __init__(self) -> None:
        self.version = 0
        self._changed = threading.Condition()

    def publish(self) -> None:
        with self._changed:
            self.version += 1
            self._changed.notify_all()

    def wait(self, seen: int, timeout: float) -> bool:
        with self._changed:
            return self._changed.wait_for(lambda: self.version != seen, timeout)


_signals: Dict[str, _Signal] = {}
_signals_lock = threading.Lock()


def _signal(db) -> _Signal:
    with _signals_lock:
        return _signals.setdefault(db.path, _Signal())


def append(tx, *, space: str, type: str, actor: str, data: dict, thread: Optional[str] = None) -> PastorEvent:
    last = tx.execute("SELECT max(id) FROM events").fetchone()[0]
    event = {"id": new_id(after=last), "space": space, "at_ms": now_ms(), "type": type, "actor": actor,
             "thread": thread, "data": data}
    try:
        parse("event@1", event)
    except PastorError as exc:
        raise ValueError(f"event does not match event@1: {exc.message}") from None
    tx.execute("INSERT INTO events(id, space, at_ms, type, actor, thread, data) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (event["id"], space, event["at_ms"], type, actor, thread, json.dumps(data, ensure_ascii=False)))
    signal = _signal(tx.database)

    def published() -> None:
        log_event("event.appended", id=event["id"], type=type, space=space)
        signal.publish()

    tx.after_commit.append(published)
    return event


Visible = Callable[[object, List[PastorEvent]], Optional[List[PastorEvent]]]


def _after(tx, space: Optional[str], cursor: str) -> List[PastorEvent]:
    if space is None:
        rows = tx.execute("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?", (cursor, BATCH))
    else:
        rows = tx.execute("SELECT * FROM events WHERE space = ? AND id > ? ORDER BY id LIMIT ?", (space, cursor, BATCH))
    return [{"id": r["id"], "space": r["space"], "at_ms": r["at_ms"], "type": r["type"], "actor": r["actor"],
             "thread": r["thread"], "data": json.loads(r["data"])} for r in rows]


def stream(db, space: Optional[str], after: Optional[str], ping_s: float, stop: threading.Event,
           visible: Visible) -> Iterator[Optional[PastorEvent]]:
    cursor = after if after and CURSOR.match(after) else ""
    signal = _signal(db)
    last_sent = time.monotonic()
    while not stop.is_set():
        seen = signal.version
        with transaction(db, write=False) as tx:
            batch = _after(tx, space, cursor)
            shown = visible(tx, batch)
        if shown is None:
            return
        for event in shown:
            yield event
            last_sent = time.monotonic()
        if batch:
            cursor = batch[-1]["id"]
            continue
        while not stop.is_set():
            remaining = last_sent + ping_s - time.monotonic()
            if remaining <= 0:
                yield None
                last_sent = time.monotonic()
                break
            if signal.wait(seen, min(remaining, STOP_CHECK_S)):
                break
