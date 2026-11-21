import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from urllib.error import HTTPError

from contract.platform import new_id
from tests.support import board_env
from tests.test_integration_guard import wait_for

MAIN = Path(__file__).resolve().parents[1] / "pastor.py"
CODEX, CLAUDE = "jesus/codex#01a1", "jan/claude-code#9a1"
REFUND = {"file": "src/payments.py", "symbol": "refund", "kind": "signature", "base_hash": "b0"}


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

    def test_step_done_releases_the_held_agent(self):
        hub = self.serve(self.folder / "hub.sqlite3")
        tokens = {}
        for agent in (CODEX, CLAUDE):
            owner = agent.split("/")[0]
            status, card = hub.post("/v1/agents/register", {"agent": agent, "owner": owner, "space": "demo",
                                                            "kind": "local_harness"}, hub.owners[owner]["owner"])
            self.assertEqual(status, 200, card)
            tokens[agent] = card["token"]
            hub.post("/v1/agents/signal", {"signal": "session_start"}, tokens[agent])
        self.assertEqual(hub.post("/v1/touches", REFUND, tokens[CODEX])[0], 200)
        status, hold = hub.post("/v1/touches", {**REFUND, "denied": "Pastor held this edit."}, tokens[CLAUDE])
        self.assertEqual(status, 200, hold)
        [held] = hold["holds"]
        self.assertEqual((held["allowed"], held["thread"] is not None), (CODEX, True))
        status, shown = hub.post("/v1/threads/show", {"thread": held["thread"]}, hub.owners["jesus"]["owner"])
        self.assertEqual(status, 200, shown)
        plan = {"steps": [{"step": 1, "agent": CODEX, "does": "add reason to refund()"}]}
        status, decided = hub.post("/v1/owner", {"decision": shown["decision"]["id"], "choice": "decide", "value": plan},
                                   hub.owners["jesus"]["owner"])
        self.assertEqual(status, 200, decided)
        wait_for(lambda: hub.post("/v1/threads/show", {"thread": held["thread"]}, hub.owners["jesus"]["owner"])[1]["record"])
        done = {"id": new_id(), "from": CODEX, "to": [{"kind": "thread", "id": held["thread"]}], "thread": held["thread"],
                "act": "step_done", "text": "reason added"}
        status, body = hub.post("/v1/decide", done, tokens[CODEX])
        self.assertEqual(status, 200, body)
        released = wait_for(lambda: hub.post("/v1/hold", {}, tokens[CLAUDE])[1]["holds"] == [], timeout=6)
        self.assertTrue(released)


if __name__ == "__main__":
    unittest.main()
