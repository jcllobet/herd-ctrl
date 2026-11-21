import json
import os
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
          "upstream_error": 503}
MAX_BODY = 1024 * 1024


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
    """Return the viewer file for a path below the board prefix, or None for any other path."""
    if name not in FILES:
        return None
    filename, kind = FILES[name]
    return 200, [("Content-Type", f"{kind}; charset=utf-8"), ("Cache-Control", "no-store")], (UI / filename).read_bytes()


def board_api(rest, method, headers, read_body, operation, about):
    """Answer the viewer's JSON API under a board prefix, or return None for a non-API path.

    rest is the path after the prefix, such as "api/board". operation(name, **params) runs a
    board operation for the signed-in viewer. about is merged into the snapshot response.
    read_body(limit) returns at most limit bytes of the request body. Writes must be
    same-origin JSON, which a cross-site form or script cannot send with the viewer's cookie.
    """
    try:
        if method == "GET" and rest == "api/board":
            return reply(200, {**about, "tasks": operation("snapshot")})
        if method != "POST" or not rest.startswith("api/"):
            return None
        action = rest.removeprefix("api/")
        origin = headers.get("Origin")
        if not origin or urlsplit(origin).netloc != headers.get("Host"):
            return reply(403, {"error": "forbidden", "message": "cross-origin write refused"})
        if action not in WRITES or headers.get("Content-Type") != "application/json":
            return reply(404, {"error": "not_found", "message": "unknown operation"})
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
