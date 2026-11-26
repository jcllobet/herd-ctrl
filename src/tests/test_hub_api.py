import contextlib
import http.client
import io
import json
import os
import time
import unittest
from unittest import mock

from hub import api, delivery, registry
from contract.platform import PastorError
from tests.support import LiveHub

CONTRACT_STATUS = {
    "invalid_input": 400, "unauthorized": 401, "forbidden": 403, "not_found": 404, "claim_lost": 409,
    "task_claimed": 409, "record_required": 409, "act_not_allowed": 409, "invalid_state": 409,
    "board_refused": 502, "board_unavailable": 503, "database_error": 503,
}


def echo(ctx, body):
    return {"agent": ctx.caller.agent, "role": ctx.caller.role, "body": body, "query": ctx.query}


def raises(error):
    def handler(ctx, body):
        raise error
    return handler


def post_route(path, handler, roles=("owner", "agent", "hosted", "frontend")):
    return {"method": "POST", "path": path, "scope": "network", "roles": roles, "schema": "signal@1",
            "handler": handler}


TEST_ROUTES = [post_route("/t/echo", echo, roles=("agent",)),
               post_route("/t/not_built", raises(NotImplementedError("delivery.send is built in lane L2"))),
               post_route("/t/crash", raises(RuntimeError("secret detail")))]
TEST_ROUTES += [post_route(f"/t/{code}", raises(PastorError(code, f"{code} happened", "a hint")))
                for code in CONTRACT_STATUS]
SIGNAL = {"signal": "prompt"}


