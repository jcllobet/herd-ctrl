import os
import re
import unittest
from pathlib import Path
from unittest import mock

from boardlink import BoardError
from contract.platform import PastorError, now_ms
from hub.board import chart, follow_step, tasks
from hub.watcher import watch_tick
from tests.task_support import CHANNEL, JAN, JESUS, SPACE, TaskHubCase, record

LATER = 10 ** 12


class TaskChartTest(unittest.TestCase):
    def test_every_state_of_the_checked_model_is_a_state_of_the_chart(self):
        model = (Path(__file__).resolve().parents[2] / "docs/blueprint/statecharts/task/Task.tla").read_text()
        modeled = set(re.findall(r'state\'? = "([a-z]+)"', model))
        self.assertEqual(modeled, {"ready", "working", "paused", "offered", "blocked", "completed", "taken", "failed",
                                   "canceled"})
        self.assertEqual(set(chart.STATES) - modeled, {"checkin"})

class ClaimTest(TaskHubCase):
    def test_a_new_task_is_a_ready_board_task_in_its_repository_channel(self):
        task = self.new_task()
        self.assertEqual(task["state"], "ready")
        root = self.board.message(task["board_task"])
        self.assertEqual(root["channel"], CHANNEL)
        self.assertEqual(root["labels"]["pastor.task"], task["id"])
        self.assertEqual(root["labels"]["pastor.phase"], "ready")

    def test_one_agent_claims_and_becomes_the_controller(self):
        task = self.new_task()
        held = self.ok(f"/v1/tasks/{task['id']}/claim", {}, self.tokens[JESUS])
        self.assertEqual((held["task"]["state"], held["task"]["controller"]), ("working", JESUS))
        status, body = self.hub.post(f"/v1/tasks/{task['id']}/claim", {}, self.tokens[JAN])
        self.assertEqual((status, body.get("error")), (409, "task_claimed"))
        root = self.board.message(task["board_task"])
        self.assertEqual(root["task"]["state"], "claimed")
        self.assertEqual(root["labels"]["pastor.phase"], "working")

    def test_a_task_added_on_board_by_anyone_is_followed_as_ready(self):
        follow_step(self.hub.db)
        for profile in ("herdctrl", "jan", "jesus-claude"):
            with self.subTest(author=profile):
                root = self.board.create_task(channel=CHANNEL, text=f"Fix CSV quoting for {profile}", profile=profile)
                follow_step(self.hub.db)
                labels = self.board.message(root["id"])["labels"]
                shown = self.get(f"/v1/tasks/{labels.get('pastor.task')}", self.tokens[JAN])
                self.assertEqual((shown["state"], shown["space"], labels["pastor.phase"]), ("ready", SPACE, "ready"))
                self.ok(f"/v1/tasks/{shown['id']}/claim", {}, self.tokens[JAN])

    def test_a_board_task_from_before_the_hub_knew_its_repository_is_followed(self):
        early = self.board.create_task(channel=CHANNEL, text="Made before the follower started", profile="jan")
        follow_step(self.hub.db)
        ledger = self.board.create_task(channel="repo/acme/ledger", text="Made before ledger joined", profile="jan")
        follow_step(self.hub.db)
        ledger_agent = self.hub.register("jan", "jan/ledger", "github.com/acme/ledger")
        follow_step(self.hub.db)
        for root, token in ((early, self.tokens[JAN]), (ledger, ledger_agent)):
            task = self.board.message(root["id"])["labels"].get("pastor.task")
            self.assertEqual(self.ok(f"/v1/tasks/{task}/claim", {}, token)["task"]["state"], "working", root["text"])


