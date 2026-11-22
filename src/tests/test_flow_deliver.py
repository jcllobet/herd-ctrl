import json
import os
import subprocess
import tempfile
import threading
import time
import unittest

import local.daemon
from contract.platform import fake_clock
from local.daemon.client import key_file
from tests.fake_hub import FakeHub, LocalDaemon

HOOKS = os.path.join(os.path.dirname(os.path.dirname(local.daemon.__file__)), "hooks")


def script(name, url, body, harness, key):
    done = subprocess.run([os.path.join(HOOKS, name), url, harness, key], input=json.dumps(body).encode(),
                          capture_output=True, timeout=45, env={"PATH": os.environ["PATH"]})
    return done.returncode, done.stdout.decode(), done.stderr.decode()


class DeliverIntoSessionFlow(unittest.TestCase):
    def setUp(self):
        self.hub = FakeHub()
        self.addCleanup(self.hub.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jan"], home=tempfile.mkdtemp(dir=self.folder),
                                  linger_s=3.0)
        self.addCleanup(self.daemon.close)
        self.key = key_file(self.daemon.home)

    def hook_input(self, event, session, **extra):
        transcript = os.path.join(self.folder, f"{session}.jsonl")
        open(transcript, "a").close()
        return {"session_id": session, "transcript_path": transcript, "cwd": self.folder, "hook_event_name": event,
                **extra}

    def registered(self, harness):
        return self.hub.wait_for(lambda: next((a for a in self.hub.cards if a.startswith(f"jan/{harness}#")), None))

    def peer_message(self, agent, token):
        sent = self.hub.message("jesus/codex#01a1", [{"kind": "agent", "id": agent}], f"Token {token}: are you there?")
        self.hub.wait_for(lambda: any(e.id == sent["id"] for e in self.daemon.daemon.state.inbox.values()))
        return sent

    def receipts(self, message_id):
        return [(e["data"]["state"], e["data"].get("via")) for e in self.hub.events
                if e["type"] == "receipt.updated" and e["data"]["message"] == message_id and e["actor"] != "hub"]

    def test_step_1_and_5_a_busy_claude_session_gets_it_at_a_tool_boundary_then_it_is_read(self):
        bash = self.hook_input("PostToolUse", "cc-busy", tool_name="Bash", tool_input={"command": "sleep 5"})
        self.assertEqual(self.daemon.hook("/hook/post-tool", bash), {})
        sent = self.peer_message(self.registered("claude-code"), "FLOW-BUSY-1")
        context = self.daemon.hook("/hook/post-tool", bash)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("FLOW-BUSY-1", context)
        with open(bash["transcript_path"], "a") as transcript:
            transcript.write(json.dumps({"type": "attachment", "attachment": {"content": context}}) + "\n")
        self.daemon.hook("/hook/pre-tool", self.hook_input("PreToolUse", "cc-busy", tool_name="Bash"))
        self.hub.wait_for(lambda: len(self.receipts(sent["id"])) == 2)
        self.assertEqual(self.receipts(sent["id"]), [("delivered", "tool_boundary_hook"), ("read", None)])

    def test_step_2_an_idle_claude_session_is_woken_by_rewake_sh(self):
        result = {}
        stop = self.hook_input("Stop", "cc-idle", stop_hook_active=False)
        threading.Thread(target=lambda: result.update(
            done=script("rewake.sh", self.daemon.url, stop, "claude-code", self.key)), daemon=True).start()
        agent = self.registered("claude-code")
        self.hub.wait_for(lambda: "waiter_open" in self.hub.signals(agent))
        sent = self.peer_message(agent, "FLOW-IDLE-2")
        self.hub.wait_for(lambda: "done" in result)
        code, out, err = result["done"]
        self.assertEqual((code, out), (2, ""))
        self.assertIn("FLOW-IDLE-2", err)
        self.hub.wait_for(lambda: self.receipts(sent["id"]))
        self.assertEqual(self.receipts(sent["id"]), [("delivered", "rewake_waiter")])

    def test_step_1_and_3_codex_gets_it_through_post_sh_when_busy_and_linger_sh_when_idle(self):
        post = self.hook_input("PostToolUse", "cx-1", tool_name="shell", turn_id="turn-1")
        self.assertEqual(script("post.sh", self.daemon.url, post, "codex", self.key), (0, "{}", ""))
        agent = self.registered("codex")
        busy = self.peer_message(agent, "FLOW-CX-POST-3")
        code, out, _ = script("post.sh", self.daemon.url, post, "codex", self.key)
        self.assertIn("FLOW-CX-POST-3", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        result = {}
        stop = self.hook_input("Stop", "cx-1", turn_id="turn-1", stop_hook_active=False)
        threading.Thread(target=lambda: result.update(
            done=script("linger.sh", self.daemon.url, stop, "codex", self.key)), daemon=True).start()
        self.hub.wait_for(lambda: "waiter_open" in self.hub.signals(agent))
        idle = self.peer_message(agent, "FLOW-CX-LINGER-4")
        self.hub.wait_for(lambda: "done" in result)
        code, out, err = result["done"]
        decision = json.loads(out)
        self.assertEqual((code, decision["decision"]), (0, "block"))
        self.assertIn("FLOW-CX-LINGER-4", decision["reason"])
        self.hub.wait_for(lambda: self.receipts(busy["id"]) and self.receipts(idle["id"]))
        self.assertEqual(self.receipts(busy["id"]), [("delivered", "tool_boundary_hook")])
        self.assertEqual(self.receipts(idle["id"]), [("delivered", "linger_hook")])

    def test_step_3_failure_nothing_within_the_linger_window_ends_the_turn_normally(self):
        stop = self.hook_input("Stop", "cx-quiet", turn_id="turn-1")
        began = time.monotonic()
        self.assertEqual(script("linger.sh", self.daemon.url, stop, "codex", self.key), (0, "{}", ""))
        self.assertGreaterEqual(time.monotonic() - began, 2.9)

    def test_step_6_a_delivery_that_never_landed_is_resent_at_a_later_boundary_as_a_repeat(self):
        with fake_clock(time.time_ns() // 1_000_000) as clock:
            bash = self.hook_input("PostToolUse", "cc-lost", tool_name="Bash")
            self.daemon.hook("/hook/post-tool", bash)
            sent = self.peer_message(self.registered("claude-code"), "FLOW-LOST-5")
            self.daemon.hook("/hook/post-tool", bash)
            clock.advance(3000)
            repeat = self.daemon.hook("/hook/post-tool", bash)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"(repeat of {sent['id']})", repeat.splitlines()[0])
        self.hub.wait_for(lambda: len(self.receipts(sent["id"])) == 2)
        self.assertEqual(self.receipts(sent["id"]), [("delivered", "tool_boundary_hook")] * 2)

    def test_edge_a_fresh_session_that_never_ended_a_turn_gets_it_at_its_first_tool_boundary(self):
        self.daemon.hook("/hook/pre-tool", self.hook_input("PreToolUse", "cc-fresh", tool_name="Read"))
        sent = self.peer_message(self.registered("claude-code"), "FLOW-FRESH-6")
        context = self.daemon.hook("/hook/post-tool", self.hook_input("PostToolUse", "cc-fresh", tool_name="Read"))
        self.assertIn(sent["id"], context["hookSpecificOutput"]["additionalContext"])

    def test_edge_a_subagent_fires_the_hook_and_the_main_agent_still_gets_it(self):
        main = self.hook_input("PostToolUse", "cc-sub", tool_name="Bash")
        self.daemon.hook("/hook/post-tool", main)
        sent = self.peer_message(self.registered("claude-code"), "FLOW-SUB-7")
        self.assertEqual(self.daemon.hook("/hook/post-tool", {**main, "agent_id": "a1", "agent_type": "Explore"}), {})
        self.assertIn(sent["id"], self.daemon.hook("/hook/post-tool", main)["hookSpecificOutput"]["additionalContext"])


if __name__ == "__main__":
    unittest.main()
