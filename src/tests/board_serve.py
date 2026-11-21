import glob
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parents[2]
PORTS = range(8810, 8815)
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
        self.port = self.port or next((p for p in PORTS if _free(p)), None)
        if self.port is None:
            raise RuntimeError("no free port in 8810-8814 for board serve")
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
