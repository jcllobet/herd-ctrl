import unittest
from unittest import mock

from hub import decisions, delivery
from hub.db import transaction
from contract.platform import PastorError
from tests.test_decisions import GROK, JAN, JESUS, SPACE, HubCase, plan

TWO_STEPS = ((JESUS, "add reason to refund options"), (JAN, "switch callers to options"))


class NegotiateFlowTest(HubCase):
    def stream_types(self, thread, until):
        seen = []
        with self.hub.stream(self.hub.frontend_tokens["jan"], space=SPACE) as events:
            while until not in seen:
                event = events.next_event()
                if event["thread"] == thread and (event["type"].startswith("decision.") or event["type"] == "owner.decision"):
                    seen.append(event["type"])
        return seen

    def test_peers_agree_and_both_frontends_read_the_record(self):
        thread, decision = self.table.open()
        self.assertEqual((decision["phase"], decision["mode"]), ("open", "peers"))
        self.agreed(thread, steps=TWO_STEPS)
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "agreed")
        shown = self.recorded(thread)
        self.assertEqual(self.stream_types(thread, until="decision.closed"),
                         ["decision.opened"] + ["decision.act"] * 4 + ["decision.made", "decision.closed"])
        self.assertEqual(shown["decision"]["phase"], "closed")
        self.assertEqual(shown["record"]["plan"], [{"step": 1, "agent": JESUS, "does": "add reason to refund options"},
                                                   {"step": 2, "agent": JAN, "does": "switch callers to options"}])
        self.assertEqual(shown["record"]["decided_by"], "parties")
        acts = self.table.events("decision.act", thread)
        self.assertEqual([(actor, data["act"]) for _, actor, data in acts],
                         [(JESUS, "share_context"), (JAN, "share_context"), (JESUS, "propose"), (JAN, "accept")])
        self.assertEqual(acts[2][2]["data"], [plan(*TWO_STEPS)])

    def test_a_deadline_with_everyone_present_escalates_and_an_owner_decides(self):
        thread, decision = self.table.open()
        self.table.shared(thread)
        self.table.ok(JESUS, "propose", thread, data=[plan((JESUS, "keep refund() as is"))])
        self.clock.advance(600_000)
        for agent in (JESUS, JAN):
            self.assertEqual(self.hub.post("/v1/agents/signal", {"signal": "heartbeat"}, self.table.tokens[agent])[0], 200)
        self.hub.server.tick()
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "escalated")
        status, body = self.table.owner("jan", decision["id"], "decide", plan((JAN, "switch callers first"))["value"])
        self.assertEqual((status, body["phase"]), (200, "agreed"))
        self.assertEqual(self.table.events("owner.decision", thread)[-1][2],
                         {"decision": decision["id"], "owner": "jan", "choice": "decide"})
        record = self.recorded(thread)["record"]
        self.assertEqual((record["decided_by"], record["provisional"], record["plan"][0]["does"]),
                         ("owners", False, "switch callers first"))

    def test_owners_silent_for_thirty_minutes_let_the_rule_decide_provisionally(self):
        thread, _ = self.table.open()
        self.table.shared(thread)
        self.table.ok(JAN, "propose", thread, data=[plan((JAN, "switch callers first"))])
        self.assertEqual(self.table.ok(JESUS, "escalate", thread)["phase"], "escalated")
        self.clock.advance(1_799_000)
        self.hub.server.tick()
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "escalated")
        self.clock.advance(1_000)
        self.hub.server.tick()
        record = self.recorded(thread)["record"]
        self.assertEqual((record["decided_by"], record["provisional"], record["plan"][0]["does"]),
                         ("rule", True, "switch callers first"))

    def test_an_owner_vetoes_reopens_once_to_context_and_a_second_veto_closes_it_unrecorded(self):
        thread, decision = self.table.open()
        self.agreed(thread)
        self.assertEqual(self.table.owner("jan", decision["id"], "veto")[1]["phase"], "vetoed")
        reopened = self.table.owner("jesus", decision["id"], "reopen")[1]
        self.assertEqual((reopened["phase"], reopened["vetoes"], reopened["quota_used"]), ("context", 1, {}))
        self.refused(self.table.act(JESUS, "propose", thread, data=[plan((JESUS, "again"))]), 409, "invalid_state")
        self.agreed(thread)
        self.assertEqual(self.table.owner("jan", decision["id"], "veto")[1]["vetoes"], 2)
        self.refused(self.table.owner("jesus", decision["id"], "reopen"), 409, "invalid_state")
        shown = self.recorded(thread)
        self.assertEqual((shown["decision"]["phase"], shown["record"]), ("closed", None))
        self.assertEqual([kind for kind, _, _ in self.table.events(thread=thread) if kind != "decision.act"],
                         ["decision.opened", "owner.decision", "decision.vetoed", "owner.decision", "decision.reopened",
                          "owner.decision", "decision.vetoed", "decision.closed"])

    def test_a_debate_where_nobody_concedes_escalates_after_the_last_round(self):
        thread, _ = self.table.open(mode="debate")
        self.table.shared(thread)
        for agent in (JESUS, JAN, JESUS, JAN):
            self.table.ok(agent, "argue", thread, data=[plan((agent, f"{agent}'s way"))])
        self.refused(self.table.act(JESUS, "argue", thread, data=[plan((JESUS, "a third time"))]), 409, "invalid_state")
        self.hub.server.tick()
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "escalated")

    def test_first_come_the_controller_answers_the_suggestion_then_decides(self):
        thread, _ = self.table.open(mode="first_come")
        self.table.shared(thread)
        self.table.ok(JAN, "suggest", thread, data=[plan((JAN, "switch callers first"))])
        self.refused(self.table.act(JESUS, "decide", thread), 409, "invalid_state")
        self.table.ok(JESUS, "reject", thread)
        self.table.ok(JESUS, "decide", thread, data=[plan((JESUS, "add reason first"))])
        record = self.recorded(thread)["record"]
        self.assertEqual((record["decided_by"], record["plan"][0]["does"]), ("controller", "add reason first"))

    def test_a_hosted_agent_joins_mid_decision_with_every_partys_consent_and_must_accept_too(self):
        self.table.add(GROK, kind="hosted_agent", reply_s=60)
        thread, _ = self.table.open()
        self.table.shared(thread)
        self.table.ok(JESUS, "propose", thread, data=[plan((JESUS, "add reason first"))])
        with self.assertRaises(PastorError) as refused, transaction(self.hub.db) as tx:
            decisions.join(tx, thread=thread, space=SPACE, agent=GROK, consenting=[JESUS])
        self.assertEqual(refused.exception.code, "invalid_state")
        with transaction(self.hub.db) as tx:
            decisions.join(tx, thread=thread, space=SPACE, agent=GROK, consenting=[JESUS, JAN])
        self.assertEqual(self.table.events(thread=thread)[-1][0], "decision.reopened")
        rejoined = self.table.show(thread)["decision"]
        self.assertEqual((rejoined["phase"], rejoined["quota_used"], rejoined["standing"]), ("context", {}, [JESUS, JAN, GROK]))
        self.assertEqual(self.table.ok(GROK, "share_context", thread)["phase"], "resolving")
        self.table.ok(JAN, "propose", thread, data=[plan((JAN, "switch callers first"))])
        self.table.ok(JESUS, "accept", thread)
        self.assertEqual(self.table.ok(GROK, "accept", thread)["phase"], "agreed")
        self.assertIn(GROK, [actor for _, actor, _ in self.table.events("decision.act", thread)])

    def test_each_act_is_also_sent_to_the_whole_thread_as_a_message(self):
        thread, _ = self.table.open()
        with mock.patch.object(delivery, "send", side_effect=lambda tx, caller, envelope: envelope) as send:
            self.table.ok(JESUS, "share_context", thread)
        (_, caller, envelope), _ = send.call_args
        self.assertEqual((caller.agent, envelope["thread"], envelope["to"], envelope["act"]),
                         (JESUS, thread, [{"kind": "thread", "id": thread}], "share_context"))


if __name__ == "__main__":
    unittest.main()
