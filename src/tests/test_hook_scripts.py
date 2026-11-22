import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import local.daemon
from local.daemon import server
from local.daemon.client import key_file
from tests.fake_hub import FakeHub, LocalDaemon

HOOKS = os.path.join(os.path.dirname(os.path.dirname(local.daemon.__file__)), "hooks")
SCRIPTS = ("pre.sh", "post.sh", "linger.sh", "rewake.sh", "session.sh")
QUICK = ("pre.sh", "post.sh", "session.sh")


def run(script, url, body=None, harness=None, timeout=45, key=""):
    args = [os.path.join(HOOKS, script), url] + ([harness, key] if harness else [])
    began = time.monotonic()
    done = subprocess.run(args, input=json.dumps(body or {"session_id": "s"}).encode(), capture_output=True,
                          timeout=timeout, env={"PATH": os.environ["PATH"]})
    return done.returncode, done.stdout, done.stderr, time.monotonic() - began


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DaemonDownTest(unittest.TestCase):
    def test_every_script_exits_0_and_prints_nothing_when_the_daemon_is_down(self):
        url = f"http://127.0.0.1:{free_port()}"
        for script in SCRIPTS:
            with self.subTest(script=script):
                code, out, err, _ = run(script, url)
                self.assertEqual((code, out, err), (0, b"", b""))

    def test_with_a_hung_daemon_the_quick_hooks_give_up_after_one_second_silently(self):
        hung = socket.socket()
        hung.bind(("127.0.0.1", 0))
        hung.listen(16)
        self.addCleanup(hung.close)
        url = "http://127.0.0.1:%d" % hung.getsockname()[1]
        key = os.path.join(tempfile.mkdtemp(), "daemon.key")
        self.addCleanup(os.remove, key)
        with open(key, "w") as out:
            out.write("X-Pastor-Key: k\n")
        for script in QUICK:
            with self.subTest(script=script):
                code, out, err, took = run(script, url, harness="codex", key=key)
                self.assertEqual((code, out, err), (0, b"", b""))
                self.assertGreaterEqual(took, 0.9)
                self.assertLess(took, 1.6)


class WithDaemonTest(unittest.TestCase):
    def setUp(self):
        self.hub = FakeHub()
        self.addCleanup(self.hub.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jan"], home=folder.name, linger_s=2.0)
        self.addCleanup(self.daemon.close)
        self.key = key_file(folder.name)

    def body(self, event):
        return {"session_id": "cx-1", "cwd": self.folder, "hook_event_name": event, "turn_id": "turn-1"}

    def test_rewake_exits_2_with_the_framed_message_on_stderr(self):
        result = {}
        thread = threading.Thread(target=lambda: result.update(
            done=run("rewake.sh", self.daemon.url, self.body("Stop"), "claude-code", key=self.key)), daemon=True)
        thread.start()
        agent = self.hub.wait_for(lambda: next(iter(self.hub.cards), None))
        self.hub.wait_for(lambda: "waiter_open" in self.hub.signals(agent))
        sent = self.hub.message("jesus/codex#01a1", [{"kind": "agent", "id": agent}], "wake up")
        thread.join(10)
        code, out, err, _ = result["done"]
        self.assertEqual((code, out), (2, b""))
        self.assertIn(f"[Pastor] Message {sent['id']}", err.decode())

    def test_a_hook_the_daemon_refuses_prints_one_line_naming_the_key_and_the_daemon_logs_it(self):
        wrong = os.path.join(self.folder, "wrong.key")
        with open(wrong, "w") as out:
            out.write("X-Pastor-Key: wrong\n")
        for key in (wrong, os.path.join(self.folder, "missing.key")):
            for script in ("pre.sh", "post.sh", "session.sh"):
                with self.subTest(script, key=key), mock.patch.object(server, "log_event") as logged:
                    code, out, err, _ = run(script, self.daemon.url, self.body("PreToolUse"), "claude-code", key=key)
                    self.assertEqual((code, out, len(err.decode().splitlines())), (1, b"", 1))
                    self.assertIn(key, err.decode())
                    self.assertIn("daemon.refused", [c.args[0] for c in logged.call_args_list])

    def test_the_harness_argument_names_the_session_and_its_parent_pid_reaches_the_daemon(self):
        code, out, _, _ = run("session.sh", self.daemon.url, self.body("SessionStart"), "codex", key=self.key)
        self.assertEqual((code, out), (0, b""))
        agent = self.hub.wait_for(lambda: next(iter(self.hub.cards), None))
        self.assertTrue(agent.startswith("jan/codex#"))
        session = next(iter(self.daemon.daemon.state.sessions.values()))
        self.assertTrue(session.ppids)


if __name__ == "__main__":
    unittest.main()
