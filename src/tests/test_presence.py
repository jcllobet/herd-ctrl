import json
import os
import unittest
from urllib.parse import quote
from unittest import mock

from contract.platform import fake_clock
from hub.db import transaction
from hub.registry import record_signal
from tests.support import LiveHub
from tests.task_support import record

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

    def test_the_hub_keeps_message_text_only_as_a_delivery_cache(self):
        done = self.send(JESUS, "answered long ago")["message"]
        for state in ("delivered", "acked"):
            self.hub.post("/v1/receipts", {"message": done["id"], "state": state, "via": "poll"}, self.tokens[JESUS])
        envelope = {"id": "m-unread", "from": JAN, "to": [{"kind": "agent", "id": JESUS}], "act": "say",
                    "text": "delivered, never read"}
        waiting = self.hub.post("/v1/send", envelope, self.tokens[JAN])[1]["message"]
        self.hub.post("/v1/receipts", {"message": waiting["id"], "state": "delivered", "via": "poll"},
                      self.tokens[JESUS])

        def texts():
            return {e["id"]: e["text"] for e in self.events("message.sent") if e["id"] in (done["id"], waiting["id"])}

        self.tick(7 * 24 * 3600 + 1)
        self.assertEqual(texts(), {done["id"]: "", waiting["id"]: "delivered, never read"})
        self.tick(23 * 24 * 3600)
        self.assertEqual(texts(), {done["id"]: "", waiting["id"]: ""})

    def test_an_agent_out_of_usage_shows_limited_and_its_mail_waits_with_reason_limited(self):
        (receipt,) = self.send(JESUS)["receipts"]
        resets = self.clock.ms + 3 * 3600 * 1000
        usage = f"/v1/agents/{quote(JESUS, safe='')}/usage"
        status, body = self.hub.post(usage, {"state": "limited", "resets_at_ms": resets, "source": "stop_failure"},
                                     self.tokens[JESUS])
        self.assertEqual((status, body["state"]), (200, "limited"), body)
        self.assertEqual((self.state(JESUS), self.presence()[JESUS]["resets_at_ms"]), ("limited", resets))
        self.assertEqual(self.hub.post(usage, {"state": "ok", "source": "turn_ok"}, self.tokens[JAN])[0], 403)
        self.hub.post(usage, {"state": "ok", "source": "turn_ok"}, self.tokens[JESUS])
        updates = [r for r in self.events("receipt.updated") if r["message"] == receipt["message"]]
        self.assertEqual([r["waiting_reason"] for r in updates], [None, "limited", None])
        self.assertEqual(self.state(JESUS), "idle")

    def test_a_reset_time_too_big_to_store_is_refused_and_one_too_far_away_is_read_as_unknown(self):
        usage = f"/v1/agents/{quote(JESUS, safe='')}/usage"
        for resets, status in ((10 ** 20, 400), (2 ** 53, 400), (self.clock.ms + 30 * 24 * 3600 * 1000, 200)):
            with self.subTest(resets=resets):
                answer = self.hub.post(usage, {"state": "limited", "resets_at_ms": resets, "source": "stop_failure"},
                                       self.tokens[JESUS])
                self.assertEqual(answer[0], status, answer)
                self.assertEqual(self.presence()[JESUS].get("resets_at_ms"), None)
        task = self.hub.post("/v1/tasks", {"text": "refunds"}, self.tokens[JESUS])[1]["id"]
        claim = self.hub.post(f"/v1/tasks/{task}/claim", {}, self.tokens[JESUS])[1]["claim"]
        far = record(task, 1, JESUS, kind="paused", reason="usage_limit", repo=SPACE,
                     resets_at_ms=self.clock.ms + 30 * 24 * 3600 * 1000)
        status, answer = self.hub.post(f"/v1/tasks/{task}/records", {"claim": claim, "record": far}, self.tokens[JESUS])
        self.assertEqual((status, answer["task"]["paused"]["resets_at_ms"]), (200, None), answer)


if __name__ == "__main__":
    unittest.main()
