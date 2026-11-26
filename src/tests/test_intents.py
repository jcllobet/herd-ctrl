import json
import os
import time
import unittest
from unittest import mock

from contract.platform import now_ms
from hub import intents
from hub.board import follow_step
from hub.db import transaction
from hub.watcher import watch_tick
from tests.task_support import JAN, JESUS, SPACE, TaskHubCase, record

FILE = "src/payments.py"
COMMIT = "9f2c1e0a" * 5


class IntentCase(TaskHubCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"PASTOR_PARK_S": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def ask(self, agent: str, held: dict, file: str = FILE, *regions: str):
        return self.hub.post("/v1/intents/request", {"task": held["task"], "claim": held["claim"],
                                                     "edits": [{"file": file, "regions": list(regions)}]},
                             self.tokens[agent])

    def live(self, agent: str = JESUS) -> list:
        return self.get(f"/v1/intents?repo={SPACE}", self.tokens[agent])["intents"]

    def events(self) -> list:
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT type, data FROM events WHERE type LIKE 'intent.%' ORDER BY id").fetchall()
        return [(row["type"], json.loads(row["data"])) for row in rows]

    def pause(self, agent: str, held: dict) -> None:
        self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": record(
            held["task"], 1, agent, "paused", reason="usage_limit")}, self.tokens[agent])

    def past_park_deadline(self) -> None:
        watch_tick(self.hub.db, now_ms() + 1500)


class IntentChartTest(IntentCase):
    def test_an_intent_is_held_parked_moved_released_and_freed_along_its_chart(self):
        held = self.claimed(JESUS)
        self.assertEqual(self.ask(JESUS, held, FILE, "refund", "export")[1]["granted"], True)
        intents.sync_labels(self.hub.db)
        labels = self.board.message(held["board_task"])["labels"]
        self.assertEqual(labels["pastor.intent"], f"{FILE}#refund, {FILE}#export")
        self.pause(JESUS, held)
        self.assertEqual({(i["region"], i["state"], i["task"]) for i in self.live()},
                         {("refund", "parked", held["task"]), ("export", "parked", held["task"])})
        again = self.ok(f"/v1/tasks/{held['task']}/resume", {}, self.tokens[JESUS])
        self.assertEqual({(i["region"], i["state"], i["holder"]) for i in self.live()},
                         {("refund", "held", JESUS), ("export", "held", JESUS)})
        self.ok("/v1/intents/release", {"task": held["task"], "claim": again["claim"], "commit": COMMIT,
                                        "intents": [{"file": FILE, "region": "refund"}]}, self.tokens[JESUS])
        self.assertEqual([i["region"] for i in self.live()], ["export"])
        self.ok(f"/v1/tasks/{held['task']}/records", {"claim": again["claim"], "record": record(
            held["task"], 2, JESUS, "completed")}, self.tokens[JESUS])
        self.assertEqual(self.live(), [])
        other = self.claimed(JAN)
        self.ask(JAN, other, FILE, "refund")
        self.pause(JAN, other)
        self.past_park_deadline()
        self.assertEqual(self.live(), [])
        intents.sync_labels(self.hub.db)
        self.assertNotIn("pastor.intent", self.board.message(other["board_task"])["labels"])
        dropped = self.claimed(JAN)
        self.ask(JAN, dropped, FILE, "refund")
        follow_step(self.hub.db)
        self.board._call("POST", f"/tasks/{dropped['board_task']}/cancel", {"reason": "not needed"}, profile="herdctrl")
        follow_step(self.hub.db)
        self.assertEqual([(i["region"], i["state"]) for i in self.live()], [("refund", "held")])
        card = self.get(f"/v1/tasks/{dropped['task']}", self.tokens[JAN])["board_task"]
        self.board._call("POST", f"/tasks/{card}/cancel", {"reason": "not needed"}, profile="jan")
        follow_step(self.hub.db)
        self.assertEqual(self.live(), [])
        walked = [(kind, data["region"], data["state"]) for kind, data in self.events()]
        self.assertEqual(walked, [
            ("intent.granted", "refund", "held"), ("intent.granted", "export", "held"),
            ("intent.parked", "refund", "parked"), ("intent.parked", "export", "parked"),
            ("intent.moved", "refund", "held"), ("intent.moved", "export", "held"),
            ("intent.released", "refund", "released"), ("intent.freed", "export", "freed"),
            ("intent.granted", "refund", "held"), ("intent.parked", "refund", "parked"),
            ("intent.freed", "refund", "freed"), ("intent.granted", "refund", "held"), ("intent.freed", "refund", "freed")])


