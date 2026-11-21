import itertools
import json
import os
import unittest
from unittest import mock

from contract import ACTS_BY_MODE, SCHEMAS, parse
from hub import decisions
from hub.db import transaction
from hub.registry import record_signal
from contract.platform import PastorError, fake_clock
from tests.support import LiveHub

SPACE = "github.com/jcllobet/pastor-ai"
JESUS, JAN, GROK = "jesus/codex#1", "jan/claude-code#1", "jesus/grok"
ENVELOPE_ACTS = SCHEMAS["envelope@1"]["properties"]["act"]["enum"]
OPENED_MS = 1_795_238_900_000
POLICY = {"PASTOR_LOG": "off", "PASTOR_VETO_WINDOW_S": "10", "PASTOR_OWNER_SILENCE_S": "1800",
          "PASTOR_DECISION_DEADLINE_S": "600", "PASTOR_DECISION_QUOTA": "3", "PASTOR_DEBATE_ROUNDS": "2"}


def plan(*steps):
    return {"schema": "plan@1", "value": {"steps": [{"step": i, "agent": agent, "does": does}
                                                    for i, (agent, does) in enumerate(steps, 1)]}}


class Table:
    def __init__(self, hub, agents=(JESUS, JAN)):
        self.hub = hub
        self.tokens = {}
        self.ids = itertools.count(1)
        for agent in agents:
            self.add(agent)

    def add(self, agent, kind="local_harness", reply_s=None):
        card = {"agent": agent, "owner": agent.split("/")[0], "space": SPACE, "kind": kind}
        if reply_s:
            card["reach"] = {"inbound": ["webhook"], "typical_reply_s": reply_s}
        status, body = self.hub.post("/v1/agents/register", card, self.hub.owner_tokens[card["owner"]])
        assert status == 200, body
        self.tokens[agent] = body["token"]
        with transaction(self.hub.db) as tx:
            record_signal(tx, agent, "webhook_healthy" if kind == "hosted_agent" else "session_start")

    def open(self, names=(JAN,), by=JESUS, app="discuss", **extra):
        token = self.tokens[by] if "/" in by else self.hub.owner_tokens[by]
        status, body = self.hub.post("/v1/threads/open", {"app": app, "topic": "How do refund() changes land?",
                                                          "with": list(names), **extra}, token)
        assert status == 200, body
        return body["thread"]["id"], body["decision"]

    def envelope(self, agent, act, thread, **extra):
        return {"id": f"01ACT{next(self.ids):021d}", "from": agent, "to": [{"kind": "thread", "id": thread}],
                "act": act, "text": f"{agent} {act}", "thread": thread, **extra}

    def act(self, agent, act, thread, **extra):
        return self.hub.post("/v1/decide", self.envelope(agent, act, thread, **extra), self.tokens[agent])

    def ok(self, agent, act, thread, **extra):
        status, body = self.act(agent, act, thread, **extra)
        assert status == 200, (agent, act, body)
        return body

    def owner(self, owner, decision, choice, value=None):
        body = {"decision": decision, "choice": choice, **({} if value is None else {"value": value})}
        return self.hub.post("/v1/owner", body, self.hub.owner_tokens[owner])

    def shared(self, thread, *agents):
        for agent in agents or (JESUS, JAN):
            self.ok(agent, "share_context", thread)

    def events(self, kind=None, thread=None):
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT type, actor, thread, data FROM events WHERE type LIKE 'decision.%' "
                              "OR type = 'owner.decision' ORDER BY id")
            return [(row["type"], row["actor"], json.loads(row["data"])) for row in rows
                    if (kind is None or row["type"] == kind) and (thread is None or row["thread"] == thread)]

    def show(self, thread, token=None):
        status, body = self.hub.post("/v1/threads/show", {"thread": thread}, token or self.tokens[JESUS])
        assert status == 200, body
        return body


class HubCase(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, POLICY)
        self.env.start()
        self.clock_context = fake_clock(OPENED_MS)
        self.clock = self.clock_context.__enter__()
        self.hub = LiveHub()
        self.table = Table(self.hub)

    def tearDown(self):
        self.hub.close()
        self.clock_context.__exit__(None, None, None)
        self.env.stop()

    def refused(self, response, status, error):
        self.assertEqual((response[0], response[1].get("error")), (status, error), response[1])
        return response[1]

    def agreed(self, thread, proposer=JESUS, accepter=JAN, steps=((JESUS, "add reason to refund options"),)):
        self.table.shared(thread)
        proposal = self.table.envelope(proposer, "propose", thread, data=[plan(*steps)])
        self.assertEqual(self.hub.post("/v1/decide", proposal, self.table.tokens[proposer])[0], 200)
        return self.table.ok(accepter, "accept", thread, in_reply_to=proposal["id"])

    def recorded(self, thread):
        self.clock.advance(10_000)
        self.hub.server.tick()
        return self.table.show(thread)


