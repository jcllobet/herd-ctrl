import json
import unittest
from unittest import mock

from pastor.contract import parse
from pastor.hub import decisions, threads
from pastor.hub.db import transaction
from pastor.hub.events import append
from pastor.hub.registry import record_signal
from pastor.platform import PastorError
from tests.support import LiveHub

SPACE = "github.com/jcllobet/pastor-ai"
JESUS, JAN = "jesus/codex#1", "jan/claude-code#1"


def decision(did, thread, phase, **extra):
    return {"id": did, "thread": thread, "question": "How do refund() changes land?", "mode": "peers",
            "mode_set_by": "default", "controller": None, "phase": phase,
            "budget": {"per_party_messages": 3, "deadline_ms": 1795239600000, "rounds": 2},
            "quota_used": {}, "standing": [JESUS, JAN], "vetoes": 0, "mode_changes": 0, **extra}


def record(rid, did, steps_done=()):
    return {"id": rid, "decision": did, "decided_by": "parties", "provisional": False, "at_ms": 1795239500000,
            "plan": [{"step": 1, "agent": JESUS, "does": "add reason to refund options"}], "steps_done": list(steps_done)}


def message(mid, thread, seq, sender=JESUS):
    return {"id": mid, "space": SPACE, "thread": thread, "from": sender, "to": [{"kind": "thread", "id": thread}],
            "act": "say", "text": f"message {seq}", "urgency": "normal", "seq": seq, "sent_ms": 1795239000000 + seq}


