from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import unicodedata
import uuid
from typing import Any, Dict, List, Optional

from . import rules
from .access import authorize
from .board import Board, Caller, parse_ref
from .errors import BoardError, forbidden, invalid, message_not_found
from .log import now_iso

INBOX_ID_MAX = 300
INBOX_LEASE_S = 300
HANDLE_MAX = 128
SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_threads (thread TEXT PRIMARY KEY, root INTEGER NOT NULL, channel TEXT NOT NULL,
                                         targets TEXT NOT NULL, external TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_external_threads (target TEXT PRIMARY KEY, thread TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_copies (message INTEGER NOT NULL, target TEXT NOT NULL, copy TEXT NOT NULL,
                                        PRIMARY KEY (message, target));
CREATE TABLE IF NOT EXISTS sync_external_messages (thread TEXT NOT NULL, ext TEXT NOT NULL, message INTEGER NOT NULL,
                                                   PRIMARY KEY (thread, ext));
CREATE TABLE IF NOT EXISTS sync_imports (principal TEXT NOT NULL, client_id TEXT NOT NULL, message INTEGER NOT NULL,
                                         PRIMARY KEY (principal, client_id));
CREATE TABLE IF NOT EXISTS inbox (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, key TEXT NOT NULL, event_id TEXT NOT NULL, thread TEXT NOT NULL,
  channel TEXT NOT NULL, event TEXT NOT NULL, raw TEXT, created_at TEXT NOT NULL, state TEXT NOT NULL,
  lease TEXT, lease_until REAL, attempt INTEGER NOT NULL DEFAULT 0, seq INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS inbox_event ON inbox(owner, key, event_id);
"""


def typable(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value)
    plain = "".join(c for c in plain if not unicodedata.category(c).startswith("M")).lower()
    return re.sub(r"[^a-z0-9._-]+", "-", plain).strip("-._")


def platform_handle(principal_handle: str, handle: str, user_id: str) -> str:
    """`support/malte-ubl`: the importer's name, then the platform user's, typable, at most 128 characters."""
    part = typable(handle) or typable(user_id)
    room = HANDLE_MAX - len(principal_handle) - 1
    return f"{principal_handle}/{part if len(part) <= room else part[:max(room, 1)].strip('-._')}"


def https_or_none(avatar: Any) -> Optional[str]:
    return avatar if isinstance(avatar, str) and avatar.startswith("https://") else None


def target_key(target: str) -> str:
    return target.split(":", 1)[0]


class Sync:
    """Sync's records on the board: platform imports, delivery receipts, thread targets, and each sync's inbox."""

    def __init__(self, board: Board, watchers):
        self.board = board
        self.watchers = watchers
        self.providers: Dict[str, Any] = {}
        board.log.db.executescript(SCHEMA)
        board.on_post_sync = self.attach_targets

    def register_provider(self, key: str, provider: Any) -> None:
        self.providers[key] = provider

    def attach_targets(self, caller: Caller, message: dict, raw_targets: List[Any]) -> None:
        """Resolve and attach external targets named in `POST /messages`'s `sync` field inside an open write."""
        root = message["re"] if message["re"] is not None else message["id"]
        for item in raw_targets:
            if isinstance(item, dict):
                raw_target, kind = item.get("target"), item.get("kind", "channel")
            elif isinstance(item, str):
                raw_target, kind = item, "channel"
            else:
                raise invalid("a sync target is a string or { target, kind }")
            if not isinstance(raw_target, str) or ":" not in raw_target:
                raise invalid("a sync target looks like slack:#incidents or slack:C0123")
            key, _, rest = raw_target.partition(":")
            provider = self.providers.get(key)
            if provider is not None and hasattr(provider, "resolve_target"):
                resolved, kind = provider.resolve_target(rest, kind)
                target = f"{key}:{resolved}"
            else:
                target = raw_target
            if self.attach(message["thread"], root, message["channel"], target, target):
                self.board.log.append("thread.synced", {"thread": message["thread"], "target": target,
                                                        "cause": "request", "kind": kind, "by": caller.author()})

    def narrowed(self, caller: Caller, what: str) -> None:
        if caller.extra.get("narrowed"):
            raise forbidden(f"this token is narrowed with x-board-can, so it can't {what}: that's its project's sync's job")

    def platform_of(self, caller: Caller, key: Optional[str]) -> Optional[str]:
        for entry in self.watchers.sync_keys(caller.principal):
            if entry["key"] == key:
                return entry["platform"]
        return key

    def profile_for(self, caller: Caller, author: Any, key: Optional[str]) -> Caller:
        if not isinstance(author, dict) or not isinstance(author.get("id"), str) or ":" not in author["id"]:
            raise invalid("author is a platform user: { id, handle, name, avatar }")
        user_id = author["id"]
        name = str(author.get("name") or author.get("handle") or user_id)[:128]
        handle = platform_handle(caller.handle, str(author.get("handle") or ""), user_id.split(":", 1)[1])
        profile = Caller(caller.principal, caller.kind, caller.handle, caller.name, caller.access, caller.avatar, user_id,
                         https_or_none(author.get("avatar")))
        profile.extra["external"] = {"handle": handle, "name": name, "platform": self.platform_of(caller, key)}
        return profile

    def thread_row(self, thread: str) -> Optional[dict]:
        row = self.board.log.db.execute("SELECT * FROM sync_threads WHERE thread=?", (thread,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["targets"], out["external"] = json.loads(out["targets"]), json.loads(out["external"])
        return out

    def attach(self, thread: str, root: int, channel: str, target: str, external: str) -> bool:
        row = self.thread_row(thread) or {"thread": thread, "root": root, "channel": channel, "targets": [], "external": {}}
        if target in row["targets"]:
            return False
        row["targets"].append(target)
        row["external"][target] = external
        self.board.log.db.execute("INSERT OR REPLACE INTO sync_threads VALUES (?,?,?,?,?)",
                                  (thread, root, channel, json.dumps(row["targets"]), json.dumps(row["external"])))
        self.board.log.db.execute("INSERT OR REPLACE INTO sync_external_threads VALUES (?,?)", (external, thread))
        return True

    def copy(self, message: int, target: str, copy: dict) -> None:
        self.board.log.db.execute("INSERT OR REPLACE INTO sync_copies VALUES (?,?,?)", (message, target, json.dumps(copy)))
        self.board.log.db.execute("INSERT OR REPLACE INTO sync_external_messages VALUES (?,?,?)",
                                  (copy["thread"], copy["message"], message))

    def find_message(self, origin: Any, ref: Any) -> dict:
        if ref is not None:
            mid = parse_ref(ref) if isinstance(ref, str) else None
            message = self.board.log.message(mid) if mid else None
        elif isinstance(origin, dict) and isinstance(origin.get("thread"), str):
            message = None
            if origin.get("message") is not None:
                row = self.board.log.db.execute("SELECT message FROM sync_external_messages WHERE thread=? AND ext=?",
                                                (origin["thread"], str(origin["message"]))).fetchone()
                message = self.board.log.message(row[0]) if row else None
            else:
                row = self.board.log.db.execute("SELECT thread FROM sync_external_threads WHERE target=?",
                                                (origin["thread"],)).fetchone()
                found = self.thread_row(row[0]) if row else None
                message = self.board.log.message(found["root"]) if found else None
        else:
            raise invalid("name the message by its `origin` or its `message`")
        if message is None:
            raise message_not_found(str(ref or (origin or {}).get("message") or (origin or {}).get("thread")))
        return message

    def mentions(self, caller: Caller, text: str, mentioned: Any) -> str:
        users = mentioned or []
        if not isinstance(users, list):
            raise invalid("mentioned is a list of platform users")
        for user in users:
            if f"@[{user.get('id')}]" not in text:
                continue
            profile = self.profile_for(caller, user, None)
            self.board.seen(profile)
            text = text.replace(f"@[{user['id']}]", f"@[{profile.actor}]")
        return text

    def import_write(self, caller: Caller, body: Any) -> dict:
        self.narrowed(caller, "import")
        if not isinstance(body, dict) or body.get("op") not in ("post", "edit", "delete", "react", "labels", "links"):
            raise invalid("op is post, edit, delete, react, labels, or links")
        op, key = body["op"], body.get("from")
        author = self.profile_for(caller, body.get("author"), key)
        if op == "post":
            return self.import_post(caller, author, body)
        message = self.find_message(body.get("origin"), body.get("message"))
        authorize(caller.access, "sync", message["channel"], message_not_found(str(message["id"])))
        if op == "edit":
            text = self.mentions(caller, rules.text(body.get("text")), body.get("mentioned"))
            self.board.edit(author, str(message["id"]), {"text": text, "revision": body.get("revision")}, origin=key)
        elif op == "delete":
            self.board.delete(author, str(message["id"]), {"revision": body.get("revision")}, origin=key)
        elif op == "react":
            self.board.react(author, str(message["id"]), {"emoji": body.get("emoji"), "remove": body.get("remove")}, origin=key)
        elif op == "labels":
            change = {k: body[k] for k in ("set", "unset", "if") if body.get(k) is not None}
            self.board.label(author, str(message["id"]), change)
        elif op == "links":
            self.board.set_links(author, str(message["id"]), self.resolve_links(body.get("links") or []), origin=key)
        return {"message": str(message["id"])}

    def resolve_links(self, links: List[dict]) -> List[dict]:
        """Attach board message IDs to links whose external thread and message already exist on the board."""
        out = []
        for link in links:
            item = dict(link)
            if item.get("message") is None and item.get("thread") and item.get("externalMessage"):
                row = self.board.log.db.execute("SELECT message FROM sync_external_messages WHERE thread=? AND ext=?",
                                                (item["thread"], str(item["externalMessage"]))).fetchone()
                if row:
                    item["message"] = row[0]
            out.append(item)
        return out

    def import_post(self, caller: Caller, author: Caller, body: dict) -> dict:
        key, origin, client_id = body.get("from"), body.get("origin"), body.get("id")
        channel, re_ = body.get("channel"), body.get("re")
        if (channel is None) == (re_ is None):
            raise invalid("a post needs `channel`; a reply needs `re`")
        where = rules.channel_path(channel) if channel is not None else self.board.readable_message(caller, re_)["channel"]
        authorize(caller.access, "sync", where)
        if client_id is not None:
            row = self.board.log.db.execute("SELECT message FROM sync_imports WHERE principal=? AND client_id=?",
                                            (caller.principal, client_id)).fetchone()
            if row:
                return {"message": str(row[0])}
        if isinstance(origin, dict) and channel is not None and origin.get("thread"):
            if self.board.log.db.execute("SELECT 1 FROM sync_external_threads WHERE target=?", (origin["thread"],)).fetchone():
                raise BoardError(409, "already_synced", f"{origin['thread']} is synced with another board thread")
        text = self.mentions(caller, body.get("text") or "", body.get("mentioned"))
        thread = None
        if channel is not None and isinstance(origin, dict) and origin.get("thread"):
            thread = f"sync:{caller.principal}:{hashlib.md5(origin['thread'].encode()).hexdigest()}"
        post = {"text": text, "noSync": body.get("noSync"), "labels": body.get("labels"), "attachments": body.get("attachments"),
                "after": body.get("after")}
        post.update({"channel": channel} if channel is not None else {"re": re_})
        links = self.resolve_links(body.get("links") or []) if body.get("links") else None
        made = self.board.post(author, {k: v for k, v in post.items() if v is not None}, thread=thread,
                               origin=origin if isinstance(origin, dict) else None, source=key, links=links)
        mid = int(made["message"]["id"])

        def record():
            if isinstance(origin, dict) and origin.get("thread"):
                message = self.board.log.message(mid)
                if channel is not None:
                    self.attach(message["thread"], mid, where, origin["thread"], origin["thread"])
                if origin.get("message") is not None:
                    self.copy(mid, origin["thread"], {"thread": origin["thread"], "message": str(origin["message"])})
            if client_id is not None:
                self.board.log.db.execute("INSERT OR IGNORE INTO sync_imports VALUES (?,?,?)", (caller.principal, client_id, mid))

        self.board.write(record)
        return {"message": str(mid)}

    def receipt(self, caller: Caller, body: Any) -> dict:
        self.narrowed(caller, "record a receipt")
        if not isinstance(body, dict) or body.get("kind") not in ("message", "files", "failed", "thread"):
            raise invalid("kind is message, files, failed, or thread")
        message = self.board.readable_message(caller, rules.ref(body.get("message"), "message"))
        authorize(caller.access, "sync", message["channel"])
        target = body.get("target")
        if not isinstance(target, str) or not 3 <= len(target) <= 300:
            raise invalid("target is a platform target")
        kind = body["kind"]
        out: Dict[str, Any] = {"ok": True}

        def run():
            fresh = self.board.log.message(message["id"])
            if kind == "thread":
                root = fresh["re"] if fresh["re"] is not None else fresh["id"]
                attached = self.attach(fresh["thread"], root, fresh["channel"], target, target)
                if attached:
                    self.board.log.append("thread.synced", {"thread": fresh["thread"], "target": target, "cause": body.get("cause", "request"),
                                                            "kind": body.get("targetKind", "thread"), "by": caller.author()})
                out["attached"] = attached
            elif kind == "message":
                external = body.get("external") or {}
                copy = {"thread": str(external.get("thread")), "message": str(external.get("message"))}
                if body.get("files") is not None:
                    copy["files"] = body["files"]
                self.copy(fresh["id"], target, copy)
                before = json.loads(json.dumps(fresh))
                fresh["undelivered"].pop(target, None)
                self.board.apply("message.synced", {"id": fresh["id"], "thread": fresh["thread"], "target": target,
                                                    "external": copy}, fresh, before)
            elif kind == "files":
                row = self.board.log.db.execute("SELECT copy FROM sync_copies WHERE message=? AND target=?",
                                                (fresh["id"], target)).fetchone()
                copy = json.loads(row[0]) if row else {"thread": target, "message": ""}
                copy["files"] = body.get("files")
                self.board.log.db.execute("INSERT OR REPLACE INTO sync_copies VALUES (?,?,?)", (fresh["id"], target, json.dumps(copy)))
            else:
                error = body.get("error")
                if not isinstance(error, str) or not 1 <= len(error) <= 500:
                    raise invalid("error says why, in 1 to 500 characters")
                before = json.loads(json.dumps(fresh))
                fresh["undelivered"][target] = error
                self.board.apply("message.sync_failed", {"id": fresh["id"], "thread": fresh["thread"], "target": target,
                                                         "error": error}, fresh, before)

        self.board.write(run)
        return out

    def sync_thread(self, caller: Caller, thread: str) -> dict:
        row = self.thread_row(thread)
        if row is None or not caller.access.readable(row["channel"]):
            raise BoardError(404, "thread_not_found", f"no synced thread {thread}")
        return {"thread": row["thread"], "root": str(row["root"]), "channel": row["channel"], "targets": row["targets"],
                "external": row["external"]}

    def find(self, caller: Caller, post: Optional[str], thread: Optional[str], message: Optional[str]) -> dict:
        out: Dict[str, Optional[str]] = {}
        if post is not None:
            row = self.board.log.db.execute("SELECT message FROM sync_imports WHERE principal=? AND client_id=?",
                                            (caller.principal, post)).fetchone()
            out["message"] = str(row[0]) if row else None
        if thread is not None:
            row = self.board.log.db.execute("SELECT thread FROM sync_external_threads WHERE target=?", (thread,)).fetchone()
            out["thread"] = row[0] if row else None
            if message is not None:
                found = self.board.log.db.execute("SELECT message FROM sync_external_messages WHERE thread=? AND ext=?",
                                                  (thread, message)).fetchone()
                out["message"] = str(found[0]) if found else None
        return {"thread": out.get("thread"), "message": out.get("message")}

    def copies(self, caller: Caller, refs: List[str]) -> dict:
        out: Dict[str, Dict[str, dict]] = {}
        for ref in refs:
            mid = parse_ref(ref)
            message = self.board.log.message(mid) if mid else None
            if message is None or not caller.access.readable(message["channel"]):
                continue
            rows = self.board.log.db.execute("SELECT target, copy FROM sync_copies WHERE message=?", (mid,))
            out[ref] = {row[0]: json.loads(row[1]) for row in rows}
        return {"copies": out}

    def synced(self, caller: Caller, ref: str) -> dict:
        message = self.board.readable_message(caller, ref)
        row = self.thread_row(message["thread"])
        targets = []
        for target in (row["targets"] if row else []):
            copy = self.board.log.db.execute("SELECT copy FROM sync_copies WHERE message=? AND target=?",
                                             (message["id"], target)).fetchone()
            copy = json.loads(copy[0]) if copy else None
            key = target_key(target)
            ext_thread = copy["thread"] if copy else row["external"].get(target)
            ext_msg = copy["message"] if copy else None
            provider = self.providers.get(key)
            url = None
            if provider is not None and ext_thread and ext_msg and hasattr(provider, "url"):
                try:
                    url = provider.url(ext_thread, ext_msg)
                except Exception:
                    url = None
            targets.append({"target": target, "key": key, "thread": ext_thread, "message": ext_msg, "url": url,
                            "undelivered": message["undelivered"].get(target)})
        return {"targets": targets}

    def linked(self, caller: Caller, url: str) -> dict:
        if not url:
            raise invalid("url is required")
        for key, provider in self.providers.items():
            if not hasattr(provider, "locate"):
                continue
            located = provider.locate(url)
            if not located:
                continue
            thread = f"{key}:{located['thread']}"
            row = self.board.log.db.execute("SELECT message FROM sync_external_messages WHERE thread=? AND ext=?",
                                            (thread, str(located["message"]))).fetchone()
            if row is not None:
                found = self.board.log.message(row[0])
                if found is not None and caller.access.readable(found["channel"]):
                    return {"message": self.board.view(found)}
        raise BoardError(404, "message_not_found", "no message on this board for that link")

    def typing(self, caller: Caller, ref: str, status: Optional[str]) -> dict:
        message = self.board.readable_message(caller, ref)
        authorize(caller.access, "post", message["channel"])
        if status is not None and (not isinstance(status, str) or not 1 <= len(status.strip()) <= 50):
            raise invalid("status is 1 to 50 characters")
        row = self.thread_row(message["thread"])
        sent = []
        for target in (row["targets"] if row else []):
            key = target_key(target)
            provider = self.providers.get(key)
            ext_thread = row["external"].get(target)
            if provider is None or not ext_thread or not hasattr(provider, "typing"):
                continue
            try:
                if provider.typing(ext_thread, status.strip() if status else None):
                    sent.append(ext_thread)
            except Exception:
                continue
        return {"targets": sent}

    def read_source(self, caller: Caller, key: str, target: str, limit: int, after: Optional[str]) -> dict:
        if not caller.access.everywhere("manage"):
            raise forbidden("reading a source on demand needs manage in every channel")
        provider = self.providers.get(key)
        if provider is None or not hasattr(provider, "read"):
            raise BoardError(404, "not_synced_here", f"no sync entry {key} runs here")
        if not target or len(target) > 4000:
            raise invalid("target is required")
        return provider.read(target, limit, after)

    def join_source(self, caller: Caller, key: str, target: str) -> dict:
        if not caller.access.everywhere("manage"):
            raise forbidden("joining a source channel needs manage in every channel")
        provider = self.providers.get(key)
        if provider is None or not hasattr(provider, "join"):
            raise BoardError(404, "not_synced_here", f"no sync entry {key} runs here")
        if not target or len(target) > 4000:
            raise invalid("target is required")
        return provider.join(target)

    # ---- the inbox ---------------------------------------------------------------------------

    def push(self, caller: Caller, key: str, body: Any) -> dict:
        self.narrowed(caller, "push to an inbox")
        if not caller.access.anywhere("sync"):
            raise forbidden("this token can't sync anywhere, so it keeps no inbox")
        events = body.get("events") if isinstance(body, dict) else None
        if not isinstance(events, list) or not 1 <= len(events) <= 50:
            raise invalid("events is a list of 1 to 50 platform events")
        for item in events:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not 1 <= len(item["id"]) <= INBOX_ID_MAX:
                raise invalid(f"an inbox event's id is 1 to {INBOX_ID_MAX} characters")
            event = item.get("event")
            if not isinstance(event, dict) or not isinstance(event.get("kind"), str) or not isinstance(event.get("thread"), str):
                raise invalid("an inbox event is { kind, thread, ... }")
        with self.board.log.lock:
            db = self.board.log.db
            seq = db.execute("SELECT COALESCE(MAX(seq), 0) FROM inbox").fetchone()[0]
            for item in events:
                seq += 1
                event = item["event"]
                db.execute("INSERT OR IGNORE INTO inbox(id, owner, key, event_id, thread, channel, event, raw, created_at, state, seq) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (str(uuid.uuid5(uuid.NAMESPACE_URL, f"{caller.principal}/{key}/{item['id']}")), caller.principal,
                            key, item["id"], event["thread"], str(event.get("channel") or ""), json.dumps(event),
                            json.dumps(item.get("raw")), now_iso(), "queued", seq))
            self.board.log.changed.notify_all()
        return {"ok": True}

    def next(self, caller: Caller, key: str, limit: int) -> dict:
        self.narrowed(caller, "lease an inbox event")
        now = time.time()
        out = []
        with self.board.log.lock:
            db = self.board.log.db
            db.execute("UPDATE inbox SET state='queued', lease=NULL, attempt=attempt+1 WHERE owner=? AND key=? AND state='leased' "
                       "AND lease_until<=?", (caller.principal, key, now))
            heads = db.execute(
                "SELECT * FROM inbox i WHERE owner=? AND key=? AND state IN ('queued','leased') AND seq = "
                "(SELECT MIN(seq) FROM inbox o WHERE o.owner=i.owner AND o.key=i.key AND o.thread=i.thread "
                "AND o.state IN ('queued','leased')) ORDER BY seq", (caller.principal, key)).fetchall()
            for row in heads:
                if len(out) >= limit or row["state"] != "queued":
                    continue
                lease = secrets.token_hex(16)
                db.execute("UPDATE inbox SET state='leased', lease=?, lease_until=? WHERE id=?", (lease, now + INBOX_LEASE_S, row["id"]))
                out.append({"id": row["id"], "key": key, "thread": row["thread"], "lease": lease, "attempt": row["attempt"],
                            "event": json.loads(row["event"]), "raw": json.loads(row["raw"]) if row["raw"] else None})
        return {"items": out}

    def ack(self, caller: Caller, key: str, item_id: str, body: Any) -> dict:
        self.narrowed(caller, "ack an inbox event")
        body = rules.strict(body, {"lease", "error"})
        with self.board.log.lock:
            row = self.board.log.db.execute("SELECT * FROM inbox WHERE id=? AND owner=? AND key=? AND state='leased' AND lease=?",
                                            (item_id, caller.principal, key, body.get("lease"))).fetchone()
            if row is None:
                raise BoardError(404, "no_item", f"no inbox event {item_id} is waiting for this token")
            state = "queued" if body.get("error") else "acked"
            self.board.log.db.execute("UPDATE inbox SET state=?, lease=NULL, attempt=attempt+? WHERE id=?",
                                      (state, 1 if body.get("error") else 0, item_id))
        return {"ok": True}

    def listing(self, caller: Caller, key: str, channel: Optional[str], limit: int) -> dict:
        sql, args = "SELECT * FROM inbox WHERE owner=? AND key=?", [caller.principal, key]
        if channel:
            sql += " AND channel=?"
            args.append(channel)
        rows = self.board.log.db.execute(sql + " ORDER BY seq DESC LIMIT ?", args + [limit]).fetchall()
        return {"events": [{"id": r["event_id"], "channel": r["channel"], "createdAt": r["created_at"], "sync": key,
                            "event": json.loads(r["event"]), "raw": json.loads(r["raw"]) if r["raw"] else None} for r in rows]}