class ActsByModeTest(HubCase):
    def test_every_act_outside_its_modes_list_is_409_act_not_allowed_and_changes_nothing(self):
        for mode, allowed in ACTS_BY_MODE.items():
            thread, _ = self.table.open(mode=mode)
            self.table.shared(thread)
            before = self.table.show(thread)["decision"]
            for act in ENVELOPE_ACTS:
                if act in allowed or act == "step_done":
                    continue
                with self.subTest(mode=mode, act=act):
                    body = self.refused(self.table.act(JESUS, act, thread, data=[plan((JESUS, "x"))]), 409, "act_not_allowed")
                    self.assertIn(act, body["message"])
            self.assertEqual(self.table.show(thread)["decision"], before)

    def test_only_the_controller_decides_adopts_or_rejects_in_first_come_and_it_never_suggests(self):
        thread, decision = self.table.open(mode="first_come")
        self.assertEqual(decision["controller"], JESUS)
        self.table.shared(thread)
        for act in ("decide", "adopt", "reject"):
            self.refused(self.table.act(JAN, act, thread), 409, "act_not_allowed")
        self.refused(self.table.act(JESUS, "suggest", thread, data=[plan((JESUS, "x"))]), 409, "act_not_allowed")


class RecordTest(HubCase):
    def assertRecordedOnce(self, thread, decision):
        self.agreed(thread)
        self.assertEqual(self.table.show(thread)["record"], None, "no record while owners may still veto")
        for _ in range(3):
            self.recorded(thread)
        made = self.table.events("decision.made", thread)
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT id FROM decision_records WHERE decision = ?", (decision,)).fetchall()
        self.assertEqual((len(made), len(rows)), (1, 1), "one record and one decision.made per decision")
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "closed")
        return made[0][2]

    def test_an_agreement_is_recorded_once_when_its_veto_window_closes(self):
        thread, decision = self.table.open()
        record = self.assertRecordedOnce(thread, decision["id"])
        parse("decision_record@1", record)
        self.assertEqual((record["decided_by"], record["provisional"], record["steps_done"]), ("parties", False, []))
        self.assertEqual(record["plan"], [{"step": 1, "agent": JESUS, "does": "add reason to refund options"}])
        self.assertEqual(self.table.show(thread)["record"], record)

    def test_planted_mutation_a_second_record_for_one_decision_fails_the_check(self):
        commit = decisions._commit

        def records_at_agreement_too(tx, before, after, facts, **kw):
            commit(tx, before, after, facts, **kw)
            if after.phase == decisions.rules.AGREED and before.phase != after.phase:
                decisions._write_record(tx, after, facts.now, "hub")

        thread, decision = self.table.open()
        with mock.patch.object(decisions, "_commit", records_at_agreement_too):
            with self.assertRaises(AssertionError):
                self.assertRecordedOnce(thread, decision["id"])

    def test_the_record_store_refuses_a_second_record_for_a_decision(self):
        thread, decision = self.table.open()
        self.assertRecordedOnce(thread, decision["id"])
        with self.assertRaises(PastorError) as raised, transaction(self.hub.db) as tx:
            decisions._write_record(tx, decisions._get(tx, decision["id"]), OPENED_MS, "hub")
        self.assertEqual(raised.exception.code, "invalid_state")


