from typing import Optional

from contract.platform import PastorError, log_event, now_ms
from hub import board
from hub.db import transaction

RULES = (
    ("state IN ('working', 'checkin') AND lease_until_ms <= ?", board.lapse),
    ("state = 'working' AND slice_ends_ms <= ?", board.end_slice),
    ("state = 'paused' AND park_deadline_ms <= ?", board.park),
)


def watch_tick(db, now: Optional[int] = None) -> None:
    now = now_ms() if now is None else now
    for where, act in RULES:
        with transaction(db, write=False) as tx:
            due = [row["id"] for row in board.due(tx, where, (now,))]
        for task in due:
            try:
                with transaction(db) as tx:
                    row = board.due(tx, "id = ? AND " + where, (task, now))
                    if row:
                        act(tx, row[0])
            except PastorError as exc:
                log_event("watcher.act_failed", task=task, act=act.__name__, error=exc.code)
    with transaction(db, write=False) as tx:
        held = [row["id"] for row in board.due(tx, "board_token IS NOT NULL AND board_until_ms <= ?",
                                                (now + board.RENEW_BEFORE_MS,))]
    for task in held:
        try:
            with transaction(db) as tx:
                row = board.due(tx, "id = ? AND board_token IS NOT NULL", (task,))
                if row:
                    board.keep_board_claim(tx, row[0], now)
        except PastorError as exc:
            log_event("watcher.board_renew_failed", task=task, error=exc.code)
