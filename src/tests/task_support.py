import json
import os
import subprocess
import tempfile
import time
import unittest
from typing import Optional
from unittest import mock

from boardlink import Board
from contract.records import diff_sha256
from contract.platform import now_ms
from tests.fake_hub import LocalDaemon
from tests.support import LiveHub

SPACE = "github.com/acme/payments"
CHANNEL = "repo/acme/payments"
JESUS, JAN = "jesus/claude", "jan/claude"
DIFF = ("diff --git a/src/payments.py b/src/payments.py\n--- a/src/payments.py\n+++ b/src/payments.py\n"
        "@@ -1,2 +1,3 @@\n def refund(amount):\n+    assert amount > 0\n     return amount\n")


def record(task: str, seq: int, agent: str = JESUS, kind: str = "checkin", diff: str = DIFF,
           reason: Optional[str] = None, repo: str = SPACE, **extra) -> dict:
    value = {"task": task, "repo": repo, "seq": seq, "kind": kind, "agent": agent, "harness": "claude-code",
             "at_ms": now_ms(), "reason": reason, "base": "9f2c1e0a", "on_main": [],
             "files": [{"path": "src/payments.py", "change": "modified", "added": 1, "removed": 0,
                        "region": "refund()", "binary": False}],
             "diff": diff, "diff_truncated": False, "diff_sha256": diff_sha256(diff), "withheld": [],
             "note": f"record {seq}: refund rejects bad amounts"}
    value.update(extra)
    return value


class TaskHubCase(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub()
        self.addCleanup(self.hub.close)
        self.board = Board(self.hub.board.url, self.hub.board.token)
        self.tokens = {JESUS: self.hub.register("jesus", JESUS, SPACE), JAN: self.hub.register("jan", JAN, SPACE)}
        for agent, token in self.tokens.items():
            self.ok("/v1/agents/signal", {"signal": "session_start"}, token)

    def ok(self, path: str, body, token: str):
        status, answer = self.hub.post(path, body, token)
        self.assertEqual(status, 200, answer)
        return answer

    def get(self, path: str, token: str):
        status, answer = self.hub.get(path, token)
        self.assertEqual(status, 200, answer)
        return answer

    def new_task(self, text: str = "Add the refunds CSV export", agent: str = JESUS) -> dict:
        return self.ok("/v1/tasks", {"text": text}, self.tokens[agent])

    def claimed(self, agent: str = JESUS) -> dict:
        task = self.new_task()
        held = self.ok(f"/v1/tasks/{task['id']}/claim", {}, self.tokens[agent])
        return {"task": task["id"], "claim": held["claim"], "board_task": task["board_task"]}


FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "claude_code.json")


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class HeldCase(unittest.TestCase):
    lease_s, slice_s = "300", "900"

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"PASTOR_LOG": "off", "PASTOR_TASK_LEASE_S": self.lease_s,
                                               "PASTOR_SLICE_S": self.slice_s})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hub = LiveHub()
        self.addCleanup(self.hub.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)
        self.origin = os.path.join(self.folder, "origin.git")
        self.repo = os.path.join(self.folder, "repo")
        git(self.folder, "init", "-q", "--bare", "-b", "main", self.origin)
        git(self.folder, "clone", "-q", self.origin, self.repo)
        for key, value in (("user.name", "Jesus"), ("user.email", "jesus@example.com")):
            git(self.repo, "config", key, value)
        with open(os.path.join(self.repo, "README.md"), "w") as out:
            out.write("payments\n")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-q", "-m", "start")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jesus"], owner="jesus",
                                  home=os.path.join(self.folder, "home"), space=SPACE)
        self.addCleanup(self.daemon.close)
        with open(FIXTURES) as file:
            self.fixtures = json.load(file)

    def payload(self, session: str, name: str, **changes) -> dict:
        body = {k: v for k, v in self.fixtures["payloads"][name].items() if k != "recorded"}
        transcript = os.path.join(self.folder, f"{session}.jsonl")
        with open(transcript, "w") as out:
            for line in self.fixtures["transcripts"].get(name, []):
                out.write(json.dumps(line) + "\n")
        return {**body, "session_id": session, "cwd": self.repo, "transcript_path": transcript, **changes}

    def hook(self, session: str, name: str, route: str = "/hook/session", ppid: Optional[int] = None, **changes):
        return self.daemon.hook(route, self.payload(session, name, **changes), ppid=str(ppid or os.getpid()))

    def caller(self, session: str) -> dict:
        return {"session": session, "harness": "claude-code"}

    def hold(self, session: str, ppid: Optional[int] = None) -> str:
        self.hook(session, "session_start", ppid=ppid)
        status, task = self.daemon.local("pastor_task", {"action": "create", "text": f"Task for {session}"},
                                         self.caller(session))
        self.assertEqual(status, 200, task)
        status, held = self.daemon.local("pastor_task", {"action": "claim", "task": task["id"]}, self.caller(session))
        self.assertEqual(status, 200, held)
        return task["id"]

    def edit(self, session: str, path: str, text: str, ppid: Optional[int] = None) -> None:
        with open(os.path.join(self.repo, path), "w") as out:
            out.write(text)
        self.hook(session, "session_start", "/hook/post-tool", ppid, hook_event_name="PostToolUse", tool_name="Write",
                  tool_input={"file_path": os.path.join(self.repo, path), "content": text})

    def task(self, task: str) -> dict:
        status, body = self.hub.get(f"/v1/tasks/{task}", self.hub.owner_tokens["jesus"])
        self.assertEqual(status, 200, body)
        return body

    def records(self, task: str) -> list:
        status, body = self.hub.get(f"/v1/tasks/{task}/records", self.hub.owner_tokens["jesus"])
        self.assertEqual(status, 200, body)
        return body["records"]

    def on_origin(self, task: str) -> str:
        return git(self.origin, "rev-parse", f"refs/pastor/work/{task}")

    def wait_for(self, predicate, timeout: float = 15.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = predicate()
            if value:
                return value
            time.sleep(0.1)
        raise AssertionError(f"condition not met within {timeout} s")
