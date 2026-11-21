import unittest

from contract.platform import now_ms
from tests.test_tasks import GROK, JAN, JESUS, TaskCase, split


class WorkPartFlowTest(TaskCase):
    def test_each_agent_claims_its_reserved_part_finishes_it_and_both_owners_get_the_result(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.refused(self.desk.claim(JAN, endpoint), 409, "reserved")
        self.assertEqual(self.desk.claim(JESUS, endpoint)[0], 200)
        self.assertEqual(self.desk.claim(JAN, writer)[0], 200)
        holders = {p["id"]: (p["holder"], p["assignee"]) for p in self.desk.parts(thread)}
        self.assertEqual(holders[endpoint], (JESUS, JESUS))
        self.assertEqual(holders[writer], (JAN, JAN))
        self.desk.do(JESUS, endpoint, "renew")
        self.desk.do(JESUS, endpoint, "step_done", "GET /refunds.csv")
        self.desk.do(JAN, writer, "step_done", "csv writer")
        self.desk.claim(JESUS, tests)
        self.desk.do(JESUS, tests, "step_done", "suite green")
        self.assertEqual([(p["status"], p["holder"]) for p in self.desk.parts(thread)],
                         [("done", JESUS), ("done", JAN), ("done", JESUS)])
        closed = self.desk.events("task.closed", thread=thread)[0][2]
        self.assertEqual((closed["outcome"], closed["owners"]), ("done", ["jan", "jesus"]))
        results = [d for _, _, d in self.desk.events("report.delivered") if d.get("kind") == "result"]
        self.assertEqual(sorted(d["owner"] for d in results), ["jan", "jesus"])
        self.assertIn("csv writer", results[0]["text"])
        first_claim = self.desk.events("task.part_claimed", "task.plan_reported", thread=thread)
        self.assertEqual(first_claim[0][0], "task.plan_reported")

    def test_step_done_on_a_freshly_claimed_part_finishes_it_through_working(self):
        thread, (endpoint, _, _) = self.planned()
        self.desk.claim(JESUS, endpoint)
        status, part = self.desk.do(JESUS, endpoint, "step_done", "done in one go")
        self.assertEqual((status, part["status"], part["holder"]), (200, "done", JESUS))
        kinds = [kind for kind, _, d in self.desk.events(thread=thread) if kind.startswith("task.part_") and d["id"] == endpoint]
        self.assertEqual(kinds, ["task.part_opened", "task.part_claimed", "task.part_started", "task.part_done"])

    def test_a_stale_epoch_gets_claim_lost_and_changes_nothing(self):
        thread, (endpoint, _, _) = self.planned()
        claim = self.desk.claim(JESUS, endpoint)[1]["claim"]
        self.desk.do(JESUS, endpoint, "release")
        self.desk.claim(JESUS, endpoint)
        before = self.desk.parts(thread)
        self.refused(self.desk.do(JESUS, endpoint, "step_done", "stale", claim=claim, epoch=1), 409, "claim_lost")
        self.assertEqual(self.desk.parts(thread), before)

    def test_a_silent_holder_loses_its_part_after_the_lease_and_another_agent_finishes_it(self):
        thread, (endpoint, _, _) = self.planned()
        self.desk.claim(JESUS, endpoint)
        self.tick(900)
        lapsed = self.desk.events("task.part_lease_lapsed", thread=thread)
        self.assertEqual([d["id"] for _, _, d in lapsed], [endpoint])
        self.assertEqual(self.desk.claim(JAN, endpoint)[1]["epoch"], 2)
        self.refused(self.desk.do(JESUS, endpoint, "step_done", "mine"), 409, "claim_lost")
        self.assertEqual(self.desk.do(JAN, endpoint, "step_done", "taken over")[1]["holder"], JAN)
        self.assertTrue(any("claim_lost" in m["framed"] for m in self.desk.notices(JESUS, "claim_lost")))

    def test_a_hosted_agent_claims_and_delivers_through_the_same_routes(self):
        self.desk.add(GROK, kind="hosted_agent", reply_s=60)
        thread, (_, docs) = self.planned([("endpoint", "200", JESUS, []), ("docs", "documented", GROK, [])],
                                         names=[JAN, GROK], parties=(JESUS, JAN, GROK))
        status, body = self.desk.claim(GROK, docs)
        self.assertEqual((status, body["deadline_ms"]), (200, now_ms() + 900_000))
        self.assertEqual(self.desk.do(GROK, docs, "step_done", "docs/refunds.md")[1]["holder"], GROK)
        self.assertEqual([d["holder"] for _, _, d in self.desk.events("task.part_done")], [GROK])

    def test_a_party_that_joins_the_running_task_decides_its_own_part_and_both_owners_are_told(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.desk.claim(JESUS, endpoint)
        self.desk.add(GROK, kind="hosted_agent", reply_s=60)
        sent = {"id": "01JOINGROK0000000000000001", "from": JESUS, "to": [{"kind": "agent", "id": GROK}],
                "thread": thread, "act": "say", "text": "Grok, Jesus added you to write the export docs."}
        self.assertEqual(self.hub.post("/v1/send", sent, self.desk.tokens[JESUS])[0], 200)
        self.tick()
        amendment = self.desk.show(thread)["decision"]
        self.assertEqual((amendment["phase"], amendment["standing"], amendment["mode"], amendment["controller"]),
                         ("open", [JESUS, JAN, GROK], "first_come", GROK))
        for agent in (JESUS, JAN, GROK):
            self.assertTrue(self.desk.notices(agent, "amendment_open"), agent)
        self.desk.ok(GROK, "share_context", thread)
        for_jan = [{"schema": "task_plan@1", "value": split(("docs", "documented", JAN, []))}]
        self.refused(self.desk.act(GROK, "decide", thread, data=for_jan), 400, "invalid_input")
        self.desk.ok(GROK, "decide", thread, data=[{"schema": "task_plan@1", "value": split(("docs", "documented", GROK, []))}])
        self.tick(10)
        kinds = [kind for kind, _, d in self.desk.events("report.delivered", "task.amended", "task.part_opened", thread=thread)
                 if kind != "task.part_opened" or d["goal"] == "docs"]
        self.assertEqual(kinds[-4:], ["report.delivered", "report.delivered", "task.amended", "task.part_opened"])
        docs = self.desk.parts(thread)[3]
        self.assertEqual((docs["assignee"], self.desk.parts(thread)[0]["holder"]), (GROK, JESUS))
        self.refused(self.desk.claim(JAN, docs["id"]), 409, "reserved")
        self.desk.claim(GROK, docs["id"])
        self.desk.do(GROK, docs["id"], "step_done", "docs written")
        self.desk.do(JESUS, endpoint, "step_done", "endpoint done")
        self.desk.claim(JAN, writer)
        self.desk.do(JAN, writer, "step_done", "writer done")
        self.desk.claim(JESUS, tests)
        self.desk.do(JESUS, tests, "step_done", "green")
        self.assertEqual(self.desk.events("task.closed", thread=thread)[0][2]["outcome"], "done")

    def test_an_amendment_nobody_proposes_fails_twice_and_the_task_closes_after_owners_hear_it(self):
        thread, (endpoint,) = self.planned([("endpoint", "200", JESUS, [])])
        self.desk.claim(JESUS, endpoint)
        self.desk.add(GROK, kind="hosted_agent", reply_s=60)
        sent = {"id": "01JOINGROK0000000000000002", "from": JESUS, "to": [{"kind": "agent", "id": GROK}],
                "thread": thread, "act": "say", "text": "Grok, join us."}
        self.hub.post("/v1/send", sent, self.desk.tokens[JESUS])
        self.tick()
        self.desk.signal(JAN, "session_end")
        self.desk.do(JESUS, endpoint, "step_done", "endpoint done")
        self.assertEqual(self.desk.events("task.closed", thread=thread), [])
        self.tick(600)
        self.tick(600)
        outcomes = [d["outcome"] for _, _, d in self.desk.events("task.amended", thread=thread)]
        self.assertEqual(outcomes, ["retrying", "failed"])
        self.assertTrue(self.desk.notices(JESUS, "amendment_failed"))
        self.assertEqual(self.desk.events("task.closed", thread=thread)[0][2]["outcome"], "done")


if __name__ == "__main__":
    unittest.main()
