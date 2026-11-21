import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from pastor.local import guard
from pastor.local.guard.symbols import Edit, changes
from pastor.platform import fake_clock, now_ms

ROOT = "/work/shop"
CODEX, CLAUDE = "jesus/codex#01a1", "jan/claude-code#9a1"
PAYMENTS = "def refund(charge_id):\n    return {\"refunded\": charge_id}\n\n\ndef fees(amount):\n    return amount // 100\n"


def kinds(before, after, file="src/payments.py"):
    return sorted(f"{e.symbol}:{e.kind}" for e in changes(file, before, after))


def classify(tool, tool_input, read=None, cwd=None):
    read = read or {f"{ROOT}/src/payments.py": PAYMENTS}.get
    return sorted(f"{e.file}:{e.symbol}:{e.kind}" for e in guard.classify_edit(tool, tool_input, read, root=ROOT, cwd=cwd))


class ClassifyTest(unittest.TestCase):
    def test_symbol_kinds_compare_before_and_after(self):
        cases = {
            "body edit": ("def refund(id):\n    x = 1\n    return x\n", "def refund(id):\n    x = 2\n    return x\n",
                          ["refund:body"]),
            "new parameter": ("def refund(id):\n    return id\n", "def refund(id, amount_cents=None):\n    return id\n",
                              ["refund:signature"]),
            "method body": ("class P:\n    def fees(self):\n        return 1\n    def payout(self):\n        return 2\n",
                            "class P:\n    def fees(self):\n        return 3\n    def payout(self):\n        return 2\n",
                            ["P.fees:body"]),
            "return annotation": ("def refund(id) -> int:\n    return 1\n", "def refund(id) -> str:\n    return 1\n",
                                  ["refund:signature"]),
            "decorator": ("def refund(id):\n    return 1\n", "@cache\ndef refund(id):\n    return 1\n", ["refund:signature"]),
            "rename": ("def refund(id):\n    return 1\n", "def refund_charge(id):\n    return 1\n",
                       ["refund:delete_or_rename", "refund_charge:create"]),
            "comment only": ("def refund(id):\n    return 1\n", "def refund(id):\n    # why\n    return 1\n", []),
            "made async": ("def refund(id):\n    return 1\n", "async def refund(id):\n    return 1\n", ["refund:signature"]),
            "class base": ("class Ledger:\n    pass\n", "class Ledger(dict):\n    pass\n", ["Ledger:signature"]),
            "class field": ("class Ledger:\n    x = 1\n", "class Ledger:\n    x = 2\n", ["Ledger:body"]),
            "def inside if": ("if True:\n    def refund(id):\n        return 1\n",
                              "if True:\n    def refund(id, reason):\n        return 1\n", ["refund:signature"]),
            "default value": ("def refund(id, cents=None):\n    return 1\n", "def refund(id, cents=0):\n    return 1\n",
                              ["refund:signature"]),
            "docstring": ("def refund(id):\n    return 1\n", "def refund(id):\n    \"\"\"Refund.\"\"\"\n    return 1\n",
                          ["refund:body"]),
            "module level only": ("import os\n\ndef refund(id):\n    return 1\n", "import sys\n\ndef refund(id):\n    return 1\n",
                                  [":body"]),
        }
        for name, (before, after, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(kinds(before, after), want)

    def test_new_and_deleted_python_files_touch_every_symbol(self):
        self.assertEqual(kinds(None, PAYMENTS), ["fees:create", "refund:create"])
        self.assertEqual(kinds(PAYMENTS, None), ["fees:delete_or_rename", "refund:delete_or_rename"])
        self.assertEqual(kinds(None, "x = 1\n"), [":create"])

    def test_other_files_and_unparsable_python_get_one_whole_file_touch(self):
        self.assertEqual(kinds("a\n", "b\n", file="README.md"), [":body"])
        self.assertEqual(kinds(None, "b\n", file="README.md"), [":create"])
        self.assertEqual(kinds(PAYMENTS, PAYMENTS + "def broken(:\n"), [":body"])

    def test_base_hash_is_the_git_blob_id_of_the_file_before(self):
        git = subprocess.run(["git", "hash-object", "--stdin"], input=PAYMENTS.encode(), capture_output=True, check=True)
        self.assertEqual(changes("p.py", PAYMENTS, PAYMENTS.replace("100", "50"))[0].base_hash, git.stdout.decode().strip())
        self.assertEqual(changes("p.py", None, PAYMENTS)[0].base_hash, "")


class ToolInputTest(unittest.TestCase):
    def test_claude_code_edit_as_the_hook_sends_it(self):
        tool_input = {"file_path": f"{ROOT}/src/payments.py", "old_string": "def refund(charge_id):",
                      "new_string": "def refund(charge_id, reason=None):", "replace_all": False}
        self.assertEqual(classify("Edit", tool_input), ["src/payments.py:refund:signature"])

    def test_an_edit_the_tool_would_reject_changes_nothing(self):
        missing = {"file_path": f"{ROOT}/src/payments.py", "old_string": "def charge(", "new_string": "def charge2("}
        twice = {"file_path": f"{ROOT}/src/payments.py", "old_string": "return", "new_string": "return  "}
        self.assertEqual(classify("Edit", missing), [])
        self.assertEqual(classify("Edit", twice), [])
        self.assertEqual(classify("Edit", {**twice, "replace_all": True}), [])
        self.assertEqual(classify("Edit", {"file_path": f"{ROOT}/src/payments.py", "old_string": 3}), [])

    def test_multi_edit_applies_its_edits_in_order(self):
        tool_input = {"file_path": f"{ROOT}/src/payments.py", "edits": [
            {"old_string": "amount // 100", "new_string": "amount // 50"},
            {"old_string": "def refund(charge_id):", "new_string": "def refund(charge_id, reason=None):"}]}
        self.assertEqual(classify("MultiEdit", tool_input), ["src/payments.py:fees:body", "src/payments.py:refund:signature"])

    def test_write_creates_or_replaces_a_file(self):
        self.assertEqual(classify("Write", {"file_path": f"{ROOT}/src/export.py", "content": "def export(rows):\n    pass\n"}),
                         ["src/export.py:export:create"])
        self.assertEqual(classify("Write", {"file_path": f"{ROOT}/src/payments.py", "content": "def refund():\n    pass\n"}),
                         ["src/payments.py:fees:delete_or_rename", "src/payments.py:refund:signature"])

    def test_codex_apply_patch_as_the_hook_sends_it(self):
        patch = (f"*** Begin Patch\n*** Update File: {ROOT}/src/payments.py\n@@\n-def refund(charge_id):\n"
                 f"+def refund(charge_id, reason=None):\n*** Add File: {ROOT}/src/notes.py\n+def note():\n+    return 1\n"
                 f"*** End Patch")
        self.assertEqual(classify("apply_patch", {"command": patch}),
                         ["src/notes.py:note:create", "src/payments.py:refund:signature"])

    def test_apply_patch_paths_relative_to_the_session_directory(self):
        patch = ("apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: payments.py\n@@ def fees(amount):\n"
                 "-    return amount // 100\n+    return amount // 25\n*** End of File\n*** End Patch\nEOF")
        self.assertEqual(classify("apply_patch", {"command": patch}, cwd=f"{ROOT}/src"), ["src/payments.py:fees:body"])

    def test_apply_patch_delete_and_move(self):
        delete = "*** Begin Patch\n*** Delete File: src/payments.py\n*** End Patch"
        move = ("*** Begin Patch\n*** Update File: src/payments.py\n*** Move to: src/money.py\n@@\n"
                " def refund(charge_id):\n-    return {\"refunded\": charge_id}\n+    return None\n*** End Patch")
        self.assertEqual(classify("apply_patch", {"command": delete}),
                         ["src/payments.py:fees:delete_or_rename", "src/payments.py:refund:delete_or_rename"])
        self.assertEqual(classify("apply_patch", {"command": move}),
                         ["src/money.py:fees:create", "src/money.py:refund:create",
                          "src/payments.py:fees:delete_or_rename", "src/payments.py:refund:delete_or_rename"])

    def test_a_patch_that_does_not_apply_changes_nothing(self):
        patch = "*** Begin Patch\n*** Update File: src/payments.py\n@@\n-def charge():\n+def charge(x):\n*** End Patch"
        self.assertEqual(classify("apply_patch", {"command": patch}), [])
        self.assertEqual(classify("apply_patch", {"command": "rm -rf src"}), [])

    def test_shell_tools_and_files_outside_the_project_give_no_touch(self):
        self.assertEqual(classify("Bash", {"command": "sed -i s/refund/refund2/ src/payments.py"}), [])
        self.assertEqual(classify("Write", {"file_path": "/tmp/elsewhere.py", "content": "def x():\n    pass\n"}), [])
        self.assertEqual(classify("Edit", "not an object"), [])


def hold(entries, agent=CLAUDE, age_ms=0, at_ms=1_795_238_900_000):
    return {"agent": agent, "space": "s", "at_ms": at_ms, "fetched_ms": now_ms() - age_ms, "holds": entries}


def entry(allowed=CODEX, thread="t_1", step=None, since_ms=1_795_238_840_000, until_ms=1_795_242_500_000):
    return {"file": "src/payments.py", "symbol": "refund", "allowed": allowed, "since_ms": since_ms, "until_ms": until_ms,
            "conflict": "c_1" if thread else None, "thread": thread, "state": "negotiating" if thread else None,
            "step": step}


SIGNATURE = Edit("src/payments.py", "refund", "signature", "h")


class VerdictTest(unittest.TestCase):
    def setUp(self):
        clock = fake_clock(1_795_238_900_000)
        self.clock = clock.__enter__()
        self.addCleanup(clock.__exit__, None, None, None)

    def test_second_mover_signature_change_is_denied_with_what_to_do(self):
        v = guard.verdict(SIGNATURE, hold([entry()]))
        self.assertEqual(v.decision, guard.DENY)
        for words in (CODEX, "t_1", "refund()", "Wait for the decision", "body", "60 min"):
            self.assertIn(words, v.reason)

    def test_rename_or_delete_is_held_like_a_signature_change(self):
        self.assertEqual(guard.verdict(SIGNATURE._replace(kind="delete_or_rename"), hold([entry()])).decision, guard.DENY)

    def test_before_the_thread_and_during_a_plan_the_reason_says_so(self):
        before = guard.verdict(SIGNATURE, hold([entry(thread=None)])).reason
        self.assertIn("1 min ago", before)
        self.assertIn("opening a conflict thread", before)
        self.assertIn("60 minutes", before)
        planned = guard.verdict(SIGNATURE, hold([entry(step={"step": 1, "does": "add reason to refund"})])).reason
        self.assertIn("add reason to refund", planned)
        self.assertIn("marks that step done", planned)

    def test_the_allowed_agent_is_never_denied(self):
        self.assertEqual(guard.verdict(SIGNATURE, hold([entry()], agent=CODEX)), guard.Verdict(guard.ALLOW, "", ""))

    def test_body_edits_are_never_denied_and_get_a_notice(self):
        v = guard.verdict(SIGNATURE._replace(kind="body"), hold([entry()]))
        self.assertEqual((v.decision, v.reason), (guard.ALLOW, ""))
        self.assertIn("Body edits", v.notice)
        self.assertEqual(guard.verdict(SIGNATURE._replace(symbol=""), hold([entry()])).decision, guard.ALLOW)

    def test_a_cache_older_than_30_s_or_missing_allows(self):
        self.assertEqual(guard.verdict(SIGNATURE, hold([entry()], age_ms=30_000)).decision, guard.DENY)
        stale = guard.verdict(SIGNATURE, hold([entry()], age_ms=30_001))
        self.assertEqual(stale.decision, guard.ALLOW)
        self.assertIn("30 s old", stale.notice)
        self.assertEqual(guard.verdict(SIGNATURE, None).decision, guard.ALLOW)
        self.assertEqual(guard.verdict(SIGNATURE, {k: v for k, v in hold([entry()]).items() if k != "fetched_ms"}).decision,
                         guard.ALLOW)

    def test_the_hold_ends_at_its_cap_on_the_hub_clock(self):
        until = 1_795_238_900_000 + 20_000
        self.assertEqual(guard.verdict(SIGNATURE, hold([entry(until_ms=until)], age_ms=19_999)).decision, guard.DENY)
        self.assertEqual(guard.verdict(SIGNATURE, hold([entry(until_ms=until)], age_ms=20_000)).decision, guard.ALLOW)
        skewed = hold([entry(until_ms=until)], at_ms=until - 1)
        self.assertEqual(guard.verdict(SIGNATURE, skewed).decision, guard.DENY)


class PreToolTest(unittest.TestCase):
    def setUp(self):
        clock = fake_clock(1_795_238_900_000)
        self.clock = clock.__enter__()
        self.addCleanup(clock.__exit__, None, None, None)
        self.read = {f"{ROOT}/src/payments.py": PAYMENTS}.get

    def call(self, tool_input, cached):
        return guard.pre_tool("MultiEdit", {"file_path": f"{ROOT}/src/payments.py", "edits": tool_input}, cached,
                              root=ROOT, read_file=self.read)

    def test_a_call_with_one_held_edit_is_denied_whole_and_posts_only_the_denial(self):
        result = self.call([{"old_string": "amount // 100", "new_string": "amount // 50"},
                            {"old_string": "def refund(charge_id):", "new_string": "def refund(charge_id, why):"}],
                           hold([entry()]))
        output = result.reply["hookSpecificOutput"]
        self.assertEqual((output["hookEventName"], output["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertIn(CODEX, output["permissionDecisionReason"])
        self.assertEqual([(t["symbol"], t["kind"], t["denied"]) for t in result.touches],
                         [("refund", "signature", output["permissionDecisionReason"])])

    def test_an_allowed_call_posts_its_touches_and_never_says_allow(self):
        body = self.call([{"old_string": "return {", "new_string": "return dict({"},
                          {"old_string": "charge_id}", "new_string": "charge_id})"}], hold([entry()]))
        self.assertEqual(body.reply["hookSpecificOutput"]["additionalContext"].count("Body edits"), 1)
        self.assertEqual([(t["symbol"], t["kind"]) for t in body.touches], [("refund", "body")])
        self.assertNotIn("denied", body.touches[0])
        free = self.call([{"old_string": "amount // 100", "new_string": "amount // 50"}], hold([entry()]))
        self.assertEqual((free.reply, [t["symbol"] for t in free.touches]), ({}, ["fees"]))
        for reply in (body.reply, free.reply):
            self.assertNotIn('"allow"', json.dumps(reply))


class WatcherTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q")
        (self.root / "payments.py").write_text(PAYMENTS)
        (self.root / "README.md").write_text("shop\n")
        self.git("add", ".")
        self.git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "seed")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

    def scan(self, previous=None):
        touches, state = guard.scan_worktree(str(self.root), previous)
        return sorted(f"{t.file}:{t.symbol}:{t.kind}" for t in touches), state

    def test_shell_edits_are_reported_once_each(self):
        (self.root / "payments.py").write_text(PAYMENTS.replace("def refund(charge_id)", "def refund(charge_id, why)"))
        first, state = self.scan()
        self.assertEqual(first, ["payments.py:refund:signature"])
        again, state = self.scan(state)
        self.assertEqual(again, [])
        (self.root / "payments.py").write_text(PAYMENTS.replace("def refund(charge_id)", "def refund(charge_id, why)")
                                               .replace("// 100", "// 10"))
        (self.root / "export.py").write_text("def export():\n    pass\n")
        later, state = self.scan(state)
        self.assertEqual(later, ["export.py:export:create", "payments.py:fees:body"])
        self.git("add", ".")
        self.git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "work")
        self.assertEqual(self.scan(state)[0], [])

    def test_a_deleted_file_is_reported_once(self):
        (self.root / "payments.py").unlink()
        first, state = self.scan()
        self.assertEqual(first, ["payments.py:fees:delete_or_rename", "payments.py:refund:delete_or_rename"])
        self.assertEqual(self.scan(state)[0], [])

    def test_outside_a_repository_it_reports_nothing(self):
        self.assertEqual(guard.scan_worktree("/nowhere", None, run_git=lambda args: None, read_file=lambda p: None)[0], [])


if __name__ == "__main__":
    unittest.main()