class AuthAndValidationTest(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub(routes=[("hub-api", api.ROUTES), ("registry", registry.ROUTES), ("test", TEST_ROUTES)])
        self.agent = self.hub.register("jan", "jan/claude-code#1")
        self.owner = self.hub.owner_tokens["jan"]

    def tearDown(self):
        self.hub.close()

    def assertError(self, result, status, code):
        self.assertEqual(result[0], status, result[1])
        self.assertEqual(result[1]["error"], code)
        self.assertTrue(result[1]["message"])
        self.assertIn("hint", result[1])

    def test_no_token_is_401_before_the_body_is_read(self):
        result = self.hub.post("/t/echo", None, raw=b"{not json")
        self.assertError(result, 401, "unauthorized")
        self.assertTrue(result[1]["hint"])

    def test_an_unknown_token_is_401(self):
        self.assertError(self.hub.post("/t/echo", SIGNAL, token="pst_forged"), 401, "unauthorized")

    def test_a_role_the_route_does_not_list_is_403(self):
        self.assertError(self.hub.post("/t/echo", SIGNAL, self.owner), 403, "forbidden")
        card = {"agent": "jan/x", "owner": "jan", "space": "demo", "kind": "local_harness"}
        self.assertError(self.hub.post("/v1/agents/register", card, self.hub.frontend_tokens["jan"]), 403, "forbidden")

    def test_a_handler_gets_the_parsed_body_the_caller_and_the_query(self):
        status, body = self.hub.post("/t/echo?space=demo", SIGNAL, self.agent)
        self.assertEqual((status, body), (200, {"agent": "jan/claude-code#1", "role": "agent", "body": SIGNAL,
                                                "query": {"space": "demo"}}))

    def test_a_body_that_is_not_json_is_400_with_a_hint(self):
        result = self.hub.post("/t/echo", None, self.agent, raw=b"{not json")
        self.assertError(result, 400, "invalid_input")
        self.assertTrue(result[1]["hint"])

    def test_a_body_that_breaks_its_schema_is_400_naming_the_field(self):
        for body, field in (({"signal": "sleep"}, "$.signal"), ({"signal": "prompt", "as": "jesus"}, "$.as"),
                            ([], "$")):
            with self.subTest(field=field):
                result = self.hub.post("/t/echo", body, self.agent)
                self.assertError(result, 400, "invalid_input")
                self.assertTrue(result[1]["message"].startswith(field + ":"))

    def test_a_body_declared_over_1_mib_is_400_before_it_is_read(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.hub.server.server_address[1], timeout=5)
        connection.putrequest("POST", "/t/echo")
        connection.putheader("Authorization", f"Bearer {self.agent}")
        connection.putheader("Content-Length", str(1024 * 1024 + 1))
        connection.endheaders()
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual((response.status, body["error"]), (400, "invalid_input"))

    def test_an_unknown_route_is_404(self):
        self.assertError(self.hub.post("/v1/nowhere", SIGNAL, self.agent), 404, "not_found")
        self.assertError(self.hub.get("/t/echo", self.agent), 404, "not_found")

    def test_every_contract_error_maps_to_its_status(self):
        for code, status in CONTRACT_STATUS.items():
            with self.subTest(code=code):
                result = self.hub.post(f"/t/{code}", SIGNAL, self.agent)
                self.assertEqual(result, (status, {"error": code, "message": f"{code} happened", "hint": "a hint"}))

    def test_a_front_door_not_built_yet_is_501(self):
        result = self.hub.post("/t/not_built", SIGNAL, self.agent)
        self.assertError(result, 501, "not_built")
        self.assertIn("lane L2", result[1]["message"])

    def test_an_unexpected_failure_is_500_without_its_details(self):
        result = self.hub.post("/t/crash", SIGNAL, self.agent)
        self.assertError(result, 500, "internal_error")
        self.assertNotIn("secret detail", json.dumps(result[1]))


class RouteTableTest(unittest.TestCase):
    def test_a_bad_routes_entry_stops_the_hub_from_starting(self):
        good = post_route("/t/a", echo)
        bad = {
            "a path defined twice": [good, good],
            "an unknown role": [post_route("/t/a", echo, roles=("admin",))],
            "an unknown schema": [{**good, "schema": "nothing@1"}],
            "a JSON POST without a schema": [{**good, "schema": None}],
            "an unknown key": [{**good, "auth": False}],
            "no scope": [{key: value for key, value in good.items() if key != "scope"}],
            "an unknown scope": [{**good, "scope": "everything"}],
            "an owner route scoped to the agent token's repository": [{**good, "scope": "own"}],
        }
        for case, entries in bad.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                LiveHub(routes=[("test", entries)]).close()


class EventStreamTest(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub(ping_s=30.0)
        self.owner = self.hub.owner_tokens["jan"]

    def tearDown(self):
        self.hub.close()

    def test_the_stream_pings_on_connect_then_sends_each_new_event_promptly(self):
        with self.hub.stream(self.owner) as events:
            self.assertEqual(events.next(), {"ping": True})
            started = time.monotonic()
            self.hub.register("jan", "jan/claude-code#1")
            frame = events.next()
            self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(frame["event"]["type"], "agent.joined")
        self.assertEqual(frame["id"], frame["event"]["id"])

    def test_a_reconnect_with_last_event_id_gets_only_later_events(self):
        for n in range(3):
            self.hub.register("jan", f"jan/claude-code#{n}")
        with self.hub.stream(self.owner) as events:
            seen = [events.next_event() for _ in range(3)]
        with self.hub.stream(self.owner, last_event_id=seen[0]["id"], timeout=0.5) as events:
            self.assertEqual([events.next_event() for _ in range(2)], seen[1:])
            with self.assertRaises(OSError):
                events.next_event()

    def test_an_agent_reads_only_its_own_space(self):
        agent = self.hub.register("jan", "jan/claude-code#1", space="demo")
        self.hub.register("jesus", "jesus/codex#1", space="other")
        self.assertEqual(self.hub.get("/v1/events?space=other", agent)[0], 403)
        with self.hub.stream(agent) as events:
            self.assertEqual(events.next_event()["space"], "demo")
        with self.hub.stream(self.hub.frontend_tokens["jesus"], space="other") as events:
            self.assertEqual(events.next_event()["actor"], "jesus/codex#1")


class TickerTest(unittest.TestCase):
    def test_a_tick_skips_front_doors_not_built_and_logs_one_that_crashes(self):
        calls = []

        def crash(db):
            raise RuntimeError("tick broke")

        def not_built(db):
            raise NotImplementedError("tasks.expire_leases is built in lane L4")

        hub = LiveHub(ticks=[("crash", crash), ("not_built", not_built), ("count", calls.append)])
        log = io.StringIO()
        try:
            with mock.patch.dict(os.environ, {"PASTOR_LOG": "on"}), contextlib.redirect_stderr(log):
                hub.server.tick()
        finally:
            hub.close()
        self.assertEqual(calls, [hub.db])
        failures = [json.loads(line) for line in log.getvalue().splitlines() if '"tick.failed"' in line]
        self.assertEqual([f["front_door"] for f in failures], ["crash"])

    def test_the_ticker_runs_every_interval_until_shutdown(self):
        calls = []
        hub = LiveHub(ticks=[("count", calls.append)])
        hub.server.start_ticker(0.01)
        time.sleep(0.2)
        hub.close()
        stopped = len(calls)
        time.sleep(0.1)
        self.assertGreaterEqual(stopped, 3)
        self.assertEqual(len(calls), stopped)

    def test_the_hub_ticks_each_component_front_door(self):
        calls = []
        with mock.patch.object(delivery, "expire_due", calls.append):
            hub = LiveHub()
        try:
            hub.server.tick()
        finally:
            hub.close()
        self.assertEqual(calls, [hub.db])


if __name__ == "__main__":
    unittest.main()