class ActRulesTest(HubCase):
    def test_sending_one_act_twice_applies_it_once(self):
        thread, _ = self.table.open()
        envelope = self.table.envelope(JESUS, "share_context", thread)
        first = self.hub.post("/v1/decide", envelope, self.table.tokens[JESUS])
        again = self.hub.post("/v1/decide", envelope, self.table.tokens[JESUS])
        self.assertEqual((first[0], again[0]), (200, 200))
        self.assertEqual(first[1], again[1])
        self.assertEqual(len(self.table.events("decision.act", thread)), 1)

    def test_only_the_threads_own_parties_act_as_themselves(self):
        thread, _ = self.table.open()
        self.table.add("jan/codex#2")
        self.table.add(GROK, kind="hosted_agent")
        with transaction(self.hub.db) as tx:
            decisions.join(tx, thread=thread, agent=GROK, role="observer")
        self.refused(self.table.act(GROK, "share_context", thread), 403, "forbidden")
        self.refused(self.table.act("jan/codex#2", "share_context", thread), 403, "forbidden")
        envelope = self.table.envelope(JAN, "share_context", thread)
        self.refused(self.hub.post("/v1/decide", envelope, self.table.tokens[JESUS]), 403, "forbidden")
        self.refused(self.table.act(JESUS, "share_context", "t_unknown"), 404, "not_found")
        threadless = {**self.table.envelope(JESUS, "share_context", thread), "thread": None}
        self.refused(self.hub.post("/v1/decide", threadless, self.table.tokens[JESUS]), 400, "invalid_input")

    def test_a_decision_in_another_space_does_not_exist_for_the_caller(self):
        thread, _ = self.table.open()
        card = {"agent": "jan/codex#9", "owner": "jan", "space": "github.com/jan/other", "kind": "local_harness"}
        self.table.tokens["jan/codex#9"] = self.hub.post("/v1/agents/register", card, self.hub.owner_tokens["jan"])[1]["token"]
        self.refused(self.table.act("jan/codex#9", "share_context", thread), 404, "not_found")

    def test_each_party_has_its_own_quota_of_counted_messages(self):
        thread, _ = self.table.open()
        self.table.shared(thread)
        for i, agent in enumerate((JESUS, JAN, JESUS, JAN, JESUS, JAN)):
            self.table.ok(agent, "counter", thread, data=[plan((agent, f"plan {i}"))])
        body = self.refused(self.table.act(JESUS, "propose", thread, data=[plan((JESUS, "one more"))]), 409, "invalid_state")
        self.assertIn("3 counted messages", body["message"])
        self.assertEqual(self.table.show(thread)["decision"]["quota_used"], {JESUS: 3, JAN: 3})

    def test_a_proposal_carries_a_plan_and_an_accept_carries_no_conditions(self):
        thread, _ = self.table.open()
        self.table.shared(thread)
        self.refused(self.table.act(JESUS, "propose", thread), 400, "invalid_input")
        empty = {"schema": "plan@1", "value": {"steps": []}}
        self.assertIn("$.data[0].value.steps", self.refused(self.table.act(JESUS, "propose", thread, data=[empty]),
                                                            400, "invalid_input")["message"])
        self.table.ok(JESUS, "propose", thread, data=[plan((JESUS, "first"))])
        body = self.refused(self.table.act(JAN, "accept", thread, data=[plan((JAN, "only if"))]), 400, "invalid_input")
        self.assertIn("no conditions", body["message"])

    def test_an_accept_for_a_proposal_no_longer_on_the_table_is_refused(self):
        thread, _ = self.table.open()
        self.table.shared(thread)
        first = self.table.envelope(JESUS, "propose", thread, data=[plan((JESUS, "first"))])
        self.hub.post("/v1/decide", first, self.table.tokens[JESUS])
        self.table.ok(JAN, "counter", thread, data=[plan((JAN, "second"))])
        self.refused(self.table.act(JESUS, "accept", thread, in_reply_to=first["id"]), 409, "invalid_state")
        self.assertEqual(self.table.ok(JESUS, "accept", thread)["phase"], "agreed")

    def test_a_debate_party_concedes_only_after_hearing_every_standing_position(self):
        thread, _ = self.table.open(mode="debate")
        self.table.shared(thread)
        body = self.refused(self.table.act(JESUS, "concede", thread), 409, "invalid_state")
        self.assertIn(JAN, body["message"])
        self.table.ok(JAN, "argue", thread, data=[plan((JAN, "keep the positional argument"))])
        self.assertEqual(self.table.ok(JESUS, "concede", thread)["phase"], "agreed")

    def test_the_mode_changes_once_when_every_party_asks_for_the_same_one(self):
        thread, _ = self.table.open()
        self.table.shared(thread)
        self.table.ok(JESUS, "propose", thread, data=[plan((JESUS, "first"))])
        debate = [{"schema": "mode@1", "value": {"mode": "debate"}}]
        self.assertEqual(self.table.ok(JESUS, "change_mode", thread, data=debate)["mode"], "peers")
        switched = self.table.ok(JAN, "change_mode", thread, data=debate)
        self.assertEqual((switched["mode"], switched["mode_set_by"], switched["mode_changes"], switched["quota_used"]),
                         ("debate", "parties", 1, {}))
        self.assertEqual(len(self.table.events("decision.mode_changed", thread)), 1)
        peers = [{"schema": "mode@1", "value": {"mode": "peers"}}]
        self.refused(self.table.act(JESUS, "change_mode", thread, data=peers), 409, "invalid_state")
        self.refused(self.table.owner("jesus", switched["id"], "mode", "first_come"), 409, "invalid_state")

    def test_party_limits_per_mode(self):
        for agent in ("jan/codex#2", "jan/codex#3", "jesus/claude-code#4"):
            self.table.add(agent)
        status, body = self.hub.post("/v1/threads/open", {"app": "discuss", "topic": "five positions", "mode": "debate",
                                                          "with": [JAN, "jan/codex#2", "jan/codex#3", "jesus/claude-code#4"]},
                                     self.table.tokens[JESUS])
        self.assertEqual((status, body["error"]), (400, "invalid_input"))
        thread, _ = self.table.open(names=(JAN, "jan/codex#2", "jan/codex#3"), mode="debate")
        with self.assertRaises(PastorError), transaction(self.hub.db) as tx:
            decisions.join(tx, thread=thread, agent="jesus/claude-code#4")

    def test_the_deadline_grows_with_a_slow_hosted_party(self):
        self.table.add(GROK, kind="hosted_agent", reply_s=120)
        _, fast = self.table.open()
        _, slow = self.table.open(names=(JAN, GROK))
        self.assertEqual(fast["budget"]["deadline_ms"], OPENED_MS + 600_000)
        self.assertEqual(slow["budget"]["deadline_ms"], OPENED_MS + 1_200_000)

    def test_a_thread_has_one_decision_at_a_time(self):
        thread, _ = self.table.open()
        with self.assertRaises(PastorError) as raised, transaction(self.hub.db) as tx:
            decisions.open_decision(tx, thread=thread, question="again")
        self.assertEqual(raised.exception.code, "invalid_state")

    def test_budgets_come_from_the_environment_and_reject_nonsense(self):
        self.assertEqual(decisions.policy({}), decisions.Policy(3, 2, 600_000, 10_000, 1_800_000))
        self.assertEqual(decisions.policy({"PASTOR_DECISION_DEADLINE_S": "1.5"}).deadline_ms, 1500)
        for name, value in (("PASTOR_DECISION_QUOTA", "0"), ("PASTOR_DEBATE_ROUNDS", "1.5"),
                            ("PASTOR_VETO_WINDOW_S", "-1"), ("PASTOR_OWNER_SILENCE_S", "soon")):
            with self.subTest(name=name), self.assertRaises(PastorError):
                decisions.policy({name: value})


