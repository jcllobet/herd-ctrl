from typing import Optional

from contract.platform import PastorError, log_event, now_ms
from hub import board, delivery, intents
from hub.board import tasks
from hub.delivery import asks
from hub.db import transaction
from hub.watcher import handoff

RULES = (
    ("state IN ('working', 'checkin') AND lease_until_ms <= ?", tasks.lapse),
    ("state = 'working' AND slice_ends_ms <= ?", tasks.end_slice),
    ("state = 'paused' AND park_deadline_ms <= ?", tasks.park),
)


USAGE_PAUSES = ("state IN ('paused', 'offered') AND paused_reason IN ('usage_limit', 'rate_limit', 'usage_low') "
                "AND resets_at_ms <= ?")


def watch_tick(db, now: Optional[int] = None) -> None:
    now = now_ms() if now is None else now
    with transaction(db) as tx:
        asks.expire_due(tx, now)
        delivery.watch_wakes(tx, now)
        intents.free_unclaimed(tx, now)
        for row in tasks.due(tx, USAGE_PAUSES, (now,)):
            delivery.wake_to_resume(tx, row)
    handoff.tick(db, now)
    for where, act in RULES:
        with transaction(db, write=False) as tx:
            due = [row["id"] for row in tasks.due(tx, where, (now,))]
        for task in due:
            try:
                with transaction(db) as tx:
                    row = tasks.due(tx, "id = ? AND " + where, (task, now))
                    if row:
                        act(tx, row[0])
            except PastorError as exc:
                log_event("watcher.act_failed", task=task, act=act.__name__, error=exc.code)
    with transaction(db, write=False) as tx:
        held = [row["id"] for row in tasks.due(tx, "board_token IS NOT NULL AND board_until_ms <= ?",
                                                (now + tasks.RENEW_BEFORE_MS,))]
    for task in held:
        try:
            with transaction(db) as tx:
                row = tasks.due(tx, "id = ? AND board_token IS NOT NULL", (task,))
                if row:
                    tasks.keep_board_claim(tx, row[0], now)
        except PastorError as exc:
            log_event("watcher.board_renew_failed", task=task, error=exc.code)
            if exc.code in board.BOARD_SAYS_IT_CHANGED:
                board.follow_task(db, task)
