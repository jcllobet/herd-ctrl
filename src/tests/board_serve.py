import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Union

from tests.fake_board import FakeBoard

REPO = Path(__file__).resolve().parents[2]
SKIP_MESSAGE = ("the Board CLI was not found, so the real-board contract cases are skipped. Install it with "
                "`npm install @vercel/board@0.54.0 --ignore-scripts` in a folder of your choice, then set "
                "PASTOR_BOARD_CLI to its node_modules/.bin/board")


def board_cli() -> Optional[str]:
    configured = os.environ.get("PASTOR_BOARD_CLI")
    if configured:
        return configured if os.access(configured, os.X_OK) else None
    on_path = shutil.which("board")
    if on_path:
        return on_path
    local = REPO / ".venv" / "board" / "node_modules" / ".bin" / "board"
    return str(local) if os.access(local, os.X_OK) else None


def _free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class RealBoard:
    def __init__(self, port: Optional[int] = None, cli: Optional[str] = None, start_timeout_s: float = 30.0):
        self.cli = cli or board_cli()
        if self.cli is None:
            raise RuntimeError(SKIP_MESSAGE)
        self.port = port
        self.start_timeout_s = start_timeout_s
        self.url = ""
        self.token_file = ""
        self.env = {}
        self._folder = ""
        self._process = None

    def __enter__(self) -> "RealBoard":
        self.port = self.port or _unused_port()
        self._folder = tempfile.mkdtemp(prefix="pastor-board-")
        config = os.path.join(self._folder, "cfg")
        os.makedirs(config)
        self.url = "http://127.0.0.1:%d/api/board" % self.port
        self.env = {"XDG_CONFIG_HOME": config, "BOARD_URL": self.url}
        try:
            self._process = subprocess.Popen(
                [self.cli, "serve", "--no-inspect", "--no-open", "--dir", os.path.join(self._folder, ".board"),
                 "--port", str(self.port)],
                env={**os.environ, **self.env}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            self._wait_until_ready(config)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _wait_until_ready(self, config: str) -> None:
        deadline = time.monotonic() + self.start_timeout_s
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise RuntimeError("board serve exited with %s" % self._process.returncode)
            files = glob.glob(os.path.join(config, "board", "local", "*.json"))
            if files and self._answers(files[0]):
                self.token_file = files[0]
                return
            time.sleep(0.1)
        raise RuntimeError("board serve did not answer on port %d within %.0fs" % (self.port, self.start_timeout_s))

    @property
    def token(self) -> str:
        return json.loads(Path(self.token_file).read_text())["token"]

    def _answers(self, token_file: str) -> bool:
        try:
            token = json.loads(Path(token_file).read_text())["token"]
            request = urllib.request.Request(self.url + "/me", headers={"authorization": "Bearer " + token})
            with urllib.request.urlopen(request, timeout=2) as response:
                return response.status == 200
        except (OSError, ValueError, KeyError, urllib.error.URLError):
            return False

    def __exit__(self, *exc) -> None:
        if self._process is not None and self._process.poll() is None:
            try:
                os.killpg(self._process.pid, 15)
            except ProcessLookupError:
                pass
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(self._process.pid, 9)
                self._process.wait()
        if self._folder:
            shutil.rmtree(self._folder, ignore_errors=True)


@contextmanager
def any_board(port: Optional[int] = None) -> Iterator[Union[RealBoard, FakeBoard]]:
    if board_cli() is None:
        fake = FakeBoard()
        try:
            yield fake
        finally:
            fake.close()
    else:
        with RealBoard(port=port) as real:
            yield real


def free_ports(ports: Iterable[int], count: int = 1) -> List[int]:
    ports = list(ports)
    found = [port for port in ports if _free(port)][:count]
    if len(found) < count:
        raise SystemExit(f"FAIL setup: fewer than {count} free ports in {min(ports)}-{max(ports)}")
    return found


def port_range(text: str) -> range:
    first, _, last = text.partition("-")
    return range(int(first), int(last or first) + 1)


class ServedHub:
    def __init__(self, folder: str, ports: Iterable[int], owners: str = "jesus,jan",
                 env: Optional[Dict[str, str]] = None):
        self.folder, self.ports, self.owners, self.env = folder, list(ports), owners, env or {}
        self.db_path, self.tokens_file = os.path.join(folder, "hub.sqlite3"), os.path.join(folder, "hub-tokens.json")
        self.board: Union[RealBoard, FakeBoard, None] = None
        self.url, self.tokens = "", {}
        self._stack = ExitStack()

    def start(self) -> "ServedHub":
        os.makedirs(self.folder, exist_ok=True)
        with ExitStack() as stack:
            board_port = free_ports(self.ports)[0]
            self.board = stack.enter_context(any_board(board_port))
            print(f"board: {'board serve' if isinstance(self.board, RealBoard) else 'fake board'} at {self.board.url}",
                  flush=True)
            token_file = os.path.join(self.folder, "board-token")
            with os.fdopen(os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
                out.write(self.board.token)
            hub_port = free_ports(p for p in self.ports if p != board_port)[0]
            with open(os.path.join(self.folder, "hub.log"), "w") as log:
                process = subprocess.Popen(
                    [sys.executable, str(REPO / "src" / "pastor.py"), "serve", "--db", self.db_path, "--bind",
                     "127.0.0.1", "--port", str(hub_port), "--bootstrap-owner-tokens", self.tokens_file],
                    stdout=subprocess.PIPE, stderr=log, text=True,
                    env={**os.environ, "PASTOR_OWNERS": self.owners, "PASTOR_HOME": os.path.join(self.folder, "hub"),
                         "PASTOR_BOARD_URL": self.board.url, "PASTOR_BOARD_TOKEN_FILE": token_file, **self.env})
            stack.callback(_stop, process)
            self.url = process.stdout.readline().strip()
            if not self.url.startswith("http://"):
                raise SystemExit(f"FAIL setup: the hub did not start; see {self.folder}/hub.log")
            with open(self.tokens_file) as file:
                self.tokens = json.load(file)
            self._stack = stack.pop_all()
        return self

    def close(self) -> None:
        self._stack.close()


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    process.stdout.close()
