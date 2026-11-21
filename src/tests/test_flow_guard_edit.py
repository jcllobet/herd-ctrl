import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pastor.hub import conflicts
from pastor.local import guard
from pastor.platform import fake_clock, now_ms
from tests.support import LiveHub
from tests.test_conflicts import CLAUDE, CODEX, MINUTE, SPACE, FakeDecisions, logged

DEMO = Path(__file__).resolve().parents[1] / "demo" / "app"
FILE = "src/payments.py"
SIGNATURE_V2 = "def refund(ledger: Ledger, payment_id: str, amount_cents: Optional[int] = None, reason: str = \"\") -> Refund:"
SIGNATURE_V1 = "def refund(ledger: Ledger, payment_id: str, amount_cents: Optional[int] = None) -> Refund:"


class Laptop:
    def __init__(self, hub, agent: str, folder: Path):
        self.hub, self.agent, self.root = hub, agent, folder / agent.split("/")[0]
        shutil.copytree(DEMO, self.root)
        for args in (["init", "-q"], ["add", "."], ["-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "seed"]):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)
        self.token = hub.register(agent.split("/")[0], agent, space=SPACE)
        self.hub.post("/v1/agents/signal", {"signal": "session_start"}, self.token)
        self.cache = None
        self.worktree = None

    def refresh(self) -> None:
        status, hold = self.hub.post("/v1/hold", {}, self.token)
        assert status == 200, hold
        self.cache = {**hold, "fetched_ms": now_ms()}

    def pre_tool(self, tool: str, tool_input: dict) -> dict:
        result = guard.pre_tool(tool, tool_input, self.cache, root=str(self.root), cwd=str(self.root))
        for touch in result.touches:
            status, body = self.hub.post("/v1/touches", touch, self.token)
            assert status == 200, body
        if "permissionDecision" not in result.reply.get("hookSpecificOutput", {}):
            self.apply(tool, tool_input)
        return result.reply

    def apply(self, tool: str, tool_input: dict) -> None:
        if tool == "Edit":
            path = self.root / tool_input["file_path"]
            path.write_text(path.read_text().replace(tool_input["old_string"], tool_input["new_string"], 1))

    def edit(self, old: str, new: str) -> dict:
        return self.pre_tool("Edit", {"file_path": FILE, "old_string": old, "new_string": new, "replace_all": False})

    def watch(self) -> list:
        touches, self.worktree = guard.scan_worktree(str(self.root), self.worktree)
        for touch in touches:
            self.hub.post("/v1/touches", touch._asdict(), self.token)
        return touches


def denied(reply: dict) -> bool:
    return reply.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


class GuardEditFlowTest(unittest.TestCase):
    def setUp(self):
        clock = fake_clock(now_ms())
        self.clock = clock.__enter__()
        self.addCleanup(clock.__exit__, None, None, None)
        self.hub = LiveHub(ticks=[("conflicts.tick", conflicts.tick)])
        self.addCleanup(self.hub.close)
        self.decisions = FakeDecisions(self.hub.db)
        patch = mock.patch("pastor.hub.decisions.open_decision", self.decisions.open_decision)
        patch.start()
        self.addCleanup(patch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.codex = Laptop(self.hub, CODEX, Path(folder.name))
        self.claude = Laptop(self.hub, CLAUDE, Path(folder.name))

    def log(self, *types):
        return logged(self.hub.db, *types)

    def held(self):
        self.codex.refresh()
        patch = (f"*** Begin Patch\n*** Update File: {self.codex.root}/{FILE}\n@@\n-{SIGNATURE_V1}\n+{SIGNATURE_V2}\n"
                 f"*** End Patch")
        self.assertEqual(self.codex.pre_tool("apply_patch", {"command": patch}), {})
        path = self.codex.root / FILE
        path.write_text(path.read_text().replace(SIGNATURE_V1, SIGNATURE_V2))
        self.claude.refresh()
        return self.claude.edit(SIGNATURE_V1, SIGNATURE_V1.replace(") -> Refund:", ", note: str = \"\") -> Refund:"))

    def test_second_mover_is_held_and_the_hub_opens_the_conflict(self):
        reply = self.held()
        self.assertTrue(denied(reply))
        reason = reply["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn(CODEX, reason)
        self.assertIn("refund()", reason)
        self.assertEqual([e["data"]["symbol"] for e in self.log("coding.touch")], ["refund"])
        self.assertEqual([e["data"]["reason"] for e in self.log("coding.edit_denied")], [reason])
        self.assertEqual([(e["data"]["first"], e["data"]["second"]) for e in self.log("coding.conflict_opened")],
                         [(CODEX, CLAUDE)])
        self.assertNotIn("note: str", (self.claude.root / FILE).read_text())

    def test_body_edits_and_the_first_mover_go_ahead(self):
        self.held()
        self.claude.refresh()
        body = self.claude.edit("    payment.refunded_cents += amount\n", "    payment.refunded_cents = payment.refunded_cents + amount\n")
        self.assertFalse(denied(body))
        self.assertIn("Body edits", body["hookSpecificOutput"]["additionalContext"])
        self.codex.refresh()
        again = self.codex.edit(SIGNATURE_V2, SIGNATURE_V2.replace('reason: str = ""', 'reason: str = "requested"'))
        self.assertEqual(again, {})
        self.assertEqual([e["data"]["kind"] for e in self.log("coding.touch")], ["signature", "body", "signature"])

    def test_a_stale_cache_or_a_down_daemon_never_blocks(self):
        self.held()
        self.claude.refresh()
        self.clock.advance(31_000)
        stale = self.claude.edit(SIGNATURE_V1, SIGNATURE_V1.replace(") -> Refund:", ", note: str = \"\") -> Refund:"))
        self.assertFalse(denied(stale))
        self.assertIn("could not confirm", stale["hookSpecificOutput"]["additionalContext"])
        self.claude.cache = None
        self.assertFalse(denied(self.claude.edit("note: str", "note: int")))

    def test_an_unparsable_file_gets_a_whole_file_touch_and_is_never_held(self):
        self.held()
        self.claude.refresh()
        reply = self.claude.edit(SIGNATURE_V1, SIGNATURE_V1.replace(") -> Refund:", ", note: str = \"\" -> Refund:"))
        self.assertFalse(denied(reply))
        self.assertEqual(self.log("coding.touch")[-1]["data"], {"agent": CLAUDE, "file": FILE, "symbol": "", "kind": "body"})

    def test_a_shell_edit_is_recorded_by_the_watcher_after_the_fact(self):
        self.held()
        path = self.claude.root / FILE
        path.write_text(path.read_text().replace(SIGNATURE_V1, SIGNATURE_V1.replace("payment_id: str", "payment_id: int")))
        self.assertEqual([(t.symbol, t.kind) for t in self.claude.watch()], [("refund", "signature")])
        self.assertEqual(self.claude.watch(), [])
        self.assertEqual(self.log("coding.touch")[-1]["data"]["agent"], CLAUDE)

    def test_the_held_agent_is_released_when_the_first_step_is_done(self):
        self.held()
        thread = self.log("coding.conflict_opened")[0]["thread"]
        made = self.decisions.record(thread, [(CODEX, "add reason to refund"), (CLAUDE, "add note to refund")])
        self.hub.server.tick()
        self.claude.refresh()
        retry = (SIGNATURE_V1, SIGNATURE_V1.replace(") -> Refund:", ", note: str = \"\") -> Refund:"))
        self.assertIn("add reason to refund", self.claude.edit(*retry)["hookSpecificOutput"]["permissionDecisionReason"])
        made = self.decisions.step_done(thread, made, 1)
        self.hub.server.tick()
        self.claude.refresh()
        self.assertFalse(denied(self.claude.edit(*retry)))
        self.decisions.step_done(thread, made, 2)
        self.hub.server.tick()
        self.assertEqual(self.log("coding.conflict_state")[-1]["data"]["state"], "resolved")

    def test_the_hold_is_gone_after_sixty_minutes(self):
        self.held()
        self.clock.advance(60 * MINUTE)
        self.claude.refresh()
        self.assertEqual(self.claude.cache["holds"], [])
        self.assertFalse(denied(self.claude.edit(SIGNATURE_V1, SIGNATURE_V1.replace("payment_id", "payment"))))
        self.hub.server.tick()
        self.assertEqual(self.log("coding.conflict_state")[-1]["data"]["state"], "stale")


if __name__ == "__main__":
    unittest.main()