class OwnerRouteTest(HubCase):
    def test_owners_choose_only_for_decisions_their_agents_are_parties_to(self):
        self.hub.close()
        self.hub = LiveHub(owners=("jesus", "jan", "ana"))
        self.table = Table(self.hub)
        _, decision = self.table.open()
        self.refused(self.table.owner("ana", decision["id"], "decide"), 403, "forbidden")
        self.refused(self.table.owner("jesus", "d_unknown", "decide"), 404, "not_found")
        self.refused(self.hub.post("/v1/owner", {"decision": decision["id"], "choice": "veto"}, self.table.tokens[JESUS]),
                     403, "forbidden")

    def test_a_body_names_a_decision_or_a_part_and_a_choice_that_fits_it(self):
        _, decision = self.table.open()
        token = self.hub.owner_tokens["jesus"]
        for body in ({"choice": "veto"}, {"decision": decision["id"], "part": "p_1", "choice": "veto"},
                     {"decision": decision["id"], "choice": "drop"}, {"part": "p_1", "choice": "veto"},
                     {"decision": decision["id"], "choice": "mode", "value": 3},
                     {"decision": decision["id"], "choice": "decide", "value": {"steps": "all"}}):
            with self.subTest(body=body):
                self.refused(self.hub.post("/v1/owner", body, token), 400, "invalid_input")

    def test_a_part_choice_is_501_until_tasks_registers_its_handler_then_goes_to_it(self):
        token = self.hub.owner_tokens["jesus"]
        with mock.patch.dict(decisions._part_choices, clear=True):
            self.refused(self.hub.post("/v1/owner", {"part": "p_1", "choice": "drop"}, token), 501, "not_built")
        calls = []

        def handler(tx, caller, body):
            calls.append((caller.owner, body))
            return {"part": body["part"], "status": "dropped"}

        with mock.patch.dict(decisions._part_choices, {"handler": handler}):
            self.assertEqual(self.hub.post("/v1/owner", {"part": "p_1", "choice": "drop", "value": {"cascade": True}}, token),
                             (200, {"part": "p_1", "status": "dropped"}))
        self.assertEqual(calls, [("jesus", {"part": "p_1", "choice": "drop", "value": {"cascade": True}})])

    def test_owners_set_the_mode_before_resolving_and_the_stricter_wins(self):
        _, decision = self.table.open()
        status, body = self.table.owner("jan", decision["id"], "mode", "first_come")
        self.assertEqual((status, body["mode"], body["mode_set_by"], body["controller"]), (200, "first_come", "owners", JESUS))
        self.assertEqual(self.table.owner("jesus", decision["id"], "mode", "debate")[1]["mode"], "debate")
        kept = self.table.owner("jan", decision["id"], "mode", "peers")[1]
        self.assertEqual((kept["mode"], kept["mode_changes"]), ("debate", 0))


