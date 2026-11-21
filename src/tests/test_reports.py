import json

from hub import decisions, reports
from hub.db import transaction
from hub.registry import record_signal
from contract.platform import PastorError
from tests.test_decisions import JAN, JESUS, HubCase, plan

STEPS = ((JESUS, "add an optional reason to refund() options"), (JAN, "switch the nine callers to the options"))
PLANTED = ("SIDE-CONDITION jan also rewrites refunds.tsx", "ASIDE the return type changes too")


class ReportCase(HubCase):
    def events(self, kind, thread):
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT actor, data FROM events WHERE type = ? AND thread = ? ORDER BY id", (kind, thread))
            return [(row["actor"], json.loads(row["data"])) for row in rows]

    def delivered(self, thread):
        return [data for _, data in self.events("report.delivered", thread)]

    def hub_messages(self, thread):
        return [data for actor, data in self.events("message.sent", thread) if actor == "hub"]


class ReportsTest(ReportCase):
    def test_both_owners_get_one_report_each_citing_the_record_the_decision_wrote(self):
        thread, decision = self.table.open()
        self.agreed(thread, steps=STEPS)
        record = self.recorded(thread)["record"]
        got = self.delivered(thread)
        self.assertEqual(sorted(r["owner"] for r in got), ["jan", "jesus"])
        self.assertEqual({(r["record"], r["decision"]) for r in got}, {(record["id"], decision["id"])})
        for report in got:
            for _, does in STEPS:
                self.assertIn(does, report["text"])
        by_owner = {r["owner"]: r["text"] for r in got}
        self.assertIn(f"1. {JESUS}, your agent: {STEPS[0][1]}", by_owner["jesus"])
        self.assertIn(f"2. {JAN}, jan's agent: {STEPS[1][1]}", by_owner["jesus"])
        self.assertIn("Your agent does step 2; step 2 starts once step 1 is done.", by_owner["jan"])
        self.assertIn("Your agent does step 1; it goes first.", by_owner["jesus"])

    def test_a_report_comes_from_the_record_never_from_what_the_agents_said(self):
        thread, _ = self.table.open()
        self.table.shared(thread)
        self.table.ok(JAN, "propose", thread, data=[plan((JAN, "keep refund() as is"))], text=PLANTED[1])
        proposal = self.table.envelope(JESUS, "counter", thread, data=[plan(*STEPS)], text="counter with both steps")
        self.assertEqual(self.hub.post("/v1/decide", proposal, self.table.tokens[JESUS])[0], 200)
        self.table.ok(JAN, "accept", thread, in_reply_to=proposal["id"], text=PLANTED[0])
        self.recorded(thread)
        got = self.delivered(thread)
        self.assertEqual(len(got), 2)
        for report in got:
            for planted in PLANTED + ("keep refund() as is",):
                self.assertNotIn(planted, report["text"])

    def test_a_report_is_written_once_per_record_and_owner(self):
        thread, decision = self.table.open()
        self.agreed(thread, steps=STEPS)
        self.recorded(thread)
        with transaction(self.hub.db) as tx:
            again = reports.report_for(tx, record=decisions.record_of(tx, decision["id"]), thread=thread, owner="jan")
        first = next(r for r in self.delivered(thread) if r["owner"] == "jan")
        self.assertEqual(again, first)
        self.assertEqual(len(self.delivered(thread)), 2)

    def test_a_task_plan_is_reported_by_tasks_and_names_the_task(self):
        thread, decision = self.table.open(app="task")
        self.agreed(thread, steps=STEPS)
        self.recorded(thread)
        self.assertEqual(self.delivered(thread), [])
        with transaction(self.hub.db) as tx:
            record = decisions.record_of(tx, decision["id"])
            for owner in ("jesus", "jan"):
                reports.report_for(tx, record=record, thread=thread, owner=owner, kind="plan")
        got = self.delivered(thread)
        self.assertEqual([(r["owner"], r["task"], r["record"], "decision" in r) for r in got],
                         [("jesus", thread, record["id"], False), ("jan", thread, record["id"], False)])
        self.assertTrue(got[0]["text"].startswith(f'Pastor report for jesus: the task plan on "'))
        with self.assertRaises(PastorError) as refused, transaction(self.hub.db) as tx:
            reports.report_for(tx, record=record, thread=thread, owner="nobody", kind="plan")
        self.assertEqual(refused.exception.code, "invalid_input")

    def test_owners_hear_an_escalation_with_a_notice_and_no_report(self):
        thread, _ = self.table.open()
        self.table.shared(thread)
        self.table.ok(JESUS, "escalate", thread)
        notices = self.hub_messages(thread)
        self.assertEqual(len(notices), 1)
        self.assertEqual(sorted(to["id"] for to in notices[0]["to"]), sorted([JESUS, JAN]))
        self.assertIn("did not settle", notices[0]["text"])
        self.assertEqual(self.delivered(thread), [])

    def test_owners_hear_a_timeout_when_a_party_went_offline(self):
        thread, _ = self.table.open()
        with transaction(self.hub.db) as tx:
            record_signal(tx, JAN, "session_end")
        self.clock.advance(600_000)
        self.hub.server.tick()
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "timed_out")
        self.assertIn("timed out", self.hub_messages(thread)[-1]["text"])
        self.assertEqual(self.delivered(thread), [])
