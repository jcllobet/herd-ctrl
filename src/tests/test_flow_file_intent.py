import os
import subprocess
import tempfile
import unittest
from unittest import mock

from contract.platform import now_ms
from contract.regions import overlaps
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
        root = os.path.realpath(self.enterContext(tempfile.TemporaryDirectory()))
        files = {"a.py": SOURCE, "cart.py": CLASS, "parse.py": OVERLOAD, "many.py": MANY, "notes.md": "one\n",
                 "cafe.py": "def café():\n    return 1\n"}
        for name, text in files.items():
            with open(os.path.join(root, name), "w") as out:
                out.write(text)
        cases = [
            ("a function's body", "a.py", "    return amount\n", "    return -amount\n", {"a.py": ["refund"]}),
            ("a method", "cart.py", "        return 1\n", "        return 3\n", {"cart.py": ["Cart.total"]}),
            ("an import", "a.py", "def refund", "import os\n\n\ndef refund", {"a.py": ["<module>", "refund"]}),
            ("a new function", "a.py", "def helper():\n    return 1\n", "def helper():\n    return 1\n\n\ndef new():\n"
             "    return 2\n", {"a.py": ["<module>", "helper", "new"]}),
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
                self.assertEqual(found, wanted)
        for name, path, wanted in (("text it cannot match", "a.py", {"a.py": ["*"]}), ("no file", "ghost.py", {})):
            with self.subTest(edit=name):
                found = guard.edit_regions("Edit", {"file_path": os.path.join(root, path), "old_string": "absent",
                                                    "new_string": "x"}, root=root, cwd=root)
                self.assertEqual(found, wanted)
        if os.path.exists(os.path.join(root, "A.PY")):
            variant = guard.edit_regions("Write", {"file_path": os.path.join(root, "A.PY"), "content": ""},
                                         root=root, cwd=root)
            self.assertEqual(list(variant), ["a.py"])


TOTALS = ("import os\n\n\ndef total(items):\n    s = 0\n    for i in items:\n        s += i\n    return s\n\n\n"
          "def median(items):\n    items = sorted(items)\n    return items[len(items) // 2]\n\n\n"
          "def mean(items):\n    return total(items) / len(items)\n")
TOTAL = TOTALS[TOTALS.index("def total"):TOTALS.index("def median")]
MEDIAN = TOTALS[TOTALS.index("def median"):TOTALS.index("def mean")]
EXTRA = "\n\ndef extra():\n    return 0\n"


def change(old: str, new: str):
    return lambda text: text.replace(old, new)


def rebase_conflicts(folder: str, mine: str, theirs: str) -> bool:
    git(folder, "init", "-q", "-b", "main")
    for key, value in (("user.name", "Jesus"), ("user.email", "jesus@example.com")):
        git(folder, "config", key, value)
    for branch, text in (("main", TOTALS), ("mine", mine), ("theirs", theirs)):
        if branch != "main":
            git(folder, "checkout", "-q", "-b", branch, "main")
        with open(os.path.join(folder, "totals.py"), "w", newline="") as out:
            out.write(text)
        git(folder, "add", "totals.py")
        git(folder, "commit", "-q", "-m", branch)
    return subprocess.run(["git", "rebase", "-q", "mine"], cwd=folder, capture_output=True).returncode != 0


class RegionsAgreeWithGitTest(unittest.TestCase):
    def test_two_edits_claim_overlapping_regions_whenever_git_conflicts_on_them(self):
        rows = [
            ("a function moved to the end by a rewrite", change("s += i", "s += 2 * i"),
             lambda t: t.replace(TOTAL, "") + "\n\n" + TOTAL.rstrip("\n") + "\n", True, True),
            ("the file rewritten with CRLF line endings", change("sorted(items)", "sorted(set(items))"),
             lambda t: t.replace("\n", "\r\n"), True, True),
            ("a function re-indented", change("s += i", "s += 2 * i"), change("        s += i", "        s = s + i"), True, True),
            ("a blank line removed above a function, and its first line", change("import os\n\n", "import os\n"),
             change("def total(items)", "def total(items, start=0)"), True, True),
            ("a function renamed", change("    s = 0\n", "    s = 0.0\n"), change("def total", "def sum_of"), True, True),
            ("a function deleted", change("sorted(items)", "sorted(set(items))"), change(MEDIAN, ""), True, True),
            ("the last function's last line and a function appended", change("/ len(items)", "/ max(1, len(items))"),
             lambda t: t + EXTRA, True, True),
            ("two functions appended", lambda t: t + EXTRA, lambda t: t + EXTRA.replace("extra", "other"), True, True),
            ("two functions' bodies", change("s += i", "s += 2 * i"), change("sorted(items)", "sorted(set(items))"),
             False, False),
            ("an import and a function's body", change("import os", "import os\nimport sys"),
             change("sorted(items)", "sorted(set(items))"), False, False),
            ("one function's last line and the next one's name", change("    return s\n", "    return int(s)\n"),
             change("def median", "def middle"), False, False),
            ("two functions swapped and a third one's body", lambda t: t.replace(TOTAL + MEDIAN, MEDIAN + TOTAL),
             change("/ len(items)", "/ max(1, len(items))"), False, True),
            ("a function added between two, and the first one's last line", change("    return s\n", "    return int(s)\n"),
             change("def median", "def extra():\n    return 0\n\n\ndef median"), False, True),
        ]
        for name, mine, theirs, conflicts, overlapping in rows:
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                ours, other = mine(TOTALS), theirs(TOTALS)
                claimed = [guard.regions("totals.py", TOTALS, text) for text in (ours, other)]
                overlap = any(overlaps(a, b) for a in claimed[0] for b in claimed[1])
                self.assertEqual((rebase_conflicts(folder, ours, other), overlap), (conflicts, overlapping), claimed)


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
        readme = os.path.join(self.repo, "README.md")
        self.assertEqual(self.tool("s-b", edit("absent", "x", readme)), "")
        self.assertIn("README.md#* overlaps README.md#*, held by task", self.tool("s-a", edit("payments", "refunds", readme)))
        held = self.intents()
        self.assertEqual(self.tool("s-b", {"tool_name": "Read", "tool_input": {"file_path": self.path}}), "")
        self.assertEqual(self.tool("s-b", {"tool_name": "Bash", "tool_input": {"command": f"sed -i '' s/a/b/ {self.path}"}}),
                         "")
        self.hook("s-c", "session_start")
        self.assertIn(f"task {first}", self.tool("s-c", refund))
        self.assertEqual(self.tool("s-c", edit("    return 1\n", "    return 2\n", self.path)), "")
        self.assertEqual(self.intents(), held)
        self.assertEqual(sorted(held), sorted([("refund", jesus), ("export", jan), ("*", jan)]))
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
