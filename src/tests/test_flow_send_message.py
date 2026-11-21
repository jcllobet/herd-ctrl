import unittest

from pastor.hub import delivery
from pastor.hub.db import transaction
from pastor.platform import fake_clock, new_id
from tests.support import LiveHub

JESUS, JAN = "jesus/codex#1", "jan/claude-code#1"
SENT, DELIVERED, READ, ACKED, EXPIRED, UNANSWERED = "sent", "delivered", "read", "acked", "expired", "unanswered"
START = 1_800_000_000_000


class SendMessageFlowTest(unittest.TestCase):
    def setUp(self):
        clock = fake_clock(START)
        self.clock = clock.__enter__()
        self.addCleanup(clock.__exit__, None, None, None)
        self.hub = LiveHub()
        self.addCleanup(self.hub.close)
        self.jesus = self.hub.register("jesus", JESUS)
        self.jan = self.hub.register("jan", JAN)
        self.hub.post("/v1/agents/signal", {"signal": "session_start"}, self.jesus)
        self.hub.post("/v1/agents/signal", {"signal": "session_start"}, self.jan)

    def send(self, token, envelope):
        status, body = self.hub.post("/v1/send", envelope, token)
        self.assertEqual(status, 200, body)
        return body

    def receipt(self, token, message, state, via=None):
        status, body = self.hub.post("/v1/receipts", {"message": message, "state": state, **({"via": via} if via else {})},
                                     token)
        self.assertEqual(status, 200, body)
        return body

    def watch(self, events, message, count):
        seen = []
        while len(seen) < count:
            event = events.next_event()
            data = event["data"]
            if event["type"] == "message.sent" and message in (data["id"], data.get("in_reply_to")):
                seen.append(("message.sent", data["id"]))
            elif event["type"] == "receipt.updated" and data["message"] == message:
                seen.append(("receipt.updated", data["state"], data["via"]))
        return seen

    def test_a_question_to_another_owner_is_delivered_read_and_answered_in_order(self):
        asked = {"id": new_id(), "from": JESUS, "to": [{"kind": "owner", "id": "jan"}], "act": "ask",
                 "text": "Which test database do the refunds tests use? VERIFY-FLOW-1", "urgency": "interrupt"}
        reply_id = new_id()
        with self.hub.stream(self.jan) as events:
            events.next()
            stored = self.send(self.jesus, asked)["message"]
            self.receipt(self.jan, asked["id"], DELIVERED, "tool_boundary_hook")
            self.receipt(self.jan, asked["id"], READ)
            reply = self.send(self.jan, {"id": reply_id, "from": JAN, "to": [{"kind": "agent", "id": JESUS}],
                                         "act": "answer", "text": "SQLite in a temp dir", "in_reply_to": asked["id"]})
            self.assertEqual(self.watch(events, asked["id"], 6), [
                ("message.sent", asked["id"]), ("receipt.updated", SENT, None),
                ("receipt.updated", DELIVERED, "tool_boundary_hook"), ("receipt.updated", READ, "tool_boundary_hook"),
                ("message.sent", reply_id), ("receipt.updated", ACKED, "tool_boundary_hook")])
        self.assertEqual((stored["seq"], reply["message"]["thread"], reply["message"]["seq"]),
                         (1, stored["thread"], 2))
        status, shown = self.hub.post("/v1/threads/show", {"thread": stored["thread"]}, self.jesus)
        self.assertEqual([m["id"] for m in shown["messages"]], [asked["id"], reply["message"]["id"]])

    def test_step_4_a_retried_send_returns_the_stored_message_and_duplicates_nothing(self):
        envelope = {"id": new_id(), "from": JESUS, "to": [{"kind": "agent", "id": JAN}], "act": "say", "text": "once"}
        first = self.send(self.jesus, envelope)
        self.assertEqual(self.send(self.jesus, envelope), first)
        with self.hub.stream(self.hub.owner_tokens["jan"]) as events:
            events.next()
            self.send(self.jesus, {"id": new_id(), "from": JESUS, "to": [{"kind": "agent", "id": JAN}], "act": "say",
                                   "text": "marker"})
            sent = []
            while not sent or sent[-1] != "marker":
                event = events.next_event()
                if event["type"] == "message.sent":
                    sent.append(event["data"]["text"])
        self.assertEqual(sent, ["once", "marker"])

    def test_step_6_a_recipient_offline_until_the_ttl_expires_and_the_sender_is_told(self):
        offline = self.hub.register("jan", "jan/codex#2")
        envelope = {"id": new_id(), "from": JESUS, "to": [{"kind": "agent", "id": "jan/codex#2"}], "act": "ask",
                    "text": "still there?", "ttl_ms": START + 2_000}
        self.send(self.jesus, envelope)
        status, refused = self.hub.post("/v1/receipts", {"message": envelope["id"], "state": DELIVERED,
                                                         "via": "rewake_waiter"}, offline)
        self.assertEqual((status, refused["error"]), (409, "invalid_state"))
        self.clock.advance(2_000)
        self.hub.server.tick()
        status, inbox = self.hub.post("/v1/inbox", {}, self.jesus)
        self.assertEqual([(m["from"], m["act"], m["data"][0]["value"]["notice"]) for m in inbox["messages"]],
                         [(delivery.HUB, "system", EXPIRED)])
        self.assertIn(f"your message {envelope['id']} to jan/codex#2 expired", inbox["messages"][0]["framed"])

    def test_edge_a_recipient_that_never_answers_is_nudged_once_then_the_sender_is_told(self):
        envelope = {"id": new_id(), "from": JESUS, "to": [{"kind": "agent", "id": JAN}], "act": "ask",
                    "text": "review please", "reply_by_ms": START + 60_000}
        self.send(self.jesus, envelope)
        self.receipt(self.jan, envelope["id"], DELIVERED, "rewake_waiter")
        for _ in range(3):
            self.clock.advance(60_000)
            self.hub.server.tick()
        status, jan_inbox = self.hub.post("/v1/inbox", {}, self.jan)
        nudges = [m for m in jan_inbox["messages"] if m["from"] == delivery.HUB]
        self.assertEqual([m["data"][0]["value"]["notice"] for m in nudges], ["nudge"])
        status, jesus_inbox = self.hub.post("/v1/inbox", {}, self.jesus)
        self.assertEqual([m["data"][0]["value"]["notice"] for m in jesus_inbox["messages"]], [UNANSWERED])

    def test_edge_a_hosted_recipient_waits_for_its_wake_instead_of_a_session(self):
        self.hub.register("jesus", "jesus/grok", kind="hosted_agent")
        envelope = {"id": new_id(), "from": JAN, "to": [{"kind": "agent", "id": "jesus/grok"}], "act": "ask",
                    "text": "take the CSV part?"}
        stored = self.send(self.jan, envelope)["message"]
        with transaction(self.hub.db, write=False) as tx:
            waiting = delivery.awaiting_hosted(tx)
        self.assertEqual([(w.agent, w.messages) for w in waiting], [("jesus/grok", [stored["id"]])])

    def test_edge_a_message_to_a_group_is_one_message_with_a_receipt_per_member(self):
        other = self.hub.register("jan", "jan/codex#2")
        self.hub.post("/v1/agents/signal", {"signal": "session_start"}, other)
        body = self.send(self.jesus, {"id": new_id(), "from": JESUS, "to": [{"kind": "group", "id": "demo"}],
                                      "act": "say", "text": "standup in 5"})
        self.assertEqual(sorted(r["recipient"] for r in body["receipts"]), [JAN, "jan/codex#2"])


if __name__ == "__main__":
    unittest.main()
