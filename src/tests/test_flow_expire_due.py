import contextlib
import io
import json
import os
import time
import unittest
from unittest import mock

from pastor.hub import decisions, delivery, tasks
from tests.support import LiveHub

STEPS = ["delivery.expire_due", "tasks.expire_leases", "decisions.tick"]


class ExpireDueFlowTest(unittest.TestCase):
    def run_ticker(self, crashing=None, ticks=3):
        calls = []

        def step(name):
            def front_door(db):
                calls.append((name, db))
                if name == crashing:
                    raise RuntimeError(f"{name} lost its store")
            return front_door

        with mock.patch.object(delivery, "expire_due", step(STEPS[0])), \
                mock.patch.object(tasks, "expire_leases", step(STEPS[1])), \
                mock.patch.object(decisions, "tick", step(STEPS[2])):
            hub = LiveHub()
        log = io.StringIO()
        try:
            with mock.patch.dict(os.environ, {"PASTOR_LOG": "on"}), contextlib.redirect_stderr(log):
                hub.server.start_ticker(0.05)
                deadline = time.monotonic() + 5
                while len(calls) < len(STEPS) * ticks and time.monotonic() < deadline:
                    time.sleep(0.01)
                with hub.stream(hub.owner_tokens["jan"]) as events:
                    events.next()
                    hub.register("jan", "jan/claude-code#1")
                    served = events.next_event()["type"]
        finally:
            hub.close()
        failed = [json.loads(line)["front_door"] for line in log.getvalue().splitlines() if '"tick.failed"' in line]
        return [name for name, _ in calls], {db for _, db in calls} == {hub.db}, failed, served

    def test_every_tick_runs_the_due_steps_in_flow_order_on_the_hub_database(self):
        names, on_hub_db, failed, served = self.run_ticker()
        self.assertEqual(names[:9], STEPS * 3)
        self.assertTrue(on_hub_db)
        self.assertEqual((failed, served), ([], "agent.joined"))

    def test_a_crashing_step_is_logged_and_never_stops_the_other_steps_or_the_hub(self):
        names, _, failed, served = self.run_ticker(crashing="tasks.expire_leases")
        self.assertEqual(names[:9], STEPS * 3)
        self.assertGreaterEqual(len(failed), 3)
        self.assertEqual(set(failed), {"tasks.expire_leases"})
        self.assertEqual(served, "agent.joined")


if __name__ == "__main__":
    unittest.main()
