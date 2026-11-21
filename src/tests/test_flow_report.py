from hub.db import transaction
from hub.registry import record_signal
from tests.test_decisions import JAN, JESUS, SPACE, plan
from tests.test_reports import STEPS, ReportCase


class ReportFlowTest(ReportCase):
    def frontend_reports(self, owner, count):
        got = []
        with self.hub.stream(self.hub.frontend_tokens[owner], space=SPACE) as events:
            while len(got) < count:
                event = events.next_event()
                if event["type"] == "report.delivered":
                    got.append(event["data"])
        return got

    def inbox_texts(self, agent, thread):
        status, body = self.hub.post("/v1/inbox", {"thread": thread}, self.table.tokens[agent])
        self.assertEqual(status, 200, body)
        return [entry["framed"] for entry in body["messages"] if entry["from"] == "hub"]

    def test_both_owners_agents_and_frontends_hear_the_same_record(self):
        thread, _ = self.table.open()
        self.agreed(thread, steps=STEPS)
        record = self.recorded(thread)["record"]
        for owner in ("jesus", "jan"):
            seen = self.frontend_reports(owner, 2)
            self.assertEqual({(r["owner"], r["record"]) for r in seen}, {("jesus", record["id"]), ("jan", record["id"])})
        texts = {r["owner"]: r["text"] for r in self.delivered(thread)}
        for agent, owner in ((JESUS, "jesus"), (JAN, "jan")):
            framed = self.inbox_texts(agent, thread)
            self.assertEqual(len(framed), 1)
            self.assertIn(texts[owner].splitlines()[0], framed[0])
            self.assertIn("(the Pastor hub, not your owner)", framed[0])

    def test_a_provisional_rule_decision_says_so_and_how_to_reopen_it(self):
        thread, _ = self.table.open()
        self.table.shared(thread)
        self.table.ok(JAN, "propose", thread, data=[plan(*STEPS)])
        self.table.ok(JESUS, "escalate", thread)
        self.clock.advance(1_800_000)
        self.hub.server.tick()
        record = self.recorded(thread)["record"]
        self.assertEqual((record["decided_by"], record["provisional"]), ("rule", True))
        for report in self.delivered(thread):
            self.assertIn("It is provisional", report["text"])
            self.assertIn("pastor_discuss", report["text"])

    def test_an_offline_owners_report_waits_in_delivery_until_its_agent_is_back(self):
        thread, _ = self.table.open()
        self.agreed(thread, steps=STEPS)
        with transaction(self.hub.db) as tx:
            record_signal(tx, JAN, "session_end")
        self.recorded(thread)
        report = next(r for r in self.delivered(thread) if r["owner"] == "jan")
        receipts = [data for _, data in self.events("receipt.updated", thread)
                    if data["recipient"] == JAN and data["message"] in {m["id"] for m in self.hub_messages(thread)}]
        self.assertEqual([r["state"] for r in receipts], ["sent"])
        with transaction(self.hub.db) as tx:
            record_signal(tx, JAN, "session_start")
        self.assertIn(report["text"].splitlines()[0], self.inbox_texts(JAN, thread)[0])
