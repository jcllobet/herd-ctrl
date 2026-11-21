import json
import os
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from .store import BoardError

UI = Path(os.environ.get("TASKBOARD_UI_DIR") or Path(__file__).resolve().parents[1] / "board-ui")
FILES = {"": ("index.html", "text/html"), "app.js": ("app.js", "text/javascript"), "style.css": ("style.css", "text/css")}
WRITES = {
    "add": ("instruction", "needs", "target"),
    "note": ("task", "text", "author"),
    "answer": ("request", "text", "author"),
    "reopen": ("task", "author"),
}
STATUS = {"unauthorized": 401, "forbidden": 403, "not_found": 404, "claim_lost": 409, "invalid_state": 409,
          "read_only": 405, "upstream_error": 503}
MAX_BODY = 1024 * 1024
BOARD_PATH = re.compile(r"api/boards/(0|[1-9][0-9]{0,18})/([a-z]+)")


def reply(status, payload, headers=()):
    return status, [("Content-Type", "application/json"), ("Cache-Control", "no-store"), *headers], json.dumps(payload).encode()


def failure(exc):
    if isinstance(exc, BoardError):
        return reply(STATUS.get(exc.code, 400), exc.as_dict())
    if isinstance(exc, sqlite3.Error):
        return reply(503, {"error": "database_error", "message": str(exc)})
    return reply(400, {"error": "invalid_input", "message": str(exc)})


def redirect(location, headers=()):
    return 302, [("Location", location), ("Cache-Control", "no-store"), *headers], b""


def static(name):
    """Return the viewer file for name ("" for the page), or None for any other name."""
    if name not in FILES:
        return None
    filename, kind = FILES[name]
    return 200, [("Content-Type", f"{kind}; charset=utf-8"), ("Cache-Control", "no-store")], (UI / filename).read_bytes()


def viewer_api(rest, method, headers, read_body, me, open_board):
    """Answer the viewer's JSON API, or return None for a path outside it.

    rest is the request path without its leading slash. me is the payload for GET api/me:
    the viewer's identity and the repositories they may open, each {"id", "name", "board"}.
    open_board(id) returns (operation, writable) for a repository in that list, where
    operation(name, **params) runs one board operation, or raises BoardError. Writes must be
    same-origin JSON, which a cross-site form or script cannot send with the viewer's cookie.
    """
    try:
        if rest == "api/me" and method == "GET":
            return reply(200, me)
        match = BOARD_PATH.fullmatch(rest)
        if not match:
            return None
        rid, action = int(match[1]), match[2]
        if method == "GET" and action == "board":
            operation, _ = open_board(rid)
            return reply(200, {"tasks": operation("snapshot")})
        if method != "POST":
            return None
        origin = headers.get("Origin")
        if not origin or urlsplit(origin).netloc != headers.get("Host"):
            return reply(403, {"error": "forbidden", "message": "cross-origin write refused"})
        if action not in WRITES or headers.get("Content-Type") != "application/json":
            return reply(404, {"error": "not_found", "message": "unknown operation"})
        operation, writable = open_board(rid)
        if not writable:
            raise BoardError("read_only", "this viewer is read-only; use the taskboard CLI")
        size = int(headers.get("Content-Length", "0"))
        if not 0 < size <= MAX_BODY:
            raise ValueError("expected a JSON body up to 1 MiB")
        body = json.loads(read_body(size))
        if not isinstance(body, dict):
            raise ValueError("expected a JSON object")
        params = {key: body[key] for key in WRITES[action] if body.get(key) not in (None, "", [])}
        if action != "add":
            params["actor_type"] = "human"
        return reply(200, operation(action, **params))
    except (BoardError, sqlite3.Error, OSError, TypeError, ValueError) as exc:
        return failure(exc)
