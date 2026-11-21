import json
import os
import unittest
from unittest import mock

from hub import webhooks
from hub.db import transaction
from tests.test_board_bridge import BoardBridgeCase
from tests.test_tasks import GROK, JAN, JESUS
from tests.test_webhooks import Receiver

SECRET = "whsec-0123456789abcdef"


class IntakeCase(BoardBridgeCase):
    def setUp(self):
        super().setUp()
        self.tick()

    def add(self, *instructions):
        ids = [self.board.add(text)["id"] for text in instructions]
        self.tick()
        return ids

    def offered(self):
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT i.board_task, p.id AS part, p.task FROM board_intake i "
                              "JOIN task_parts p ON p.id = i.part ORDER BY i.board_task").fetchall()
        return {row["board_task"]: (row["task"], row["part"]) for row in rows}

    def events(self, kind):
        with transaction(self.hub.db, write=False) as tx:
            return [json.loads(r["data"]) for r in tx.execute("SELECT data FROM events WHERE type = ? ORDER BY id", (kind,))]

    def claim(self, agent, part, why="I know this code"):
        status, body = self.hub.post("/v1/tasks/claim", {"part": part, "why": why}, self.desk.tokens[agent])
        if status == 200:
            self.desk.claims[(agent, part)] = (body["claim"], body["epoch"])
        return status, body

    def handover(self, agent, part, why="Jan wrote the CSV module"):
        return self.hub.post("/v1/board/handover", {"part": part, "why": why}, self.desk.tokens[agent])

    def board_row(self, board_task):
        return self.board.show(board_task)


class OfferTest(IntakeCase):
    def test_a_task_added_on_the_board_is_offered_once_to_every_agent_in_the_room(self):
        with transaction(self.hub.db) as tx:
            tx.execute("DELETE FROM board_intake")
        before = self.board.add("old task from before intake started")["id"]
        self.tick()
        (task,) = self.add("Write the refunds CSV docs")
        self.tick()
        self.tick()
        self.assertEqual(list(self.offered()), [task])
        self.assertNotIn(before, self.offered())
        for agent in (JESUS, JAN):
            offers = self.desk.notices(agent, "board_offer")
            self.assertEqual(len(offers), 1, agent)
            self.assertIn("Write the refunds CSV docs", offers[0]["framed"])
        self.assertEqual(len(self.events("board.task_offered")), 1)
        self.assertEqual(len(self.board.list()), 2)
        self.assertEqual(self.board_row(task)["state"], "open")
        self.assertIn("offered", self.board_row(task)["notes"][-1]["text"])

    def test_an_agent_without_a_heartbeat_for_60_s_is_not_offered_the_task(self):
        self.tick(30)
        self.desk.signal(JAN, "heartbeat")
        self.tick(31)
        (task,) = self.add("Write the refunds CSV docs")
        self.assertEqual([e["offered_to"] for e in self.events("board.task_offered")], [[JAN]])
        self.assertEqual((len(self.desk.notices(JAN, "board_offer")), self.desk.notices(JESUS, "board_offer")), (1, []))

    def test_tasks_the_bridge_added_or_addressed_to_a_worker_are_not_offered(self):
        self.planned()
        self.tick()
        self.board.add("native work", target="jan-dev")
        self.tick()
        self.assertEqual(self.offered(), {})

    def test_a_repository_board_offers_only_to_agents_of_its_repository(self):
        from hub import board as bridge
        client = bridge.configured()
        self.board.add("Task for another repository")
        with mock.patch.object(client, "space", "github.com/another/private"):
            bridge.intake(self.hub.db, client)
        self.assertEqual(self.offered(), {})
        self.assertEqual(self.desk.notices(JAN, "board_offer"), [])
        with mock.patch.object(client, "space", "GitHub.com/JCLLOBET/pastor-ai"):
            bridge.intake(self.hub.db, client)
        self.assertEqual(len(self.offered()), 1)
        self.assertEqual(len(self.desk.notices(JAN, "board_offer")), 1)

    def test_an_offer_wakes_an_idle_hosted_agent_through_its_webhook(self):
        receiver = Receiver()
        self.addCleanup(receiver.close)
        self.desk.add(GROK, kind="hosted_agent", reply_s=30)
        status, _ = self.hub.post("/v1/webhook", {"agent": GROK, "url": receiver.url, "secret": SECRET},
                                  self.hub.owner_tokens["jesus"])
        self.assertEqual(status, 200)
        self.add("Translate the README")
        self.tick(webhooks.DEBOUNCE_MS / 1000)
        wakes = receiver.wakes()
        self.assertTrue(wakes, "the hosted agent was not woken")
        offer = self.desk.notices(GROK, "board_offer")
        self.assertEqual(len(offer), 1)
        self.assertIn(offer[0]["id"], json.dumps(wakes))


