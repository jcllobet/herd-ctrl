import json
import os
import shutil
import tempfile
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock
from urllib.error import HTTPError

from boardlink import Board
from hub.api import create_server
from hub.db import open_db, transaction
from hub.network import found
from hub.registry import register_agent
from tests.fake_board import FakeBoard


def wait_for(predicate, timeout: float = 8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition not met within %.1fs" % timeout)


def logged(db, *types: str) -> List[dict]:
    with transaction(db, write=False) as tx:
        rows = tx.execute("SELECT type, actor, thread, data FROM events ORDER BY id").fetchall()
    return [{"type": t, "actor": a, "thread": th, "data": json.loads(d)} for t, a, th, d in rows
            if not types or t in types]


def with_board(test, db, board: Optional[FakeBoard] = None) -> FakeBoard:
    board = board or FakeBoard()
    test.addCleanup(board.close)
    db.board = Board(board.url, board.token)
    return board


def board_env(test) -> None:
    board = FakeBoard()
    test.addCleanup(board.close)
    folder = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, folder, True)
    token_file = os.path.join(folder, "board-token")
    with open(token_file, "w") as out:
        out.write(board.token)
    patch = mock.patch.dict(os.environ, {"PASTOR_BOARD_URL": board.url, "PASTOR_BOARD_TOKEN_FILE": token_file})
    patch.start()
    test.addCleanup(patch.stop)


class LiveHub:
    def __init__(self, owners=("jesus", "jan"), ping_s: float = 15.0, routes=None, ticks=None, board=None,
                 port: int = 0):
        self._folder = tempfile.TemporaryDirectory()
        self.db = open_db(os.path.join(self._folder.name, "hub.sqlite3"))
        self.board = board or FakeBoard()
        self._own_board = board is None
        self.db.board = Board(self.board.url, self.board.token)
        self.owner_tokens: Dict[str, str] = {}
        self.frontend_tokens: Dict[str, str] = {}
        with transaction(self.db) as tx:
            for owner in owners:
                self.owner_tokens[owner] = register_agent(tx, {"agent": owner, "owner": owner, "kind": "human"}, "owner")
                self.frontend_tokens[owner] = register_agent(
                    tx, {"agent": f"{owner}/frontend", "owner": owner, "kind": "human"}, "frontend")
                found(tx, owner)
        try:
            self.server = create_server(self.db, "127.0.0.1", port, ping_s=ping_s, routes=routes, ticks=ticks)
        except BaseException:
            self._folder.cleanup()
            raise
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        if self._own_board:
            self.board.close()
        self._folder.cleanup()

    def register(self, owner: str, agent: str, space: str = "demo", kind: str = "local_harness") -> str:
        card = {"agent": agent, "owner": owner, "space": space, "kind": kind}
        status, body = self.post("/v1/agents/register", card, self.owner_tokens[owner])
        assert status == 200, body
        return body["token"]

    def post(self, path: str, body: Any, token: Optional[str] = None, raw: Optional[bytes] = None,
             method: str = "POST") -> Tuple[int, Any]:
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = raw if raw is not None else json.dumps(body).encode()
        return _call(urllib.request.Request(self.url + path, data=data, headers=headers, method=method))

    def get(self, path: str, token: Optional[str] = None) -> Tuple[int, Any]:
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        return _call(urllib.request.Request(self.url + path, headers=headers))

    def stream(self, token: str, last_event_id: Optional[str] = None, space: Optional[str] = None,
               timeout: float = 5.0) -> "EventStream":
        headers = {"Authorization": f"Bearer {token}"}
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        query = f"?space={space}" if space else ""
        return EventStream(urllib.request.urlopen(
            urllib.request.Request(f"{self.url}/v1/events{query}", headers=headers), timeout=timeout))


def _call(request: urllib.request.Request) -> Tuple[int, Any]:
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read())
        finally:
            exc.close()


class EventStream:
    def __init__(self, response):
        self.response = response

    def __enter__(self) -> "EventStream":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.response.close()

    def next(self) -> Dict[str, Any]:
        frame: Dict[str, Any] = {}
        while True:
            line = self.response.readline()
            if not line:
                raise EOFError("the hub closed the stream")
            line = line.decode().rstrip("\n")
            if line == "":
                if frame:
                    return frame
            elif line.startswith(":"):
                frame["ping"] = True
            elif line.startswith("id: "):
                frame["id"] = line[4:]
            elif line.startswith("data: "):
                frame["event"] = json.loads(line[6:])

    def next_event(self) -> Dict[str, Any]:
        while True:
            frame = self.next()
            if "event" in frame:
                return frame["event"]

