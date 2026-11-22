import json
import unittest

from hub.db import transaction
from hub.registry import (OFFLINE_AFTER_MS, TIMEOUT, agents_in, authenticate, card_of, expire_presence,
                          live_sessions, normalize_space, presence, presence_of, record_signal, register_agent)
from contract.platform import PastorError, fake_clock
from tests.support import LiveHub

SIGNAL_FOR = {"SESSION_START": "session_start", "PROMPT": "prompt", "TOOL_START": "tool_start", "TOOL_END": "tool_end",
              "TURN_END": "turn_end", "SESSION_END": "session_end", "WEBHOOK_HEALTHY": "webhook_healthy",
              "WAKE": "wake", "RUN_END": "run_end", "WEBHOOK_FAILS_3X": "webhook_fails_3x", "HEARTBEAT": "heartbeat"}
EVENT_OF = {signal: event for event, signal in SIGNAL_FOR.items()}
SIGNALS = (*SIGNAL_FOR.values(), "waiter_open", "waiter_closed")
PATH_TO = {"offline": (), "idle": ("session_start",), "busy_interruptible": ("session_start", "prompt"),
           "busy_uninterruptible": ("session_start", "prompt", "tool_start"), "asleep": ("webhook_healthy",)}


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub()
        self.made = 0

    def tearDown(self):
        self.hub.close()

    def caller(self, token):
        with transaction(self.hub.db, write=False) as tx:
            return authenticate(tx, token)

    def events(self, kind):
        with transaction(self.hub.db, write=False) as tx:
            return [(row["space"], row["actor"], json.loads(row["data"]))
                    for row in tx.execute("SELECT * FROM events WHERE type = ? ORDER BY id", (kind,))]

    def agent(self, kind="local_harness"):
        self.made += 1
        agent = f"jan/claude-code#{self.made}"
        with transaction(self.hub.db) as tx:
            register_agent(tx, {"agent": agent, "owner": "jan", "space": "demo", "kind": kind}, "agent")
        return agent

    def signal(self, agent, *signals):
        with transaction(self.hub.db) as tx:
            return [record_signal(tx, agent, signal) for signal in signals]

    def presence(self, agent):
        with transaction(self.hub.db, write=False) as tx:
            return presence_of(tx, agent)

    def moves(self, agent):
        return [data["presence"] for _, _, data in self.events("agent.presence") if data["agent"] == agent]

    def test_a_registered_token_speaks_as_its_own_agent(self):
        token = self.hub.register("jan", "jan/claude-code#1", space="demo")
        self.assertEqual(tuple(self.caller(token)), ("jan/claude-code#1", "jan", "agent", "demo"))
        self.assertEqual(tuple(self.caller(self.hub.owner_tokens["jan"])), ("jan", "jan", "owner", None))
        self.assertIsNone(self.caller("pst_forged"))

    def test_tokens_are_stored_only_as_hashes(self):
        token = self.hub.register("jan", "jan/claude-code#1")
        with transaction(self.hub.db, write=False) as tx:
            rows = [tuple(row) for row in tx.execute("SELECT * FROM agents")]
        self.assertNotIn(token, repr(rows))
        self.assertNotIn(self.hub.owner_tokens["jan"], repr(rows))

    def test_a_hosted_agent_card_gets_the_hosted_role(self):
        token = self.hub.register("jesus", "jesus/grok", kind="hosted_agent")
        self.assertEqual(self.caller(token).role, "hosted")

    def test_an_owner_registers_only_its_own_agents(self):
        card = {"agent": "jesus/codex#1", "owner": "jesus", "space": "demo", "kind": "local_harness"}
        status, body = self.hub.post("/v1/agents/register", card, self.hub.owner_tokens["jan"])
        self.assertEqual((status, body["error"]), (403, "forbidden"))
        status, body = self.hub.post("/v1/agents/register", {**card, "agent": "codex#1"}, self.hub.owner_tokens["jesus"])
        self.assertEqual((status, body["error"]), (400, "invalid_input"))

    def test_registering_again_replaces_the_token_and_joins_once(self):
        old = self.hub.register("jan", "jan/claude-code#1")
        new = self.hub.register("jan", "jan/claude-code#1")
        self.assertIsNone(self.caller(old))
        self.assertEqual(self.caller(new).agent, "jan/claude-code#1")
        self.assertEqual(len(self.events("agent.joined")), 1)

    def test_an_agent_id_is_owner_slash_harness_hash_session_or_owner_slash_name(self):
        for agent, status in (("jan/claude-code#9a1", 200), ("jan/grok", 200), ("jan/", 400), ("jan/a b", 400),
                              ("jan/codex#1/x", 400), ("janx/codex#1", 400), ("jan/#1", 400)):
            with self.subTest(agent=agent):
                card = {"agent": agent, "owner": "jan", "space": "demo", "kind": "local_harness"}
                self.assertEqual(self.hub.post("/v1/agents/register", card, self.hub.owner_tokens["jan"])[0], status)

    def test_an_agent_cannot_take_the_id_of_a_frontend_token(self):
        card = {"agent": "jan/frontend", "owner": "jan", "space": "demo", "kind": "hosted_agent"}
        status, body = self.hub.post("/v1/agents/register", card, self.hub.owner_tokens["jan"])
        self.assertEqual((status, body["error"]), (403, "forbidden"))
        self.assertEqual(self.caller(self.hub.frontend_tokens["jan"]).role, "frontend")

    def test_two_spellings_of_one_git_remote_are_one_space_and_credentials_are_dropped(self):
        for agent, remote in (("jan/claude-code#1", "git@github.com:JCLLobet/Pastor-AI.git"),
                              ("jesus/codex#1", "https://x-access-token:ghp_secret@github.com/jcllobet/pastor-ai/")):
            card = {"agent": agent, "owner": agent.split("/")[0], "space": remote, "kind": "local_harness"}
            status, body = self.hub.post("/v1/agents/register", card, self.hub.owner_tokens[card["owner"]])
            self.assertEqual((status, body["space"]), (200, "github.com/jcllobet/pastor-ai"))
        self.assertEqual({space for space, _, _ in self.events("agent.joined")}, {"github.com/jcllobet/pastor-ai"})
        with transaction(self.hub.db, write=False) as tx:
            stored = repr([tuple(row) for row in tx.execute("SELECT * FROM agents")] +
                          [tuple(row) for row in tx.execute("SELECT * FROM events")])
        self.assertNotIn("ghp_secret", stored)
        for remote in ("ssh://git@github.com:22/jcllobet/pastor-ai.git", "https://github.com/jcllobet/pastor-ai",
                       "github.com/jcllobet/pastor-ai", " git@github.com:jcllobet/pastor-ai.git\n"):
            self.assertEqual(normalize_space(remote), "github.com/jcllobet/pastor-ai", remote)
        self.assertEqual(normalize_space("demo"), "demo")

    def test_an_agent_id_stays_in_the_one_repository_it_first_registered_in(self):
        card = {"agent": "jesus/grok", "owner": "jesus", "space": "one", "kind": "hosted_agent"}
        token = self.hub.owner_tokens["jesus"]
        self.assertEqual(self.hub.post("/v1/agents/register", card, token)[0], 200)
        self.assertEqual(self.hub.post("/v1/agents/register", card, token)[0], 200)
        status, body = self.hub.post("/v1/agents/register", {**card, "space": "two"}, token)
        self.assertEqual((status, body["error"]), (409, "invalid_state"))
        status, body = self.hub.post("/v1/agents/register", {**card, "agent": "jesus/talk", "space": "network"}, token)
        self.assertEqual((status, body["error"]), (400, "invalid_input"))
        self.assertEqual([space for space, _, _ in self.events("agent.joined")], ["one"])

    def test_every_transition_on_the_presence_chart_moves_presence_and_records_it(self):
        self.assertEqual(set(SIGNAL_FOR) | {TIMEOUT}, set(presence.EVENTS))
        for state, moves in presence.TRANSITIONS.items():
            for event, target in moves.items():
                with self.subTest(state=state, event=event), fake_clock() as clock:
                    agent = self.agent()
                    self.signal(agent, *PATH_TO[state])
                    self.assertEqual(self.presence(agent), state)
                    before = self.moves(agent)
                    if event == TIMEOUT:
                        clock.advance(OFFLINE_AFTER_MS)
                        expire_presence(self.hub.db)
                    else:
                        self.assertEqual(self.signal(agent, SIGNAL_FOR[event]), [target])
                    self.assertEqual((self.presence(agent), self.moves(agent)), (target, before + [target]))

    def test_a_signal_the_chart_does_not_allow_leaves_presence_and_records_nothing(self):
        for state in presence.STATES:
            for signal in SIGNALS:
                if EVENT_OF.get(signal) in presence.TRANSITIONS[state]:
                    continue
                with self.subTest(state=state, signal=signal):
                    agent = self.agent()
                    self.signal(agent, *PATH_TO[state])
                    before = self.moves(agent)
                    self.assertEqual(self.signal(agent, signal), [state])
                    self.assertEqual((self.presence(agent), self.moves(agent)), (state, before))

    def test_an_unknown_signal_is_refused(self):
        agent = self.agent()
        with self.assertRaises(PastorError) as raised:
            self.signal(agent, "sleep")
        self.assertEqual(raised.exception.code, "invalid_input")
        token = self.hub.register("jan", "jan/codex#1")
        status, body = self.hub.post("/v1/agents/signal", {"signal": "sleep"}, token)
        self.assertEqual((status, body["error"]), (400, "invalid_input"))
        self.assertIn("$.signal", body["message"])

    def test_only_agents_have_presence(self):
        for agent in ("jan/claude-code#404", "jan", "jan/frontend"):
            with self.subTest(agent=agent), self.assertRaises(PastorError) as raised:
                self.presence(agent)
            self.assertEqual(raised.exception.code, "not_found")

    def test_an_owners_live_sessions_are_its_session_agents_in_the_space_that_are_not_offline(self):
        with fake_clock() as clock:
            older, offline, newer = self.agent(), self.agent(), self.agent()
            for agent in (older, newer):
                clock.advance(1000)
                self.signal(agent, "session_start")
            self.hub.register("jan", "jan/grok", kind="hosted_agent")
            self.hub.register("jan", "jan/codex#elsewhere", space="other")
            self.hub.register("jesus", "jesus/codex#1")
            with transaction(self.hub.db) as tx:
                record_signal(tx, "jan/grok", "webhook_healthy")
                record_signal(tx, "jan/codex#elsewhere", "session_start")
                record_signal(tx, "jesus/codex#1", "session_start")
                self.assertEqual(live_sessions(tx, owner="jan", space="demo"), [newer, older])
                self.assertEqual({a.agent: (a.owner, a.kind, a.presence) for a in agents_in(tx, "demo")}, {
                    older: ("jan", "local_harness", "idle"), offline: ("jan", "local_harness", "offline"),
                    newer: ("jan", "local_harness", "idle"), "jan/grok": ("jan", "hosted_agent", "asleep"),
                    "jesus/codex#1": ("jesus", "local_harness", "idle")})
                self.assertEqual(card_of(tx, "jan/grok")["owner"], "jan")


if __name__ == "__main__":
    unittest.main()
