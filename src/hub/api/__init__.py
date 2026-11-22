import json
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from contract import SCHEMAS, parse
from hub import board, conflicts, decisions, delivery, events, mcp, network, registry, reports, watcher, webhooks
from hub.db import transaction
from contract.platform import PastorError, log_event

ROLES = frozenset({"owner", "agent", "hosted", "frontend"})
MAX_BODY = 1024 * 1024
STATUS = {
    "invalid_input": 400, "unauthorized": 401, "forbidden": 403, "not_found": 404,
    "claim_lost": 409, "task_claimed": 409, "record_required": 409, "act_not_allowed": 409, "invalid_state": 409,
    "board_refused": 502, "board_unavailable": 503,
    "internal_error": 500, "not_built": 501, "database_error": 503,
}
PING = b": ping\n\n"


class Route(NamedTuple):
    method: str
    path: str
    roles: FrozenSet[str]
    scope: Any
    schema: Optional[str]
    handler: Callable[..., Any]
    raw: bool


class Context(NamedTuple):
    db: Any
    caller: Any
    query: Dict[str, str]
    repo: Optional[str] = None


def _route(entry: dict, owner: str) -> Route:
    where = f"{owner} route {entry.get('method')} {entry.get('path')}"
    unknown = set(entry) - set(Route._fields)
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
    route = Route(entry.get("method"), entry.get("path"), frozenset(entry.get("roles", ())), entry.get("scope"),
                  entry.get("schema"), entry.get("handler"), bool(entry.get("raw", False)))
    if route.method not in ("GET", "POST") or not str(route.path).startswith("/"):
        raise ValueError(f"{where}: method must be GET or POST and path must start with /")
    if not route.roles or not route.roles <= ROLES:
        raise ValueError(f"{where}: roles must be a non-empty subset of {sorted(ROLES)}")
    if route.scope not in (network.SPACE, network.OWN) and not callable(route.scope):
        raise ValueError(f"{where}: scope must be {network.SPACE!r}, {network.OWN!r} for the agent token's repository, "
                         "or a function (tx, ctx, body) naming the repository the request concerns")
    if route.scope == network.OWN and not route.roles <= set(registry.AGENT_ROLES):
        raise ValueError(f"{where}: scope {network.OWN!r} is for routes only agent and hosted tokens call")
    if route.schema is not None and route.schema not in SCHEMAS:
        raise ValueError(f"{where}: schema {route.schema} is not in contract/schemas")
    if not route.raw and (route.method == "POST") != (route.schema is not None):
        raise ValueError(f"{where}: a JSON POST route names the schema of its body, and a GET route names none")
    if not callable(route.handler):
        raise ValueError(f"{where}: handler is not callable")
    return route


def _route_table(sources: Iterable[Tuple[str, List[dict]]]) -> Dict[Tuple[str, str], Route]:
    table: Dict[Tuple[str, str], Route] = {}
    owners: Dict[Tuple[str, str], str] = {}
    for owner, entries in sources:
        for entry in entries:
            route = _route(entry, owner)
            key = (route.method, route.path)
            if key in table:
                raise ValueError(f"{route.method} {route.path} is defined by both {owners[key]} and {owner}")
            table[key], owners[key] = route, owner
    return table


def component_routes() -> List[Tuple[str, List[dict]]]:
    return [("hub-api", ROUTES), ("registry", registry.ROUTES), ("delivery", delivery.ROUTES),
            ("decisions", decisions.ROUTES), ("follower", board.ROUTES), ("conflicts", conflicts.ROUTES),
            ("webhooks", webhooks.ROUTES), ("remote-mcp", mcp.ROUTES), ("reports", reports.ROUTES),
            ("network", network.ROUTES)]


def component_ticks() -> List[Tuple[str, Callable[[Any], None]]]:
    return [("registry.expire_presence", registry.expire_presence), ("delivery.expire_due", delivery.expire_due),
            ("watcher.watch_tick", watcher.watch_tick), ("decisions.tick", decisions.tick),
            ("conflicts.tick", conflicts.tick), ("webhooks.deliver_wakes", webhooks.deliver_wakes)]


class HubServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: Tuple[str, int], db, routes: Dict[Tuple[str, str], Route],
                 ticks: List[Tuple[str, Callable[[Any], None]]], ping_s: float):
        super().__init__(address, _Handler)
        self.db, self.routes, self.ticks, self.ping_s = db, routes, ticks, ping_s
        self.stop = threading.Event()

    def tick(self) -> None:
        for name, front_door in self.ticks:
            try:
                front_door(self.db)
            except NotImplementedError:
                pass
            except Exception as exc:
                log_event("tick.failed", front_door=name, error=repr(exc), trace=traceback.format_exc())

    def start_ticker(self, interval_s: float = 1.0) -> threading.Thread:
        def run() -> None:
            while not self.stop.wait(interval_s):
                self.tick()

        thread = threading.Thread(target=run, name="pastor-ticker", daemon=True)
        thread.start()
        return thread

    def start_follower(self, wait_s: float = 5.0) -> threading.Thread:
        thread = threading.Thread(target=board.follow, args=(self.db, self.stop, wait_s), name="pastor-follower",
                                  daemon=True)
        thread.start()
        return thread

    def shutdown(self) -> None:
        self.stop.set()
        super().shutdown()


