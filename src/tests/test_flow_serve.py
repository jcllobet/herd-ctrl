import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import closing
from pathlib import Path

from tests.support import board_env

SRC = Path(__file__).resolve().parents[1]
PASTOR = ("-m", "pastor")
TICK_DOORS = """
import sys, time
sys.path.insert(0, {src!r})
from hub import delivery, watcher

def expire_due(db):
    with open({ticks!r}, "a") as out:
        out.write("%f\\n" % time.monotonic())

def watch_tick(db):
    raise RuntimeError("the task store is unreachable")

delivery.expire_due, watcher.watch_tick = expire_due, watch_tick
from pastor import main
sys.exit(main(sys.argv[1:]))
"""


class ServeFlowTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.dir = Path(self.folder.name)
        self.processes = []
        board_env(self)

    def tearDown(self):
        for process in self.processes:
            process.terminate()
            process.communicate(timeout=5)
        self.folder.cleanup()

    def serve(self, db="hub.sqlite3", program=PASTOR):
        process = subprocess.Popen(
            [sys.executable, *program, "serve", "--db", str(self.dir / db), "--port", "0",
             "--bootstrap-owner-tokens", str(self.dir / "tokens.json")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=SRC, env={**os.environ, "PASTOR_LOG": "on"})
        self.processes.append(process)
        return process, process.stdout.readline().strip()

    def stop(self, process):
        process.terminate()
        _, log = process.communicate(timeout=5)
        self.processes.remove(process)
        return log

    def tokens(self):
        return json.loads((self.dir / "tokens.json").read_text())

    def first_line(self, url, token):
        request = urllib.request.Request(url + "/v1/events", headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.readline()

    def call(self, url, path, body, token):
        request = urllib.request.Request(url + path, data=json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def tool(self, url, token, name, **arguments):
        answer = self.call(url, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": name, "arguments": arguments}}, token)["result"]
        self.assertFalse(answer["isError"], answer)
        return json.loads(answer["content"][0]["text"])

    def test_a_hosted_agents_task_claim_survives_a_hub_restart(self):
        process, url = self.serve()
        card = {"agent": "jesus/grok", "owner": "jesus", "space": "demo", "kind": "hosted_agent"}
        agent = self.call(url, "/v1/agents/register", card, self.tokens()["jesus"]["owner"])["token"]
        task = self.tool(url, agent, "pastor_task", action="create", text="Release notes for the export")["id"]
        self.tool(url, agent, "pastor_task", action="claim", task=task)
        self.stop(process)
        _, url = self.serve()
        self.assertEqual(self.tool(url, agent, "pastor_task", action="renew", task=task)["state"], "working")

    def test_serve_prints_its_url_first_and_writes_private_owner_tokens(self):
        _, url = self.serve()
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+$")
        self.assertEqual(stat.S_IMODE((self.dir / "tokens.json").stat().st_mode), 0o600)
        tokens = self.tokens()
        self.assertEqual({owner: sorted(roles) for owner, roles in tokens.items()},
                         {"jesus": ["frontend", "owner"], "jan": ["frontend", "owner"]})
        self.assertEqual(self.first_line(url, tokens["jan"]["owner"]), b": ping\n")

    def test_restarting_keeps_the_tokens_working_on_the_same_or_a_fresh_database(self):
        process, _ = self.serve()
        before = self.tokens()
        self.stop(process)
        for db in ("hub.sqlite3", "fresh.sqlite3"):
            with self.subTest(db=db):
                process, url = self.serve(db)
                self.assertEqual(self.tokens(), before)
                self.assertEqual(self.first_line(url, before["jesus"]["frontend"]), b": ping\n")
                self.stop(process)

    def test_tokens_never_reach_the_hub_log(self):
        process, url = self.serve()
        owner = self.tokens()["jesus"]["owner"]
        card = {"agent": "jesus/codex#1", "owner": "jesus", "space": "demo", "kind": "local_harness"}
        request = urllib.request.Request(url + "/v1/agents/register", data=json.dumps(card).encode(),
                                         headers={"Authorization": f"Bearer {owner}"})
        with urllib.request.urlopen(request, timeout=5) as response:
            agent = json.loads(response.read())["token"]
        self.first_line(url, agent)
        log = self.stop(process)
        self.assertIn("event.appended", log)
        for token in (owner, agent):
            self.assertNotIn(token, log)

    def test_the_ticker_calls_each_front_door_every_second_and_a_crash_never_stops_the_hub(self):
        ticks = self.dir / "ticks.txt"
        process, url = self.serve(program=("-I", "-c", TICK_DOORS.format(src=str(SRC), ticks=str(ticks))))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and len(ticks.read_text().split() if ticks.exists() else []) < 4:
            time.sleep(0.1)
        self.assertEqual(self.first_line(url, self.tokens()["jan"]["frontend"]), b": ping\n")
        log = self.stop(process)
        at = [float(line) for line in ticks.read_text().split()]
        self.assertGreaterEqual(len(at), 4)
        for gap in (later - earlier for earlier, later in zip(at, at[1:])):
            self.assertTrue(0.5 < gap < 2.0, f"ticks {gap:.2f} s apart")
        failed = [json.loads(line) for line in log.splitlines() if '"tick.failed"' in line]
        self.assertGreaterEqual(len(failed), len(at) - 1)
        self.assertEqual({f["front_door"] for f in failed}, {"watcher.watch_tick"})

    def test_a_busy_port_exits_1_with_a_json_error(self):
        _, url = self.serve()
        result = subprocess.run([sys.executable, *PASTOR, "serve", "--db", str(self.dir / "other.sqlite3"),
                                 "--port", url.rsplit(":", 1)[1]], capture_output=True, text=True, cwd=SRC, timeout=10)
        self.assertEqual((result.returncode, json.loads(result.stderr.splitlines()[-1])["error"]), (1, "invalid_input"))

    def test_a_database_from_newer_code_exits_1_with_schema_version(self):
        with closing(sqlite3.connect(self.dir / "hub.sqlite3")) as raw:
            raw.execute("PRAGMA user_version = 999")
        process, first = self.serve()
        _, err = process.communicate(timeout=10)
        self.processes.remove(process)
        self.assertEqual((process.returncode, first), (1, ""))
        self.assertEqual(json.loads(err.splitlines()[-1])["error"], "schema_version")


if __name__ == "__main__":
    unittest.main()
