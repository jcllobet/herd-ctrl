import json
import os
import unittest
from unittest import mock

from contract.platform import fake_clock
from hub.db import transaction
from hub.registry import record_signal
from tests.support import LiveHub

SPACE = "github.com/jcllobet/pastor-ai"
JESUS, JAN, GROK = "jesus/claude-code#1", "jan/claude-code#1", "jan/grok"


class PresenceCase(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"PASTOR_LOG": "off"})
        self.env.start()
        self.clock_context = fake_clock()
        self.clock = self.clock_context.__enter__()
        self.hub = LiveHub()
        self.tokens = {agent: self.hub.register(agent.split("/")[0], agent, space=SPACE) for agent in (JESUS, JAN)}
        for agent in (JESUS, JAN):
            self.signal(agent, "session_start")

    def tearDown(self):
        self.hub.close()
        self.clock_context.__exit__(None, None, None)
        self.env.stop()

    def signal(self, agent, signal):
        status, body = self.hub.post("/v1/agents/signal", {"signal": signal}, self.tokens[agent])
        self.assertEqual(status, 200, body)
        return body["presence"]

    def tick(self, seconds=0):
        self.clock.advance(int(seconds * 1000))
        self.hub.server.tick()

    def presence(self, token=None, space=SPACE):
        status, body = self.hub.get(f"/v1/presence?space={space}", token or self.hub.frontend_tokens["jesus"])
        self.assertEqual(status, 200, body)
        return {row["handle"]: row for row in body}

    def state(self, agent):
        return self.presence()[agent]["state"]

    def events(self, kind):
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT data FROM events WHERE type = ? ORDER BY id", (kind,)).fetchall()
        return [json.loads(row["data"]) for row in rows]

    def send(self, to, text="Which test database do the refunds tests use?"):
        envelope = {"id": f"m-{to}-{self.clock.ms}", "from": JAN, "to": [{"kind": "agent", "id": to}], "act": "ask",
                    "text": text}
        status, body = self.hub.post("/v1/send", envelope, self.tokens[JAN])
        self.assertEqual(status, 200, body)
        return body


class TimeoutTest(PresenceCase):
    def test_an_agent_goes_offline_60_s_after_its_last_heartbeat(self):
        self.tick(40)
        self.signal(JAN, "heartbeat")
        self.tick(19)
        self.assertEqual((self.state(JESUS), self.state(JAN)), ("idle", "idle"))
        self.tick(1)
        self.assertEqual((self.state(JESUS), self.state(JAN)), ("offline", "idle"))
        self.assertIn({"agent": JESUS, "presence": "offline"}, self.events("agent.presence"))
        self.tick(40)
        self.assertEqual(self.state(JAN), "offline")

    def test_a_busy_agent_also_goes_offline_and_a_heartbeat_brings_it_back(self):
        self.signal(JESUS, "prompt")
        self.signal(JESUS, "tool_start")
        self.tick(61)
        self.assertEqual(self.state(JESUS), "offline")
        self.assertEqual(self.signal(JESUS, "heartbeat"), "idle")
        self.tick(30)
        self.assertEqual(self.state(JESUS), "idle")

    def test_a_hosted_agent_has_no_daemon_and_does_not_time_out(self):
        self.hub.register("jan", GROK, space=SPACE, kind="hosted_agent")
        with transaction(self.hub.db) as tx:
            record_signal(tx, GROK, "webhook_healthy")
        self.tick(600)
        self.assertEqual(self.state(GROK), "closed")
        with transaction(self.hub.db) as tx:
            record_signal(tx, GROK, "wake")
        self.tick(600)
        self.assertEqual(self.state(GROK), "busy")


class PresenceRouteTest(PresenceCase):
    def test_presence_lists_each_agent_of_the_space_with_its_state_and_last_heartbeat(self):
        started = self.clock.ms
        self.tick(5)
        self.signal(JAN, "prompt")
        self.hub.register("jesus", "jesus/codex#elsewhere", space="github.com/another/repo")
        rows = self.presence()
        self.assertEqual(sorted(rows), [JAN, JESUS])
        self.assertEqual(rows[JESUS], {"handle": JESUS, "owner": "jesus", "harness": None, "state": "idle",
                                       "last_seen_ms": started})
        self.assertEqual((rows[JAN]["state"], rows[JAN]["last_seen_ms"]), ("busy", started + 5000))

    def test_an_agent_reads_only_its_own_space(self):
        self.assertEqual(sorted(self.presence(self.tokens[JAN])), [JAN, JESUS])
        status, body = self.hub.get("/v1/presence?space=github.com/another/repo", self.tokens[JAN])
        self.assertEqual((status, body["error"]), (403, "forbidden"))


class WaitingReasonTest(PresenceCase):
    def test_a_message_to_an_agent_whose_daemon_is_offline_waits_with_reason_offline(self):
        self.tick(30)
        self.signal(JAN, "heartbeat")
        self.tick(31)
        (receipt,) = self.send(JESUS)["receipts"]
        self.assertEqual((receipt["state"], receipt["waiting_reason"]), ("sent", "offline"))

    def test_the_reason_follows_the_recipient_busy_then_offline_then_gone_once_delivered(self):
        self.signal(JESUS, "prompt")
        (receipt,) = self.send(JESUS)["receipts"]
        self.assertEqual((receipt["state"], receipt["waiting_reason"]), ("sent", "busy"))
        self.signal(JAN, "heartbeat")
        self.tick(61)
        updates = [r for r in self.events("receipt.updated") if r["message"] == receipt["message"]]
        self.assertEqual([r["waiting_reason"] for r in updates], ["busy", "offline"])
        self.assertEqual(self.signal(JESUS, "heartbeat"), "idle")
        status, delivered = self.hub.post("/v1/receipts", {"message": receipt["message"], "state": "delivered",
                                                           "via": "tool_boundary_hook"}, self.tokens[JESUS])
        self.assertEqual(status, 200, delivered)
        self.assertEqual((delivered["state"], delivered["waiting_reason"]), ("delivered", None))


if __name__ == "__main__":
    unittest.main()
