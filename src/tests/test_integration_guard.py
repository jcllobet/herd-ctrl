import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from pastor.hub import registry
from pastor.hub.db import transaction
from pastor.local.daemon.model import agent_id
from pastor.local.guard.symbols import blob_hash
from tests.fake_hub import LocalDaemon
from tests.support import LiveHub
from tests.test_conflicts import logged

DEMO = Path(__file__).resolve().parents[1] / "demo" / "app"
PAYMENTS = "src/payments.py"
SIGNATURE = "def refund(ledger: Ledger, payment_id: str, amount_cents: Optional[int] = None) -> Refund:"
CODEX = "jesus/codex#01a1"


def wait_for(predicate, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition not met within %.1fs" % timeout)


def denied(reply: dict) -> bool:
    return reply.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


class JanLaptop(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub()
        self.addCleanup(self.hub.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name) / "jan-proj"
        shutil.copytree(DEMO, self.repo)
        for args in (["init", "-q"], ["add", "."], ["-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "seed"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        self.transcript = Path(folder.name) / "jan.jsonl"
        self.transcript.touch()
        self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jan"], home=tempfile.mkdtemp(dir=folder.name))
        self.addCleanup(self.daemon.close)
        self.codex = self.hub.register("jesus", CODEX, space="demo")
        self.hub.post("/v1/agents/signal", {"signal": "session_start"}, self.codex)
        self.jan = agent_id("jan", "claude-code", "jan-1")

    def hook(self, route, event, **extra):
        body = {"session_id": "jan-1", "cwd": str(self.repo), "transcript_path": str(self.transcript),
                "hook_event_name": event, **extra}
        return self.daemon.hook(route, body)

    def edit(self, old, new, path=PAYMENTS):
        return self.hook("/hook/pre-tool", "PreToolUse", tool_name="Edit",
                         tool_input={"file_path": str(self.repo / path), "old_string": old, "new_string": new})

    def codex_moves_first(self):
        source = (DEMO / PAYMENTS).read_text()
        touch = {"file": PAYMENTS, "symbol": "refund", "kind": "signature", "base_hash": blob_hash(source)}
        status, body = self.hub.post("/v1/touches", touch, self.codex)
        self.assertEqual(status, 200, body)

    def start_session(self):
        self.hook("/hook/session", "SessionStart")
        self.hook("/hook/session", "UserPromptSubmit")

    def holds_refund(self):
        return wait_for(lambda: any(f"{PAYMENTS}#refund" in s.get("held", ()) for s in self.daemon.daemon.status()["sessions"]))

    def drained(self):
        wait_for(lambda: self.daemon.daemon.status()["queued"] == 0)

    def presence(self):
        self.drained()
        with transaction(self.hub.db, write=False) as tx:
            return registry.presence_of(tx, self.jan)

    def log(self, *types):
        return logged(self.hub.db, *types)


class GuardSeamTest(JanLaptop):
    def test_the_second_movers_signature_edit_is_denied_and_the_hub_opens_the_conflict(self):
        self.codex_moves_first()
        self.start_session()
        self.holds_refund()
        reply = self.edit(SIGNATURE, SIGNATURE.replace(") -> Refund:", ', note: str = "") -> Refund:'))
        self.assertTrue(denied(reply), reply)
        reason = reply["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn(CODEX, reason)
        self.assertIn("refund()", reason)
        opened = wait_for(lambda: self.log("coding.conflict_opened"))
        self.assertEqual([(e["data"]["first"], e["data"]["second"]) for e in opened], [(CODEX, self.jan)])
        self.assertEqual([(e["data"]["agent"], e["data"]["symbol"], e["data"]["reason"])
                          for e in self.log("coding.edit_denied")], [(self.jan, "refund", reason)])
        self.assertNotIn(self.jan, [e["data"]["agent"] for e in self.log("coding.touch")])

    def test_a_body_edit_on_the_held_function_is_allowed_with_a_notice_and_posted_as_a_touch(self):
        self.codex_moves_first()
        self.start_session()
        self.holds_refund()
        reply = self.edit("    payment.refunded_cents += amount\n",
                          "    payment.refunded_cents = payment.refunded_cents + amount\n")
        self.assertFalse(denied(reply), reply)
        self.assertIn("Body edits", reply["hookSpecificOutput"]["additionalContext"])
        touches = wait_for(lambda: [e["data"] for e in self.log("coding.touch") if e["data"]["agent"] == self.jan])
        self.assertEqual(touches, [{"agent": self.jan, "file": PAYMENTS, "symbol": "refund", "kind": "body"}])

    def test_a_shell_edit_is_posted_by_the_working_tree_watcher(self):
        self.start_session()
        path = self.repo / "src" / "export.py"
        path.write_text(path.read_text().replace("def payments_json(ledger: Ledger)", "def payments_json(ledger: Ledger, indent: int = 2)"))
        touch = wait_for(lambda: [e["data"] for e in self.log("coding.touch") if e["data"]["agent"] == self.jan])
        self.assertEqual(touch, [{"agent": self.jan, "file": "src/export.py", "symbol": "payments_json", "kind": "signature"}])


class PresenceTrapTest(JanLaptop):
    def test_a_denied_tool_never_makes_the_session_uninterruptible(self):
        self.codex_moves_first()
        self.start_session()
        self.holds_refund()
        self.assertTrue(denied(self.edit(SIGNATURE, SIGNATURE.replace("payment_id: str", "payment: str"))))
        self.assertEqual(self.presence(), "busy_interruptible")
        self.hook("/hook/pre-tool", "PreToolUse", tool_name="Bash", tool_input={"command": "ls"})
        self.assertEqual(self.presence(), "busy_uninterruptible")
        self.hook("/hook/post-tool", "PostToolUse", tool_name="Bash", tool_input={"command": "ls"})
        self.assertEqual(self.presence(), "busy_interruptible")
        self.hook("/hook/session", "Stop")
        self.assertEqual(self.presence(), "idle")

    def test_a_tool_left_open_is_closed_when_the_next_prompt_arrives(self):
        self.start_session()
        self.hook("/hook/pre-tool", "PreToolUse", tool_name="Bash", tool_input={"command": "sleep 60"})
        self.assertEqual(self.presence(), "busy_uninterruptible")
        self.hook("/hook/session", "UserPromptSubmit")
        self.assertEqual(self.presence(), "busy_interruptible")
        self.hook("/hook/session", "Stop")
        self.assertEqual(self.presence(), "idle")

    def test_a_session_ending_mid_tool_goes_offline(self):
        self.start_session()
        self.hook("/hook/pre-tool", "PreToolUse", tool_name="Bash", tool_input={"command": "sleep 60"})
        self.hook("/hook/session", "SessionEnd")
        self.assertEqual(self.presence(), "offline")


if __name__ == "__main__":
    unittest.main()