class WhoGetsWhichRegionTest(IntentCase):
    def test_each_request_is_granted_or_denied_with_the_holders_note(self):
        jesus, jan = self.claimed(JESUS), self.claimed(JAN)
        steps = [
            ("jesus takes refund", JESUS, jesus, ("refund", "Cart"), True),
            ("jesus asks again", JESUS, jesus, ("refund",), True),
            ("jan asks for the same function", JAN, jan, ("refund",), False),
            ("jan asks for another function", JAN, jan, ("export",), True),
            ("jan asks for a method inside jesus's class", JAN, jan, ("Cart.total",), False),
            ("jan asks for the whole file", JAN, jan, ("*",), False),
            ("jan asks for the module code", JAN, jan, ("<module>",), True),
        ]
        for name, agent, held, regions, granted in steps:
            with self.subTest(step=name):
                status, answer = self.ask(agent, held, FILE, *regions)
                self.assertEqual((status, answer["granted"]), (200, granted), answer)
                if not granted:
                    self.assertEqual((answer["holder"]["task"], answer["holder"]["agent"]), (jesus["task"], JESUS))
                    self.assertIn("Add the refunds CSV export", answer["reason"])
        for limit, most in (("TASK_REGIONS", 3), ("TASK_REGIONS_PER_MINUTE", 3)):
            with self.subTest(step=f"jan asks for more parts than {limit}"), mock.patch.object(intents, limit, most):
                status, answer = self.ask(JAN, jan, FILE, "a1", "a2")
                self.assertEqual((status, answer["error"]), (409, "invalid_state"), answer)
        denied = [data for kind, data in self.events() if kind == "intent.denied"][0]
        self.assertEqual((denied["task"], denied["agent"], denied["holder"]["task"], denied["holder"]["note"]),
                         (jan["task"], JAN, jesus["task"], "Add the refunds CSV export"))
        check = self.ok("/v1/intents/check", {"edits": [{"file": FILE, "regions": ["refund", "helper"]}]},
                        self.tokens[JAN])
        self.assertEqual([b["region"] for b in check["blocked"]], ["refund"])
        self.pause(JESUS, jesus)
        with self.subTest(step="jan asks for a region parked on jesus's task"):
            self.assertEqual(self.ask(JAN, jan, FILE, "refund")[1]["granted"], False)
        self.past_park_deadline()
        with self.subTest(step="jan asks after the park deadline"):
            self.assertEqual(self.ask(JAN, jan, FILE, "refund")[1]["granted"], True)
        moved = self.ok(f"/v1/tasks/{jesus['task']}/claim", {}, self.tokens[JAN])
        with self.subTest(step="the former controller asks under its old claim"):
            status, answer = self.ask(JESUS, jesus, FILE, "Cart")
            self.assertEqual((status, answer["error"]), (409, "task_moved"))
            self.assertIn(f"task {jesus['task']} moved to {JAN}", answer["message"])
        with self.subTest(step="the former controller releases under its old claim"):
            status, answer = self.hub.post("/v1/intents/release", {
                "task": jesus["task"], "claim": jesus["claim"], "commit": COMMIT,
                "intents": [{"file": FILE, "region": "refund"}]}, self.tokens[JESUS])
            self.assertEqual((status, answer["error"]), (409, "task_moved"))
        with self.subTest(step="the former controller checks under its old claim before its daemon noticed"):
            check = self.ok("/v1/intents/check", {"edits": [{"file": FILE, "regions": ["Cart"]}],
                                                  "tasks": [{"task": jesus["task"], "claim": jesus["claim"]}]},
                            self.tokens[JESUS])
            self.assertEqual([b.get("moved") for b in check["blocked"]], [f"task {jesus['task']} moved to {JAN}"])
        with self.subTest(step="the new controller asks"):
            self.assertEqual(self.ask(JAN, {**jesus, "claim": moved["claim"]}, FILE, "Cart")[1]["granted"], True)
        self.ok("/v1/intents/release", {"task": jan["task"], "claim": jan["claim"], "commit": COMMIT,
                                        "intents": [{"file": FILE, "region": "export"}]}, self.tokens[JAN])
        with self.subTest(step="another task asks for a released region"):
            self.assertEqual(self.ask(JAN, {**jesus, "claim": moved["claim"]}, FILE, "export")[1]["granted"], True)
        release = {"task": jan["task"], "claim": jan["claim"], "intents": [{"file": FILE, "region": "Cart"}]}
        with self.subTest(step="a release names a commit that is not a full hex id"):
            status, answer = self.hub.post("/v1/intents/release", {**release, "commit": "z" * 40}, self.tokens[JAN])
            self.assertEqual((status, answer["error"]), (400, "invalid_input"))
        with self.subTest(step="a task releases a region another task holds"):
            self.assertEqual(self.ok("/v1/intents/release", {**release, "commit": COMMIT}, self.tokens[JAN])["released"], [])
            self.assertIn(("Cart", "held"), {(i["region"], i["state"]) for i in self.live()})
        with self.subTest(step="an agent of another repository asks for a region of this task"):
            outsider = self.hub.register("jan", "jan/elsewhere", "github.com/acme/ledger")
            status, answer = self.hub.post("/v1/intents/request", {"task": jan["task"], "claim": jan["claim"], "edits": [
                {"file": FILE, "regions": ["helper"]}]}, outsider)
            self.assertEqual((status, answer["error"]), (404, "not_found"), answer)


