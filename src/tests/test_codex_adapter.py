import contextlib
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from local.install import install_codex
from tests.fake_hub import FakeHub, LocalDaemon

try:
    import tomllib
except ImportError:
    tomllib = None


class CodexAdapterTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.realpath(folder.name)
        self.project = os.path.join(self.root, "jesus-proj")
        os.makedirs(self.project)
        self.hub = FakeHub()
        self.addCleanup(self.hub.close)
        self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jesus"], owner="jesus", linger_s=2.0)
        self.addCleanup(self.daemon.close)
        environ = {k: v for k, v in os.environ.items() if k != "CODEX_HOME"}
        with mock.patch.dict(os.environ, {**environ, "HOME": os.path.join(self.root, "home"),
                                           "PASTOR_HOME": self.daemon.home}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()):
            install_codex(["--project", self.project, "--daemon-port", self.daemon.url.rsplit(":", 1)[1], "--yes"])
        self.codex = os.path.join(self.root, "home", ".codex")
        with open(os.path.join(self.codex, "hooks.json")) as file:
            self.hooks = json.load(file)["hooks"]

    def hook(self, event, **extra):
        [group] = self.hooks[event]
        [handler] = group["hooks"]
        body = {"session_id": "019a-codex-adapter", "turn_id": "019a-turn-1", "cwd": self.project,
                "transcript_path": os.path.join(self.root, "rollout.jsonl"), "hook_event_name": event,
                "model": "gpt-5.6-luna", "permission_mode": "bypassPermissions", **extra}
        done = subprocess.run(["/bin/sh", "-c", handler["command"]], input=json.dumps(body), capture_output=True,
                              text=True, timeout=handler["timeout"] + 5, cwd=self.project, env={"PATH": os.environ["PATH"]})
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def agent(self):
        return self.hub.wait_for(lambda: next((a for a in self.hub.cards if a.startswith("jesus/codex#")), None))

    def peer_message(self, text):
        sent = self.hub.message("jan/claude-code#9a1b2c3d", [{"kind": "agent", "id": self.agent()}], text)
        self.hub.wait_for(lambda: any(e.id == sent["id"] for e in self.daemon.daemon.state.inbox.values()))
        return sent

    def receipt_moves(self, message):
        return self.hub.wait_for(lambda: [(r["state"], r["via"]) for r in self.hub.receipts(message=message["id"])])

    def test_a_busy_codex_gets_the_message_as_post_tool_context(self):
        self.assertIsNone(self.hook("SessionStart", source="startup"))
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="Run the tests"))
        bash = {"tool_name": "Bash", "tool_input": {"command": "sleep 3"}, "tool_use_id": "exec-1"}
        self.assertIn(self.hook("PreToolUse", **bash), (None, {}))
        sent = self.peer_message("CX-ADAPTER-1: which database do the refund tests use?")
        answer = self.hook("PostToolUse", tool_response="done", **bash)
        self.assertEqual(answer["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("CX-ADAPTER-1", answer["hookSpecificOutput"]["additionalContext"])
        self.assertIn(f"[Pastor] Message {sent['id']}", answer["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.receipt_moves(sent), [("delivered", "tool_boundary_hook")])

    def test_a_codex_ending_its_turn_lingers_and_keeps_going_with_a_message(self):
        self.hook("SessionStart", source="startup")
        result = {}
        linger = threading.Thread(target=lambda: result.update(answer=self.hook("Stop", stop_hook_active=False)),
                                  daemon=True)
        linger.start()
        self.hub.wait_for(lambda: "waiter_open" in self.hub.signals(self.agent()))
        sent = self.peer_message("CX-ADAPTER-2: are you there?")
        linger.join(10)
        self.assertEqual(result["answer"]["decision"], "block")
        self.assertIn("CX-ADAPTER-2", result["answer"]["reason"])
        self.assertEqual(self.receipt_moves(sent), [("delivered", "linger_hook")])
        self.assertEqual(self.hook("Stop", stop_hook_active=True), {})

    @unittest.skipUnless(tomllib, "reading TOML needs Python 3.11+")
    def test_the_mcp_server_codex_starts_acts_as_the_session_its_hooks_registered(self):
        self.hook("SessionStart", source="startup")
        with open(os.path.join(self.codex, "config.toml"), "rb") as file:
            server = tomllib.load(file)["mcp_servers"]["pastor"]
        self.assertEqual(server["default_tools_approval_mode"], "approve")
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "pastor_status", "arguments": {}}}]
        done = subprocess.run([server["command"], *server["args"]], input="".join(json.dumps(r) + "\n" for r in requests),
                              capture_output=True, text=True, timeout=20, cwd=self.project, env={"PATH": os.environ["PATH"]})
        replies = {r["id"]: r for r in map(json.loads, done.stdout.splitlines())}
        self.assertEqual(json.loads(replies[2]["result"]["content"][0]["text"])["agent"], self.agent())


if __name__ == "__main__":
    unittest.main()
