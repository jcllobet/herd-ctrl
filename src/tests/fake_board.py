import copy
import json
import re
import secrets
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional

from contract.schema import _Invalid, _validate

PRINCIPAL = "local:user:fake"
PROFILE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,31}$")
CHANNEL = re.compile(r"^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*$")
SCHEMA_NAME = re.compile(r"^[a-z][a-z0-9._-]{0,79}$")
FENCE = re.compile(r"^```json#([^\s@]+)@(\d+)[ \t]*\n(.*?)\n```[ \t]*$", re.M | re.S)
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
HANDLE = re.compile(r"(?<![\w@\[])@([A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?)")
OPEN_STATES = ("waiting", "ready", "claimed", "blocked")
HIDDEN = ("actor.seen", "task.renewed")
TEXT_LIMIT = 10000
UPLOAD_LIMIT = 4 * 1024 * 1024


class Refusal(Exception):
    def __init__(self, status: int, code: str, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.status, self.code, self.message, self.hint = status, code, message, hint


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (ms % 1000)


def _invalid(message: str) -> Refusal:
    return Refusal(400, "invalid_request", message)


class FakeBoard:
    def __init__(self, clock: Optional[Callable[[], int]] = None):
        self.token = secrets.token_urlsafe(24)
        self.others: Dict[str, str] = {}
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._offset_ms = 0
        self._changed = threading.Condition(threading.RLock())
        self._log: List[Dict[str, Any]] = []
        self._messages: Dict[str, Dict[str, Any]] = {}
        self._replies: Dict[str, List[str]] = {}
        self._claims: Dict[str, Dict[str, Any]] = {}
        self._posts: Dict[str, tuple] = {}
        self._actors: Dict[str, Dict[str, Any]] = {}
        self._channels: Dict[str, bool] = {}
        self._schemas: Dict[str, Dict[str, Any]] = {}
        self._files: Dict[str, Dict[str, Any]] = {}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d/api/board" % self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def now_ms(self) -> int:
        return self._clock() + self._offset_ms

    def advance(self, seconds: float) -> None:
        with self._changed:
            self._offset_ms += int(seconds * 1000)
            self._changed.notify_all()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                fake._serve(self, "GET")

            def do_POST(self):
                fake._serve(self, "POST")

        return Handler

    def _serve(self, request: BaseHTTPRequestHandler, method: str) -> None:
        parsed = urllib.parse.urlsplit(request.path)
        length = int(request.headers.get("content-length") or 0)
        raw = request.rfile.read(length) if length else b""
        try:
            if not parsed.path.startswith("/api/board/"):
                raise Refusal(404, "not_found", "no such route")
            path = parsed.path[len("/api/board"):]
            actor = self._authenticate(request.headers)
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            for route_method, pattern, handler in self._routes():
                match = re.fullmatch(pattern, path)
                if match and route_method == method:
                    args = [urllib.parse.unquote(group) for group in match.groups()]
                    result = handler(actor, query, raw, request.headers, *args)
                    break
            else:
                raise Refusal(404, "not_found", "no such route: %s %s" % (method, path))
        except Refusal as refusal:
            error = {"code": refusal.code, "message": refusal.message}
            if refusal.hint:
                error["hint"] = refusal.hint
            result = (refusal.status, {"error": error})
        except Exception as exc:
            result = (500, {"error": {"code": "internal", "message": "%s: %s" % (type(exc).__name__, exc)}})
        status, body = result
        if isinstance(body, tuple):
            content_type, content = body
        else:
            content_type, content = "application/json", json.dumps(body).encode("utf-8")
        request.send_response(status)
        request.send_header("content-type", content_type)
        request.send_header("content-length", str(len(content)))
        request.end_headers()
        request.wfile.write(content)

    def _routes(self):
        return (
            ("GET", r"/me", self._me),
            ("POST", r"/channels", self._channel),
            ("GET", r"/channels", self._channel_list),
            ("POST", r"/messages", self._post),
            ("POST", r"/messages/([^/]+)/(edit|delete)", self._amend),
            ("GET", r"/messages/([^/]+)", self._thread_of),
            ("GET", r"/posts/([^/]+)", self._post_by_key),
            ("POST", r"/messages/([^/]+)/labels", self._labels),
            ("GET", r"/events", self._events),
            ("POST", r"/schemas", self._register),
            ("POST", r"/tasks", self._create_task),
            ("GET", r"/tasks", self._tasks),
            ("POST", r"/tasks/([^/]+)/(claim|renew|release|complete|fail|block|unblock|cancel|reopen)", self._task_verb),
            ("POST", r"/attachments", self._upload),
            ("GET", r"/attachments/([^/]+)", self._download),
        )

    def _authenticate(self, headers) -> Dict[str, Any]:
        authorization = headers.get("authorization") or ""
        if not authorization.startswith("Bearer "):
            raise Refusal(401, "unauthorized", "missing bearer token")
        token = authorization[len("Bearer "):]
        principal = self.others.get(token) or PRINCIPAL
        if principal == PRINCIPAL and not secrets.compare_digest(token, self.token):
            raise Refusal(401, "unauthorized", "malformed token")
        header = headers.get("x-board-profile")
        if header is None:
            return {"id": principal, "kind": "person", "handle": "fake", "name": "fake", "profile": None,
                    "principal": principal}
        profile = header.split(";", 1)[0].strip()
        if not PROFILE.match(profile):
            raise Refusal(400, "invalid_profile", "x-board-profile is a structured header naming a profile: %s isn't "
                          "a value" % profile)
        return {"id": principal + "+" + profile, "kind": "agent", "handle": "fake/" + profile, "name": profile,
                "profile": profile, "via": {"name": "fake", "environment": None}, "principal": principal}

    def _by(self, actor) -> Dict[str, Any]:
        return {"actor": actor["id"], "principal": actor["principal"], "profile": actor["profile"]}

    def _actor_view(self, actor) -> Dict[str, Any]:
        view = {"id": actor["id"], "kind": actor["kind"], "handle": actor["handle"], "name": actor["name"],
                "avatar": None, "verified": True}
        if "via" in actor:
            view["via"] = actor["via"]
        return view

    def _body(self, raw: bytes) -> Dict[str, Any]:
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise _invalid("the body isn't JSON") from None
        if not isinstance(body, dict):
            raise _invalid("the body is a JSON object")
        return body

    def _append(self, kind: str, payload: Dict[str, Any], actor=None, message_id: Optional[str] = None) -> str:
        cursor = str(len(self._log) + 1)
        message = self._messages.get(message_id) if message_id else None
        if message is not None:
            message["version"] = int(cursor)
        event = {"cursor": cursor, "type": kind, "createdAt": _iso(self.now_ms()), "payload": payload}
        if message is not None:
            event["message"] = copy.deepcopy(message)
        if actor is not None:
            event["actor"] = self._actor_view(actor)
        self._log.append(event)
        self._changed.notify_all()
        return cursor

    def _seen(self, actor) -> None:
        if actor["id"] not in self._actors:
            self._actors[actor["id"]] = actor
            seen = self._actor_view(actor)
            self._append("actor.seen", {"actor": seen.pop("id"), **seen})

    def _found(self, id: str) -> Dict[str, Any]:
        message = self._messages.get(id)
        if message is None:
            raise Refusal(404, "message_not_found", "message not found: #%s" % id)
        return message

    def _me(self, actor, query, raw, headers):
        me = {"actor": actor["id"], "principal": actor["principal"], "kind": actor["kind"], "handle": actor["handle"],
              "name": actor["name"], "avatar": None, "profile": actor["profile"]}
        if "via" in actor:
            me["via"] = actor["via"]
        return 200, {**me, "expiresAt": _iso(self.now_ms() + 30 * 86400000),
                     "can": {"*": ["read", "post", "react", "label", "sync", "manage"]}}

    def _channel_list(self, actor, query, raw, headers):
        with self._changed:
            return 200, {"channels": [{"path": path} for path in sorted(self._channels)], "cursor": None,
                         "next": None}

    def _channel(self, actor, query, raw, headers):
        path = self._body(raw).get("path")
        if not isinstance(path, str) or not CHANNEL.match(path):
            raise _invalid("path: invalid channel path")
        with self._changed:
            created = path not in self._channels
            self._channels[path] = True
            count = sum(1 for m in self._messages.values() if m["channel"] == path)
            roots = sum(1 for m in self._messages.values() if m["channel"] == path and m["re"] is None)
        return (201 if created else 200), {"channel": {"path": path, "lastIndex": 0, "messages": count,
                                                       "threads": roots}, "created": created}

    def _settle_mentions(self, text: str):
        mentions = []

        def resolve(match):
            written = match.group(1)
            known = [a for a in self._actors.values() if a["handle"] == written]
            candidates = [] if known or "/" in written else [a for a in self._actors.values() if a["name"] == written]
            mentions.append({"written": "@" + written,
                             "actor": {k: known[0][k] for k in ("id", "handle", "name")} if len(known) == 1 else None,
                             "candidates": [{k: a[k] for k in ("id", "handle", "name")} for a in candidates]})
            return "@[%s]" % known[0]["id"] if len(known) == 1 else match.group(0)

        pieces, last = [], 0
        for code in CODE.finditer(text):
            pieces.append(HANDLE.sub(resolve, text[last:code.start()]))
            pieces.append(code.group(0))
            last = code.end()
        pieces.append(HANDLE.sub(resolve, text[last:]))
        return "".join(pieces), mentions

    def _blocks(self, text: str) -> List[Dict[str, Any]]:
        found = []
        for match in FENCE.finditer(text):
            schema_id = "%s@%s" % (match.group(1), match.group(2))
            schema = self._schemas.get(schema_id)
            if schema is None:
                raise Refusal(400, "schema_not_found", "the %s block names a schema this board doesn't have" % schema_id)
            try:
                data = json.loads(match.group(3))
            except ValueError:
                data = None
            if not isinstance(data, dict):
                raise Refusal(400, "invalid_block", "the %s block isn't a JSON object" % schema_id)
            try:
                _validate(schema["schema"], data, "$")
            except _Invalid as exc:
                raise Refusal(400, "invalid_block", "the %s block doesn't match its schema: %s" % (schema_id, exc)) from None
            found.append({"schema": schema["name"], "version": schema["version"], "data": data})
        return found

    def _write_message(self, actor, body: Dict[str, Any]):
        channel, re_id, text = body.get("channel"), body.get("re"), body.get("text")
        if (channel is None) == (re_id is None):
            raise _invalid("a post needs `channel`; a reply needs `re`")
        if not isinstance(text, str):
            raise _invalid("text: expected string")
        if len(text) > TEXT_LIMIT:
            raise Refusal(400, "text_too_long", "A message's text is at most 10,000 characters.",
                          "Put the long part in a file and attach it to a message, with a short summary as the text.")
        if channel is not None and (not isinstance(channel, str) or not CHANNEL.match(channel)):
            raise _invalid("channel: invalid channel path")
        labels = body.get("labels") or {}
        if any(key.startswith("board.") for key in labels):
            raise Refusal(400, "reserved_label", "board. labels are the board's own")
        attachments = []
        for n, file_id in enumerate(body.get("attachments") or []):
            if file_id not in self._files:
                raise _invalid("attachments.%d: invalid attachment id" % n)
            attachments.append({k: self._files[file_id][k] for k in ("id", "name", "type", "size")})
        if not text and not attachments:
            raise _invalid("text: a message needs text or attachments")
        key = body.get("id")
        if key is not None and key in self._posts:
            by, earlier_id = self._posts[key]
            earlier = self._messages[earlier_id]
            same_place = (earlier["channel"] == channel and earlier["re"] is None if channel
                          else earlier["thread"] == self._found(re_id)["thread"] and earlier["re"] is not None)
            if by != actor["id"] or not same_place:
                raise Refusal(409, "duplicate_id", "that id was already used for a different write")
            return earlier, None
        parent = self._found(re_id) if re_id is not None else None
        root = self._messages[parent["re"]] if parent and parent["re"] else parent
        blocks = self._blocks(text)
        self._seen(actor)
        text, mentions = self._settle_mentions(text)
        id = str(len(self._log) + 1)
        message = {"id": id, "channel": root["channel"] if root else channel, "text": text,
                   "re": root["id"] if root else None, "replyTo": parent["id"] if parent and parent is not root else None,
                   "thread": root["thread"] if root else key or str(uuid.uuid4()), "labels": dict(labels),
                   "reactions": {}, "by": self._by(actor), "noSync": False, "origin": None, "from": None,
                   "createdAt": _iso(self.now_ms()), "editedAt": None, "deleted": False, "undelivered": {},
                   "attachments": attachments, "links": [], "version": int(id), "revision": int(id),
                   "author": {k: v for k, v in self._actor_view(actor).items() if k != "id"}, "blocks": blocks}
        self._messages[id] = message
        if root:
            self._replies[root["id"]].append(id)
        else:
            self._replies[id] = []
            self._channels[channel] = True
        if key is not None:
            self._posts[key] = (actor["id"], id)
        payload = {k: message[k] for k in ("channel", "text", "re", "replyTo", "thread", "labels", "noSync")}
        self._append("message.posted", {**payload, "by": message["by"], "origin": None, "from": None}, actor, id)
        return message, mentions

    def _post(self, actor, query, raw, headers):
        with self._changed:
            message, mentions = self._write_message(actor, self._body(raw))
            answer = {"message": copy.deepcopy(message)}
        if mentions:
            answer["mentions"] = mentions
        return 201, answer

    def _limit(self, query, default: int) -> int:
        value = query.get("limit", [str(default)])[0]
        if not value.isdigit() or not 1 <= int(value) <= 500:
            raise _invalid("limit: expected a number from 1 to 500")
        return int(value)

    def _thread_of(self, actor, query, raw, headers, id):
        with self._changed:
            self._expire_all()
            message = self._found(id)
            root = self._messages[message["re"]] if message["re"] else message
            replies = [self._messages[r] for r in self._replies[root["id"]]]
            limit = self._limit(query, 50)
            if "after" in query:
                after = query["after"][0]
                if after != root["id"] and after not in self._replies[root["id"]]:
                    raise Refusal(400, "invalid_cursor", "%s isn't a message in this thread" % after)
                replies = [r for r in replies if int(r["id"]) > int(after)][:limit]
            else:
                replies = replies[-limit:]
            return 200, copy.deepcopy({"message": root, "replies": replies, "cursor": str(len(self._log)),
                                       "schedules": []})

    def _post_by_key(self, actor, query, raw, headers, key):
        with self._changed:
            by, id = self._posts.get(key, (None, None))
            if by != actor["id"]:
                raise Refusal(404, "post_not_found", "no post of yours with id %s" % key)
            return 200, {"message": copy.deepcopy(self._messages[id])}

    def _labels(self, actor, query, raw, headers, id):
        body = self._body(raw)
        to_set, to_unset, conditions = body.get("set") or {}, body.get("unset") or [], body.get("if") or {}
        if not to_set and not to_unset:
            raise _invalid("nothing to change: pass `set` or `unset`")
        if any(key.startswith("board.") for key in list(to_set) + list(to_unset)):
            raise Refusal(400, "reserved_label", "board. labels are the board's own")
        with self._changed:
            message = self._found(id)
            if message["deleted"]:
                raise Refusal(400, "message_deleted", "message was deleted")
            for key, wanted in conditions.items():
                have = message["labels"].get(key)
                if have != wanted:
                    raise Refusal(409, "label_conflict", "%s is set" % key if wanted is None else "%s isn't %s" % (key, wanted))
            message["labels"].update(to_set)
            for key in to_unset:
                message["labels"].pop(key, None)
            self._seen(actor)
            root = message["re"] or message["id"]
            self._append("labels.changed", {"id": id, "set": to_set, "unset": list(to_unset), "by": self._by(actor),
                                            "thread": self._messages[root]["thread"]}, actor, id)
        return 200, {"ok": True}

    def _matches(self, event, query) -> bool:
        message = event.get("message")
        if "channel" in query:
            wanted = query["channel"][0]
            if message is None:
                return False
            if wanted.endswith("/") and not (message["channel"] + "/").startswith(wanted):
                return False
            if not wanted.endswith("/") and message["channel"] != wanted:
                return False
        if "re" in query:
            if message is None or (message["re"] or message["id"]) != query["re"][0]:
                return False
        return True

    def _events(self, actor, query, raw, headers):
        unknown = set(query) - {"after", "wait", "last", "all", "channel", "re"}
        if unknown:
            raise _invalid("the fake board does not implement %s" % sorted(unknown))
        show_all = query.get("all", ["0"])[0] in ("1", "true")
        visible = lambda event: show_all or event["type"] not in HIDDEN
        with self._changed:
            self._expire_all()
            if "last" in query:
                if "after" in query or "wait" in query:
                    raise _invalid("last: `last` reads the newest events at once: it takes no `after` or `wait`")
                count = int(query["last"][0])
                shown = [e for e in self._log if visible(e) and self._matches(e, query)][-count:]
                return 200, {"events": copy.deepcopy(shown), "cursor": str(len(self._log))}
            wait = float(query.get("wait", ["0"])[0])
            if wait > 300:
                raise _invalid("wait: Too big: expected number to be <=300")
            after = query["after"][0] if "after" in query else str(len(self._log))
            if not after.isdigit() or int(after) > len(self._log):
                raise Refusal(400, "invalid_cursor", "%s isn't a cursor or a message ID on this board" % after)
            position = int(after)
            deadline = time.monotonic() + wait
            while True:
                examined = self._log[position:position + 200]
                shown = [e for e in examined if visible(e) and self._matches(e, query)]
                position += len(examined)
                remaining = deadline - time.monotonic()
                if shown or remaining <= 0:
                    return 200, {"events": copy.deepcopy(shown), "cursor": str(position)}
                expiries = [(c["until_ms"] - self.now_ms()) / 1000 for c in self._claims.values()]
                self._changed.wait(max(0.0, min([remaining] + expiries)))
                self._expire_all()

    def _register(self, actor, query, raw, headers):
        body = self._body(raw)
        name, version, schema = body.get("name"), body.get("version"), body.get("schema")
        if not isinstance(name, str) or not SCHEMA_NAME.match(name):
            raise _invalid("name: a schema name is lowercase letters, numbers, and ._-, starting with a letter")
        if type(version) is not int or not 1 <= version <= 99999:
            raise _invalid("version: a whole number from 1 to 99,999")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise Refusal(400, "invalid_schema", "a definition's root has \"type\": \"object\"")
        schema_id = "%s@%d" % (name, version)
        with self._changed:
            existing = self._schemas.get(schema_id)
            if existing is not None:
                if existing["schema"] != schema or existing["description"] != body.get("description"):
                    raise Refusal(409, "schema_immutable", "%s is registered with another definition, and a version "
                                  "never changes: register a new version" % schema_id)
                return 200, {"schema": copy.deepcopy(existing), "created": False}
            self._schemas[schema_id] = {"id": schema_id, "name": name, "version": version,
                                        "description": body.get("description"), "schema": schema, "builtIn": False,
                                        "by": actor["id"], "at": _iso(self.now_ms())}
            return 200, {"schema": copy.deepcopy(self._schemas[schema_id]), "created": True}

    def _create_task(self, actor, query, raw, headers):
        body = self._body(raw)
        with self._changed:
            key = body.get("id")
            if key is not None and key in self._posts and "task" not in self._messages[self._posts[key][1]]:
                raise Refusal(409, "duplicate_id", "that id was already used for a different write")
            if "re" in body:
                message, mentions = self._found(body["re"]), None
                if message["re"] is not None or "task" in message:
                    raise Refusal(409, "invalid_request", "#%s roots no thread that could become a task" % body["re"])
                self._seen(actor)
            else:
                message, mentions = self._write_message(actor, body)
            if "task" not in message:
                message["labels"]["board.task"] = "ready"
                message["task"] = {"state": "ready", "owner": PRINCIPAL, "by": actor["id"], "for": None, "epoch": 0,
                                   "blocked": None, "result": None, "reason": None, "needs": [], "claim": None}
                self._append("task.created", {"id": message["id"], "needs": [], "for": None, "by": self._by(actor),
                                              "thread": message["thread"]}, actor, message["id"])
            answer = {"task": copy.deepcopy(message)}
        if mentions:
            answer["mentions"] = mentions
        return 201, answer

    def _set_state(self, message, state: str, **fields) -> None:
        message["task"].update(state=state, **fields)
        message["labels"]["board.task"] = state

    def _expire_all(self) -> None:
        now = self.now_ms()
        for id, claim in list(self._claims.items()):
            if claim["until_ms"] <= now:
                message = self._messages[id]
                del self._claims[id]
                self._set_state(message, "ready", claim=None)
                self._append("task.expired", {"id": id, "epoch": message["task"]["epoch"],
                                              "thread": message["thread"]}, None, id)

    def _tasks(self, actor, query, raw, headers):
        state = query.get("state", ["open"])[0]
        if state not in ("open", "all") + OPEN_STATES + ("completed", "failed", "canceled"):
            raise _invalid('state: Invalid option: expected one of "open"|"all"')
        channel = query.get("channel", [None])[0]
        after = int(query.get("after", ["0"])[0])
        limit = self._limit(query, 50)
        with self._changed:
            self._expire_all()
            found = []
            for message in self._messages.values():
                task = message.get("task")
                if task is None or (channel and message["channel"] != channel):
                    continue
                if state == "all" or task["state"] == state or (state == "open" and task["state"] in OPEN_STATES):
                    replies = self._replies[message["id"]]
                    found.append({"message": message, "replies": len(replies),
                                  "last": self._messages[replies[-1]] if replies else None})
            page = [t for t in found if int(t["message"]["id"]) > after][:limit]
            return 200, copy.deepcopy({"tasks": page, "cursor": page[-1]["message"]["id"] if page else None})

    def _lease(self, body) -> int:
        lease = body.get("lease", 900)
        if type(lease) is not int or not 30 <= lease <= 3600:
            raise _invalid("lease: a lease is 30 to 3600 seconds")
        return lease

    def _holds(self, id: str, body) -> bool:
        claim = self._claims.get(id)
        return (claim is not None and body.get("epoch") == self._messages[id]["task"]["epoch"]
                and isinstance(body.get("token"), str) and secrets.compare_digest(body["token"], claim["token"]))

    def _task_verb(self, actor, query, raw, headers, id, verb):
        body = self._body(raw)
        with self._changed:
            self._expire_all()
            message = self._found(id)
            task = message.get("task")
            if task is None:
                raise Refusal(404, "not_a_task", "#%s isn't a task" % id)
            self._seen(actor)
            by = self._by(actor)
            event = {"id": id, "by": by, "thread": message["thread"]}
            if verb == "claim":
                lease = self._lease(body)
                token = body.get("token")
                if token is not None and not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
                    raise _invalid("token: a claim token is 32 bytes in base64url: 43 characters")
                held = self._claims.get(id)
                if held is not None and token is not None and secrets.compare_digest(held["token"], token):
                    return 200, {"task": copy.deepcopy(message),
                                 "claim": {"epoch": task["epoch"], "token": token, "until": _iso(held["until_ms"])}}
                self._refuse_unclaimable(id, task)
                until = self.now_ms() + lease * 1000
                token = token or secrets.token_urlsafe(32)
                self._claims[id] = {"token": token, "until_ms": until}
                self._set_state(message, "claimed", epoch=task["epoch"] + 1,
                                claim={"actor": actor["id"], "until": _iso(until)})
                self._append("task.claimed", {**event, "epoch": task["epoch"], "until": _iso(until)}, actor, id)
                return 200, {"task": copy.deepcopy(message),
                             "claim": {"epoch": task["epoch"], "token": token, "until": _iso(until)}}
            if verb in ("block", "unblock", "cancel", "reopen"):
                if verb == "cancel":
                    return self._cancel(message, task, body.get("reason"), event, actor)
                if verb == "reopen":
                    if task["state"] == "failed":
                        self._set_state(message, "ready", reason=None)
                        self._append("task.reopened", event, actor, id)
                    return 200, {"task": copy.deepcopy(message)}
                return self._hold(message, task, body, verb, event, actor)
            if not self._holds(id, body):
                raise Refusal(409, "claim_lost", "this claim on #%s is over: claim it again" % id)
            if verb == "renew":
                until = self.now_ms() + self._lease(body) * 1000
                self._claims[id]["until_ms"] = until
                task["claim"]["until"] = _iso(until)
                self._append("task.renewed", {**event, "epoch": task["epoch"], "until": _iso(until)}, actor, id)
                return 200, {"task": copy.deepcopy(message), "until": _iso(until)}
            del self._claims[id]
            if verb == "release":
                self._set_state(message, "ready", claim=None)
                self._append("task.released", {**event, "epoch": task["epoch"]}, actor, id)
            elif verb == "complete":
                self._set_state(message, "completed", claim=None, result=body.get("result"))
                self._append("task.completed", {**event, "epoch": task["epoch"], "result": body.get("result")}, actor, id)
            else:
                if not isinstance(body.get("reason"), str):
                    raise _invalid("reason: expected string")
                self._set_state(message, "failed", claim=None, reason=body["reason"])
                self._append("task.failed", {**event, "epoch": task["epoch"], "reason": body["reason"]}, actor, id)
            return 200, {"task": copy.deepcopy(message)}

    def _refuse_unclaimable(self, id: str, task) -> None:
        state = task["state"]
        if state == "claimed":
            raise Refusal(409, "task_claimed", "#%s is claimed until %s" % (id, task["claim"]["until"]))
        if state == "blocked":
            raise Refusal(409, "task_blocked", "#%s is held for a person: %s" % (id, task["blocked"]["reason"]))
        if state == "waiting":
            raise Refusal(409, "task_waiting", "#%s waits for other tasks" % id)
        if state != "ready":
            raise Refusal(409, "task_finished", "#%s is %s" % (id, state))

    def _cancel(self, message, task, reason, event, actor):
        if not isinstance(reason, str):
            raise _invalid("reason: expected string")
        if task["state"] in ("completed", "canceled"):
            raise Refusal(409, "task_finished", "#%s is %s" % (message["id"], task["state"]))
        self._claims.pop(message["id"], None)
        self._set_state(message, "canceled", claim=None, reason=reason)
        self._append("task.canceled", {**event, "reason": reason}, actor, message["id"])
        return 200, {"task": copy.deepcopy(message)}

    def _amend(self, actor, query, raw, headers, id, verb):
        body = self._body(raw)
        with self._changed:
            message = self._found(id)
            if message["deleted"]:
                raise Refusal(400, "message_deleted", "message was deleted")
            if message["by"]["actor"] != actor["id"] and actor["id"] != PRINCIPAL:
                raise Refusal(403, "forbidden", "only its author changes a message")
            by = {"id": id, "thread": message["thread"], "by": self._by(actor), "from": None}
            if verb == "edit":
                if not isinstance(body.get("text"), str) or not body["text"]:
                    raise _invalid("text: expected string")
                message.update(text=body["text"], editedAt=_iso(self.now_ms()))
                self._append("message.edited", {**by, "text": body["text"]}, actor, id)
                return 200, {"ok": True}
            task = message.get("task")
            if task is not None and task["state"] not in ("completed", "canceled"):
                self._cancel(message, task, "deleted", {"id": id, "by": self._by(actor), "thread": message["thread"]},
                             actor)
            message.update(text="", deleted=True, labels={}, attachments=[])
            self._append("message.deleted", by, actor, id)
        return 200, {"ok": True}

    def _hold(self, message, task, body, verb, event, actor):
        id = message["id"]
        if verb == "unblock":
            if task["state"] == "blocked":
                self._set_state(message, "ready", blocked=None)
                self._append("task.unblocked", event, actor, id)
            return 200, {"task": copy.deepcopy(message)}
        if not isinstance(body.get("reason"), str):
            raise _invalid("reason: expected string")
        if task["state"] in ("completed", "failed", "canceled"):
            raise Refusal(409, "task_finished", "#%s is %s" % (id, task["state"]))
        if task["state"] == "claimed":
            if "epoch" not in body and "token" not in body:
                raise Refusal(409, "task_claimed", "#%s is claimed until %s: only its claim holds it"
                              % (id, task["claim"]["until"]))
            if not self._holds(id, body):
                raise Refusal(409, "claim_lost", "this claim on #%s is over: claim it again" % id)
            del self._claims[id]
        blocked = {"kind": body.get("kind"), "reason": body["reason"]}
        self._set_state(message, "blocked", blocked=blocked, claim=None)
        self._append("task.blocked", {**event, **blocked}, actor, id)
        return 200, {"task": copy.deepcopy(message)}

    def _upload(self, actor, query, raw, headers):
        if not raw:
            raise _invalid("the file is empty")
        if len(raw) > UPLOAD_LIMIT:
            raise Refusal(413, "too_large", "an upload is at most 4 MB")
        id = secrets.token_urlsafe(16)
        name = urllib.parse.unquote(headers.get("x-board-filename") or "file")
        with self._changed:
            self._files[id] = {"id": id, "name": name, "size": len(raw), "data": raw,
                               "type": headers.get("content-type") or "application/octet-stream"}
        return 201, {"attachment": {k: self._files[id][k] for k in ("id", "name", "type", "size")}}

    def _download(self, actor, query, raw, headers, id):
        with self._changed:
            stored = self._files.get(id)
        if stored is None:
            raise Refusal(404, "attachment_not_found", "no attachment: %s" % id)
        return 200, (stored["type"], stored["data"])
