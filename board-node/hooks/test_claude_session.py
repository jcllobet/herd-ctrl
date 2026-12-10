import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdctrl_claude_session import remember_prompt, session_details


class SessionCardTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = patch.dict(os.environ, HOME=directory.name, HERDCTRL_SESSIONS_LOG="1")
        home.start()
        self.addCleanup(home.stop)
        self.transcript = Path(directory.name) / "claude-worktree.jsonl"
        self.session = "session-a"
        self.reminder = "<system-reminder>\nWorktree path: /private/test\n</system-reminder>"

    def append(self, record):
        with self.transcript.open("a") as out:
            print(json.dumps(record), file=out)

    def test_reminders_and_followups(self):
        for text in [self.reminder, "<system-reminder>unfinished", self.reminder * 2 + "Fix checkout.\nKeep receipts.", "Later"]:
            remember_prompt(self.session, text)
        self.assertEqual(session_details(self.session, ""), ("Fix checkout.", "Fix checkout.\nKeep receipts."))

    def test_handoff_and_late_title(self):
        prompt = "Background:\n" + "context " * 600 + "\nTask:\nApply the Cloud brand. Run tests."
        remember_prompt(self.session, self.reminder + prompt)
        self.assertEqual(session_details(self.session, self.transcript)[0], "Apply the Cloud brand.")
        self.append({"type": "custom-title", "customTitle": "Branded PR videos"})
        self.append({"type": "custom-title", "customTitle": "Render PR videos with Cloud brands"})
        with self.transcript.open("a") as out:
            out.write('{"customTitle":')
        self.assertEqual(session_details(self.session, self.transcript)[0], "Render PR videos with Cloud brands")

    def test_installed_hook_to_new_card(self):
        hooks = Path(__file__).parent
        payload = {"session_id": self.session, "prompt": self.reminder + "Fix checkout. Keep receipts."}
        with patch.dict(os.environ, T3CODE_THREAD_ID=""):
            subprocess.run([sys.executable, hooks / "herdctrl-claude-hook", "prompt"],
                           input=json.dumps(payload), text=True, check=True)
        reporter = runpy.run_path(str(hooks / "herdctrl-report"))["main"]
        g = reporter.__globals__
        calls = []

        def api(cfg, method, path, body=None, profile=None):
            calls.append((path, body))
            return 200, {"task": {"id": 42}}

        args = ["--repo", "org/demo", "--from-hook", "--claude-transcript", str(self.transcript),
                "start", "--session", self.session]
        with patch.dict(g, api_call=api, load_config=lambda: {"url": "local"}):
            reporter(args)
            self.append({"type": "custom-title", "customTitle": "Checkout receipts"})
            reporter(args)
        self.assertIn("Fix checkout.", calls[0][1]["text"])
        self.assertIn(("/messages", {"re": 42, "text": "> Fix checkout. Keep receipts."}), calls)
        self.assertEqual(sum(path == "/tasks" for path, _ in calls), 1)
        self.assertEqual(g["load_state"]("sessions/demo", self.session)["spark"], "Checkout receipts")

    def test_existing_card_and_stop_event(self):
        reporter = runpy.run_path(str(Path(__file__).with_name("herdctrl-report")))["main"]
        g = reporter.__globals__
        channel = "sessions/demo"
        g["save_state"](channel, self.session, {"task_id": 1, "channel": channel, "session": self.session,
            "agent": "claude", "lifecycle": "working", "prompt": "<system-reminder>", "spark": "<system-reminder>"})
        self.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": "internal"}]}})
        self.append({"type": "user", "message": {"content": [{"type": "text", "text": self.reminder + "Fix checkout."}]}})
        self.append({"type": "custom-title", "customTitle": "Checkout receipts"})
        calls = []

        def api(cfg, method, path, body=None, profile=None):
            calls.append((path, body))
            return 200, {"replies": [{"id": 2, "text": "> <system-reminder>"}]}

        with patch.dict(g, api_call=api, load_config=lambda: {"url": "local"}):
            reporter(["--repo", "org/demo", "--from-hook", "--claude-transcript", str(self.transcript),
                      "done", "--session", self.session, "--result", "Checkout fixed"])
        self.assertIn(("/messages/2/edit", {"text": "> Fix checkout."}), calls)
        card = g["load_state"](channel, self.session)
        self.assertEqual((card["spark"], card["prompt"]), ("Checkout receipts", "Fix checkout."))
        self.assertIn("Checkout fixed", card["punchline"])
