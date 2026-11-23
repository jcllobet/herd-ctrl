import hmac
import json
import os
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Union
from urllib.parse import parse_qs, urlsplit

from local.daemon import local_api
from local.daemon.client import KEY_HEADER, ensure_key
from local.daemon.hooks import HOOKS, Reply, Request, wait
from contract.platform import PastorError, log_event

MAX_BODY = 32 * 1024 * 1024
STALL_S = 2.0


class DaemonServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, daemon, port: int):
        super().__init__(("127.0.0.1", port), _Handler)
        self.d = daemon
        self.key = ensure_key(daemon.home)
        self.hosts = {f"127.0.0.1:{self.server_address[1]}", f"localhost:{self.server_address[1]}"}
        self.beat = time.monotonic()

    def service_actions(self) -> None:
        self.beat = time.monotonic()

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d" % self.server_address[1]


def watchdog(server: DaemonServer, stop: threading.Event) -> None:
    lock = server.d.state.lock
    while not stop.wait(0.5):
        stalled = time.monotonic() - server.beat > STALL_S
        if lock.acquire(timeout=STALL_S):
            lock.release()
        else:
            stalled = True
        if stalled and not stop.is_set():
            log_event("daemon.watchdog", state="stalled, exiting")
            os._exit(3)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60
    server: DaemonServer

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def _handle(self) -> None:
        began = time.monotonic()
        url = urlsplit(self.path)
        refused = self._refused()
        if refused:
            log_event("daemon.refused", route=url.path, status=refused[0], error=refused[1]["error"])
            self.close_connection = True
            self._send(*refused)
            return
        query = {key: values[-1] for key, values in parse_qs(url.query).items()}
        body = self._body()
        route = HOOKS.get((self.command, url.path))
        if route is not None:
            self._hook(route, url.path, query, body, began)
        elif self.command == "GET" and url.path == "/status":
            self._send(200, {**self.server.d.status(), "pid": os.getpid(), "url": self.server.url})
        elif self.command == "POST" and url.path == "/takeover/stop":
            try:
                self._send(200, self.server.d.takeovers.stop(str(body.get("task") or "")))
            except PastorError as exc:
                self._send(404, exc.as_dict())
        elif self.command == "POST" and url.path.startswith("/local/"):
            try:
                self._send(*local_api.handle(self.server.d, url.path[len("/local/"):], body))
            except Exception as exc:
                log_event("daemon.local_failed", route=url.path, error=repr(exc))
                self._send(500, {"error": "internal_error", "message": "the daemon failed on this call",
                                 "hint": "The daemon log has the details."})
        else:
            self._send(404, {"error": "not_found", "message": f"no route {self.command} {url.path}",
                             "hint": "See Daemon local API in contract/CONTRACT.md."})

    def _refused(self):
        if self.headers.get("Origin") is not None or self.headers.get("Host") not in self.server.hosts:
            return 403, {"error": "forbidden", "message": "the daemon answers only local programs, not web pages",
                         "hint": "Call it from this laptop at 127.0.0.1, without an Origin header."}
        kind = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if self.command == "POST" and kind != "application/json":
            return 415, {"error": "invalid_input", "message": "the daemon takes only application/json",
                         "hint": "Send Content-Type: application/json."}
        given = self.headers.get(KEY_HEADER, "").encode()
        if not hmac.compare_digest(given, self.server.key.encode()):
            return 401, {"error": "unauthorized", "message": "the daemon key is missing or wrong",
                         "hint": f"Send the {KEY_HEADER} header from PASTOR_HOME/daemon.key, as pastor install "
                                 "sets the hooks and the MCP server to do."}
        return None

    def _hook(self, route, path: str, query: dict, body: dict, began: float) -> None:
        d = self.server.d
        if query.get("session") and not body.get("session_id"):
            body["session_id"] = query["session"]
        try:
            reply = route(d, Request(query, body, self._alive))
        except Exception as exc:
            log_event("daemon.hook_failed", route=path, error=repr(exc))
            reply = Reply("" if route is wait else {})
        written = self._send(200, reply.body)
        if reply.delivered:
            s, entries, via = reply.delivered
            if written:
                d.delivered(s, entries, via)
            else:
                d.state.give_back(entries)
        log_event("daemon.hook", route=path, harness=query.get("harness"), session=body.get("session_id"),
                  tool=body.get("tool_name"), subagent=bool(body.get("agent_id")),
                  ms=round((time.monotonic() - began) * 1000, 1))

    def _body(self) -> dict:
        length = self.headers.get("Content-Length", "")
        size = int(length) if length.isdigit() else 0
        if not size:
            return {}
        raw = self.rfile.read(min(size, MAX_BODY + 1))
        if size > MAX_BODY:
            self.close_connection = True
            return {}
        try:
            body = json.loads(raw)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return {}
        return body if isinstance(body, dict) else {}

    def _alive(self) -> bool:
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if not readable:
                return True
            return self.connection.recv(1, socket.MSG_PEEK) != b""
        except (OSError, ValueError):
            return False

    def _send(self, status: int, payload: Union[dict, list, str, None]) -> bool:
        if isinstance(payload, str):
            body, kind = payload.encode(), "text/plain; charset=utf-8"
        else:
            body, kind = json.dumps(payload, ensure_ascii=False).encode(), "application/json"
        try:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            return True
        except (OSError, ValueError):
            self.close_connection = True
            return False
