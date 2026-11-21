import unittest
from typing import Optional

from boardlink import Board
from contract.records import diff_sha256
from contract.platform import now_ms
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
