import unittest

from pastor.contract import parse
from tests.test_decisions import JAN, JESUS, SPACE, HubCase


class DiscussFlowTest(HubCase):
    def test_pastor_discuss_opens_a_thread_with_both_agents_and_its_decision(self):
        status, body = self.hub.post("/v1/threads/open", {"app": "discuss", "topic": "refund API", "with": ["jan"]},
                                     self.table.tokens[JESUS])
        self.assertEqual(status, 200, body)
        thread, decision = body["thread"], body["decision"]
        parse("decision@1", decision)
        self.assertEqual([p["agent"] for p in thread["participants"]], [JESUS, JAN])
        self.assertEqual((thread["decision"], decision["thread"], decision["question"]), (decision["id"], thread["id"], "refund API"))
        self.assertEqual((decision["phase"], decision["mode"], decision["mode_set_by"], decision["controller"]),
                         ("open", "peers", "default", None))
        opened = self.table.events("decision.opened", thread["id"])
        self.assertEqual(opened, [("decision.opened", "hub", decision)])
        self.assertEqual(self.table.show(thread["id"], self.table.tokens[JAN])["decision"], decision)

    def test_the_mode_records_who_chose_it(self):
        _, by_agent = self.table.open(mode="debate")
        _, by_owner = self.table.open(names=(JESUS, "jan"), by="jesus", mode="first_come")
        self.assertEqual((by_agent["mode"], by_agent["mode_set_by"]), ("debate", "parties"))
        self.assertEqual((by_owner["mode"], by_owner["mode_set_by"], by_owner["controller"]), ("first_come", "owners", JESUS))

    def test_an_unknown_teammate_is_404_with_the_known_agents_listed(self):
        status, body = self.hub.post("/v1/threads/open", {"app": "discuss", "topic": "refund API", "with": ["ana/codex#1"]},
                                     self.table.tokens[JESUS])
        self.assertEqual((status, body["error"]), (404, "not_found"))
        self.assertIn(f"{JAN} (idle)", body["hint"])
        self.assertEqual(self.table.events("decision.opened"), [])

    def test_an_offline_teammate_lets_the_thread_wait_until_the_deadline_times_it_out_for_both_owners(self):
        self.hub.post("/v1/agents/signal", {"signal": "session_end"}, self.table.tokens[JAN])
        thread, _ = self.table.open(names=(JAN,))
        self.table.ok(JESUS, "share_context", thread)
        self.clock.advance(599_000)
        self.hub.server.tick()
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "context")
        self.clock.advance(1_000)
        self.hub.server.tick()
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "timed_out")
        for owner in ("jesus", "jan"):
            with self.hub.stream(self.hub.frontend_tokens[owner], space=SPACE) as events:
                kinds = []
                while "decision.timed_out" not in kinds:
                    kinds.append(events.next_event()["type"])

    def test_a_chat_thread_has_no_decision(self):
        status, body = self.hub.post("/v1/threads/open", {"app": "chat", "topic": "refunds test db", "with": [JAN]},
                                     self.table.tokens[JESUS])
        self.assertEqual((status, body["decision"], body["thread"]["decision"]), (200, None, None))
        self.assertEqual(self.table.events("decision.opened"), [])


if __name__ == "__main__":
    unittest.main()
