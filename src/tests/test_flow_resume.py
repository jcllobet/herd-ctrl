import threading
import time

from hub.watcher import watch_tick
from tests.task_support import HeldCase


class ResumeTest(HeldCase):
    def test_an_agent_paused_for_usage_is_woken_when_it_resets_and_holds_its_task_again(self):
        session = "s-resume"
        task = self.hold(session)
        self.edit(session, "refunds.py", "def refund(amount):\n    return amount\n")
        info = self.fixtures["transcripts"]["stop_failure_usage_limit"][0]["apiErrorParams"]["rate_limit_info"]
        info["resetsAt"] = int(time.time()) + 2
        self.hook(session, "stop_failure_usage_limit")
        woke = {}
        waiter = threading.Thread(target=lambda: woke.update(text=self.hook(session, "stop_failure_usage_limit",
                                                                            "/hook/wait")), daemon=True)
        waiter.start()
        self.assertEqual(self.wait_for(lambda: self.task(task)["paused"])["reason"], "usage_limit")
        watch_tick(self.hub.db)
        self.assertEqual(self.task(task)["state"], "paused")
        time.sleep(max(0.0, info["resetsAt"] - time.time()) + 0.1)
        watch_tick(self.hub.db)
        watch_tick(self.hub.db)
        waiter.join(15)
        self.assertIn(f"task {task} is yours again", woke.get("text", ""))
        shown = self.task(task)
        self.assertEqual((shown["state"], shown["controller"].split("#")[0]), ("working", "jesus/claude-code"))
