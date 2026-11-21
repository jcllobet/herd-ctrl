#!/usr/bin/env python3
import argparse
import json
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from taskboard_core.store import Board, BoardError

STATIC = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/style.css": "style.css"}
WRITES = {
    "add": ("instruction", "needs", "target"),
    "note": ("task", "text", "author"),
    "answer": ("request", "text", "author"),
    "reopen": ("task", "author"),
}
STATUS = {"unauthorized": 401, "forbidden": 403, "not_found": 404, "claim_lost": 409, "invalid_state": 409}


def connect(db, url):
    """Return an operation caller and a display location for a local file or a remote board.

    A remote board uses TASKBOARD_TOKEN when set, otherwise the saved taskboard login session.
    """
    if url:
        from taskboard_core import session
        from taskboard_core.remote import call_remote

        def remote(name, **params):
            token = os.environ.get("TASKBOARD_TOKEN")
            endpoint, token = (url, token) if token else session.credential(url)
            return call_remote(endpoint, token, name, params)

        return remote, urlsplit(url).netloc
    board = Board(db)
    with board.connection():
        pass
    return lambda name, **params: getattr(board, name)(**params), str(Path(*Path(db).resolve().parts[-2:]))


def snapshot(operation, workers):
    """Read every task with its prerequisites and notes, fetching details concurrently."""
    tasks = operation("list")
    ids = [task["id"] for task in tasks]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        details = list(pool.map(lambda task: operation("show", task=task), ids))
    for task, detail in zip(tasks, details):
        task["needs"] = [need["id"] for need in detail["needs"]]
        task["notes"] = detail["notes"]
    return tasks


def make_handler(operation, name, where, workers):
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def respond(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def fail(self, exc):
            if isinstance(exc, BoardError):
                self.respond(STATUS.get(exc.code, 400), exc.as_dict())
            elif isinstance(exc, sqlite3.Error):
                self.respond(503, {"error": "database_error", "message": str(exc)})
            else:
                self.respond(400, {"error": "invalid_input", "message": str(exc)})

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/board":
                try:
                    self.respond(200, {"name": name, "at": where, "tasks": snapshot(operation, workers)})
                except (BoardError, sqlite3.Error, OSError) as exc:
                    self.fail(exc)
                return
            if path not in STATIC:
                self.send_error(404)
                return
            body = (HERE / STATIC[path]).read_bytes()
            kind = {"html": "text/html", "js": "text/javascript", "css": "text/css"}[STATIC[path].rsplit(".", 1)[1]]
            self.send_response(200)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            action = urlsplit(self.path).path.removeprefix("/api/")
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                self.respond(403, {"error": "forbidden", "message": "cross-origin write refused"})
                return
            if action not in WRITES or self.headers.get("Content-Type") != "application/json":
                self.respond(404, {"error": "not_found", "message": "unknown operation"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 1024 * 1024:
                    raise ValueError("expected a JSON body up to 1 MiB")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
                params = {key: body[key] for key in WRITES[action] if body.get(key) not in (None, "", [])}
                if action != "add":
                    params["actor_type"] = "human"
                self.respond(200, operation(action, **params))
            except (BoardError, sqlite3.Error, OSError, TypeError, ValueError) as exc:
                self.fail(exc)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Serve the taskboard inspector UI.")
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument("--db", help="local SQLite path (default: TASKBOARD_DB or .taskboard.sqlite3)")
    storage.add_argument("--url", help="remote board URL (default: TASKBOARD_URL)")
    parser.add_argument("--name", default="taskboard", help="board name shown in the sidebar")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8200)
    args = parser.parse_args()
    url = args.url or (None if args.db else os.environ.get("TASKBOARD_URL"))
    db = args.db or os.environ.get("TASKBOARD_DB") or ".taskboard.sqlite3"
    try:
        operation, where = connect(db, url)
    except (BoardError, sqlite3.Error, OSError) as exc:
        print(f"cannot open board {url or db}: {exc}", file=sys.stderr)
        return 1
    handler = make_handler(operation, args.name, where, 8 if url else 2)
    with ThreadingHTTPServer((args.bind, args.port), handler) as server:
        host, port = server.server_address
        print(f"http://{host}:{port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
