from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from . import rules
from .access import FULL, Access, parse_can
from .board import Board, Caller
from .errors import BoardError, invalid, not_kept
from .log import Log
from .profile_header import parse_profile_header
from .attachments import Attachments
from .avatars import avatar_response
from .log import now_iso
from .schedules import Schedules
from .schemas import Schemas
from .grants import Grants
from .oidc import OidcVerifier, looks_like_jwt
from .openapi import build_openapi
from .sync import Sync
from .tasks import Tasks
from .watchers import Watchers

VERSION = "0.57.0"
SSE_SECONDS = 25.0
TOKEN_DAYS = 30


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(log: Log, principal: str, kind: str, handle: str, name: str, can="all",
                avatar: Optional[str] = None, days: int = TOKEN_DAYS) -> str:
    """Store a new bearer token for `principal` and return it; only its SHA-256 is kept."""
    token = "tb_" + secrets.token_urlsafe(32)
    expires = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + days * 86400))
    with log.lock:
        log.db.execute("INSERT INTO tokens VALUES (?,?,?,?,?,?,?,?)",
                       (digest(token), principal, kind, handle, name, avatar, json.dumps(can), expires))
    return token


class Raw:
    """A response that isn't JSON: its own headers and bytes."""

    def __init__(self, headers: List[Tuple[str, str]], data: bytes):
        self.headers = headers
        self.data = data


class Query:
    def __init__(self, raw: str):
        self.values: Dict[str, List[str]] = parse_qs(raw, keep_blank_values=True)

    def one(self, name: str) -> Optional[str]:
        values = self.values.get(name)
        if not values:
            return None
        if len(values) > 1:
            raise invalid(f"{name} is given more than once")
        return values[0]

    def many(self, name: str) -> List[str]:
        return self.values.get(name, [])

    def only(self, *names: str) -> None:
        unknown = set(self.values) - set(names)
        if unknown:
            raise invalid(f"unknown query parameter {sorted(unknown)[0]}")

    def number(self, name: str, low: int, high: int) -> Optional[int]:
        value = self.one(name)
        return None if value is None else rules.positive_int(value, name, low, high)

    def filters(self) -> dict:
        out = {}
        for name in ("channel", "re", "by", "mentions", "from", "text"):
            value = self.one(name)
            if value is not None:
                out[name] = value
        if "text" in out and not 1 <= len(out["text"]) <= 200:
            raise invalid("text is 1 to 200 characters")
        labels = self.many("label")
        if labels:
            out["label"] = rules.label_filters(labels)
        return out


Route = Tuple[str, "re.Pattern[str]", str]


def routes() -> List[Route]:
    table = [
        ("GET", "/me", "me"), ("GET", "/channels", "channels"), ("POST", "/channels", "create_channel"),
        ("GET", "/actors", "actors"), ("GET", "/messages", "channel_messages"), ("POST", "/messages", "post"),
        ("GET", "/messages/([^/]+)", "thread"), ("POST", "/messages/([^/]+)/edit", "edit"),
        ("POST", "/messages/([^/]+)/delete", "delete"), ("POST", "/messages/([^/]+)/reactions", "react"),
        ("POST", "/messages/([^/]+)/labels", "label"), ("GET", "/threads", "threads"), ("GET", "/events", "events"),
        ("GET", "/posts/([^/]+)", "posted"),
        ("POST", "/schedules", "schedule"), ("GET", "/schedules", "schedules"),
        ("POST", "/schedules/([^/]+)/cancel", "cancel_schedule"),
        ("GET", "/tasks", "tasks"), ("POST", "/tasks", "create_task"), ("POST", "/tasks/batch", "create_tasks"),
        ("GET", "/tasks/batch/([^/]+)", "created_tasks"), ("POST", "/tasks/claim", "claim_ready"),
        ("POST", "/tasks/([^/]+)/(claim|renew|release|complete|fail|block|unblock|reopen|assign|needs|cancel)",
         "task_verb"),
        ("GET", "/grants", "grants"), ("POST", "/grants", "create_grant"), ("POST", "/grants/batch", "create_grants"),
        ("GET", "/grants/explain", "explain"), ("POST", "/grants/([^/]+)/update", "update_grant"),
        ("POST", "/grants/([^/]+)/revoke", "revoke_grant"),
        ("GET", "/schemas", "schemas"), ("GET", "/schemas/([^/]+)", "schema"), ("POST", "/schemas", "create_schema"),
        ("POST", "/attachments", "upload"), ("GET", "/attachments/([^/]+)", "attachment"),
        ("GET", "/watchers", "watchers"), ("POST", "/watchers", "register"), ("GET", "/watchers/matches", "matches"),
        ("POST", "/watchers/matches/([^/]+)/ack", "ack"),
        ("POST", "/sync/imports", "sync_import"), ("POST", "/sync/receipts", "sync_receipt"),
        ("GET", "/sync/threads/([^/]+)", "sync_thread"), ("GET", "/sync/find", "sync_find"),
        ("GET", "/sync/copies", "sync_copies"), ("GET", "/messages/([^/]+)/sync", "synced"),
        ("POST", "/messages/([^/]+)/sync", "attach_sync"), ("POST", "/messages/([^/]+)/typing", "typing"),
        ("GET", "/links", "linked"),
        ("GET", "/sources/([^/]+)/read", "read_source"), ("POST", "/sources/([^/]+)/join", "join_source"),
        ("POST", "/inbox/([^/]+)", "inbox_push"), ("GET", "/inbox/([^/]+)/next", "inbox_next"),
        ("POST", "/inbox/([^/]+)/([^/]+)/ack", "inbox_ack"), ("GET", "/inbox/([^/]+)", "inbox"),
        ("POST", "/webhooks/([^/]+)", "webhook"), ("POST", "/wake", "wake"),
    ]
    return [(method, re.compile(f"^{path}$"), name) for method, path, name in table]


