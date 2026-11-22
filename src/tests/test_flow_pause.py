import os
import subprocess
import threading
import time
from unittest import mock
from urllib.parse import quote

from hub.watcher import watch_tick
from tests.task_support import SPACE, HeldCase


class PauseTest(HeldCase):
    def stop_twice(self, session: str, task: str):
        text = self.hook(session, "stop", "/hook/wait")
        self.assertIn("Check in now", text)
        threading.Thread(target=self.hook, args=(session, "stop", "/hook/wait"), daemon=True).start()

    def passing_then_limited(self, session: str, task: str):
        self.hook(session, "stop_failure_overloaded")
        self.hook(session, "stop_failure_usage_limit")

    def reset_too_far(self, session: str, task: str):
        info = self.fixtures["transcripts"]["stop_failure_usage_limit"][0]["apiErrorParams"]["rate_limit_info"]
        with mock.patch.dict(info, {"resetsAt": 99999999999999999999}):
            self.hook(session, "stop_failure_usage_limit")

    def broken_checkout_then_limited(self, session: str, task: str):
        status, answer = self.daemon.local("pastor_task", {"action": "checkin", "task": task, "text": "half"},
                                           self.caller(session))
        self.assertEqual(status, 200, answer)
        with open(os.path.join(self.repo, ".git", "HEAD"), "w") as out:
            out.write("ref: refs/heads/gone\n")
        self.hook(session, "stop_failure_usage_limit")

    def test_each_way_a_held_task_stops_pauses_it_with_its_reason_and_saved_work(self):
        table = [
            ("usage_limit", self.passing_then_limited, 1795356818000),
            ("usage_limit", self.reset_too_far, None),
            ("rate_limit", lambda s, t: self.hook(s, "stop_failure_rate_limit"), None),
            ("session_closed", lambda s, t: self.hook(s, "session_end"), None),
            ("stopped", self.stop_twice, None),
            ("stalled", lambda s, t: self.hook(s, "user_prompt_submit"), None),
            ("usage_limit", self.broken_checkout_then_limited, 1795356818000),
        ]
        for row, (reason, stop, resets) in enumerate(table):
            with self.subTest(reason, resets=resets):
                session = f"s-{row}-{reason}"
                with mock.patch.dict(os.environ, {"PASTOR_SLICE_S": "1" if reason == "stalled" else "900"}):
                    task = self.hold(session)
                self.edit(session, f"{session}.py", f"reason = {reason!r}\nrow = {row}\n")
                stop(session, task)
                paused = self.wait_for(lambda: self.task(task)["paused"])
                self.assertEqual((paused["reason"], paused["resets_at_ms"]), (reason, resets))
                record = self.records(task)[-1]
                self.assertEqual((record["kind"], record["reason"], record["resets_at_ms"]), ("paused", reason, resets))
                self.assertEqual([f["path"] for f in record["files"]], [f"{session}.py"])
                self.assertEqual(self.on_origin(task), record["snapshot"]["commit"])
        self.assertIn("could not take a new snapshot", record["note"])
        presence = {row["handle"]: row["state"] for row in self.hub.get(
            f"/v1/presence?space={quote(SPACE)}", self.hub.frontend_tokens["jesus"])[1]}
        self.assertEqual([state for handle, state in presence.items() if "#" in handle].count("limited"), 4)


class LeaseTest(HeldCase):
    lease_s = "3"

    def test_the_daemon_renews_the_lease_while_the_session_lives_and_it_lapses_once_the_session_is_gone(self):
        session = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (session.kill(), session.wait()))
        task = self.hold("s-lease", ppid=session.pid)
        self.edit("s-lease", "lease.py", "lease = 1\n", session.pid)
        time.sleep(5)
        watch_tick(self.hub.db)
        self.assertEqual(self.task(task)["state"], "working")
        session.kill()
        session.wait()
        time.sleep(4)
        watch_tick(self.hub.db)
        self.assertEqual(self.task(task)["paused"]["reason"], "lease_lapsed")
        self.assertEqual(self.records(task)[-1]["snapshot"]["commit"], self.on_origin(task))
