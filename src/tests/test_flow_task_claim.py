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
        self.assertEqual(modeled, {"ready", "working", "paused", "offered", "blocked", "completed"})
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


class StrictWriteTest(TaskHubCase):
    def test_a_stale_claim_cannot_write_to_a_completed_task(self):
        held = self.claimed()
        self.ok(f"/v1/tasks/{held['task']}/records",
                {"claim": held["claim"], "record": record(held["task"], 1, kind="completed")}, self.tokens[JESUS])
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/records",
                                     {"claim": held["claim"], "record": record(held["task"], 2)}, self.tokens[JESUS])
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

        def refuse_stuck(tx, row):
            if row["id"] == stuck["task"]:
                raise PastorError("board_refused", "Board refused it", "retry")
            labels(tx, row)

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
