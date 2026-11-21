import hashlib
import hmac
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pastor.contract import parse
from pastor.hub import webhooks
from pastor.hub.db import transaction
from pastor.platform import PastorError, fake_clock, new_id
from tests.support import LiveHub

START = 1_800_000_000_000
GROK, JAN = "jesus/grok", "jan/claude-code#1"
SECRET = "whsec-0123456789abcdef"


class Receiver:
    def __init__(self):
        self.requests, self.statuses = [], []
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                receiver.requests.append({"headers": dict(self.headers), "body": body, "path": self.path})
                status = receiver.statuses.pop(0) if receiver.statuses else 200
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", receiver.elsewhere)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.url = "http://127.0.0.1:%d/hook?team=demo" % self.server.server_address[1]
        self.elsewhere = self.url

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def wakes(self):
        return [json.loads(r["body"]) for r in self.requests]


class SignatureTest(unittest.TestCase):
    BODY = b'{"event":"pastor.wake"}'

    def test_the_signature_is_the_contracts_hmac_sha256_of_ms_dot_body(self):
        expected = hmac.new(SECRET.encode(), b"1800000000000." + self.BODY, hashlib.sha256).hexdigest()
        self.assertEqual(webhooks.sign(SECRET, 1_800_000_000_000, self.BODY), "sha256=" + expected)

    def test_a_signed_wake_within_the_window_is_accepted(self):
        stamp = START - webhooks.REPLAY_WINDOW_MS
        webhooks.verify(SECRET, str(stamp), webhooks.sign(SECRET, stamp, self.BODY), self.BODY, now=START)

    def test_a_bad_signature_is_rejected(self):
        good = webhooks.sign(SECRET, START, self.BODY)
        for secret, signature, body in ((SECRET, good, self.BODY + b" "), ("another-secret-0000", good, self.BODY),
                                        (SECRET, "sha256=" + "0" * 64, self.BODY), (SECRET, "", self.BODY)):
            with self.assertRaises(PastorError) as caught:
                webhooks.verify(secret, str(START), signature, body, now=START)
            self.assertEqual(caught.exception.code, "unauthorized")

    def test_a_replayed_wake_older_than_5_minutes_is_rejected(self):
        for stamp in (START - webhooks.REPLAY_WINDOW_MS - 1, START - 6 * 60 * 1000, START + 6 * 60 * 1000):
            with self.assertRaises(PastorError) as caught:
                webhooks.verify(SECRET, str(stamp), webhooks.sign(SECRET, stamp, self.BODY), self.BODY, now=START)
            self.assertIn("5 minutes", caught.exception.message)

    def test_a_timestamp_that_is_not_milliseconds_is_rejected(self):
        with self.assertRaises(PastorError):
            webhooks.verify(SECRET, "yesterday", webhooks.sign(SECRET, START, self.BODY), self.BODY, now=START)


