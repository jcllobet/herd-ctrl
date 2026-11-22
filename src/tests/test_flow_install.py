import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request

from tests.fake_hub import FakeHub, LocalDaemon

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(SRC, "pastor.py")
SETUP = os.path.join(SRC, "demo", "setup_demo.sh")


def snapshot(folder):
    found = {}
    for here, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in names:
            path = os.path.join(here, name)
            with open(path, "rb") as file:
                found[os.path.relpath(path, folder)] = hashlib.sha256(file.read()).hexdigest()
    return found


def the_handler(groups):
    [group] = groups
    [handler] = group["hooks"]
    return handler


class InstallFlow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.realpath(folder.name)
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        subprocess.run(["sh", SETUP, os.path.join(self.root, "demo")], check=True, capture_output=True)
        self.jan = os.path.join(self.root, "demo", "jan-proj")
        self.jesus = os.path.join(self.root, "demo", "jesus-proj")
        self.hub = FakeHub()
        self.addCleanup(self.hub.close)
        self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jan"], linger_s=2.0)
        self.addCleanup(self.daemon.close)
        self.port = self.daemon.url.rsplit(":", 1)[1]

    def pastor(self, *argv):
        done = subprocess.run([sys.executable, MAIN, *argv], capture_output=True, text=True, timeout=30,
                              env={"PATH": os.environ["PATH"], "HOME": self.home, "PASTOR_HOME": self.daemon.home})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def hook_input(self, event, **extra):
        return {"session_id": "cc-flow", "cwd": self.jan, "hook_event_name": event,
                "transcript_path": os.path.join(self.root, "cc-flow.jsonl"), **extra}

    def run_command(self, handler, body):
        done = subprocess.run(["/bin/sh", "-c", handler["command"]], input=json.dumps(body), capture_output=True,
                              text=True, timeout=handler["timeout"] + 5, cwd=self.jan, env={"PATH": os.environ["PATH"]})
        return done.returncode, done.stdout, done.stderr

    def post(self, handler, body):
        request = urllib.request.Request(handler["url"], data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=handler["timeout"]) as response:
            return json.loads(response.read())

    def peer_message(self, agent, text):
        sent = self.hub.message("jesus/codex#01a1", [{"kind": "agent", "id": agent}], text)
        self.hub.wait_for(lambda: any(e.id == sent["id"] for e in self.daemon.daemon.state.inbox.values()))
        return sent

    def test_claude_install_twice_changes_no_byte_and_the_installed_hooks_and_server_reach_the_daemon(self):
        first = self.pastor("install", "claude", "--project", self.jan, "--daemon-port", self.port)
        self.assertIn(f"Your Pastor daemon answers at {self.daemon.url}.", first.stdout)
        installed = snapshot(self.jan)
        self.assertTrue({".claude/settings.json", ".mcp.json", "CLAUDE.md", ".claude/commands/msg.md"} <= set(installed))
        again = self.pastor("install", "claude", "--project", self.jan, "--daemon-port", self.port)
        self.assertEqual(snapshot(self.jan), installed)
        self.assertEqual([line.split()[0] for line in again.stdout.splitlines()[:4]], ["unchanged"] * 4)
        self.assertEqual(snapshot(self.home), {})

        with open(os.path.join(self.jan, ".claude", "settings.json")) as file:
            hooks = json.load(file)["hooks"]
        self.assertEqual(self.run_command(the_handler(hooks["SessionStart"]), self.hook_input("SessionStart")),
                         (0, "", ""))
        agent = self.hub.wait_for(lambda: next((a for a in self.hub.cards if a.startswith("jan/claude-code#")), None))
        bash = {"tool_name": "Bash", "tool_input": {"command": "sleep 5"}}
        self.post(the_handler(hooks["PreToolUse"]), self.hook_input("PreToolUse", **bash))
        self.peer_message(agent, "FLOW-BUSY-1: which database do the refund tests use?")
        boundary = self.post(the_handler(hooks["PostToolUse"]), self.hook_input("PostToolUse", **bash))
        self.assertIn("FLOW-BUSY-1", boundary["hookSpecificOutput"]["additionalContext"])

        stop, result = the_handler(hooks["Stop"]), {}
        self.assertTrue(stop["async"] and stop["asyncRewake"])
        waiter = threading.Thread(target=lambda: result.update(done=self.run_command(stop, self.hook_input("Stop"))),
                                  daemon=True)
        waiter.start()
        self.hub.wait_for(lambda: "waiter_open" in self.hub.signals(agent))
        self.peer_message(agent, "FLOW-IDLE-2: are you there?")
        waiter.join(10)
        code, out, err = result["done"]
        self.assertEqual((code, out), (2, ""))
        self.assertIn("FLOW-IDLE-2", err)

        with open(os.path.join(self.jan, ".mcp.json")) as file:
            server = json.load(file)["mcpServers"]["pastor"]
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "pastor_status", "arguments": {}}}]
        done = subprocess.run([server["command"], *server["args"]], input="".join(json.dumps(r) + "\n" for r in requests),
                              capture_output=True, text=True, timeout=20, cwd=self.jan, env={"PATH": os.environ["PATH"]})
        replies = {r["id"]: r for r in map(json.loads, done.stdout.splitlines())}
        self.assertEqual(replies[1]["result"]["serverInfo"]["name"], "pastor")
        status = json.loads(replies[2]["result"]["content"][0]["text"])
        self.assertEqual(status["agent"], agent)

    def test_codex_inline_prints_overrides_and_writes_no_global_file(self):
        before = snapshot(self.home)
        done = self.pastor("install", "codex", "--project", self.jesus, "--daemon-port", self.port, "--inline")
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(before, {})
        self.assertIn("AGENTS.md", snapshot(self.jesus))
        words = shlex.split(done.stdout)
        self.assertEqual(words[::2], ["-c"] * (len(words) // 2))
        self.assertIn(f'command="{os.path.join(SRC, "local", "hooks", "linger.sh")} '
                      f'http://127.0.0.1:{self.port} codex {self.daemon.home}/daemon.key",timeout=35', done.stdout)


if __name__ == "__main__":
    unittest.main()
