import inspect
import json
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .store import BoardError


ACTIONS = frozenset(("add", "list", "show", "claim", "note", "ask", "answer", "renew", "done", "fail",
                     "reopen", "next_notification", "ack_notification", "next_wake", "ack_wake"))
USER_AGENT = "OpenAI File Downloader, XaiImageApiFetch/1.0"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Return None so urllib stops before forwarding the board token to newurl."""
        return None


def call_remote(url, token, action, params):
    """Call action at the board's base URL using token for bearer authentication.

    params maps operation argument names to JSON values. Return the decoded
    result, including None for an empty claim. Server-reported board errors
    become BoardError with the original code, message, and optional hint.
    """
    if urlsplit(url).scheme not in ("http", "https"):
        raise BoardError("invalid_input", "board URL must use http or https")
    request = Request(
        f"{url.rstrip('/')}/v1/{action}", data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}",
                 "User-Agent": USER_AGENT},
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            error = json.load(exc)
        except (UnicodeError, ValueError):
            error = {}
        if isinstance(error, dict) and "error" in error and "message" in error:
            raise BoardError(error["error"], error["message"], error.get("hint")) from exc
        raise BoardError("remote_error", f"board returned HTTP {exc.code}") from exc
    except (OSError, URLError, ValueError) as exc:
        raise BoardError("remote_error", str(exc)) from exc


def create_server(board, host, port, token):
    """Bind a threaded HTTP server to host and port for operations on board.

    Requests authenticate with the shared bearer token. Port 0 asks the OS
    to choose a port. The caller gets the bound server, can read its
    server_address, and owns its serving loop and shutdown.
    """
    expected = f"Bearer {token}".encode()

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not secrets.compare_digest(self.headers.get("Authorization", "").encode(), expected):
                self.respond(401, {"error": "unauthorized", "message": "invalid board token"})
                return
            action = self.path.removeprefix("/v1/")
            if self.path != f"/v1/{action}" or action not in ACTIONS:
                self.respond(404, {"error": "not_found", "message": "unknown operation"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 1024 * 1024:
                    raise ValueError("expected a JSON body up to 1 MiB")
                params = json.loads(self.rfile.read(size))
                if not isinstance(params, dict):
                    raise ValueError("expected a JSON object")
                operation = getattr(board, action)
                inspect.signature(operation).bind(**params)
                payload = operation(**params)
            except BoardError as exc:
                status = {"not_found": 404, "claim_lost": 409, "invalid_state": 409,
                          "schema_version": 500}.get(exc.code, 400)
                self.respond(status, exc.as_dict())
                return
            except (TypeError, ValueError, RecursionError) as exc:
                self.respond(400, {"error": "invalid_input", "message": str(exc)})
                return
            except sqlite3.Error as exc:
                self.respond(503, {"error": "database_error", "message": str(exc)})
                return
            self.respond(200, payload)

    return ThreadingHTTPServer((host, port), Handler)
