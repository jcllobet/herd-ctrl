import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from urllib.error import HTTPError

from tests.support import board_env

MAIN = Path(__file__).resolve().parents[1] / "pastor.py"


class ServedHub:
    def __init__(self, folder: Path, db: Path):
        self.process = subprocess.Popen(
            [sys.executable, str(MAIN), "serve", "--db", str(db), "--port", "0",
             "--bootstrap-owner-tokens", str(folder / "tokens.json")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "PASTOR_LOG": "off", "PASTOR_VETO_WINDOW_S": "0"})
        self.url = self.process.stdout.readline().strip()
        self.owners = json.loads((folder / "tokens.json").read_text()) if self.url else {}

    def stop(self) -> str:
        self.process.terminate()
        _, err = self.process.communicate(timeout=10)
        return err

    def post(self, path, body, token):
        request = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()


class ServeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        board_env(self)

    def serve(self, db):
        hub = ServedHub(self.folder, db)
        self.addCleanup(lambda: hub.process.poll() is None and hub.stop())
        return hub

    def test_serve_creates_the_database_folder_it_is_given(self):
        db = self.folder / "home" / ".pastor" / "hub.sqlite3"
        hub = self.serve(db)
        url, log = hub.url, hub.stop()
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+$", log)
        self.assertTrue(db.is_file())


if __name__ == "__main__":
    unittest.main()