class Api:
    """The Board protocol over one `Board`: it verifies who calls, then dispatches the route."""

    def __init__(self, board: Board, mount: str = "/api/board", starting_grants=None):
        self.board = board
        self.tasks = Tasks(board)
        self.schemas = Schemas(board.log)
        board.blocks = self.schemas.check_text
        self.files = Attachments(board.log, board.log.path.parent / "attachments")
        board.files = self.files.for_write
        self.schedules = Schedules(board)
        self.watchers = Watchers(board)
        self.sync = Sync(board, self.watchers)
        self.grants = Grants(board.log) if starting_grants is None else Grants(board.log, starting_grants)
        self.webhooks: Dict[str, Callable[[dict, bytes], dict]] = {}
        self.oidc = OidcVerifier(board.url, self.grants.issuers)
        self.mount = mount.rstrip("/")
        self.table = routes()
        self.authenticators: List[Callable[[dict], Optional[Caller]]] = [self.bearer]

    def bearer(self, headers: dict) -> Optional[Caller]:
        auth = headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return None
        token = auth[7:]
        if looks_like_jwt(token):
            return self.admit(self.oidc.verify(token))
        row = self.board.log.db.execute("SELECT * FROM tokens WHERE hash=?", (digest(token),)).fetchone()
        if row is None or row["expires"] and row["expires"] < time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()):
            raise BoardError(401, "unauthorized", "invalid or expired token")
        caller = Caller(row["principal"], row["kind"], row["handle"], row["name"], Access.of(json.loads(row["can"])),
                        row["avatar"], expires=row["expires"])
        return self.admit(caller)

    def admit(self, caller: Caller) -> Caller:
        """The caller's access: everything for the board's owner, and otherwise what the grants give its principal."""
        if caller.principal.startswith("local:user:"):
            caller.extra["owner"] = True
            return caller
        who = caller.extra.get("who") or (
            {"kind": "user", "userId": caller.principal.split(":", 2)[-1], "member": True} if caller.kind == "person" else {})
        granted = self.grants.access_for(who)
        if granted is None:
            raise BoardError(403, "forbidden", f"this token can't use this board: no grant lets in {caller.handle}")
        caller.extra["who"] = who
        caller.access = granted.narrow(caller.access)
        return caller

    def caller(self, headers: dict) -> Caller:
        for authenticate in self.authenticators:
            caller = authenticate(headers)
            if caller is not None:
                break
        else:
            raise BoardError(401, "unauthorized", "this board needs a token", "pass Authorization: Bearer <token>")
        can = headers.get("x-board-can")
        if can is not None:
            scope = Access.of(parse_can(can))
            caller.access = caller.access.narrow(scope)
            caller.extra["narrowed"] = True
            caller.extra["scope"] = scope
        profile = headers.get("x-board-profile")
        if profile is not None:
            parsed = parse_profile_header(profile)
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", parsed["name"]):
                raise BoardError(400, "invalid_profile", f"{parsed['name']} isn't a profile name")
            caller.profile = parsed["name"]
            caller.profile_avatar = parsed["avatar"]
        return caller

    def discovery(self, origin: str) -> dict:
        url = origin + self.mount
        sync = [{"key": key, "platform": key} for key in self.webhooks]
        return {"version": VERSION, "url": url, "audience": url, "team_id": None, "project_id": None,
                "sync": sync, "wake_by_path": self.watchers.wake_by_path}

    def handle(self, method: str, target: str, headers: dict, read_body: Callable[[], bytes],
               origin: str) -> Tuple[int, object]:
        parts = urlsplit(target)
        path = parts.path
        if not (path == self.mount or path.startswith(self.mount + "/")):
            raise BoardError(404, "not_found", f"no route: {method} {path}")
        path = path[len(self.mount):] or "/"
        if path == "/" and method == "GET":
            return 200, self.discovery(origin)
        if path == "/openapi.json" and method == "GET":
            return 200, build_openapi(VERSION, origin + self.mount, self.table)
        if method == "GET" and path.startswith("/avatars/") and "/" not in path[9:]:
            ctype, data = avatar_response(unquote(path[9:]))
            return 200, Raw([("Content-Type", ctype), ("Cache-Control", "public, max-age=86400")], data)
        for verb, pattern, name in self.table:
            found = pattern.match(path)
            if found and verb == method:
                break
        else:
            raise BoardError(404, "not_found", f"no route: {method} {path}")
        if name == "webhook":
            key = unquote(found.group(1))
            if key not in self.webhooks:
                raise BoardError(404, "not_found", f"no sync entry {key} on this board")
            return 200, self.webhooks[key](headers, read_body())
        if name == "wake":
            woke = self.watchers.match_new()
            return 200, {"ok": True, "ran": len(woke)}
        caller = self.caller(dict(headers, **{":method": method}))
        query = Query(parts.query)
        body = None
        if name == "upload":
            body = (headers, read_body())
        elif method == "POST":
            raw = read_body()
            if raw:
                try:
                    body = json.loads(raw)
                except ValueError:
                    raise invalid("the body isn't JSON") from None
        args = [unquote(group) for group in found.groups()]
        return getattr(self, "route_" + name)(caller, query, body, *args)

    def route_me(self, caller, query, body):
        return 200, self.board.me(caller)

    def route_channels(self, caller, query, body):
        query.only("prefix", "after", "limit")
        return 200, self.board.channels(caller, query.one("prefix"), query.one("after"), query.number("limit", 1, 500))

    def route_create_channel(self, caller, query, body):
        return self.board.create_channel(caller, body)

    def route_actors(self, caller, query, body):
        query.only("id")
        ids = query.many("id") or None
        if ids is not None and len(ids) > 100:
            raise invalid("name at most 100 actors")
        return 200, self.board.actors(ids)

    def route_channel_messages(self, caller, query, body):
        query.only("channel", "after", "limit")
        channel = query.one("channel")
        if channel is None:
            raise invalid("channel is required")
        return 200, self.board.channel_messages(caller, channel, query.one("after"), query.number("limit", 1, 500))

    def route_post(self, caller, query, body):
        return 201, self.board.post(caller, body)

    def route_thread(self, caller, query, body, ref):
        query.only("after", "limit")
        return 200, self.board.thread(caller, ref, query.one("after"), query.number("limit", 1, 500))

    def route_edit(self, caller, query, body, ref):
        return 200, self.board.edit(caller, ref, body)

    def route_delete(self, caller, query, body, ref):
        return 200, self.board.delete(caller, ref, body)

    def route_react(self, caller, query, body, ref):
        return 200, self.board.react(caller, ref, body)

    def route_label(self, caller, query, body, ref):
        return 200, self.board.label(caller, ref, body)

    def route_posted(self, caller, query, body, client_id):
        return 200, self.board.posted(caller, client_id)

    def route_threads(self, caller, query, body):
        query.only("channel", "re", "by", "mentions", "label", "from", "text", "after", "before", "limit")
        before, after = query.one("before"), query.one("after")
        if before is not None and after is not None:
            raise invalid("`before` pages back from a page's `older`, and `after` reads forward: pass one")
        return 200, self.board.threads(caller, query.filters(), after, before, query.number("limit", 1, 500))

    def events_args(self, query: Query):
        query.only("channel", "re", "by", "mentions", "label", "from", "text", "after", "wait", "all", "last")
        wait = query.one("wait")
        try:
            wait_s = float(wait) if wait is not None else 0.0
        except ValueError:
            raise invalid("wait is a number of seconds") from None
        if not 0 <= wait_s <= 300:
            raise invalid("wait is between 0 and 300")
        last = query.number("last", 1, 100)
        if last is not None and (query.one("after") is not None or wait is not None):
            raise invalid("`last` reads the newest events at once: it takes no `after` or `wait`")
        include_all = rules.flag(query.one("all"), "all") if query.one("all") is not None else False
        return query.filters(), query.one("after"), wait_s, include_all, last

    def route_events(self, caller, query, body):
        filters, after, wait, include_all, last = self.events_args(query)
        return 200, self.board.events(caller, filters, after, wait, include_all, last)

    def route_tasks(self, caller, query, body):
        query.only("channel", "state", "label", "by", "owner", "for", "needs", "after", "limit", "latest")
        latest = rules.flag(query.one("latest"), "latest") if query.one("latest") is not None else False
        if latest and query.one("after") is not None:
            raise invalid("`latest` reads every task to find the last active: it takes no `after`")
        labels = query.many("label")
        listed = {"channel": query.one("channel"), "state": query.one("state"), "by": query.one("by"),
                  "owner": query.one("owner"), "for": query.one("for"), "needs": query.one("needs"),
                  "after": query.one("after"), "limit": query.number("limit", 1, 500), "latest": latest,
                  "label": rules.label_filters(labels) if labels else None}
        return 200, self.tasks.listing(caller, listed)

    def route_create_task(self, caller, query, body):
        return self.tasks.create(caller, body)

    def route_create_tasks(self, caller, query, body):
        return self.tasks.create_many(caller, body)

    def route_created_tasks(self, caller, query, body, client_id):
        query.only("request")
        return 200, self.tasks.created(caller, client_id, query.one("request"))

    def route_claim_ready(self, caller, query, body):
        return 200, self.tasks.claim_ready(caller, body)

    def route_task_verb(self, caller, query, body, ref, verb):
        tasks = self.tasks
        if verb == "claim":
            return 200, tasks.claim(caller, ref, body)
        if verb == "renew":
            return 200, tasks.renew(caller, ref, body)
        if verb in ("release", "complete", "fail"):
            return 200, tasks.settle(caller, ref, body, {"release": "task.released", "complete": "task.completed",
                                                         "fail": "task.failed"}[verb])
        if verb == "block":
            return 200, tasks.block(caller, ref, body)
        if verb == "unblock":
            return 200, tasks.unblock(caller, ref)
        if verb == "reopen":
            return 200, tasks.reopen(caller, ref)
        if verb == "assign":
            return 200, tasks.assign(caller, ref, body)
        if verb == "needs":
            return 200, tasks.needs(caller, ref, body)
        return 200, tasks.cancel(caller, ref, body)

    def route_watchers(self, caller, query, body):
        return 200, self.watchers.listing(caller)

    def route_register(self, caller, query, body):
        return 200, self.watchers.register(caller, body)

    def route_matches(self, caller, query, body):
        query.only("limit", "wait")
        wait = query.one("wait")
        try:
            wait_s = float(wait) if wait is not None else 0.0
        except ValueError:
            raise invalid("wait is a number of seconds") from None
        if not 0 <= wait_s <= 25:
            raise invalid("wait is 0 to 25 seconds")
        return 200, self.watchers.matches(caller, query.number("limit", 1, 50) or 10, wait_s)

    def route_ack(self, caller, query, body, match_id):
        return 200, self.watchers.ack(caller, match_id, body)

    def route_sync_import(self, caller, query, body):
        return 200, self.sync.import_write(caller, body)

    def route_sync_receipt(self, caller, query, body):
        return 200, self.sync.receipt(caller, body)

    def route_sync_thread(self, caller, query, body, thread):
        return 200, self.sync.sync_thread(caller, thread)

    def route_sync_find(self, caller, query, body):
        query.only("post", "thread", "message")
        return 200, self.sync.find(caller, query.one("post"), query.one("thread"), query.one("message"))

    def route_sync_copies(self, caller, query, body):
        query.only("message")
        refs = query.many("message")
        if not 1 <= len(refs) <= 100:
            raise invalid("name 1 to 100 messages")
        return 200, self.sync.copies(caller, refs)

    def route_synced(self, caller, query, body, ref):
        return 200, self.sync.synced(caller, ref)

    def route_attach_sync(self, caller, query, body, ref):
        target = (body or {}).get("target")
        return 200, self.sync.receipt(caller, {"kind": "thread", "message": ref, "target": target, "targetKind": "channel",
                                               "cause": "request"})

    def route_typing(self, caller, query, body, ref):
        body = rules.strict(body, {"status"})
        return 200, self.sync.typing(caller, ref, body.get("status"))

    def route_read_source(self, caller, query, body, key):
        query.only("target", "limit", "after")
        return 200, self.sync.read_source(caller, key, query.one("target") or "", query.number("limit", 1, 200) or 50,
                                          query.one("after"))

    def route_join_source(self, caller, query, body, key):
        body = rules.strict(body, {"target"})
        return 200, self.sync.join_source(caller, key, body.get("target") or "")

    def route_linked(self, caller, query, body):
        query.only("url")
        return 200, self.sync.linked(caller, query.one("url") or "")

    def route_inbox_push(self, caller, query, body, key):
        return 200, self.sync.push(caller, key, body)

    def route_inbox_next(self, caller, query, body, key):
        query.only("limit")
        return 200, self.sync.next(caller, key, query.number("limit", 1, 50) or 10)

    def route_inbox_ack(self, caller, query, body, key, item_id):
        return 200, self.sync.ack(caller, key, item_id, body)

    def route_inbox(self, caller, query, body, key):
        query.only("channel", "limit")
        return 200, self.sync.listing(caller, key, query.one("channel"), query.number("limit", 1, 500) or 50)

    def route_schedule(self, caller, query, body):
        return 201, self.schedules.create(caller, body)

    def route_schedules(self, caller, query, body):
        query.only("re", "channel", "by", "all")
        all_ = rules.flag(query.one("all"), "all") if query.one("all") is not None else False
        return 200, self.schedules.listing(caller, {"re": query.one("re"), "channel": query.one("channel"),
                                                    "by": query.one("by"), "all": all_})

    def route_cancel_schedule(self, caller, query, body, ref):
        return 200, self.schedules.cancel(caller, ref)

    def route_grants(self, caller, query, body):
        return 200, self.grants.listing(caller)

    def route_create_grant(self, caller, query, body):
        if not isinstance(body, dict):
            raise invalid("the body is a grant")
        grant = {k: v for k, v in body.items() if k != "lockMeOut"}
        return 200, {"grant": self.grants.create(caller, [grant], bool(body.get("lockMeOut")))[0]}

    def route_create_grants(self, caller, query, body):
        body = rules.strict(body, {"grants", "lockMeOut"})
        grants = body.get("grants")
        if not isinstance(grants, list) or not 1 <= len(grants) <= 16:
            raise invalid("grants is a list of 1 to 16 grants")
        return 200, {"grants": self.grants.create(caller, grants, bool(body.get("lockMeOut")))}

    def route_update_grant(self, caller, query, body, grant_id):
        return 200, self.grants.update(caller, grant_id, body)

    def route_revoke_grant(self, caller, query, body, grant_id):
        return 200, self.grants.revoke(caller, grant_id, body)

    def route_explain(self, caller, query, body):
        query.only("channel", "user", "project", "environment", "github", "workflow", "branch", "event", "oidc", "claim", "app")
        asked: Dict[str, object] = {k: query.one(k) for k in ("channel", "user", "project", "environment", "github", "workflow", "branch", "event", "oidc", "app")}
        claims = query.many("claim")
        if claims:
            asked["claim"] = claims
        if sum(asked[k] is not None for k in ("user", "project", "github", "oidc", "app")) > 1:
            raise invalid("name one principal: user, project, github, oidc, or app")
        return 200, self.explain_for(caller, asked)

    def explain_for(self, caller, asked: dict) -> dict:
        return self.grants.explain(caller, asked)

    def route_schemas(self, caller, query, body):
        return 200, self.schemas.listing()

    def route_schema(self, caller, query, body, schema_id):
        return 200, {"schema": self.schemas.one(schema_id)}

    def route_create_schema(self, caller, query, body):
        return 200, self.schemas.register(caller, body, now_iso())

    def route_upload(self, caller, query, body):
        headers, data = body
        return 201, self.files.upload(caller, headers, data)

    def route_attachment(self, caller, query, body, file_id):
        headers, data = self.files.download(caller, file_id)
        return 200, Raw(headers, data)


