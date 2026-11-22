import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest

import local.daemon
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

    def test_the_scripts_are_executable_posix_sh(self):
        for script in SCRIPTS:
            path = os.path.join(HOOKS, script)
            with self.subTest(script=script):
                self.assertTrue(os.access(path, os.X_OK))
                with open(path) as file:
                    self.assertEqual(file.readline().strip(), "#!/bin/sh")
                self.assertEqual(subprocess.run(["/bin/sh", "-n", path]).returncode, 0)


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

    def test_the_harness_argument_names_the_session_and_its_parent_pid_reaches_the_daemon(self):
        code, out, _, _ = run("session.sh", self.daemon.url, self.body("SessionStart"), "codex", key=self.key)
        self.assertEqual((code, out), (0, b""))
        agent = self.hub.wait_for(lambda: next(iter(self.hub.cards), None))
        self.assertTrue(agent.startswith("jan/codex#"))
        session = next(iter(self.daemon.daemon.state.sessions.values()))
        self.assertTrue(session.ppids)


if __name__ == "__main__":
    unittest.main()