class WakesTest(unittest.TestCase):
    def setUp(self):
        clock = fake_clock(START)
        self.clock = clock.__enter__()
        self.addCleanup(clock.__exit__, None, None, None)
        self.hub = LiveHub()
        self.addCleanup(self.hub.close)
        self.receiver = Receiver()
        self.addCleanup(self.receiver.close)
        self.grok = self.hub.register("jesus", GROK, kind="hosted_agent")
        self.jan = self.hub.register("jan", JAN)
        self.hub.post("/v1/agents/signal", {"signal": "session_start"}, self.jan)
        self.owner = self.hub.owner_tokens["jesus"]

    def register(self, url=None, agent=GROK, token=None):
        return self.hub.post("/v1/webhook", {"agent": agent, "url": url or self.receiver.url, "secret": SECRET},
                             token or self.owner)

    def send(self, text, act="say", thread=None):
        envelope = {"id": new_id(), "from": JAN, "to": [{"kind": "agent", "id": GROK}], "act": act, "text": text}
        if thread:
            envelope["thread"] = thread
        status, body = self.hub.post("/v1/send", envelope, self.jan)
        self.assertEqual(status, 200, body)
        return body["message"]

    def events(self, kind=None):
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT type, thread, data FROM events ORDER BY id").fetchall()
        return [{"type": r["type"], "thread": r["thread"], **json.loads(r["data"])} for r in rows
                if kind is None or r["type"] == kind]

    def presence(self):
        return [e["presence"] for e in self.events("agent.presence") if e["agent"] == GROK]

    def test_a_webhook_is_registered_only_after_a_signed_test_ping_answers(self):
        self.assertEqual(self.register(), (200, {"ok": True}))
        (ping,) = self.receiver.requests
        webhooks.verify(SECRET, ping["headers"]["X-Pastor-Timestamp"], ping["headers"]["X-Pastor-Signature"], ping["body"])
        wake = parse("wake@1", json.loads(ping["body"]))
        self.assertEqual((wake["agent"], wake["threads"], wake["messages"]), (GROK, [], []))
        self.assertEqual(ping["path"], "/hook?team=demo")
        self.assertEqual(self.presence(), ["asleep"])
        logged = json.dumps(self.events())
        self.assertNotIn(SECRET, logged)
        self.assertNotIn(self.receiver.url, logged)

    def test_a_ping_that_fails_or_redirects_registers_nothing(self):
        self.receiver.statuses = [500, 302]
        for _ in range(2):
            status, body = self.register()
            self.assertEqual((status, body["error"]), (400, "invalid_input"), body)
        self.assertEqual(len(self.receiver.requests), 2)
        self.assertEqual(self.presence(), [])
        self.send("no webhook, so no wake")
        self.hub.server.tick()
        self.assertEqual(len(self.receiver.requests), 2)

    def test_only_the_owner_registers_and_only_for_a_hosted_agent(self):
        self.assertEqual(self.register(token=self.hub.owner_tokens["jan"])[1]["error"], "forbidden")
        self.assertEqual(self.register(agent=JAN, token=self.hub.owner_tokens["jan"])[1]["error"], "invalid_input")
        self.assertEqual(self.hub.post("/v1/webhook", {"agent": GROK, "url": self.receiver.url, "secret": SECRET},
                                       self.grok)[0], 403)
        self.assertEqual(self.receiver.requests, [])

    def test_webhook_urls_are_http_to_an_address_wakes_may_reach(self):
        for url, code in (("ftp://127.0.0.1/hook", "invalid_input"), ("file:///etc/passwd", "invalid_input"),
                          ("http://user:pw@127.0.0.1/hook", "invalid_input"), ("http://127.0.0.1/a b", "invalid_input"),
                          ("http://169.254.169.254/latest/meta-data", "forbidden"), ("http://0.0.0.0:80/", "forbidden"),
                          ("http://[fe80::1]/hook", "forbidden"), ("http://10.0.0.7/hook", "forbidden")):
            status, body = self.register(url=url)
            self.assertEqual(body["error"], code, url)
        self.assertEqual(self.receiver.requests, [])

    def test_a_wake_is_signed_and_points_at_ids_without_any_message_text(self):
        self.register()
        asked = self.send("Which test database do the refunds tests use? WAKE-TEXT-7731", act="ask")
        self.hub.server.tick()
        ping, wake = self.receiver.requests
        webhooks.verify(SECRET, wake["headers"]["X-Pastor-Timestamp"], wake["headers"]["X-Pastor-Signature"], wake["body"])
        self.assertNotIn(b"WAKE-TEXT-7731", wake["body"])
        self.assertNotIn(b"refunds", wake["body"])
        body = parse("wake@1", json.loads(wake["body"]))
        self.assertEqual((body["agent"], body["threads"], body["messages"], body["reply_by_ms"]),
                         (GROK, [asked["thread"]], [asked["id"]], asked["reply_by_ms"]))
        self.assertEqual([(e["agent"], e["attempt"], e["thread"]) for e in self.events("wake.sent")],
                         [(GROK, 1, asked["thread"])])
        self.assertEqual(self.presence(), ["asleep", "busy_interruptible"])

    def test_each_message_is_woken_for_once_and_a_later_one_waits_out_the_debounce(self):
        self.register()
        first = self.send("one")
        self.hub.server.tick()
        second = self.send("two", thread=first["thread"])
        self.hub.server.tick()
        other = self.send("another thread is not held back")
        self.hub.server.tick()
        self.clock.advance(webhooks.DEBOUNCE_MS - 1)
        self.hub.server.tick()
        self.assertEqual([w["messages"] for w in self.receiver.wakes()[1:]], [[first["id"]], [other["id"]]])
        self.clock.advance(1)
        self.hub.server.tick()
        self.clock.advance(60_000)
        self.hub.server.tick()
        self.assertEqual([w["messages"] for w in self.receiver.wakes()[1:]],
                         [[first["id"]], [other["id"]], [second["id"]]])

    def test_a_failed_wake_is_retried_after_its_backoff(self):
        self.register()
        self.receiver.statuses = [503]
        message = self.send("retry me")
        self.hub.server.tick()
        self.hub.server.tick()
        self.assertEqual([e["attempt"] for e in self.events("wake.failed")], [1])
        self.clock.advance(webhooks.BACKOFF_MS[0])
        self.hub.server.tick()
        self.assertEqual([e["attempt"] for e in self.events("wake.sent")], [2])
        self.assertEqual([w["messages"] for w in self.receiver.wakes()[1:]], [[message["id"]]] * 2)
        self.assertEqual(self.presence(), ["asleep", "busy_interruptible"])

    def test_three_failed_wakes_in_a_row_mark_the_agent_offline(self):
        self.register()
        self.receiver.statuses = [500, 500, 500]
        first = self.send("nobody is listening")
        self.hub.server.tick()
        self.clock.advance(webhooks.BACKOFF_MS[0] - 1)
        self.hub.server.tick()
        self.assertEqual(len(self.receiver.requests), 2)
        self.clock.advance(1)
        self.hub.server.tick()
        self.clock.advance(webhooks.BACKOFF_MS[1])
        self.hub.server.tick()
        self.assertEqual([e["attempt"] for e in self.events("wake.failed")], [1, 2, 3])
        self.assertEqual(self.presence(), ["asleep", "offline"])
        self.send("still nobody", thread=first["thread"])
        self.clock.advance(60_000)
        self.hub.server.tick()
        self.assertEqual(len(self.receiver.requests), 4)
        self.assertEqual(self.register(), (200, {"ok": True}))
        self.hub.server.tick()
        self.assertEqual([len(w["messages"]) for w in self.receiver.wakes()[5:]], [2])
        self.assertEqual(self.presence(), ["asleep", "offline", "asleep", "busy_interruptible"])


if __name__ == "__main__":
    unittest.main()