class WaitingForAPersonTest(IntentCase):
    def test_a_task_waiting_for_a_person_keeps_its_regions_parked_for_the_park_time_then_frees_them(self):
        held, other = self.claimed(JESUS), self.claimed(JAN)
        self.ask(JESUS, held, FILE, "refund")
        asked = now_ms()
        self.ok(f"/v1/tasks/{held['task']}/ask", {"claim": held["claim"], "question": "Refund in cents?"},
                self.tokens[JESUS])
        time.sleep(0.6)
        self.ok(f"/v1/tasks/{held['task']}/answer", {"text": "yes"}, self.hub.owner_tokens["jesus"])
        watch_tick(self.hub.db, asked + 1200)
        self.assertEqual(self.ask(JAN, other, FILE, "refund")[1]["granted"], False)
        taken = self.ok(f"/v1/tasks/{held['task']}/claim", {}, self.tokens[JAN])
        self.assertEqual([(i["region"], i["state"], i["holder"]) for i in self.live()], [("refund", "held", JAN)])
        self.ok(f"/v1/tasks/{held['task']}/ask", {"claim": taken["claim"], "question": "And in euros?"},
                self.tokens[JAN])
        self.past_park_deadline()
        self.assertEqual(self.live(), [])
        with transaction(self.hub.db, write=False) as tx:
            told = [row["body"] for row in tx.execute("SELECT body FROM messages WHERE body LIKE '%park time%'")]
        self.assertEqual(len(told), 1, told)
        self.assertIn(f"{FILE}#refund", told[0])


if __name__ == "__main__":
    unittest.main()
