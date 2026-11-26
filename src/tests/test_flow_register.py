import unittest

from hub.db import transaction
from hub.registry import presence_of
from contract.platform import fake_clock
from tests.support import LiveHub

SPACE = "github.com/jcllobet/pastor-ai"
ONE_TURN = [("session_start", "idle"), ("prompt", "busy_interruptible"), ("tool_start", "busy_uninterruptible"),
            ("tool_end", "busy_interruptible"), ("turn_end", "idle"), ("session_end", "offline")]


class RegisterSessionFlowTest(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub()

    def tearDown(self):
        self.hub.close()

    def signal(self, token, signal, query=""):
        return self.hub.post("/v1/agents/signal" + query, {"signal": signal}, token)

    def presence(self, agent):
        with transaction(self.hub.db, write=False) as tx:
            return presence_of(tx, agent)

    def test_a_session_registers_and_each_hook_signal_streams_its_presence(self):
        with self.hub.stream(self.hub.frontend_tokens["jesus"]) as events:
            self.assertEqual(events.next(), {"ping": True})
            token = self.hub.register("jan", "jan/claude-code#9a1", space=SPACE)
            joined = events.next_event()
            self.assertEqual((joined["type"], joined["actor"], joined["data"]["agent"], joined["space"]),
                             ("agent.joined", "jan/claude-code#9a1", "jan/claude-code#9a1", SPACE))
            for signal, expected in ONE_TURN:
                with self.subTest(signal=signal):
                    self.assertEqual(self.signal(token, signal), (200, {"agent": "jan/claude-code#9a1", "presence": expected}))
                    event = events.next_event()
                    self.assertEqual((event["type"], event["actor"], event["data"]),
                                     ("agent.presence", "jan/claude-code#9a1",
                                      {"agent": "jan/claude-code#9a1", "presence": expected}))

    def test_three_minutes_inside_one_tool_stays_busy_uninterruptible(self):
        with fake_clock() as clock:
            token = self.hub.register("jan", "jan/claude-code#9a1")
            for signal in ("session_start", "prompt", "tool_start"):
                self.signal(token, signal)
            with self.hub.stream(self.hub.owner_tokens["jan"], timeout=0.5) as events:
                streamed = [events.next_event() for _ in range(4)]
                for second in range(1, 181):
                    clock.advance(1000)
                    if second % 20 == 0:
                        self.signal(token, "heartbeat")
                    self.hub.server.tick()
                self.assertEqual(self.presence("jan/claude-code#9a1"), "busy_uninterruptible")
                with self.assertRaises(OSError):
                    events.next_event()
            self.assertEqual(streamed[-1]["data"]["presence"], "busy_uninterruptible")
            self.assertEqual(self.signal(token, "tool_end")[1]["presence"], "busy_interruptible")

    def test_a_read_token_cannot_write(self):
        self.hub.register("jan", "jan/claude-code#1")
        frontend = self.hub.frontend_tokens["jan"]
        writes = [("/v1/agents/register", {"agent": "jan/x", "owner": "jan", "space": "demo", "kind": "local_harness"}),
                  ("/v1/agents/signal", {"signal": "session_start"}),
                  ("/v1/threads/open", {"app": "chat", "topic": "t", "with": ["jan/claude-code#1"]})]
        for path, body in writes:
            with self.subTest(path=path):
                status, answer = self.hub.post(path, body, frontend)
                self.assertEqual((status, answer["error"]), (403, "forbidden"))
        self.assertEqual(self.presence("jan/claude-code#1"), "offline")

    def test_a_token_speaks_only_as_its_own_agent(self):
        mine = self.hub.register("jesus", "jesus/codex#1")
        self.hub.register("jan", "jan/claude-code#1")
        status, body = self.hub.post("/v1/agents/signal", {"signal": "session_start", "agent": "jan/claude-code#1"}, mine)
        self.assertEqual((status, body["error"]), (400, "invalid_input"))
        self.assertIn("$.agent", body["message"])
        self.assertEqual(self.signal(mine, "session_start", "?agent=jan/claude-code%231")[1]["agent"], "jesus/codex#1")
        self.assertEqual((self.presence("jan/claude-code#1"), self.presence("jesus/codex#1")), ("offline", "idle"))
        card = {"agent": "jesus/codex#2", "owner": "jesus", "space": "demo", "kind": "local_harness"}
        self.assertEqual(self.hub.post("/v1/agents/register", card, self.hub.owner_tokens["jan"])[0], 403)
        self.assertEqual(self.signal(self.hub.owner_tokens["jesus"], "session_start")[0], 403)

    def test_a_hosted_agent_joins_as_hosted_and_its_presence_is_the_hubs_to_move(self):
        card = {"agent": "jesus/grok", "owner": "jesus", "space": SPACE, "kind": "hosted_agent", "harness": None,
                "name": "Grok Bot", "reach": {"inbound": ["webhook"], "outbound": ["mcp_remote"], "typical_reply_s": 60}}
        with self.hub.stream(self.hub.owner_tokens["jan"]) as events:
            events.next()
            status, body = self.hub.post("/v1/agents/register", card, self.hub.owner_tokens["jesus"])
            joined = events.next_event()
        self.assertEqual(status, 200)
        self.assertEqual((joined["type"], joined["data"]["kind"], joined["data"]["agent"]),
                         ("agent.joined", "hosted_agent", "jesus/grok"))
        self.assertEqual(joined["data"]["reach"], card["reach"])
        self.assertEqual(self.signal(body["token"], "session_start")[0], 403)


if __name__ == "__main__":
    unittest.main()