def handler_for(api: Api, public_origin: Optional[str], pages: Optional[Callable] = None,
                resolve_api: Optional[Callable[[str], Optional[Api]]] = None):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "herdctrl-board"

        def log_message(self, *args):
            pass

        def origin(self) -> str:
            return public_origin or f"http://{self.headers.get('Host', '127.0.0.1')}"

        def send_json(self, status: int, body: object) -> None:
            if isinstance(body, Raw):
                self.send_response(status)
                for key, value in body.headers:
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body.data)))
                self.end_headers()
                self.wfile.write(body.data)
                return
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def dispatch(self) -> None:
            headers = {k.lower(): v for k, v in self.headers.items()}
            length = int(headers.get("content-length") or 0)
            read_body = lambda: self.rfile.read(length) if length else b""
            try:
                parts = urlsplit(self.path)
                if pages is not None:
                    page = pages(self.command, parts.path, parse_qs(parts.query), headers, read_body)
                    if page is not None:
                        return self.send_json(*page)
                target_api = (resolve_api(parts.path) if resolve_api is not None else None) or api
                if (self.command == "GET" and "text/event-stream" in headers.get("accept", "")
                        and parts.path == target_api.mount + "/events"):
                    return self.stream(target_api, headers)
                status, body = target_api.handle(self.command, self.path, headers, read_body, self.origin())
                self.send_json(status, body)
            except BoardError as error:
                self.send_json(error.status, error.body())
            except Exception as error:
                self.send_json(500, {"error": {"code": "internal", "message": f"{type(error).__name__}: {error}"}})

        def stream(self, target_api: Api, headers: dict) -> None:
            caller = target_api.caller(headers)
            query = Query(urlsplit(self.path).query)
            filters, after, _, include_all, _ = target_api.events_args(query)
            start = headers.get("last-event-id") or after
            cursor = target_api.board.events(caller, filters, start, 0, include_all, None)["cursor"] if start else str(target_api.board.log.head())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            if start:
                cursor = start
            deadline = time.monotonic() + SSE_SECONDS
            while time.monotonic() < deadline:
                page = target_api.board.events(caller, filters, cursor, min(5.0, deadline - time.monotonic()), include_all, None)
                for event in page["events"]:
                    self.wfile.write(f"id: {event['cursor']}\nevent: message\ndata: {json.dumps(event)}\n\n".encode())
                cursor = page["cursor"]
                self.wfile.write(b": keep-alive\n\n")
                self.wfile.flush()

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = dispatch

    return Handler


def serve(directory: Path, host: str, port: int, mount: str = "/api/board", public_origin: Optional[str] = None,
          token_file: Optional[Path] = None, handle: Optional[str] = None) -> None:
    """Serve one board from `directory`, writing an owner token to `token_file` the first time."""
    log = Log(directory / "board.sqlite3")
    origin = public_origin or f"http://{host}:{port}"
    board = Board(log, origin + mount)
    api = Api(board, mount)
    if token_file is not None and not token_file.exists():
        name = handle or "owner"
        token = issue_token(log, f"local:user:{name}", "person", name, name)
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(json.dumps({"url": origin + mount, "token": token, "handle": name}))
        token_file.chmod(0o600)
    print(f"serving a board at {origin}{mount}, its log in {directory}", flush=True)
    run_server(api, host, port, public_origin)


def run_server(api: Api, host: str, port: int, public_origin: Optional[str], pages: Optional[Callable] = None,
               resolve_api: Optional[Callable[[str], Optional[Api]]] = None) -> None:
    server = ThreadingHTTPServer((host, port), handler_for(api, public_origin, pages, resolve_api))
    server.daemon_threads = True
    server.serve_forever()