def create_server(db, host: str, port: int, *, ping_s: float = 15.0,
                  routes: Optional[Iterable[Tuple[str, List[dict]]]] = None,
                  ticks: Optional[Iterable[Tuple[str, Callable[[Any], None]]]] = None) -> HubServer:
    table = _route_table(component_routes() if routes is None else routes)
    return HubServer((host, port), db, table, list(component_ticks() if ticks is None else ticks), ping_s)


def _match(routes: Dict[Tuple[str, str], Route], method: str, path: str) -> Tuple[Optional[Route], Dict[str, str]]:
    route = routes.get((method, path))
    if route is not None:
        return route, {}
    parts = path.split("/")
    for (verb, template), candidate in routes.items():
        pattern = template.split("/")
        if verb != method or "{" not in template or len(pattern) != len(parts):
            continue
        params = {}
        for want, got in zip(pattern, parts):
            if want.startswith("{") and want.endswith("}") and got:
                params[want[1:-1]] = unquote(got)
            elif want != got:
                break
        else:
            return candidate, params
    return None, {}


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


class _Handler(BaseHTTPRequestHandler):
    server: HubServer

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def send_response(self, code: int, message: Optional[str] = None) -> None:
        self.responded = True
        super().send_response(code, message)

    def _handle(self) -> None:
        self.responded = False
        began = time.monotonic()
        path = urlsplit(self.path).path
        try:
            status = self._dispatch(path)
        except PastorError as exc:
            status = self._fail(STATUS.get(exc.code, 500), exc.as_dict())
        except NotImplementedError as exc:
            status = self._fail(501, PastorError("not_built", str(exc) or f"{path} is not built yet",
                                                 "This part of Pastor lands with a later build lane.").as_dict())
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            log_event("http.failed", method=self.command, path=path, error=repr(exc), trace=traceback.format_exc())
            status = self._fail(500, {"error": "internal_error", "message": "the hub failed on this request",
                                      "hint": "The hub log has the details."})
        log_event("http.request", method=self.command, path=path, status=status,
                  ms=round((time.monotonic() - began) * 1000, 1))

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

    def _dispatch(self, path: str) -> int:
        caller = self._authenticate()
        route, params = _match(self.server.routes, self.command, path)
        if route is None:
            raise PastorError("not_found", f"no route {self.command} {path}",
                              "See the Hub HTTP API table in contract/CONTRACT.md.")
        if caller.role not in route.roles:
            raise PastorError("forbidden", f"a {caller.role} token cannot call {self.command} {path}",
                              f"This route takes a token with role {', '.join(sorted(route.roles))}.")
        query = {key: values[-1] for key, values in parse_qs(urlsplit(self.path).query).items()}
        query.update(params)
        body = parse(route.schema, self._read_json()) if route.schema and not route.raw else None
        ctx = Context(self.server.db, caller, query)
        ctx = ctx._replace(repo=network.admit(ctx, route.scope, body))
        if route.raw:
            route.handler(ctx, self)
            return 200
        self._send_json(200, route.handler(ctx, body))
        return 200

    def _authenticate(self):
        token = _bearer(self.headers)
        if not token:
            raise PastorError("unauthorized", "missing bearer token", "Send the header Authorization: Bearer <token>.")
        with transaction(self.server.db, write=False) as tx:
            caller = registry.authenticate(tx, token)
        if caller is None:
            raise PastorError("unauthorized", "unknown token", "Use a token from pastor serve "
                              "--bootstrap-owner-tokens or from POST /v1/agents/register.")
        return caller

    def _read_json(self) -> Any:
        length = self.headers.get("Content-Length", "")
        size = int(length) if length.isdigit() else -1
        if not 0 < size <= MAX_BODY:
            raise PastorError("invalid_input", "the body must be JSON of 1 byte to 1 MiB with a Content-Length",
                              "Send one JSON object of at most 1 MiB.")
        try:
            return json.loads(self.rfile.read(size), parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise PastorError("invalid_input", f"the body is not JSON: {exc}", "Send one JSON object encoded as UTF-8.")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _fail(self, status: int, payload: dict) -> int:
        if self.responded:
            log_event("http.failed_after_response", path=self.path, error=payload.get("error"))
        else:
            self._send_json(status, payload)
        return status


def _bearer(headers) -> str:
    scheme, _, token = headers.get("Authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _stream_space(tx, ctx: Context, body: None) -> str:
    named = ctx.query.get("space")
    return registry.normalize_space(named) if named else ctx.caller.space or network.SPACE


def _events(ctx: Context, request: _Handler) -> None:
    space = ctx.repo if ctx.query.get("space") or ctx.caller.space else None
    request.send_response(200)
    request.send_header("Content-Type", "text/event-stream")
    request.send_header("Cache-Control", "no-store")
    request.send_header("X-Accel-Buffering", "no")
    request.end_headers()
    request.wfile.write(PING)
    server, token = request.server, _bearer(request.headers)

    def visible(tx, batch: List[dict]) -> Optional[List[dict]]:
        if registry.authenticate(tx, token) != ctx.caller or network.refused(tx, ctx.caller, ctx.repo):
            return None
        return [event for event in batch if delivery.may_stream(tx, ctx.caller, event)]

    for event in events.stream(ctx.db, space, request.headers.get("Last-Event-ID"), server.ping_s, server.stop,
                               visible):
        if event is None:
            request.wfile.write(PING)
        else:
            request.wfile.write(f"id: {event['id']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode())


ROUTES = [
    {"method": "GET", "path": "/v1/events", "scope": _stream_space, "roles": tuple(ROLES), "raw": True,
     "handler": _events},
]
