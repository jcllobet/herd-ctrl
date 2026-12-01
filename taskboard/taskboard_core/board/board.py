from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import mentions, rules
from .access import Access, authorize
from .errors import BoardError, forbidden, invalid, message_not_found
from .log import Log
from .views import HIDDEN_EVENTS, actor_view, event_view, message_view

EVENTS_PAGE = 200


@dataclass
class Caller:
    """Who a request acts as: a verified principal, and the profile it chose, with what it may do."""

    principal: str
    kind: str
    handle: str
    name: str
    access: Access
    avatar: Optional[str] = None
    profile: Optional[str] = None
    profile_avatar: Optional[str] = None
    expires: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def actor(self) -> str:
        return f"{self.principal}+{self.profile}" if self.profile else self.principal

    def author(self) -> dict:
        return {"actor": self.actor, "principal": self.principal, "profile": self.profile}

    def actor_doc(self) -> dict:
        external = self.extra.get("external")
        if external:
            doc = {"id": self.actor, "kind": "external", "handle": external["handle"], "name": external["name"],
                   "avatar": self.profile_avatar, "via": {"name": self.handle, "environment": None}}
            if external.get("platform"):
                doc["platform"] = external["platform"]
            return doc
        if self.profile:
            return {"id": self.actor, "kind": "agent", "handle": f"{self.handle}/{self.profile}", "name": self.profile,
                    "avatar": self.profile_avatar, "via": {"name": self.handle, "environment": None}, "verified": True}
        return {"id": self.principal, "kind": self.kind, "handle": self.handle, "name": self.name,
                "avatar": self.avatar, "verified": True}


def parse_ref(value: str) -> Optional[int]:
    """A message ID as this board writes it, a positive decimal; anything else names nothing."""
    return int(value) if isinstance(value, str) and value.isdigit() and value[0] != "0" and len(value) < 19 else None