class SeamsTest(HubCase):
    def test_a_subscriber_sees_each_event_in_the_transaction_that_appends_it(self):
        seen = []

        def subscriber(tx, event):
            stored = tx.execute("SELECT count(*) FROM events WHERE id = ?", (event["id"],)).fetchone()[0]
            seen.append((event["type"], stored))

        with mock.patch.dict(decisions._subscribers, {"test": subscriber}):
            thread, _ = self.table.open()
            self.agreed(thread)
            self.recorded(thread)
        self.assertEqual(seen, [("decision.opened", 1), ("decision.act", 1), ("decision.act", 1), ("decision.act", 1),
                                ("decision.act", 1), ("decision.made", 1), ("decision.closed", 1)])

    def test_a_subscriber_that_fails_rolls_back_the_change_it_reacts_to(self):
        thread, _ = self.table.open()

        def broken(tx, event):
            raise PastorError("invalid_state", "the reaction failed", "fix it")

        with mock.patch.dict(decisions._subscribers, {"broken": broken}):
            self.refused(self.table.act(JESUS, "share_context", thread), 409, "invalid_state")
        self.assertEqual(self.table.show(thread)["decision"]["phase"], "open")
        self.assertEqual(self.table.events("decision.act", thread), [])

    def test_proposal_of_returns_the_agreed_split_and_the_record_holds_one_step_per_part(self):
        thread, decision = self.table.open(app="task")
        self.table.shared(thread)
        split = {"schema": "task_plan@1", "value": {"parts": [
            {"goal": "endpoint", "done_means": "test passes", "assignee": JESUS, "areas": ["src/api.py"]},
            {"goal": "CSV writer", "done_means": "rows match", "assignee": JAN, "needs": [0]}]}}
        proposal = self.table.envelope(JAN, "propose", thread, data=[split])
        self.hub.post("/v1/decide", proposal, self.table.tokens[JAN])
        self.table.ok(JESUS, "accept", thread)
        with transaction(self.hub.db, write=False) as tx:
            self.assertEqual(decisions.proposal_of(tx, decision["id"]), proposal)
        record = self.recorded(thread)["record"]
        self.assertEqual(record["plan"], [{"step": 1, "agent": JESUS, "does": "endpoint", "refs": ["src/api.py"]},
                                          {"step": 2, "agent": JAN, "does": "CSV writer"}])

    def test_steps_are_done_in_plan_order_by_their_own_agent(self):
        thread, _ = self.table.open()
        self.refused(self.table.act(JESUS, "step_done", thread), 404, "not_found")
        self.agreed(thread, steps=((JESUS, "add reason to refund options"), (JAN, "switch callers to options")))
        self.refused(self.table.act(JESUS, "step_done", thread), 404, "not_found")
        self.recorded(thread)
        self.refused(self.table.act(JAN, "step_done", thread), 409, "invalid_state")
        self.refused(self.table.act(JAN, "step_done", thread, data=[{"schema": "step@1", "value": {"step": 1}}]),
                     403, "forbidden")
        self.table.ok(JESUS, "step_done", thread)
        self.table.ok(JAN, "step_done", thread)
        done = self.table.events("decision.step_done", thread)
        self.assertEqual([(actor, data["steps_done"]) for _, actor, data in done], [(JESUS, [1]), (JAN, [1, 2])])
        self.assertEqual(self.table.show(thread)["record"]["steps_done"], [1, 2])
        self.refused(self.table.act(JAN, "step_done", thread), 409, "invalid_state")


if __name__ == "__main__":
    unittest.main()
