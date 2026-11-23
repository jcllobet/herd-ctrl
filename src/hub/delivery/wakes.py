import os
from typing import List, Optional

from contract.platform import PastorError, log_event, new_id, now_ms
from hub.events import append

QUEUED, HANDED, CLAIMED, EXPIRED = "queued", "handed", "claimed", "expired"
OPEN = (QUEUED, HANDED)
MESSAGE, RESUME, ASK, HANDOFF = "message", "resume", "ask", "handoff"
RESERVE_MS = 60 * 1000
COLUMNS = ("id, agent, space, thread, reason, message, task, ask, handoff, due_ms, state, deliveries, retry_ms, "
           "deadline_ms, created_ms, claimed_ms")


def redeliver_ms() -> int:
    text = os.environ.get("PASTOR_WAKE_REDELIVER_S", "")
    return int(float(text) * 1000) if text else 15 * 60 * 1000


def view(row) -> dict:
    return {"wake": row["id"], "agent": row["agent"], "space": row["space"], "thread": row["thread"],
            "reason": row["reason"], "message": row["message"], "task": row["task"], "ask": row["ask"],
            "handoff": row["handoff"], "state": row["state"], "deliveries": row["deliveries"],
            "deadline_ms": row["deadline_ms"]}


def _row(tx, wake: str, agent: Optional[str] = None):
    row = tx.execute(f"SELECT {COLUMNS} FROM wakes WHERE id = ?", (wake,)).fetchone()
    if row is None or (agent is not None and row["agent"] != agent):
        raise PastorError("not_found", f"no wake {wake} for {agent}", "Use a wake id from GET /v1/wakes/next or "
                          "a wake.queued event addressed to this agent.")
    return row


def _event(tx, row, type: str, actor: str) -> None:
    append(tx, space=row["space"], type=type, actor=actor, data=view(row), thread=row["thread"])
    log_event(type, wake=row["id"], agent=row["agent"], reason=row["reason"], deliveries=row["deliveries"])


def queue(tx, *, agent: str, space: str, thread: str, reason: str, deadline_ms: int, message: Optional[str] = None,
          task: Optional[str] = None, ask: Optional[str] = None, due_ms: Optional[int] = None,
          handoff: Optional[str] = None) -> Optional[dict]:
    now = now_ms()
    inserted = tx.execute("INSERT OR IGNORE INTO wakes(id, agent, space, thread, reason, message, task, ask, handoff, "
                          "due_ms, state, retry_ms, deadline_ms, created_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                          "?, ?)", (new_id("w_"), agent, space, thread, reason, message, task, ask, handoff, due_ms,
                                    QUEUED, now, deadline_ms, now)).rowcount
    if not inserted:
        return None
    row = tx.execute(f"SELECT {COLUMNS} FROM wakes WHERE rowid = last_insert_rowid()").fetchone()
    _event(tx, row, "wake.queued", "hub")
    return view(row)


def _live(row, now: int) -> bool:
    return row["state"] in OPEN and now < row["deadline_ms"]


def next_for(tx, agent: str) -> Optional[dict]:
    now = now_ms()
    row = tx.execute(f"SELECT {COLUMNS} FROM wakes WHERE agent = ? AND state = ? AND retry_ms <= ? AND deadline_ms > ? "
                     "ORDER BY created_ms, id LIMIT 1", (agent, QUEUED, now, now)).fetchone()
    if row is None:
        return None
    tx.execute("UPDATE wakes SET retry_ms = ? WHERE id = ?", (now + RESERVE_MS, row["id"]))
    return view(row)


def ack(tx, caller, wake: str) -> dict:
    row = _row(tx, wake, caller.agent)
    now = now_ms()
    if not _live(row, now):
        raise PastorError("invalid_state", f"wake {wake} is {row['state'] if row['state'] not in OPEN else EXPIRED}",
                          "Drop it: it was claimed, or it passed its deadline and its owner was told.")
    tx.execute("UPDATE wakes SET state = ?, deliveries = deliveries + 1, retry_ms = ? WHERE id = ?",
               (HANDED, now + redeliver_ms(), wake))
    row = _row(tx, wake)
    _event(tx, row, "wake.handed", caller.agent)
    return view(row)


def claim(tx, caller, wake: str) -> Optional[dict]:
    row = _row(tx, wake, caller.agent)
    now = now_ms()
    if row["state"] == EXPIRED or (row["state"] in OPEN and now >= row["deadline_ms"]):
        log_event("wake.claim_refused", wake=wake, agent=caller.agent, why="expired")
        return None
    won = tx.execute("UPDATE wakes SET state = ?, claimed_ms = ? WHERE id = ? AND state IN (?, ?) AND deadline_ms > ?",
                     (CLAIMED, now, wake, *OPEN, now)).rowcount
    if not won:
        raise PastorError("claim_lost", f"wake {wake} is already claimed", "Another turn took this wake; start nothing.")
    row = _row(tx, wake)
    _event(tx, row, "wake.claimed", caller.agent)
    return view(row)


def delivered(tx, message: str, agent: str) -> None:
    now = now_ms()
    row = tx.execute(f"SELECT {COLUMNS} FROM wakes WHERE message = ? AND agent = ? AND state IN (?, ?) "
                     "AND deadline_ms > ?", (message, agent, *OPEN, now)).fetchone()
    if row is not None:
        tx.execute("UPDATE wakes SET state = ?, claimed_ms = ? WHERE id = ?", (CLAIMED, now, row["id"]))
        _event(tx, _row(tx, row["id"]), "wake.claimed", agent)


def requeue_due(tx, now: int) -> None:
    rows = tx.execute(f"SELECT {COLUMNS} FROM wakes WHERE state = ? AND retry_ms <= ? AND deadline_ms > ?",
                      (HANDED, now, now)).fetchall()
    if rows:
        log_event("watch.scan", handed=len(rows))
    for row in rows:
        tx.execute("UPDATE wakes SET state = ?, retry_ms = ? WHERE id = ? AND state = ?", (QUEUED, now, row["id"], HANDED))
        _event(tx, _row(tx, row["id"]), "wake.queued", "hub")


def expire_due(tx, now: int) -> List[dict]:
    rows = tx.execute(f"SELECT {COLUMNS} FROM wakes WHERE state IN (?, ?) AND deadline_ms <= ?", (*OPEN, now)).fetchall()
    ended = []
    for row in rows:
        tx.execute("UPDATE wakes SET state = ? WHERE id = ? AND state IN (?, ?)", (EXPIRED, row["id"], *OPEN))
        after = _row(tx, row["id"])
        _event(tx, after, "wake.expired", "hub")
        log_event("watch.expired", wake=after["id"], agent=after["agent"], deliveries=after["deliveries"])
        ended.append(view(after))
    return ended


def end_handoff(tx, handoff: str, claimed: bool) -> None:
    now = now_ms()
    row = tx.execute(f"SELECT {COLUMNS} FROM wakes WHERE handoff = ? AND state IN (?, ?)", (handoff, *OPEN)).fetchone()
    if row is None:
        return
    if claimed:
        tx.execute("UPDATE wakes SET state = ?, claimed_ms = ? WHERE id = ?", (CLAIMED, now, row["id"]))
    else:
        tx.execute("UPDATE wakes SET state = ? WHERE id = ?", (EXPIRED, row["id"]))
    _event(tx, _row(tx, row["id"]), "wake.claimed" if claimed else "wake.expired", "hub")
