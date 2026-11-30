from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

from . import rules
from .access import Access, authorize
from .board import Board, Caller, parse_ref
from .errors import BoardError, forbidden, invalid, message_not_found
from .log import now_iso
from .views import actor_view

MIN_EVERY_MS = 60_000
MAX_AHEAD_MS = 366 * 86_400_000
DURATION = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h|d)$")
UNIT_MS = {"s": 1000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}
SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel TEXT NOT NULL, re INTEGER, text TEXT NOT NULL, labels TEXT NOT NULL, no_sync INTEGER NOT NULL,
  attachments TEXT NOT NULL, first INTEGER NOT NULL, every INTEGER, until INTEGER, times INTEGER,
  creator TEXT NOT NULL, created_at TEXT NOT NULL,
  sent INTEGER NOT NULL DEFAULT 0, next INTEGER, last INTEGER, canceled TEXT
);
CREATE INDEX IF NOT EXISTS schedules_next ON schedules(next) WHERE next IS NOT NULL;
"""


def ms(value: str, what: str) -> int:
    found = DURATION.match(value) if isinstance(value, str) else None
    if not found:
        raise invalid("durations look like 30s, 30m, 12h, or 1d")
    return int(float(found.group(1)) * UNIT_MS[found.group(2)])


def instant(value: Any, what: str) -> int:
    if not isinstance(value, str):
        raise invalid(f"{what} is an ISO time with an offset")
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise invalid(f"{what} is an ISO time with an offset") from None
    if moment.tzinfo is None:
        raise invalid(f"{what} is an ISO time with an offset")
    return int(moment.timestamp() * 1000)


def iso(at: Optional[int]) -> Optional[str]:
    if at is None:
        return None
    return datetime.fromtimestamp(at / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def next_send(row: dict, n: int, at: int, now: int) -> Optional[int]:
    """The send after one due at `at`: the next slot after now, so missed slots are skipped, not replayed."""
    if row["every"] is None or row["times"] is not None and n + 1 >= row["times"]:
        return None
    nxt = at + row["every"] * max(1, (now - at) // row["every"] + 1)
    return None if row["until"] is not None and nxt > row["until"] else nxt


class Schedules:
    """Messages posted later as their creator: once, or on a repeat until a stop."""

    def __init__(self, board: Board):
        self.board = board
        board.log.db.executescript(SCHEMA)
        board.pending_schedules = self.pending_in
        self.wake = threading.Event()
        self.thread = threading.Thread(target=self.loop, name="board-schedules", daemon=True)
        self.thread.start()

    def view(self, row: dict) -> dict:
        creator = json.loads(row["creator"])
        actor = self.board.log.actor(creator["actor"]) or {}
        canceled = json.loads(row["canceled"]) if row["canceled"] else None
        author = actor_view(actor) or {"kind": "person", "handle": creator["principal"], "name": creator["principal"], "avatar": None}
        author.pop("verified", None)
        return {"id": f"s{row['id']}", "channel": row["channel"], "re": None if row["re"] is None else str(row["re"]),
                "text": row["text"], "labels": json.loads(row["labels"]), "noSync": bool(row["no_sync"]),
                "attachments": json.loads(row["attachments"]), "first": iso(row["first"]), "every": row["every"],
                "until": iso(row["until"]), "times": row["times"], "sent": row["sent"], "next": iso(row["next"]),
                "last": None if row["last"] is None else str(row["last"]),
                "state": "canceled" if canceled else "done" if row["next"] is None else "pending",
                "canceled": canceled, "by": {"actor": creator["actor"], "principal": creator["principal"],
                                             "profile": creator["profile"]},
                "author": author, "createdAt": row["created_at"]}

    def row(self, ref: str) -> dict:
        found = re.match(r"^s([1-9][0-9]{0,17})$", ref)
        row = self.board.log.db.execute("SELECT * FROM schedules WHERE id=?", (int(found.group(1)),)).fetchone() if found else None
        if row is None:
            raise BoardError(404, "schedule_not_found", f"no schedule {ref}")
        return dict(row)

    def create(self, caller: Caller, body: Any) -> dict:
        body = rules.strict(body, {"channel", "re", "text", "labels", "noSync", "attachments", "in", "at", "every", "until",
                                   "for", "times"})
        text = body.get("text", "")
        if not isinstance(text, str) or not text.strip() and not body.get("attachments"):
            raise invalid("message text is empty")
        rules.text(text, allow_empty=True)
        if (body.get("channel") is None) == (body.get("re") is None):
            raise invalid("a schedule needs `channel` for a new thread, or `re` for a reply")
        if body.get("in") is None and body.get("at") is None and body.get("every") is None:
            raise invalid("say when: `in`, `at`, or `every`")
        if body.get("in") is not None and body.get("at") is not None:
            raise invalid("`in` and `at` contradict each other")
        stops = [k for k in ("until", "for", "times") if body.get(k) is not None]
        if len(stops) > 1:
            raise invalid("pick one stop: `until`, `for`, or `times`")
        if stops and body.get("every") is None:
            raise invalid("`until`, `for`, and `times` stop a repeat: add `every`")
        labels = rules.labels(body.get("labels"))
        self.board.check_labels(labels)
        now = int(time.time() * 1000)
        every = ms(body["every"], "every") if body.get("every") is not None else None
        if every is not None and every < MIN_EVERY_MS:
            raise invalid("every: a repeat is at least 1m")
        first = (now + ms(body["in"], "in") if body.get("in") is not None
                 else instant(body["at"], "at") if body.get("at") is not None else now + every)
        until = instant(body["until"], "until") if body.get("until") is not None else None
        if body.get("for") is not None:
            until = first + ms(body["for"], "for")
        times = body.get("times")
        if times is not None and (isinstance(times, bool) or not isinstance(times, int) or times < 1):
            raise invalid("times is a positive whole number")
        if first > now + MAX_AHEAD_MS or until is not None and until > now + MAX_AHEAD_MS:
            raise invalid("a schedule reaches at most 366 days ahead")
        re_id = None
        if body.get("re") is not None:
            target = self.board.readable_message(caller, rules.ref(body["re"], "re"))
            root = self.board.log.message(target["re"]) if target["re"] is not None else target
            channel, re_id = root["channel"], root["id"]
        else:
            channel = rules.channel_path(body["channel"])
        authorize(caller.access, "post", channel)
        if labels:
            authorize(caller.access, "label", channel)
        files = self.board.files(caller, body.get("attachments"))
        creator = {"actor": caller.actor, "principal": caller.principal, "profile": caller.profile,
                   "kind": caller.kind, "handle": caller.handle, "name": caller.name, "avatar": caller.avatar,
                   "profile_avatar": caller.profile_avatar, "can": caller.access.summary()}
        def run():
            self.board.seen(caller)
            cur = self.board.log.db.execute(
                "INSERT INTO schedules(channel, re, text, labels, no_sync, attachments, first, every, until, times, creator, "
                "created_at, next) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (channel, re_id, text, json.dumps(labels), int(bool(body.get("noSync"))), json.dumps(files), first, every,
                 until, times, json.dumps(creator), now_iso(), first))
            return dict(self.board.log.db.execute("SELECT * FROM schedules WHERE id=?", (cur.lastrowid,)).fetchone())

        row = self.board.write(run)
        self.wake.set()
        return {"schedule": self.view(row)}

    def visible(self, caller: Caller, row: dict) -> bool:
        return caller.access.readable(row["channel"])

    def listing(self, caller: Caller, query: dict) -> dict:
        sql, args = "SELECT * FROM schedules", []
        where = []
        if not query.get("all"):
            where.append("next IS NOT NULL")
        if query.get("channel"):
            channel = query["channel"]
            if channel.endswith("/"):
                where.append("(channel=? OR substr(channel, 1, ?)=?)")
                args += [channel[:-1], len(channel), channel]
            else:
                where.append("channel=?")
                args.append(channel)
        if query.get("re"):
            target = self.board.readable_message(caller, query["re"])
            where.append("re=?")
            args.append(target["re"] if target["re"] is not None else target["id"])
        if where:
            sql += " WHERE " + " AND ".join(where)
        rows = [dict(r) for r in self.board.log.db.execute(sql + " ORDER BY id", args)]
        if query.get("by"):
            who = self.board.who(query["by"])
            rows = [r for r in rows if json.loads(r["creator"])["actor"] in who or json.loads(r["creator"])["principal"] in who]
        return {"schedules": [self.view(r) for r in rows if self.visible(caller, r)]}

    def pending_in(self, root: int) -> list:
        rows = self.board.log.db.execute("SELECT * FROM schedules WHERE re=? AND next IS NOT NULL ORDER BY id", (root,))
        return [self.view(dict(r)) for r in rows]

    def cancel(self, caller: Caller, ref: str) -> dict:
        row = self.row(ref)
        if not caller.access.readable(row["channel"]):
            raise BoardError(404, "schedule_not_found", f"no schedule {ref}")
        creator = json.loads(row["creator"])
        mine = creator["actor"] == caller.actor if caller.profile else creator["principal"] == caller.principal
        if not (mine and caller.access.can("post", row["channel"]) or caller.access.can("manage", row["channel"])):
            raise forbidden("only its creator, or manage in its channel, cancels a schedule")
        with self.board.log.lock:
            if row["next"] is not None:
                canceled = {"by": caller.author(), "reason": "canceled"}
                self.board.log.db.execute("UPDATE schedules SET next=NULL, canceled=? WHERE id=?", (json.dumps(canceled), row["id"]))
        return {"schedule": self.view(self.row(ref))}

    def loop(self) -> None:
        while True:
            self.wake.clear()
            now = int(time.time() * 1000)
            row = self.board.log.db.execute("SELECT MIN(next) FROM schedules WHERE next IS NOT NULL").fetchone()
            soonest = row[0]
            if soonest is not None and soonest <= now:
                self.fire_due(now)
                continue
            self.wake.wait(min(30.0, (soonest - now) / 1000) if soonest is not None else 30.0)

    def fire_due(self, now: int) -> None:
        rows = [dict(r) for r in self.board.log.db.execute(
            "SELECT * FROM schedules WHERE next IS NOT NULL AND next<=? ORDER BY next, id", (now,))]
        for row in rows:
            try:
                self.send(row, now)
            except Exception as error:
                print(f"schedule s{row['id']} send failed: {type(error).__name__}: {error}", flush=True)
                with self.board.log.lock:
                    self.board.log.db.execute("UPDATE schedules SET next=? WHERE id=?", (now + 60_000, row["id"]))

    def send(self, row: dict, now: int) -> None:
        creator = json.loads(row["creator"])
        caller = Caller(creator["principal"], creator["kind"], creator["handle"], creator["name"],
                        Access.of(creator["can"]), creator["avatar"], creator["profile"], creator["profile_avatar"])
        n = row["sent"]

        def run():
            fresh = dict(self.board.log.db.execute("SELECT * FROM schedules WHERE id=?", (row["id"],)).fetchone())
            if fresh["next"] is None or fresh["sent"] != n:
                return
            stop = None
            if fresh["re"] is not None:
                root = self.board.log.message(fresh["re"])
                if root is None or root["deleted"]:
                    stop = "thread_deleted"
            if stop is None and not caller.access.can("post", fresh["channel"]):
                stop = "revoked"
            if stop is not None:
                canceled = {"by": {"actor": "board:schedule", "principal": "board:schedule", "profile": None}, "reason": stop}
                self.board.log.db.execute("UPDATE schedules SET next=NULL, canceled=? WHERE id=?", (json.dumps(canceled), fresh["id"]))
                return
            thread = root["thread"] if fresh["re"] is not None else f"schedule:s{fresh['id']}:{n}"
            message = self.board.new_message(caller, fresh["channel"], fresh["text"], json.loads(fresh["labels"]),
                                             bool(fresh["no_sync"]), thread, fresh["re"], None,
                                             json.loads(fresh["attachments"]), schedule={"id": fresh["id"], "n": n})
            nxt = next_send(fresh, n, fresh["next"], now)
            self.board.log.db.execute("UPDATE schedules SET sent=sent+1, last=?, next=? WHERE id=?",
                                      (message["id"], nxt, fresh["id"]))

        self.board.write(run)