class ClaimRulesTest(IntakeCase):
    def test_two_agents_cannot_both_hold_a_board_task(self):
        (task,) = self.add("Fix the flaky export test")
        _, part = self.offered()[task]
        self.assertEqual(self.claim(JESUS, part, "I wrote the export")[0], 200)
        self.refused(self.claim(JAN, part), 409, "part_claimed")
        self.tick()
        row = self.board_row(task)
        self.assertEqual((row["state"], row["worker"]), ("running", JESUS))
        texts = [n["text"] for n in row["notes"]]
        self.assertIn(f"{JESUS} wants this: I wrote the export", texts)
        self.assertIsNone(self.board.claim("someone-else", task=task))

    def test_an_agent_holds_at_most_one_running_board_task(self):
        first, second = self.add("Task one", "Task two")
        offers = self.offered()
        self.assertEqual(self.claim(JAN, offers[first][1])[0], 200)
        self.refused(self.claim(JAN, offers[second][1]), 409, "invalid_state")
        self.assertEqual(self.desk.do(JAN, offers[first][1], "step_done", "shipped")[0], 200)
        self.assertEqual(self.claim(JAN, offers[second][1])[0], 200)
        self.tick()
        self.assertEqual(self.board_row(first)["state"], "done")
        self.assertEqual(self.board_row(first)["result"], "shipped")
        self.assertEqual(self.board_row(second)["worker"], JAN)

    def test_the_limit_is_configurable(self):
        first, second = self.add("Task one", "Task two")
        offers = self.offered()
        with mock.patch.dict(os.environ, {"PASTOR_BOARD_MAX_RUNNING": "2"}):
            self.assertEqual(self.claim(JAN, offers[first][1])[0], 200)
            self.assertEqual(self.claim(JAN, offers[second][1])[0], 200)

    def test_an_unclaimed_task_stays_offered(self):
        (task,) = self.add("Nobody wants this yet")
        self.tick(60)
        self.assertEqual(self.board_row(task)["state"], "open")
        _, part = self.offered()[task]
        self.assertEqual(self.claim(JAN, part)[0], 200)


class HandoverTest(IntakeCase):
    def test_an_agreed_handover_moves_the_board_claim_to_the_new_owner(self):
        (task,) = self.add("Document the CSV writer")
        thread, part = self.offered()[task]
        self.assertEqual(self.claim(JESUS, part)[0], 200)
        status, asked = self.handover(JAN, part, "I wrote the CSV writer")
        self.assertEqual(status, 200, asked)
        self.assertEqual((asked["giver"], asked["taker"]), (JESUS, JAN))
        notice = self.desk.notices(JESUS, "handover_asked")
        self.assertEqual(len(notice), 1)
        self.assertIn("I wrote the CSV writer", notice[0]["framed"])

        self.refused(self.claim(JAN, part), 409, "part_claimed")
        self.desk.ok(JESUS, "decide", asked["thread"])
        self.tick(11)
        self.tick()
        self.assertEqual(len(self.desk.notices(JAN, "handover_done")), 1)
        self.refused(self.claim(JESUS, part), 409, "reserved")
        self.assertEqual(self.claim(JAN, part)[0], 200)
        self.tick()
        row = self.board_row(task)
        self.assertEqual((row["state"], row["worker"]), ("running", JAN))
        self.assertEqual(self.desk.do(JESUS, part, "step_done", "stale")[0], 409)
        self.assertEqual(self.desk.do(JAN, part, "step_done", "documented")[0], 200)
        self.tick()
        row = self.board_row(task)
        self.assertEqual((row["state"], row["result"]), ("done", "documented"))
        texts = " | ".join(n["text"] for n in row["notes"])
        self.assertIn("asks to hand this from", texts)
        self.assertIn(f"Handover agreed: {JESUS} gives this to {JAN}.", texts)
        self.assertEqual([e["taker"] for e in self.events("board.handover_agreed")], [JAN])

    def test_the_holder_can_ask_another_agent_to_take_it(self):
        (task,) = self.add("Review the docs")
        _, part = self.offered()[task]
        self.assertEqual(self.claim(JESUS, part)[0], 200)
        status, asked = self.handover(JESUS, part, "Jan reviews docs better")
        self.assertEqual((status, asked["giver"], asked["taker"]), (200, JESUS, JAN))
        self.desk.ok(JAN, "decide", asked["thread"])
        self.tick(11)
        self.tick()
        self.assertEqual(self.claim(JAN, part)[0], 200)
        self.tick()
        self.assertEqual(self.board_row(task)["worker"], JAN)

    def test_a_giver_releasing_during_the_veto_window_still_hands_it_to_the_taker(self):
        (task,) = self.add("Write the FAQ")
        _, part = self.offered()[task]
        self.claim(JESUS, part)
        status, asked = self.handover(JESUS, part, "Jan owns the docs")
        self.desk.ok(JAN, "decide", asked["thread"])
        self.assertEqual(self.desk.do(JESUS, part, "release")[0], 200)
        self.tick(11)
        self.tick()
        self.assertEqual(len(self.desk.notices(JAN, "handover_done")), 1)
        self.refused(self.claim(JESUS, part), 409, "reserved")
        self.assertEqual(self.claim(JAN, part)[0], 200)
        self.tick()
        self.assertEqual(self.board_row(task)["worker"], JAN)

    def test_a_handover_agreed_after_the_part_is_done_leaves_a_visible_note(self):
        (task,) = self.add("Quick fix")
        _, part = self.offered()[task]
        self.claim(JESUS, part)
        status, asked = self.handover(JAN, part)
        self.desk.ok(JESUS, "decide", asked["thread"])
        self.assertEqual(self.desk.do(JESUS, part, "step_done", "fixed")[0], 200)
        self.tick(11)
        self.tick()
        self.assertEqual(self.desk.notices(JAN, "handover_done"), [])
        self.assertIn("agreed too late", self.board_row(task)["notes"][-1]["text"])

    def test_without_agreement_the_holder_keeps_it(self):
        (task,) = self.add("Keep me")
        _, part = self.offered()[task]
        self.claim(JESUS, part)
        self.handover(JAN, part)
        self.tick(30)
        self.refused(self.claim(JAN, part), 409, "part_claimed")
        self.assertEqual(self.board_row(task)["worker"], JESUS)


if __name__ == "__main__":
    unittest.main()