class BoardDecidesTest(TaskHubCase):
    def setUp(self):
        super().setUp()
        follow_step(self.hub.db)

    def act(self, path: str, body=None, profile=None):
        return self.board._call("POST", path, body or {}, profile=profile)

    def state(self, task: str) -> str:
        follow_step(self.hub.db)
        return self.get(f"/v1/tasks/{task}", self.tokens[JAN])["state"]

    def test_the_hub_follows_each_change_board_makes_to_a_task(self):
        held = {}

        def claim(task):
            held[task] = self.board.claim(task, 300, profile="herdctrl")["claim"]

        def done(verb, **body):
            return lambda task: self.act(f"/tasks/{task}/{verb}", {"epoch": held[task]["epoch"],
                                                                   "token": held[task]["token"], **body})

        cases = [
            ("canceled by its owner", [(lambda t: self.act(f"/tasks/{t}/cancel", {"reason": "not needed"}), "canceled")]),
            ("claimed and completed by a Board client", [(claim, "taken"), (done("complete"), "completed")]),
            ("claimed and released by a Board client", [(claim, "taken"), (done("release"), "ready")]),
            ("failed, then reopened", [(claim, "taken"), (done("fail", reason="flaky"), "failed"),
                                       (lambda t: self.act(f"/tasks/{t}/reopen"), "ready")]),
            ("its root deleted", [(lambda t: self.act(f"/messages/{t}/delete", profile="jan"), "canceled")]),
        ]
        for name, steps in cases:
            with self.subTest(name):
                root = self.board.create_task(channel=CHANNEL, text=name, profile="jan")["id"]
                task = self.task_of(root)
                for step, expected in steps:
                    step(root)
                    self.assertEqual(self.state(task), expected)
        status, answer = self.hub.post(f"/v1/tasks/{task}/claim", {}, self.tokens[JAN])
        self.assertEqual((status, answer["error"]), (409, "invalid_state"))
        plain = self.board.post(channel=CHANNEL, text="Plain thread", profile="jan")["id"]
        follow_step(self.hub.db)
        self.act("/tasks", {"re": plain}, profile="jan")
        task = self.task_of(plain)
        self.assertEqual((self.state(task), self.ok("/v1/threads/show", {"thread": task}, self.tokens[JAN])["thread"]["app"]),
                         ("ready", "task"))
        opened = self.ok("/v1/threads/open", {"app": "discuss", "topic": "Which CSV dialect?", "with": [JAN]},
                         self.tokens[JESUS])["thread"]
        self.act("/tasks", {"re": opened["board_root"]}, profile="jan")
        follow_step(self.hub.db)
        self.assertEqual((self.board.message(opened["board_root"])["task"]["state"],
                          self.ok("/v1/threads/show", {"thread": opened["id"]}, self.tokens[JAN])["thread"]["app"]),
                         ("canceled", "discuss"))

    def task_of(self, root: str) -> str:
        follow_step(self.hub.db)
        return self.board.message(root)["labels"].get("pastor.task")

    def test_a_claim_board_let_lapse_while_the_hub_was_away_is_held_again(self):
        held = self.claimed(JAN)
        self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": record(
            held["task"], 1, JAN, kind="paused", reason="usage_limit")}, self.tokens[JAN])
        self.hub.board.advance(tasks.BOARD_LEASE_S + 1)
        follow_step(self.hub.db)
        task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])
        self.assertEqual((task["state"], task["paused"]["by"], self.board.message(held["board_task"])["task"]["state"]),
                         ("paused", JAN, "claimed"))
        self.assertEqual(self.ok(f"/v1/tasks/{held['task']}/resume", {}, self.tokens[JAN])["task"]["state"], "working")

    def test_a_claim_board_ends_is_over_for_its_controller(self):
        def by_follower(held):
            follow_step(self.hub.db)

        def by_watcher(held):
            watch_tick(self.hub.db, now=now_ms() + 200 * 1000)

        def by_checkin(held):
            status, answer = self.hub.post(f"/v1/tasks/{held['task']}/records",
                                           {"claim": held["claim"], "record": record(held["task"], 2, JAN)}, self.tokens[JAN])
            self.assertEqual((status, answer["error"]), (409, "claim_lost"))

        for name, learns, kind in (("the follower reads it", by_follower, "checkin"),
                                   ("the watcher's Board renewal is refused", by_watcher, "paused"),
                                   ("the next check-in asks Board", by_checkin, "checkin")):
            with self.subTest(name):
                held = self.claimed(JAN)
                self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": record(
                    held["task"], 1, JAN, kind=kind, reason="usage_limit" if kind == "paused" else None)}, self.tokens[JAN])
                self.act(f"/tasks/{held['board_task']}/cancel", {"reason": "the owner called it off"})
                learns(held)
                task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])
                self.assertEqual((task["state"], task["result"]), ("canceled", "the owner called it off"))
                told = [m for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[JAN])["messages"]
                        if m["thread"] == held["task"] and "Your claim on it ended" in m["framed"]]
                self.assertEqual(len(told), 1)
                self.assertEqual([r["seq"] for r in self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JESUS])
                                  ["records"]], [1])


class StrictWriteTest(TaskHubCase):
    def test_a_stale_claim_cannot_write_to_a_completed_task(self):
        held = self.claimed()
        self.ok(f"/v1/tasks/{held['task']}/records",
                {"claim": held["claim"], "record": record(held["task"], 1, kind="completed")}, self.tokens[JESUS])
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/renew", {"claim": held["claim"]}, self.tokens[JESUS])
        self.assertEqual((status, body.get("error")), (409, "claim_lost"))

    def test_only_the_controller_writes_even_with_the_claim_token(self):
        held = self.claimed()
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/renew", {"claim": held["claim"]}, self.tokens[JAN])
        self.assertEqual((status, body.get("error")), (409, "claim_lost"))

    def test_a_paused_and_resumed_task_refuses_the_old_claim(self):
        held = self.claimed()
        self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": record(
            held["task"], 1, kind="paused", reason="usage_limit", resets_at_ms=now_ms() + 3_600_000)},
            self.tokens[JESUS])
        task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JAN])
        self.assertEqual(task["state"], "paused")
        self.assertEqual(task["paused"]["reason"], "usage_limit")
        resumed = self.ok(f"/v1/tasks/{held['task']}/resume", {}, self.tokens[JESUS])
        self.assertEqual(resumed["task"]["state"], "working")
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/renew", {"claim": held["claim"]},
                                     self.tokens[JESUS])
        self.assertEqual((status, body.get("error")), (409, "claim_lost"))
        self.ok(f"/v1/tasks/{held['task']}/renew", {"claim": resumed["claim"]}, self.tokens[JESUS])


