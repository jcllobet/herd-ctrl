import unittest

from hub import delivery
from hub.db import transaction
from tests.test_tasks import GROK, JAN, JESUS, REFUNDS, SPACE, TaskCase, split


class PostTaskFlowTest(TaskCase):
    def frontend(self, thread, until):
        seen = []
        with self.hub.stream(self.hub.frontend_tokens["jan"], space=SPACE) as events:
            while until not in [kind for kind, _ in seen]:
                event = events.next_event()
                if event["thread"] == thread:
                    seen.append((event["type"], event["data"]))
        return seen

    def test_the_agents_agree_a_split_and_both_owners_hear_it_before_any_part_opens(self):
        thread, decision = self.desk.post(goal="Build the refunds CSV export", constraints="no new dependencies")
        self.assertEqual((decision["phase"], decision["mode"]), ("open", "peers"))
        self.assertTrue(any("no new dependencies" in m["framed"] for m in self.desk.notices(JAN, "task_posted")))
        self.desk.agree(thread, split(*REFUNDS))
        self.tick(10)
        seen = self.frontend(thread, until="task.part_opened")
        kinds = [kind for kind, _ in seen if kind.startswith(("task.", "report.")) or kind == "decision.made"]
        self.assertEqual(kinds[:5], ["task.posted", "decision.made", "report.delivered", "report.delivered",
                                     "task.plan_reported"])
        self.assertEqual(sorted(data["owner"] for kind, data in seen if kind == "report.delivered"), ["jan", "jesus"])
        self.assertTrue(all(data["task"] == thread for kind, data in seen if kind == "report.delivered"))
        parts = self.desk.parts(thread)
        self.assertEqual([(p["goal"], p["assignee"], p["status"]) for p in parts],
                         [("endpoint", JESUS, "open"), ("CSV writer", JAN, "open"), ("tests", JESUS, "open")])
        for owner, agent in (("jesus", JESUS), ("jan", JAN)):
            reports = [m["framed"] for m in self.desk.inbox(agent) if f"Pastor report for {owner}: the task plan" in m["framed"]]
            self.assertEqual(len(reports), 1, owner)
            self.assertIn(f"{JAN}, {'your agent' if owner == 'jan' else 'jan' + chr(39) + 's agent'}: CSV writer", reports[0])

    def test_a_hosted_assignee_has_a_message_waiting_once_the_plan_is_made(self):
        self.desk.add(GROK, kind="hosted_agent", reply_s=60)
        thread, _ = self.desk.post([JAN, GROK])
        self.desk.agree(thread, split(("endpoint", "200", JESUS, []), ("docs", "the export is documented", GROK, [])),
                        parties=(JESUS, JAN, GROK))
        self.tick(10)
        docs = self.desk.parts(thread)[1]["id"]
        with transaction(self.hub.db, write=False) as tx:
            waiting = [w for w in delivery.awaiting_hosted(tx) if w.agent == GROK and w.thread == thread]
        self.assertTrue(waiting, "a webhook wake has a message to point Grok at")
        ready = self.desk.notices(GROK, "part_open")
        self.assertTrue(any(docs in m["framed"] and "reserved for jesus/grok" in m["framed"] for m in ready))

    def test_an_owner_posts_from_the_frontend_and_names_the_mode(self):
        status, body = self.hub.post("/v1/tasks/post", {"with": [JESUS, "jan"], "goal": "Ship the export", "mode": "debate"},
                                     self.hub.owner_tokens["jesus"])
        self.assertEqual((status, body["decision"]["mode"], body["decision"]["mode_set_by"]), (200, "debate", "owners"))
        self.assertEqual([p["agent"] for p in body["thread"]["participants"]], [JESUS, JAN])
        self.assertEqual(self.desk.events("task.posted")[0][1], "jesus")

    def test_planning_that_times_out_with_a_party_offline_closes_the_task_unplanned_for_both_owners(self):
        thread, _ = self.desk.post()
        self.desk.signal(JAN, "session_end")
        self.tick(600)
        closed = self.desk.events("task.closed", thread=thread)
        self.assertEqual([(d["outcome"], d["parts"]) for _, _, d in closed], [("unplanned", [])])
        self.assertTrue(self.desk.notices(JESUS, "task_closed"))

    def test_owners_settle_an_escalated_planning_decision_with_the_latest_proposal(self):
        thread, decision = self.desk.post()
        self.desk.propose(thread, split(*REFUNDS))
        self.clock.advance(600_000)
        for agent in (JESUS, JAN):
            self.desk.signal(agent, "heartbeat")
        self.tick()
        self.assertEqual(self.desk.show(thread)["decision"]["phase"], "escalated")
        status, _ = self.hub.post("/v1/owner", {"decision": decision["id"], "choice": "decide"}, self.hub.owner_tokens["jan"])
        self.assertEqual(status, 200)
        self.tick(10)
        reported = self.desk.events("task.plan_reported", thread=thread)[0][2]
        self.assertEqual((reported["decided_by"], len(self.desk.parts(thread))), ("owners", 3))
        self.assertEqual(self.desk.parts(thread)[2]["needs"], [p["id"] for p in self.desk.parts(thread)[:2]])

    def test_an_owner_vetoing_the_split_in_its_veto_window_keeps_the_task_planning(self):
        thread, decision = self.desk.post()
        self.desk.agree(thread, split(*REFUNDS))
        self.assertEqual(self.hub.post("/v1/owner", {"decision": decision["id"], "choice": "veto"},
                                       self.hub.owner_tokens["jan"])[0], 200)
        self.tick(10)
        self.assertEqual((self.desk.parts(thread), self.desk.events("task.plan_reported")), ([], []))
        self.assertEqual(self.hub.post("/v1/owner", {"decision": decision["id"], "choice": "reopen"},
                                       self.hub.owner_tokens["jesus"])[0], 200)
        self.desk.agree(thread, split(*REFUNDS[:2]))
        self.tick(10)
        self.assertEqual(len(self.desk.parts(thread)), 2)


if __name__ == "__main__":
    unittest.main()