class Board:
    """One board: its log, its tables, and the protocol's operations on them."""

    def __init__(self, log: Log, url: str):
        self.log = log
        self.url = url
        self.task_view: Optional[Callable[[dict], dict]] = None
        self.on_edit: Optional[Callable[[dict, Caller], None]] = None
        self.blocks: Callable[[str], List[dict]] = lambda text: []
        self.files: Callable[[Caller, Any], List[dict]] = lambda caller, ids: []
        self.pending_schedules: Callable[[int], List[dict]] = lambda root: []
        self.on_post_sync: Optional[Callable[[Caller, dict, List[Any]], None]] = None
        self.on_delete: Optional[Callable[[dict, Caller], None]] = None

    # ---- reads -------------------------------------------------------------------------------

    def actors_for(self, messages: List[dict]) -> Dict[str, dict]:
        ids = {m["by"]["actor"] for m in messages}
        return self.log.actors(ids)

    def view(self, message: dict) -> dict:
        return message_view(message, self.actors_for([message]), self.task_view)

    def views(self, messages: List[dict]) -> List[dict]:
        actors = self.actors_for(messages)
        return [message_view(m, actors, self.task_view) for m in messages]

    def readable_message(self, caller: Caller, ref: str) -> dict:
        mid = parse_ref(ref)
        message = self.log.message(mid) if mid else None
        if message is None or not caller.access.readable(message["channel"]):
            raise message_not_found(ref)
        return message

    def me(self, caller: Caller) -> dict:
        doc = caller.actor_doc()
        out = {"actor": caller.actor, "principal": caller.principal, "kind": doc["kind"], "handle": doc["handle"],
               "name": doc["name"], "avatar": doc["avatar"], "profile": caller.profile}
        if caller.profile:
            out["via"] = doc["via"]
        out["expiresAt"] = caller.expires
        out["can"] = caller.access.summary()
        return out

    def thread(self, caller: Caller, ref: str, after: Optional[str], limit: Optional[int]) -> dict:
        message = self.readable_message(caller, ref)
        root = self.log.message(message["re"]) if message["re"] is not None else message
        replies = self.log.replies(root["id"])
        if after is not None:
            anchor = parse_ref(after)
            if anchor is None or not any(r["id"] == anchor for r in replies) and anchor != root["id"]:
                raise message_not_found(after)
            replies = [r for r in replies if r["id"] > anchor]
            if limit:
                replies = replies[:limit]
        elif limit:
            replies = replies[-limit:]
        views = self.views([root] + replies)
        return {"message": views[0], "replies": views[1:], "cursor": str(self.log.head()),
                "schedules": self.pending_schedules(root["id"])}

    def channel_messages(self, caller: Caller, channel: str, after: Optional[str], limit: Optional[int]) -> dict:
        rules.channel_path(channel)
        head = self.log.head()
        if not caller.access.readable(channel):
            return {"messages": [], "cursor": str(head)}
        if after is not None:
            anchor = parse_ref(after)
            if anchor is None and after != "0":
                raise BoardError(400, "invalid_cursor", f"{after} isn't a cursor of this board")
            rows = self.log.db.execute("SELECT doc FROM messages WHERE channel=? AND id>? ORDER BY id LIMIT ?",
                                       (channel, anchor or 0, limit or 500)).fetchall()
            messages = [json.loads(r[0]) for r in rows]
            cursor = messages[-1]["id"] if limit and len(messages) == limit else head
        else:
            rows = self.log.db.execute("SELECT doc FROM messages WHERE channel=? ORDER BY id DESC LIMIT ?",
                                       (channel, limit or 50)).fetchall()
            messages = [json.loads(r[0]) for r in reversed(rows)]
            cursor = head
        return {"messages": self.views(messages), "cursor": str(cursor)}

    def channels(self, caller: Caller, prefix: Optional[str], after: Optional[str], limit: Optional[int]) -> dict:
        limit = limit or 100
        rows = self.log.db.execute("SELECT * FROM channels ORDER BY path").fetchall()
        channels = [r for r in rows if caller.access.readable(r["path"])
                    and (prefix is None or r["path"].startswith(prefix)) and (after is None or r["path"] > after)]
        page = channels[:limit]
        out = [{"path": r["path"], "lastIndex": r["last_index"], "messages": r["messages"], "threads": r["threads"]}
               for r in page]
        nxt = page[-1]["path"] if len(channels) > limit else None
        return {"channels": out, "cursor": str(self.log.head()), "next": nxt}

    def actors(self, ids: Optional[List[str]]) -> dict:
        found = self.log.actors(ids)
        return {"actors": [actor_view(a, with_id=True) for a in found.values()], "cursor": str(self.log.head())}

    def posted(self, caller: Caller, client_id: str) -> dict:
        row = self.log.db.execute("SELECT message FROM posts WHERE actor=? AND client_id=?",
                                  (caller.actor, client_id)).fetchone()
        message = self.log.message(row[0]) if row else None
        if message is None:
            raise BoardError(404, "post_not_found", f"no post of yours has id {client_id}")
        return {"message": self.view(message)}

    # ---- writes ------------------------------------------------------------------------------

    def seen(self, caller: Caller) -> None:
        doc = caller.actor_doc()
        known = self.log.actor(doc["id"])
        if known == doc:
            return
        payload = {"actor": doc["id"], "kind": doc["kind"], "handle": doc["handle"], "name": doc["name"],
                   "avatar": doc["avatar"]}
        if doc.get("verified"):
            payload["verified"] = True
        for key in ("via", "platform"):
            if doc.get(key):
                payload[key] = doc[key]
        self.log.append("actor.seen", payload)
        self.log.put_actor(doc)
        if caller.profile:
            principal = Caller(caller.principal, caller.kind, caller.handle, caller.name, caller.access, caller.avatar)
            if self.log.actor(caller.principal) is None:
                self.seen(principal)

    def write(self, fn: Callable[[], Any]) -> Any:
        with self.log.lock:
            self.log.db.execute("BEGIN IMMEDIATE")
            try:
                result = fn()
            except BaseException:
                self.log.db.execute("ROLLBACK")
                raise
            self.log.db.execute("COMMIT")
            self.log.changed.notify_all()
            return result

    def apply(self, kind: str, payload: dict, message: dict, before: Optional[dict] = None) -> int:
        """Record an event that changes `message`, and keep the tables and its snapshot with it."""
        idx, created = self.log.append(kind, payload, message, before)
        message["version"] = idx
        if kind in ("message.posted", "message.edited", "message.deleted"):
            message["revision"] = idx
        if kind == "message.posted":
            message["createdAt"] = created
            message["id"] = idx
        if kind == "message.edited":
            message["editedAt"] = created
        self.log.put(message)
        self.log.snapshot(idx, message)
        if kind == "message.posted":
            root = message["re"] if message["re"] is not None else message["id"]
            self.log.touch_thread(root, message["channel"], idx)
        return idx

    def with_mentions(self, text: str) -> str:
        return mentions.resolve(text, mentions.holders(self.log.actors()))

    def check_labels(self, labels: Dict[str, str]) -> None:
        for key in labels:
            if key.startswith(rules.RESERVED_LABEL_PREFIX):
                raise BoardError(400, "reserved_label", "labels under board. are the board's own: a task's actions change them")

    def new_message(self, caller: Caller, channel: str, text: str, labels: Dict[str, str], no_sync: bool,
                    thread: str, re_id: Optional[int] = None, reply_to: Optional[int] = None,
                    attachments: Optional[List[dict]] = None, schedule: Optional[dict] = None,
                    origin: Optional[dict] = None, source: Optional[str] = None,
                    links: Optional[List[dict]] = None) -> dict:
        """Post one message as `caller` inside an open write: its event, its tables, and its channel's counts."""
        blocks = self.blocks(text) if source is None else []
        stored = self.with_mentions(text)
        payload = {"channel": channel, "text": stored, "re": re_id, "replyTo": reply_to, "thread": thread,
                   "labels": labels, "noSync": no_sync, "by": caller.author(), "origin": origin, "from": source}
        if attachments:
            payload["attachments"] = attachments
        if links:
            payload["links"] = links
        if schedule:
            payload["schedule"] = schedule
        message = {"id": 0, "channel": channel, "text": stored, "re": re_id, "replyTo": reply_to, "thread": thread,
                   "labels": dict(labels), "reactions": {}, "by": caller.author(), "noSync": no_sync,
                   "origin": origin, "from": source, "createdAt": "", "editedAt": None, "deleted": False,
                   "undelivered": {}, "attachments": list(attachments or []), "links": list(links or []), "blocks": blocks}
        if schedule:
            message["schedule"] = schedule
        idx = self.apply("message.posted", payload, message)
        self.log.touch_channel(channel, idx, True, re_id is None)
        return message

    def new_root(self, caller: Caller, channel: str, text: str, labels: Dict[str, str], no_sync: bool,
                 thread: str) -> dict:
        return self.new_message(caller, channel, text, labels, no_sync, thread)

    def post(self, caller: Caller, body: Any, along: Optional[Callable[[dict], None]] = None,
             task: bool = False, thread: Optional[str] = None, origin: Optional[dict] = None,
             source: Optional[str] = None, links: Optional[List[dict]] = None) -> dict:
        """Post or reply as `caller`. `along` adds events to a new root in the same write; `thread`, `origin` and
        `source` are a sync import's: the root's thread key, where it is on its platform, and its sync key."""
        forced_thread = thread
        body = rules.strict(body, {"channel", "re", "text", "labels", "noSync", "sync", "id", "attachments", "after"})
        text = body.get("text", "")
        if not isinstance(text, str):
            raise invalid("text is a string")
        attachments = body.get("attachments") or []
        if not text.strip() and not attachments:
            raise invalid("message text is empty")
        rules.text(text, allow_empty=True)
        channel, re_ = body.get("channel"), body.get("re")
        if (channel is None) == (re_ is None):
            raise invalid("a post needs `channel`; a reply needs `re`")
        no_sync = bool(rules.boolean(body.get("noSync"), "noSync"))
        if no_sync and body.get("sync"):
            raise invalid("`noSync` and `sync` contradict each other")
        if body.get("after") is not None and re_ is None:
            raise invalid("`after` is for replies: it names the newest message in `re`'s thread")
        labels = rules.labels(body.get("labels"))
        self.check_labels(labels)
        client_id = body.get("id")
        if client_id is not None and (not isinstance(client_id, str) or not 1 <= len(client_id) <= rules.CLIENT_ID_MAX
                                      or not rules.storable(client_id)):
            raise invalid("id is a string of 1 to 200 characters")
        if channel is not None:
            rules.channel_path(channel)
        else:
            rules.ref(re_, "re")
        if body.get("after") is not None:
            rules.ref(body["after"], "after")

        def run():
            if client_id is not None:
                row = self.log.db.execute("SELECT message FROM posts WHERE actor=? AND client_id=?",
                                          (caller.actor, client_id)).fetchone()
                if row:
                    return self.log.message(row[0])
            if re_ is not None:
                target = self.readable_message(caller, re_)
                root = self.log.message(target["re"]) if target["re"] is not None else target
                where = root["channel"]
                authorize(caller.access, "post", where)
                if root["deleted"]:
                    raise message_not_found(re_)
                if body.get("after") is not None:
                    newest = self.log.db.execute("SELECT MAX(id) FROM messages WHERE root=?", (root["id"],)).fetchone()[0]
                    if str(newest) != body["after"]:
                        raise BoardError(409, "newer_message", f"#{newest} came after #{body['after']}")
                thread_key, re_id = root["thread"], root["id"]
                reply_to = target["id"] if target["id"] != root["id"] else None
            else:
                where = channel
                authorize(caller.access, "post", where)
                if task and labels:
                    authorize(caller.access, "label", where)
                thread_key, re_id, reply_to = forced_thread or client_id or str(uuid.uuid4()), None, None
            sync_targets = body.get("sync")
            if sync_targets:
                if not isinstance(sync_targets, list) or len(sync_targets) > 10:
                    raise invalid("sync is a list of up to 10 targets")
                authorize(caller.access, "sync", where)
            files = self.files(caller, attachments)
            self.seen(caller)
            message = self.new_message(caller, where, text, labels, no_sync, thread_key, re_id, reply_to, files,
                                       origin=origin, source=source, links=links)
            if sync_targets and self.on_post_sync is not None:
                self.on_post_sync(caller, message, sync_targets)
            if along is not None:
                along(message)
            if client_id is not None:
                self.log.db.execute("INSERT INTO posts(actor, client_id, message) VALUES (?,?,?)",
                                    (caller.actor, client_id, message["id"]))
            return message

        message = self.write(run)
        out = {"message": self.view(message)}
        named = self.mentions_in(text)
        if named:
            out["mentions"] = named
        return out

    def mentions_in(self, text: str) -> List[dict]:
        """Each handle a text mentions, with the one actor who has it, or the candidates when several do."""
        actors = list(self.log.actors().values())
        out, seen = [], set()
        for index, length, kind, name in mentions.found(text):
            if kind != "handle" or name in seen:
                continue
            seen.add(name)
            holders = [{"id": a["id"], "handle": a["handle"], "name": a["name"]} for a in actors
                       if a["handle"].lower() == name]
            out.append({"written": text[index:index + length], "actor": holders[0] if len(holders) == 1 else None,
                        "candidates": holders if len(holders) > 1 else []})
        return out

    def create_channel(self, caller: Caller, body: Any) -> tuple:
        body = rules.strict(body, {"path"})
        path = rules.channel_path(body.get("path"), "path")

        def run():
            authorize(caller.access, "read", path)
            authorize(caller.access, "post", path)
            if self.log.db.execute("SELECT 1 FROM channels WHERE path=?", (path,)).fetchone():
                return False
            self.seen(caller)
            idx, _ = self.log.append("channel.created", {"channel": path, "by": caller.author()})
            self.log.touch_channel(path, idx, False, False)
            return True

        created = self.write(run)
        row = self.log.db.execute("SELECT * FROM channels WHERE path=?", (path,)).fetchone()
        view = {"path": path, "lastIndex": row["last_index"], "messages": row["messages"], "threads": row["threads"]}
        return (201 if created else 200), {"channel": view, "created": created}

    def own(self, caller: Caller, message: dict, verb: str) -> None:
        by = message["by"]
        mine = by["actor"] == caller.actor if caller.profile else by["principal"] == caller.principal
        if not mine:
            raise forbidden(f"only the author can {verb} a message")

    def revision(self, body: dict, message: dict) -> None:
        wanted = body.get("revision")
        if wanted is None:
            return
        if not isinstance(wanted, int) or isinstance(wanted, bool) or wanted < 1:
            raise invalid("revision is a positive whole number")
        if wanted != message["revision"]:
            raise BoardError(409, "revision_conflict",
                             f"#{message['id']} changed since revision {wanted}: it is at {message['revision']}")

    def set_links(self, caller: Caller, ref: str, links: List[dict], origin: Optional[str] = None) -> dict:
        """Replace a message's external links and emit `message.linked`."""
        def run():
            message = self.readable_message(caller, ref)
            if message["deleted"]:
                raise message_not_found(ref)
            before = json.loads(json.dumps(message))
            message["links"] = list(links)
            payload = {"id": message["id"], "thread": message["thread"], "links": list(links),
                       "by": caller.author(), "from": origin}
            self.apply("message.linked", payload, message, before)

        self.write(run)
        return {"ok": True}

    def edit(self, caller: Caller, ref: str, body: Any, origin: Optional[str] = None) -> dict:
        body = rules.strict(body, {"text", "revision"})
        text = rules.text(body.get("text"))

        def run():
            message = self.readable_message(caller, ref)
            authorize(caller.access, "post", message["channel"])
            self.own(caller, message, "edit")
            self.revision(body, message)
            if message["deleted"]:
                raise message_not_found(ref)
            blocks = self.blocks(text) if origin is None else []
            stored = self.with_mentions(text)
            if message["text"] == stored:
                return
            self.seen(caller)
            before = json.loads(json.dumps(message))
            message["text"] = stored
            message["blocks"] = blocks
            payload = {"id": message["id"], "thread": message["thread"], "text": stored, "by": caller.author(), "from": origin}
            self.apply("message.edited", payload, message, before)
            if self.on_edit is not None:
                self.on_edit(message, caller)

        self.write(run)
        return {"ok": True}

    def delete(self, caller: Caller, ref: str, body: Any, origin: Optional[str] = None) -> dict:
        body = rules.strict(body, {"revision"})

        def run():
            message = self.readable_message(caller, ref)
            authorize(caller.access, "post", message["channel"])
            if message["deleted"]:
                return
            self.own(caller, message, "delete")
            self.revision(body, message)
            self.seen(caller)
            if self.on_delete is not None:
                self.on_delete(message, caller)
            before = json.loads(json.dumps(message))
            message.update(deleted=True, text="", reactions={}, labels={}, attachments=[], links=[], blocks=[])
            payload = {"id": message["id"], "thread": message["thread"], "by": caller.author(), "from": origin}
            self.apply("message.deleted", payload, message, before)

        self.write(run)
        return {"ok": True}

    def react(self, caller: Caller, ref: str, body: Any, origin: Optional[str] = None) -> dict:
        body = rules.strict(body, {"emoji", "remove"})
        emoji = rules.emoji(body.get("emoji"))
        remove = bool(rules.boolean(body.get("remove"), "remove"))

        def run():
            message = self.readable_message(caller, ref)
            authorize(caller.access, "react", message["channel"])
            if message["deleted"]:
                raise message_not_found(ref)
            actors = message["reactions"].get(emoji, [])
            if (caller.actor in actors) != remove:
                return
            self.seen(caller)
            before = json.loads(json.dumps(message))
            if remove:
                rest = [a for a in actors if a != caller.actor]
                if rest:
                    message["reactions"][emoji] = rest
                else:
                    del message["reactions"][emoji]
            else:
                message["reactions"][emoji] = actors + [caller.actor]
            payload = {"id": message["id"], "thread": message["thread"], "emoji": emoji, "by": caller.author(), "from": origin}
            self.apply("reaction.removed" if remove else "reaction.added", payload, message, before)

        self.write(run)
        return {"ok": True}

    def label(self, caller: Caller, ref: str, body: Any) -> dict:
        body = rules.strict(body, {"set", "unset", "if"})
        if body.get("set") is None and body.get("unset") is None:
            raise invalid("nothing to change: pass `set` or `unset`")
        new = rules.labels(body.get("set"))
        unset = body.get("unset") or []
        if not isinstance(unset, list):
            raise invalid("unset is a list of label keys")
        unset = [rules.label_key(k) for k in unset]
        self.check_labels(dict.fromkeys(list(new) + unset, ""))
        expected = body.get("if") or {}
        if not isinstance(expected, dict) or len(expected) > rules.LABEL_CONDITIONS_MAX:
            raise invalid(f"`if` names at most {rules.LABEL_CONDITIONS_MAX} labels")
        for key, value in expected.items():
            rules.label_key(key)
            if value is not None:
                rules.label_value(value, new=False)

        def run():
            message = self.readable_message(caller, ref)
            authorize(caller.access, "label", message["channel"])
            if message["deleted"]:
                raise message_not_found(ref)
            for key, value in expected.items():
                now = message["labels"].get(key)
                if value is None and now is not None:
                    raise BoardError(409, "label_conflict", f"{key} is set")
                if value is not None and now != value:
                    raise BoardError(409, "label_conflict", f"{key} isn't {value}")
            changes = {k: v for k, v in new.items() if message["labels"].get(k) != v}
            removes = [k for k in unset if k in message["labels"] and k not in new]
            if not changes and not removes:
                return
            self.seen(caller)
            before = json.loads(json.dumps(message))
            message["labels"].update(changes)
            for key in removes:
                del message["labels"][key]
            payload = {"id": message["id"], "thread": message["thread"], "set": changes, "unset": removes,
                       "by": caller.author()}
            self.apply("labels.changed", payload, message, before)

        self.write(run)
        return {"ok": True}

    # ---- threads, search and the feed --------------------------------------------------------

    def matcher(self, caller: Caller, filters: dict) -> Callable[[Optional[dict]], bool]:
        """A predicate for `/threads` and `/events` filters, applied to one message as it is."""
        channel = filters.get("channel")
        re_ = parse_ref(filters["re"]) if filters.get("re") else None
        by = self.who(filters.get("by")) if filters.get("by") else None
        wanted = self.mention_keys(caller, filters.get("mentions")) if filters.get("mentions") else None
        labels = filters.get("label") or []
        source = filters.get("from")
        phrase = filters["text"].lower() if filters.get("text") else None

        def match(message: Optional[dict]) -> bool:
            if message is None:
                return False
            if channel is not None:
                if channel.endswith("/"):
                    if message["channel"] != channel[:-1] and not message["channel"].startswith(channel):
                        return False
                elif message["channel"] != channel:
                    return False
            if filters.get("re") is not None and (re_ is None or message["id"] != re_ and message["re"] != re_):
                return False
            if by is not None and message["by"]["actor"] not in by and message["by"]["principal"] not in by:
                return False
            if wanted is not None and not wanted & mentions.terms(message["text"]):
                return False
            if labels:
                root = self.log.message(message["re"]) if message["re"] is not None else None
                for key, values in labels:
                    held = [m["labels"].get(key) for m in (message, root) if m is not None]
                    if not any(v is not None and (values is None or v in values) for v in held):
                        return False
            if source is not None and (message.get("from") or "board") != source:
                return False
            if phrase is not None and phrase not in message["text"].lower():
                return False
            return True

        return match

    def who(self, name: str) -> set:
        found = {name}
        for actor in self.log.actors().values():
            if actor["handle"].lower() == name.lower().lstrip("@"):
                found.add(actor["id"])
        return found

    def mention_keys(self, caller: Caller, name: str) -> set:
        """What a `mentions` filter matches: `me` is the caller's actor ID and handle; a handle is also its holders' IDs."""
        if name == "me":
            return {caller.actor, caller.principal, mentions.term(caller.handle)}
        name = name[1:] if name.startswith("@") else name
        out = {mentions.term(name)}
        out |= {actor["id"] for actor in self.log.actors().values() if actor["handle"].lower() == name.lower()}
        return out

    def threads(self, caller: Caller, filters: dict, after: Optional[str], before: Optional[str],
                limit: Optional[int]) -> dict:
        limit = limit or 50
        match = self.matcher(caller, filters)
        channel = filters.get("channel")
        sql, args = "SELECT root, active FROM threads", []
        if channel and not channel.endswith("/"):
            sql += " WHERE channel=?"
            args.append(channel)
        if before is not None:
            at, _, root = before.partition(".")
            if not (at.isdigit() and root.isdigit()):
                raise BoardError(400, "invalid_cursor", f"{before} isn't a page's older")
            sql += (" AND" if args else " WHERE") + " (active < ? OR (active = ? AND root < ?))"
            args += [int(at), int(at), int(root)]
        if after is not None:
            anchor = parse_ref(after)
            if anchor is None and after != "0":
                raise BoardError(400, "invalid_cursor", f"{after} isn't a cursor of this board")
            sql += (" AND" if args else " WHERE") + " active > ?"
            args.append(anchor or 0)
        sql += " ORDER BY active ASC, root ASC" if after is not None else " ORDER BY active DESC, root DESC"
        found, more = [], False
        for row in self.log.db.execute(sql, args):
            root = self.log.message(row["root"])
            if root is None or not caller.access.readable(root["channel"]):
                continue
            replies = self.log.replies(root["id"])
            if not any(match(m) for m in [root] + replies):
                continue
            if len(found) == limit:
                more = True
                break
            live = [r for r in replies if not r["deleted"]]
            found.append((row["active"], root, len(live), live[-1] if live else None))
        older = f"{found[-1][0]}.{found[-1][1]['id']}" if more and found else None
        if after is None:
            found.reverse()
        views = []
        for active, root, count, last in found:
            pair = self.views([root] + ([last] if last else []))
            views.append({"message": pair[0], "replies": count, "last": pair[1] if last else None})
        out = {"threads": views, "cursor": str(self.log.head())}
        if after is None:
            out["older"] = older
        return out

    def feed(self, caller: Caller, filters: dict, after: Optional[int], include_all: bool,
             stop: Optional[int] = None) -> tuple:
        """Events after `after` the caller may see and the filters match, and the cursor to read on from."""
        match = self.matcher(caller, filters) if any(filters.values()) else None
        rows = self.log.events(after, EVENTS_PAGE)
        actors = self.log.actors()
        out = []
        cursor = after
        for row in rows:
            cursor = row["idx"]
            view = self.visible(caller, row, match, include_all, actors)
            if view is not None:
                out.append(view)
        return out, cursor

    def visible(self, caller: Caller, row, match, include_all: bool, actors: Dict[str, dict]) -> Optional[dict]:
        if row["type"] in HIDDEN_EVENTS and not include_all:
            return None
        after = json.loads(row["snapshot"]) if row["snapshot"] else None
        before = json.loads(row["before"]) if row["before"] else None
        channel = row["channel"]
        if after is None and before is None:
            if channel is not None:
                if not caller.access.readable(channel) or match is not None and not include_all:
                    return None
            elif not (include_all and caller.access.everywhere("read")):
                return None
        elif not caller.access.readable(channel):
            return None
        if match is not None and not (match(before) or match(after)):
            return None
        return event_view(row, actors, self.task_view)

    def events(self, caller: Caller, filters: dict, after: Optional[str], wait: float, include_all: bool,
               last: Optional[int]) -> dict:
        head = self.log.head()
        if last is not None:
            match = self.matcher(caller, filters) if any(filters.values()) else None
            actors = self.log.actors()
            found = []
            for row in reversed(self.log.events_before(head, EVENTS_PAGE * 10)):
                view = self.visible(caller, row, match, include_all, actors)
                if view is not None:
                    found.append(view)
                    if len(found) == last:
                        break
            return {"events": list(reversed(found)), "cursor": str(head)}
        start = head
        if after is not None:
            anchor = parse_ref(after)
            if anchor is None and after != "0":
                raise BoardError(400, "invalid_cursor", f"{after} isn't a cursor of this board")
            start = min(anchor or 0, head)
        deadline = time.monotonic() + wait
        while True:
            events, cursor = self.feed(caller, filters, start, include_all)
            if events or time.monotonic() >= deadline:
                return {"events": events, "cursor": str(cursor)}
            start = cursor
            with self.log.lock:
                if self.log.head() <= cursor:
                    self.log.changed.wait(max(0.0, deadline - time.monotonic()))
