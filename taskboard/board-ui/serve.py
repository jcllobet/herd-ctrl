#!/usr/bin/env python3
import argparse
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from taskboard_core.store import Board, BoardError
from taskboard_core.web import reply, static, viewer_api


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


def make_handler(operation, name, where):
    me = {"login": None, "at": where, "readonly": False, "repos": [{"id": 0, "name": name, "board": True}]}

    def open_board(rid):
        if rid != 0:
            raise BoardError("not_found", "this local viewer serves one board, with ID 0")
        return operation, True

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def answer(self, method):
            path = urlsplit(self.path).path.removeprefix("/")
            found = (static(path) if method == "GET" else None) or \
                viewer_api(path, method, self.headers, self.rfile.read, me, open_board) or \
                reply(404, {"error": "not_found", "message": "unknown page"})
            status, headers, body = found
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.answer("GET")

        def do_POST(self):
            self.answer("POST")

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Serve the taskboard viewer for a local or remote board.")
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
    with ThreadingHTTPServer((args.bind, args.port), make_handler(operation, args.name, where)) as server:
        host, port = server.server_address
        print(f"http://{host}:{port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
