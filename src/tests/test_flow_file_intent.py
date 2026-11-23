import os
import unittest
from unittest import mock

from contract.platform import now_ms
from hub.watcher import watch_tick
from local.daemon.model import agent_id
from tests.task_support import SPACE, HeldCase, git

PAYMENTS = "src/payments.py"
SOURCE = "def refund(amount):\n    return amount\n\n\ndef export(rows):\n    return rows\n\n\ndef helper():\n    return 1\n"


def edit(old: str, new: str, path: str) -> dict:
    return {"tool_name": "Edit", "tool_input": {"file_path": path, "old_string": old, "new_string": new}}


class FileIntentTest(HeldCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"PASTOR_PARK_S": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        os.makedirs(os.path.join(self.repo, "src"))
        with open(os.path.join(self.repo, PAYMENTS), "w") as out:
            out.write(SOURCE)
        git(self.repo, "add", PAYMENTS)
        git(self.repo, "commit", "-q", "-m", "payments")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.path = os.path.join(self.repo, PAYMENTS)

    def tool(self, session: str, call: dict) -> str:
        reply = self.hook(session, "session_start", "/hook/pre-tool", hook_event_name="PreToolUse", **call)
        return (reply.get("hookSpecificOutput") or {}).get("permissionDecisionReason", "") if reply else ""

    def intents(self) -> list:
        status, body = self.hub.get(f"/v1/intents?repo={SPACE}", self.hub.owner_tokens["jesus"])
        self.assertEqual(status, 200, body)
        return [(i["region"], i["holder"]) for i in body["intents"]]

    def test_each_edit_asks_for_its_region_and_a_read_never_asks(self):
        jesus, jan = agent_id("jesus", "claude-code", "s-a"), agent_id("jesus", "claude-code", "s-b")
        first = self.hold("s-a")
        self.hold("s-b")
        refund = edit("    return amount\n", "    return -amount\n", self.path)
        self.assertEqual(self.tool("s-a", refund), "")
        denied = self.tool("s-b", refund)
        self.assertIn(f"task {first} \"Task for s-a\" ({jesus})", denied)
        self.assertEqual(self.tool("s-b", edit("    return rows\n", "    return list(rows)\n", self.path)), "")
        held = self.intents()
        self.assertEqual(self.tool("s-b", {"tool_name": "Read", "tool_input": {"file_path": self.path}}), "")
        self.assertEqual(self.tool("s-b", {"tool_name": "Bash", "tool_input": {"command": f"sed -i '' s/a/b/ {self.path}"}}),
                         "")
        self.hook("s-c", "session_start")
        self.assertIn(f"task {first}", self.tool("s-c", refund))
        self.assertEqual(self.tool("s-c", edit("    return 1\n", "    return 2\n", self.path)), "")
        self.assertEqual(self.intents(), held)
        self.assertEqual(sorted(held), sorted([("refund", jesus), ("export", jan)]))
        status, _ = self.daemon.local("pastor_task", {"action": "pause", "task": first}, self.caller("s-a"))
        self.assertEqual(status, 200)
        watch_tick(self.hub.db, now_ms() + 1500)
        status, _ = self.daemon.local("pastor_task", {"action": "claim", "task": first}, self.caller("s-b"))
        self.assertEqual(status, 200)
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                self.assertIn(f"task {first} moved to {jan}", self.tool("s-a", refund))
                self.daemon.daemon.work.ask(lambda: None)


if __name__ == "__main__":
    unittest.main()
