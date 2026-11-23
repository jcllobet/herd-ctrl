import os
import unittest
from unittest import mock

from contract.platform import now_ms
from hub.watcher import watch_tick
from local import guard
from local.daemon.model import agent_id
from tests.task_support import SPACE, HeldCase, git

PAYMENTS = "src/payments.py"
SOURCE = "def refund(amount):\n    return amount\n\n\ndef export(rows):\n    return rows\n\n\ndef helper():\n    return 1\n"


def edit(old: str, new: str, path: str) -> dict:
    return {"tool_name": "Edit", "tool_input": {"file_path": path, "old_string": old, "new_string": new}}


CLASS = "class Cart:\n    def total(self):\n        return 1\n\n    def tax(self):\n        return 2\n"
OVERLOAD = "@overload\ndef parse(x: int) -> int: ...\n@overload\ndef parse(x: str) -> str: ...\ndef parse(x):\n    return x\n"
MANY = "".join(f"def f{i}():\n    return {i}\n\n\n" for i in range(51))


class RegionTest(unittest.TestCase):
    def test_an_edit_claims_the_parts_of_the_file_it_changes(self):
        root = os.path.realpath(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        files = {"a.py": SOURCE, "cart.py": CLASS, "parse.py": OVERLOAD, "many.py": MANY, "notes.md": "one\n",
                 "cafe.py": "def café():\n    return 1\n"}
        for name, text in files.items():
            with open(os.path.join(root, name), "w") as out:
                out.write(text)
        cases = [
            ("a function's body", "a.py", "    return amount\n", "    return -amount\n", {"a.py": ["refund"]}),
            ("a method", "cart.py", "        return 1\n", "        return 3\n", {"cart.py": ["Cart.total"]}),
            ("an import", "a.py", "def refund", "import os\n\n\ndef refund", {"a.py": ["<module>"]}),
            ("a new function", "a.py", "def helper():\n    return 1\n", "def helper():\n    return 1\n\n\ndef new():\n"
             "    return 2\n", {"a.py": ["<module>", "new"]}),
            ("one of several defs of one name", "parse.py", "def parse(x: int) -> int", "def parse(x: float) -> float",
             {"parse.py": ["parse"]}),
            ("a file that is not Python", "notes.md", "one", "two", {"notes.md": ["*"]}),
            ("a name that is not ASCII", "cafe.py", "return 1", "return 2", {"cafe.py": ["café"]}),
            ("more parts than Pastor names", "many.py", "    return ", "    return -", {"many.py": ["*"]}),
        ]
        for name, file, old, new, wanted in cases:
            with self.subTest(edit=name):
                found = guard.edit_regions("Edit", {"file_path": os.path.join(root, file), "old_string": old,
                                                    "new_string": new, "replace_all": True}, root=root, cwd=root)
                self.assertEqual((found.wanted, found.unmatched), (wanted, None))
        missing = guard.edit_regions("Edit", {"file_path": os.path.join(root, "a.py"), "old_string": "absent",
                                              "new_string": "x"}, root=root, cwd=root)
        self.assertEqual((missing.wanted, missing.unmatched), ({}, "a.py"))
        if os.path.exists(os.path.join(root, "A.PY")):
            variant = guard.edit_regions("Write", {"file_path": os.path.join(root, "A.PY"), "content": ""},
                                         root=root, cwd=root)
            self.assertEqual(list(variant.wanted), ["a.py"])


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
        self.assertIn(f"task {first}", self.tool("s-b", edit("absent", "x", self.path)))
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
        self.assertEqual(self.tool("s-a", edit("    return 1\n", "    return 2\n", self.path)), "")


if __name__ == "__main__":
    unittest.main()