class WatcherTest(TaskHubCase):
    def test_a_lapsed_lease_pauses_the_task_with_a_record_instead_of_making_it_ready(self):
        held = self.claimed()
        watch_tick(self.hub.db, now=now_ms() + 10 * 60 * 1000)
        task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JAN])
        self.assertEqual(task["state"], "paused")
        self.assertEqual((task["paused"]["by"], task["paused"]["reason"]), (JESUS, "lease_lapsed"))
        records = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"]
        self.assertEqual([(r["kind"], r["reason"]) for r in records], [("paused", "lease_lapsed")])
        root = self.board.message(held["board_task"])
        self.assertEqual((root["task"]["state"], root["labels"]["pastor.paused"]), ("claimed", "lease_lapsed"))
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/claim", {}, self.tokens[JAN])
        self.assertEqual(status, 409, body)

    @mock.patch.dict(os.environ, {"PASTOR_SLICE_S": "60"})
    def test_a_used_up_slice_waits_for_a_check_in(self):
        held = self.claimed()
        task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])
        watch_tick(self.hub.db, now=task["slice_ends_ms"] + 1)
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])["state"], "checkin")
        answer = self.ok(f"/v1/tasks/{held['task']}/records",
                         {"claim": held["claim"], "record": record(held["task"], 1)}, self.tokens[JESUS])
        self.assertEqual(answer["task"]["state"], "working")

    def test_a_task_board_refuses_to_move_leaves_the_watcher_moving_the_others(self):
        stuck, other = self.claimed(), self.claimed(JAN)
        labels = tasks._labels

        def refuse_stuck(tx, row, root=None):
            if row["id"] == stuck["task"]:
                raise PastorError("board_refused", "Board refused it", "retry")
            labels(tx, row, root)

        with mock.patch.object(tasks, "_labels", refuse_stuck):
            watch_tick(self.hub.db, now=now_ms() + 10 * 60 * 1000)
        self.assertEqual([self.get(f"/v1/tasks/{held['task']}", self.tokens[JAN])["state"] for held in (stuck, other)],
                         ["working", "paused"])

    def test_a_paused_task_goes_back_on_the_board_at_its_park_deadline(self):
        held = self.claimed()
        watch_tick(self.hub.db, now=now_ms() + 10 * 60 * 1000)
        watch_tick(self.hub.db, now=now_ms() + 3 * 60 * 60 * 1000)
        task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JAN])
        self.assertEqual(task["state"], "ready")
        self.assertEqual(self.board.message(held["board_task"])["task"]["state"], "ready")
        again = self.ok(f"/v1/tasks/{held['task']}/claim", {}, self.tokens[JAN])
        self.assertEqual(again["task"]["controller"], JAN)
        self.ok(f"/v1/tasks/{held['task']}/records", {"claim": again["claim"], "record": record(
            held["task"], task["record_seq"] + 1, JAN)}, self.tokens[JAN])
        records = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JESUS])["records"]
        self.assertEqual([(r["seq"], r["agent"]) for r in records], [(1, "hub"), (2, JAN)])

    def test_the_hub_keeps_holding_a_paused_tasks_board_claim_so_no_board_client_takes_it(self):
        held = self.claimed()
        self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": record(
            held["task"], 1, kind="paused", reason="usage_limit")}, self.tokens[JESUS])
        self.hub.board.advance(200)
        watch_tick(self.hub.db, now=now_ms() + 200 * 1000)
        self.hub.board.advance(200)
        with self.assertRaises(BoardError) as taken:
            self.board.claim(held["board_task"], 300, profile="herdctrl")
        self.assertEqual(taken.exception.code, "task_claimed")

    def test_removing_the_controllers_owner_pauses_the_task(self):
        held = self.claimed(JAN)
        self.ok("/v1/network/remove", {"login": "jan"}, self.hub.owner_tokens["jesus"])
        task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])
        self.assertEqual((task["state"], task["paused"]["reason"]), ("paused", "member_removed"))


class AskHumanTest(TaskHubCase):
    @mock.patch.dict(os.environ, {"PASTOR_SLICE_S": "60"})
    def test_a_question_blocks_the_task_until_a_person_answers(self):
        for slice_used_up in (False, True):
            with self.subTest(slice_used_up=slice_used_up):
                held = self.claimed()
                if slice_used_up:
                    shown = self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])
                    watch_tick(self.hub.db, now=shown["slice_ends_ms"] + 1)
                asked = self.ok(f"/v1/tasks/{held['task']}/ask", {"claim": held["claim"], "question": "Which dialect?"},
                                self.tokens[JESUS])
                self.assertEqual((asked["task"]["state"], asked["task"]["question"]), ("blocked", "Which dialect?"))
                self.assertEqual(self.board.message(held["board_task"])["task"]["state"], "blocked")
                answered = self.ok(f"/v1/tasks/{held['task']}/answer", {"text": "Excel's"},
                                   self.hub.owner_tokens["jesus"])
                self.assertEqual(answered["task"]["state"], "ready")


if __name__ == "__main__":
    unittest.main()