class ThreadsTest(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub()
        self.tokens = {agent: self.hub.register(agent.split("/")[0], agent, space=SPACE)
                       for agent in (JESUS, JAN, "jan/claude-code#2", "jan/codex#3")}
        self.hub.register("jesus", "jesus/grok", space=SPACE, kind="hosted_agent")
        self.elsewhere = self.hub.register("jan", "jan/codex#9", space="github.com/jan/other")
        with transaction(self.hub.db) as tx:
            for agent in (JESUS, JAN, "jan/codex#3"):
                record_signal(tx, agent, "session_start")
            record_signal(tx, "jesus/grok", "webhook_healthy")

    def tearDown(self):
        self.hub.close()

    def open(self, token, names=(JAN,), app="chat", **extra):
        return self.hub.post("/v1/threads/open", {"app": app, "topic": "refunds test db", "with": list(names), **extra},
                             token)

    def opened(self, names=(JAN,)):
        status, body = self.open(self.tokens[JESUS], names)
        self.assertEqual(status, 200, body)
        return body["thread"]["id"]

    def show(self, thread, token):
        return self.hub.post("/v1/threads/show", {"thread": thread}, token)

    def events(self, kind):
        with transaction(self.hub.db, write=False) as tx:
            return [(row["actor"], row["thread"], json.loads(row["data"]))
                    for row in tx.execute("SELECT * FROM events WHERE type = ? ORDER BY id", (kind,))]

    def thread_count(self):
        with transaction(self.hub.db, write=False) as tx:
            return tx.execute("SELECT count(*) FROM threads").fetchone()[0]

    def log(self, kind, data, thread):
        with transaction(self.hub.db) as tx:
            append(tx, space=SPACE, type=kind, actor="hub", data=data, thread=thread)

    def join(self, thread, agent, role="party", consenting=()):
        with transaction(self.hub.db) as tx:
            return threads.join(tx, thread=thread, agent=agent, role=role, consenting=consenting)

    def assertRefused(self, code, call, *args, **kwargs):
        with self.assertRaises(PastorError) as raised:
            call(*args, **kwargs)
        self.assertEqual(raised.exception.code, code, raised.exception.message)
        return raised.exception

    def test_an_agent_opens_a_chat_with_a_teammates_agent(self):
        status, body = self.open(self.tokens[JESUS])
        self.assertEqual((status, body["decision"]), (200, None))
        thread = body["thread"]
        parse("thread@1", thread)
        self.assertTrue(thread["id"].startswith("t_"))
        self.assertEqual({key: thread[key] for key in ("space", "app", "topic", "participants", "decision")},
                         {"space": SPACE, "app": "chat", "topic": "refunds test db", "decision": None,
                          "participants": [{"agent": JESUS, "role": "party"}, {"agent": JAN, "role": "party"}]})
        self.assertEqual(self.events("thread.opened"), [(JESUS, thread["id"], thread)])

    def test_an_owner_name_stands_for_that_owners_live_sessions_in_the_space(self):
        status, body = self.open(self.tokens[JESUS], names=("jan",))
        self.assertEqual(status, 200, body)
        agents = [p["agent"] for p in body["thread"]["participants"]]
        self.assertEqual((agents[0], sorted(agents[1:])), (JESUS, [JAN, "jan/codex#3"]))

    def test_an_unknown_or_absent_teammate_is_404_listing_the_agents_in_the_space(self):
        for names in (("jan/claude-code#7",), ("jan/codex#9",), ("nobody",)):
            with self.subTest(names=names):
                status, body = self.open(self.tokens[JESUS], names)
                self.assertEqual((status, body["error"]), (404, "not_found"))
                self.assertIn(f"{JAN} (idle)", body["hint"])
                self.assertIn("jan/claude-code#2 (offline)", body["hint"])
        for agent in (JAN, "jan/codex#3"):
            self.hub.post("/v1/agents/signal", {"signal": "session_end"}, self.tokens[agent])
        status, body = self.open(self.tokens[JESUS], names=("jan",))
        self.assertEqual((status, body["message"]), (404, f"jan has no live session in {SPACE}"))
        self.assertEqual(self.thread_count(), 0)

    def test_an_owner_opens_a_thread_between_agents_without_joining_it(self):
        status, body = self.open(self.hub.owner_tokens["jesus"], names=(JESUS, "jan"))
        self.assertEqual(status, 200, body)
        self.assertEqual(sorted(p["agent"] for p in body["thread"]["participants"]), [JAN, "jan/codex#3", JESUS])
        self.assertEqual(self.events("thread.opened")[0][0], "jesus")
        status, body = self.open(self.hub.owner_tokens["jesus"], names=("jan",))
        self.assertEqual((status, body["error"]), (400, "invalid_input"))

    def test_a_thread_needs_two_agents_and_a_chat_has_no_mode(self):
        for token, names in ((self.tokens[JESUS], (JESUS,)), (self.hub.owner_tokens["jan"], (JAN,))):
            with self.subTest(names=names):
                self.assertEqual(self.open(token, names)[1]["error"], "invalid_input")
        status, body = self.open(self.tokens[JESUS], mode="debate")
        self.assertEqual((status, body["error"]), (400, "invalid_input"))
        self.assertIn("$.mode", body["message"])
        self.assertEqual(self.thread_count(), 0)

    def test_a_discussion_opens_its_thread_and_its_decision_in_one_transaction(self):
        def open_decision(tx, **asked):
            return decision("d_1", asked["thread"], "context", mode=asked["mode"], mode_set_by=asked["mode_set_by"])

        with mock.patch.object(decisions, "open_decision", side_effect=open_decision) as opener:
            status, body = self.open(self.tokens[JESUS], app="discuss", mode="debate")
        self.assertEqual(status, 200, body)
        thread = body["thread"]
        self.assertEqual((thread["app"], thread["decision"], body["decision"]["id"]), ("discuss", "d_1", "d_1"))
        self.assertEqual(opener.call_args.kwargs, {"thread": thread["id"], "question": "refunds test db",
                                                   "mode": "debate", "mode_set_by": "parties"})
        refusal = PastorError("invalid_state", "the decision cannot open", "a hint")
        with mock.patch.object(decisions, "open_decision", side_effect=refusal):
            status, body = self.open(self.tokens[JESUS], app="task")
        self.assertEqual((status, body["error"]), (409, "invalid_state"))
        self.assertEqual((self.thread_count(), len(self.events("thread.opened"))), (1, 1))

    def test_show_returns_the_thread_with_no_decision_record_or_messages_until_any_are_recorded(self):
        status, body = self.open(self.tokens[JESUS])
        readers = {"agent": self.tokens[JAN], "owner": self.hub.owner_tokens["jesus"],
                   "frontend": self.hub.frontend_tokens["jan"]}
        for reader, token in readers.items():
            with self.subTest(reader=reader):
                self.assertEqual(self.show(body["thread"]["id"], token),
                                 (200, {"thread": body["thread"], "decision": None, "messages": [], "record": None}))

    def test_show_reads_the_current_decision_its_record_and_the_messages_from_the_threads_events(self):
        thread, other = self.opened(), self.opened()
        first, second = message("01M1", thread, 1), message("01M2", thread, 2, sender=JAN)
        self.log("message.sent", first, thread)
        self.log("decision.opened", decision("d_1", thread, "open"), thread)
        self.log("decision.made", record("r_1", "d_1"), thread)
        self.log("message.sent", message("01M9", other, 1), other)
        self.log("message.sent", second, thread)
        self.log("decision.opened", decision("d_2", thread, "context"), thread)
        resolving = decision("d_2", thread, "resolving", quota_used={JESUS: 1})
        self.log("decision.act", {**resolving, "act": "01ACT"}, thread)
        status, body = self.show(thread, self.tokens[JAN])
        self.assertEqual(status, 200, body)
        self.assertEqual((body["thread"]["decision"], body["decision"], body["record"], body["messages"]),
                         ("d_2", resolving, None, [first, second]))
        parse("decision@1", body["decision"])
        done = record("r_2", "d_2", steps_done=[1])
        self.log("decision.made", record("r_2", "d_2"), thread)
        self.log("decision.step_done", done, thread)
        self.assertEqual(self.show(thread, self.tokens[JAN])[1]["record"], done)

    def test_show_hides_a_thread_of_another_space_as_if_it_did_not_exist(self):
        thread = self.opened()
        hidden, unknown = self.show(thread, self.elsewhere), self.show("t_unknown", self.tokens[JAN])
        self.assertEqual((hidden[0], hidden[1]["error"]), (404, "not_found"))
        self.assertEqual(hidden[1]["hint"], unknown[1]["hint"])

    def test_a_thread_without_a_decision_takes_a_new_party_once(self):
        thread = self.opened()
        joined = self.join(thread, "jesus/grok")
        self.assertEqual(joined["participants"][-1], {"agent": "jesus/grok", "role": "party"})
        self.join(thread, "jesus/grok")
        self.assertEqual(self.events("thread.participant_joined"),
                         [("hub", thread, {"agent": "jesus/grok", "role": "party"})])

    def test_a_party_joins_a_decision_being_resolved_only_with_every_present_partys_consent(self):
        thread = self.opened()
        self.log("decision.opened", decision("d_1", thread, "resolving"), thread)
        self.assertRefused("invalid_state", self.join, thread, "jesus/grok")
        refused = self.assertRefused("invalid_state", self.join, thread, "jesus/grok", consenting=[JESUS])
        self.assertIn(JAN, refused.message)
        self.hub.post("/v1/agents/signal", {"signal": "session_end"}, self.tokens[JAN])
        self.assertRefused("invalid_state", self.join, thread, "jesus/grok", consenting=[JESUS, JAN])
        self.hub.post("/v1/agents/signal", {"signal": "session_start"}, self.tokens[JAN])
        joined = self.join(thread, "jesus/grok", consenting=[JESUS, JAN])
        self.assertIn({"agent": "jesus/grok", "role": "party"}, joined["participants"])
        self.assertEqual(joined["decision"], "d_1")

    def test_no_party_joins_while_owners_hold_the_decision_but_an_observer_may(self):
        for phase in ("escalated", "agreed", "vetoed"):
            with self.subTest(phase=phase):
                thread = self.opened()
                self.log("decision.opened", decision("d_" + phase, thread, phase), thread)
                self.assertRefused("invalid_state", self.join, thread, "jesus/grok", consenting=[JESUS, JAN])
                self.assertIn({"agent": "jesus/grok", "role": "observer"},
                              self.join(thread, "jesus/grok", role="observer")["participants"])

    def test_a_party_joins_freely_before_the_parties_resolve_and_after_the_decision_ends(self):
        for phase in ("open", "context", "closed", "timed_out"):
            with self.subTest(phase=phase):
                thread = self.opened()
                self.log("decision.opened", decision("d_" + phase, thread, phase), thread)
                self.assertIn({"agent": "jesus/grok", "role": "party"}, self.join(thread, "jesus/grok")["participants"])

    def test_only_an_agent_of_the_threads_space_joins(self):
        thread = self.opened()
        self.assertRefused("not_found", self.join, thread, "jan/codex#9")
        self.assertRefused("not_found", self.join, "t_unknown", "jesus/grok")


if __name__ == "__main__":
    unittest.main()
