from __future__ import annotations

import hashlib
import json
import re
import secrets
import shlex
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from . import rules
from .access import Access
from .board import Board, Caller
from .errors import BoardError, forbidden, invalid
from .oidc import private_host
from .views import event_view

WATCHERS_MAX = 64
LEASE_S = 300
TRIES_MAX = 5
WAKE_TIMEOUT_S = 5
WATCHER_ID = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,31}$")
PATH_RE = re.compile(r"^/[^?#]*$")
VERCEL_PROJECT = re.compile(r"^vercel:project:([^:]+):(.+)$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS registrations (owner TEXT PRIMARY KEY, doc TEXT NOT NULL, since INTEGER NOT NULL,
                                          position INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS matches (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, watcher TEXT NOT NULL, thread TEXT NOT NULL, event INTEGER NOT NULL,
  state TEXT NOT NULL, lease TEXT, lease_until REAL, attempt INTEGER NOT NULL DEFAULT 0, not_before REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS matches_queue ON matches(owner, state, watcher, thread, event);
"""
NARROWED = "this token is narrowed with x-board-can: registering and running watchers is its project's job"


def parse_tail(tail: str) -> dict:
    """`support --label status=open --mentions me`: a channel or pattern, then the filters `vb tail` takes."""
    try:
        words = shlex.split(tail)
    except ValueError:
        raise invalid(f"tail {tail!r} doesn't parse") from None
    filters: Dict[str, Any] = {}
    labels: List[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        if word.startswith("--"):
            name = word[2:]
            if name == "all":
                filters["all"] = True
                at += 1
                continue
            if at + 1 >= len(words) or name not in ("label", "by", "mentions", "re", "from", "text", "channel"):
                raise invalid(f"tail {tail!r}: unknown or empty option {word}")
            if name == "label":
                labels.append(words[at + 1])
            else:
                filters[name] = words[at + 1]
            at += 2
        else:
            if "channel" in filters:
                raise invalid(f"tail {tail!r} names more than one channel")
            filters["channel"] = word
            at += 1
    if labels:
        filters["label"] = rules.label_filters(labels)
    return filters


class Watchers:
    """Registered watchers: each registrant's tails, matched against the log, queued per watcher and thread,
    with optional HTTPS push wake-ups (`POST <url>/wake`) and `wake_by_path` support."""

    def __init__(self, board: Board, wake_by_path: bool = True, allow_local_wake: bool = False):
        self.board = board
        self.wake_by_path = wake_by_path
        self.allow_local_wake = allow_local_wake
        board.log.db.executescript(SCHEMA)
        self.lock = threading.Lock()
        self.last_woken: Dict[str, float] = {}
        threading.Thread(target=self.wake_loop, name="watcher-wake", daemon=True).start()

    def narrowed(self, caller: Caller) -> None:
        if caller.extra.get("narrowed"):
            raise forbidden(NARROWED)

    def view(self, owner: str, doc: dict) -> dict:
        out: Dict[str, Any] = {"owner": owner, "url": doc.get("url"), "watch": doc["watch"],
                               "sync": doc["sync"], "hash": doc["hash"]}
        if doc.get("path"):
            out["url"] = None
            out["path"] = doc["path"]
            if doc.get("branch"):
                out["branch"] = doc["branch"]
        return out

    def listing(self, caller: Caller) -> dict:
        rows = self.board.log.db.execute("SELECT owner, doc FROM registrations ORDER BY owner").fetchall()
        everyone = caller.access.everywhere("manage")
        return {"watchers": [self.view(r[0], json.loads(r[1])) for r in rows if everyone or r[0] == caller.principal]}

    def register(self, caller: Caller, body: Any) -> dict:
        self.narrowed(caller)
        body = rules.strict(body, {"watch", "sync", "url", "path", "branch"})
        raw_url, raw_path, raw_branch = body.get("url"), body.get("path"), body.get("branch")
        if raw_url is not None and raw_path is not None:
            raise invalid("register a url or a path, not both")
        if raw_branch is not None and raw_path is None:
            raise invalid("a branch goes with a path")
        wake_url: Optional[str] = None
        wake_path: Optional[str] = None
        wake_branch: Optional[str] = None
        if raw_path is not None:
            if not self.wake_by_path:
                raise BoardError(501, "no_wake_by_path", "this board wakes nothing: register no path, and pull your matches")
            if not isinstance(raw_path, str) or len(raw_path) > 300 or not PATH_RE.match(raw_path):
                raise invalid("a path starts with / and has no query or fragment")
            if not VERCEL_PROJECT.match(caller.principal):
                raise BoardError(403, "not_a_project", "registering a wake path requires a Vercel project token")
            wake_path = re.sub(r"(.)/+$", r"\1", raw_path)
            if raw_branch is not None:
                if not isinstance(raw_branch, str) or not 1 <= len(raw_branch) <= 255:
                    raise invalid("branch is 1 to 255 characters")
                wake_branch = raw_branch
        if raw_url is not None:
            if not isinstance(raw_url, str) or len(raw_url) > 500:
                raise invalid("url is an https URL up to 500 characters")
            parsed = urllib.parse.urlsplit(raw_url)
            local_ok = self.allow_local_wake and parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost")
            if not local_ok:
                if parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment or parsed.username or parsed.password:
                    raise invalid("wake-ups go over https with no query or credentials")
                if private_host(parsed.hostname):
                    raise invalid(f"wake-up url must be on the public internet, not {parsed.hostname}")
            wake_url = raw_url.rstrip("/")
        watch = body.get("watch")
        if not isinstance(watch, dict):
            raise invalid("watch is an object of watcher ID to { tail }")
        if len(watch) > WATCHERS_MAX:
            raise BoardError(400, "too_many_watchers", f"a registration holds at most {WATCHERS_MAX} watchers")
        for name, spec in watch.items():
            if not WATCHER_ID.match(name):
                raise invalid("ids start with a letter and use up to 32 letters, numbers, and hyphens")
            if not isinstance(spec, dict) or set(spec) != {"tail"} or not isinstance(spec["tail"], str) or len(spec["tail"]) > 1000:
                raise invalid(f"watch.{name} is {{ tail }}")
            parse_tail(spec["tail"])
        sync = body.get("sync") or []
        if not isinstance(sync, list) or len(sync) > 32:
            raise invalid("sync is a list of at most 32 entries")
        for entry in sync:
            if (not isinstance(entry, dict) or set(entry) != {"key", "platform"}
                    or not all(isinstance(entry[k], str) and 1 <= len(entry[k]) <= 64 for k in entry)):
                raise invalid("a sync entry is { key, platform }")
        if not caller.access.anywhere("read"):
            raise forbidden("this token reads nothing, so it watches nothing")
        if sync and not caller.access.anywhere("sync"):
            raise forbidden("this token can't sync anywhere, so it registers no sync")
        digest = hashlib.md5(json.dumps({"watch": watch, "sync": sync}, sort_keys=True).encode()).hexdigest()
        doc = {"watch": watch, "sync": sync, "hash": digest, "can": caller.access.summary(),
               "url": wake_url, "path": wake_path, "branch": wake_branch,
               "caller": {"principal": caller.principal, "kind": caller.kind, "handle": caller.handle, "name": caller.name}}
        with self.board.log.lock:
            head = self.board.log.head()
            self.board.log.db.execute(
                "INSERT INTO registrations VALUES (?,?,?,?) ON CONFLICT(owner) DO UPDATE SET doc=excluded.doc, "
                "since=excluded.since, position=excluded.position", (caller.principal, json.dumps(doc), head, head))
            self.board.log.db.execute("DELETE FROM matches WHERE owner=? AND state IN ('queued','leased')", (caller.principal,))
        return self.view(caller.principal, doc)

    def wake_loop(self) -> None:
        """Push-wake remote watchers with a registered `url` whenever new events match their tails."""
        while True:
            try:
                woke = self.match_new()
                for owner, doc in woke.items():
                    if doc.get("url"):
                        self.push_wake(owner, doc["url"], doc["hash"])
            except Exception as error:
                print(f"watcher wake failed: {type(error).__name__}: {error}", flush=True)
            with self.board.log.lock:
                self.board.log.changed.wait(5.0)

    def push_wake(self, owner: str, url: str, reg_hash: str) -> None:
        now = time.monotonic()
        if now - self.last_woken.get(owner, 0.0) < 0.5:
            return
        self.last_woken[owner] = now
        target = url.rstrip("/") + "/wake"
        req = urllib.request.Request(target, data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "x-board-watchers": reg_hash,
                                              "User-Agent": "herdctrl-board"})
        try:
            with urllib.request.urlopen(req, timeout=WAKE_TIMEOUT_S) as resp:
                resp.read(1024)
        except (urllib.error.URLError, OSError) as error:
            print(f"watcher wake {target} failed: {error}", flush=True)

    def sync_keys(self, principal: str) -> List[dict]:
        row = self.board.log.db.execute("SELECT doc FROM registrations WHERE owner=?", (principal,)).fetchone()
        return json.loads(row[0])["sync"] if row else []

    def match_new(self) -> Dict[str, dict]:
        """Queue a match for each new event each registered tail sees; returns `{owner: doc}` that got new matches."""
        woke: Dict[str, dict] = {}
        with self.lock:
            regs = self.board.log.db.execute("SELECT owner, doc, position FROM registrations").fetchall()
            head = self.board.log.head()
            for owner, raw, position in regs:
                if position >= head:
                    continue
                doc = json.loads(raw)
                access = Access.of(doc["can"])
                info = doc["caller"]
                reader = Caller(owner, info["kind"], info["handle"], info["name"], access)
                tails = {name: parse_tail(spec["tail"]) for name, spec in doc["watch"].items()}
                matchers = {name: self.board.matcher(reader, {k: v for k, v in f.items() if k != "all"}) for name, f in tails.items()}
                actors = self.board.log.actors()
                matched_any = False
                for row in self.board.log.events(position, 1000):
                    for name, filters in tails.items():
                        payload = json.loads(row["payload"])
                        if (payload.get("by") or {}).get("actor") == f"{owner}+{name}":
                            continue
                        if self.board.visible(reader, row, matchers[name], filters.get("all", False), actors) is not None:
                            self.queue(owner, name, row)
                            matched_any = True
                    if doc["sync"] and row["snapshot"] and row["type"].startswith(("message.", "reaction.", "labels.", "thread.")):
                        if access.can("sync", row["channel"]) and self.board.visible(reader, row, None, False, actors):
                            self.queue(owner, "@sync", row)
                            matched_any = True
                    position = row["idx"]
                if matched_any:
                    woke[owner] = doc
                with self.board.log.lock:
                    self.board.log.db.execute("UPDATE registrations SET position=? WHERE owner=? AND position<?",
                                              (position, owner, position))
        return woke

    def queue(self, owner: str, watcher: str, row) -> None:
        message = json.loads(row["snapshot"]) if row["snapshot"] else {}
        thread = message.get("thread") or f"event:{row['idx']}"
        match_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{owner}/{watcher}/{row['idx']}"))
        with self.board.log.lock:
            self.board.log.db.execute("INSERT OR IGNORE INTO matches(id, owner, watcher, thread, event, state) VALUES (?,?,?,?,?,?)",
                                      (match_id, owner, watcher, thread, row["idx"], "queued"))

    def matches(self, caller: Caller, limit: int, wait: float) -> dict:
        self.narrowed(caller)
        deadline = time.monotonic() + wait
        while True:
            self.match_new()
            handed = self.lease(caller, limit)
            if handed or time.monotonic() >= deadline:
                return {"matches": handed}
            with self.board.log.lock:
                self.board.log.changed.wait(min(1.0, max(0.0, deadline - time.monotonic())))

    def lease(self, caller: Caller, limit: int) -> List[dict]:
        now = time.time()
        out = []
        with self.board.log.lock:
            db = self.board.log.db
            for row in db.execute("SELECT * FROM matches WHERE owner=? AND state='leased' AND lease_until<=?",
                                  (caller.principal, now)).fetchall():
                failed = row["attempt"] + 1 >= TRIES_MAX
                db.execute("UPDATE matches SET state=?, attempt=attempt+1, lease=NULL WHERE id=?",
                           ("failed" if failed else "queued", row["id"]))
            heads = db.execute(
                "SELECT * FROM matches m WHERE owner=? AND state IN ('queued','leased') AND event = "
                "(SELECT MIN(event) FROM matches o WHERE o.owner=m.owner AND o.watcher=m.watcher AND o.thread=m.thread "
                "AND o.state IN ('queued','leased')) ORDER BY event", (caller.principal,)).fetchall()
            actors = self.board.log.actors()
            for row in heads:
                if len(out) >= limit:
                    break
                if row["state"] != "queued" or row["not_before"] > now:
                    continue
                event = db.execute("SELECT * FROM log WHERE idx=?", (row["event"],)).fetchone()
                if event["channel"] and not caller.access.readable(event["channel"]):
                    db.execute("UPDATE matches SET state='skipped' WHERE id=?", (row["id"],))
                    continue
                lease = secrets.token_hex(16)
                db.execute("UPDATE matches SET state='leased', lease=?, lease_until=? WHERE id=?",
                           (lease, now + LEASE_S, row["id"]))
                out.append({"id": row["id"], "watcher": row["watcher"], "thread": row["thread"], "lease": lease,
                            "attempt": row["attempt"], "event": event_view(event, actors, self.board.task_view)})
        return out

    def ack(self, caller: Caller, match_id: str, body: Any) -> dict:
        self.narrowed(caller)
        body = rules.strict(body, {"lease", "error", "skip"})
        lease = body.get("lease")
        if not isinstance(lease, str) or not 1 <= len(lease) <= 64:
            raise invalid("lease is the match's lease")
        with self.board.log.lock:
            db = self.board.log.db
            row = db.execute("SELECT * FROM matches WHERE id=? AND owner=? AND state='leased' AND lease=?",
                             (match_id, caller.principal, lease)).fetchone()
            if row is None:
                raise BoardError(404, "no_match", f"no match {match_id} is waiting for this token")
            if body.get("error") and not body.get("skip"):
                attempt = row["attempt"] + 1
                state = "failed" if attempt >= TRIES_MAX else "queued"
                delay = min(30.0, 2 ** (attempt - 1))
                db.execute("UPDATE matches SET state=?, attempt=?, lease=NULL, not_before=? WHERE id=?",
                           (state, attempt, time.time() + delay, match_id))
            else:
                db.execute("UPDATE matches SET state=? WHERE id=?", ("skipped" if body.get("skip") else "acked", match_id))
        return {"ok": True}
