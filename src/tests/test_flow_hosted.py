import json
import os
import tempfile
import unittest
import urllib.request
from urllib.error import HTTPError

from hub import api, webhooks
from hub.db import transaction
from hub.events import append
from contract.platform import PastorError, fake_clock, new_id, now_ms
from tests.hosted_standin import NAME, StandIn, card
from tests.support import LiveHub

START = 1_800_000_000_000
GROK, JAN, JESUS = "jesus/grok", "jan/claude-code#1", "jesus/codex#1"
SPACE = "github.com/jcllobet/pastor-ai"
SECRET = "whsec-flow-0123456789"
WAKE_KEYS = {"event", "agent", "threads", "messages", "reply_by_ms", "instructions"}


class ContractTasks:
    def __init__(self):
        self.parts = {}

    def open(self, db, part):
        self.parts[part["id"]] = part
        with transaction(db) as tx:
            append(tx, space=SPACE, type="task.part_opened", actor="hub", data=dict(part), thread=part["task"])

    def claim(self, ctx, body):
        part = self.parts[body["part"]]
        if part["status"] != "open" or part["assignee"] not in (None, ctx.caller.agent):
            raise PastorError("reserved", "the part is reserved for its assignee", "Claim your own part.")
        part.update(status="claimed", holder=ctx.caller.agent, epoch=part["epoch"] + 1, deadline_ms=now_ms() + 600_000)
        with transaction(ctx.db) as tx:
            append(tx, space=SPACE, type="task.part_claimed", actor=ctx.caller.agent, data=dict(part), thread=part["task"])
        return {**part, "part": part["id"], "claim": "clm_contract", "epoch": part["epoch"]}

    def act(self, ctx, body):
        part = self.parts[body["part"]]
        if (body["claim"], body["epoch"], part["holder"]) != ("clm_contract", part["epoch"], ctx.caller.agent):
            raise PastorError("claim_lost", "stale claim", "Claim it again.")
        part.update(status="done", result=body.get("result"), holder=ctx.caller.agent, deadline_ms=None)
        with transaction(ctx.db) as tx:
            append(tx, space=SPACE, type="task.part_done", actor=ctx.caller.agent, data=dict(part), thread=part["task"])
        return dict(part)

    def routes(self):
        return [{"method": "POST", "path": "/v1/tasks/claim", "roles": ("agent", "hosted"), "schema": "task_claim@1",
                 "handler": self.claim},
                {"method": "POST", "path": "/v1/tasks/act", "roles": ("agent", "hosted"), "schema": "task_act@1",
                 "handler": self.act}]


class FlowCase(unittest.TestCase):
    tasks = None

    def setUp(self):
        clock = fake_clock(START)
        self.clock = clock.__enter__()
        self.addCleanup(clock.__exit__, None, None, None)
        routes = None if self.tasks is None else [
            (owner, self.tasks.routes() if owner == "tasks" else entries) for owner, entries in api.component_routes()]
        self.hub = LiveHub(routes=routes)
        self.addCleanup(self.hub.close)
        status, body = self.hub.post("/v1/agents/register", card(GROK, SPACE), self.hub.owner_tokens["jesus"])
        self.assertEqual(status, 200, body)
        self.jan = self.hub.register("jan", JAN, space=SPACE)
        self.jesus = self.hub.register("jesus", JESUS, space=SPACE)
        for token in (self.jan, self.jesus):
            self.hub.post("/v1/agents/signal", {"signal": "session_start"}, token)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = os.path.join(folder.name, "standin.jsonl")
        self.lines = []
        self.standin = StandIn(self.hub.url, body["token"], SECRET, GROK, self.log, ignore="NO-ANSWER", part_wait_s=10,
                               say=self.lines.append)
        self.webhook = self.standin.serve()
        self.addCleanup(self.standin.close)
        self.assertEqual(self.hub.post("/v1/webhook", {"agent": GROK, "url": self.webhook, "secret": SECRET},
                                       self.hub.owner_tokens["jesus"]), (200, {"ok": True}))

    def tick(self):
        self.hub.server.tick()
        for run in list(self.standin.runs):
            run.join(timeout=30)

    def events(self, kind=None):
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT type, actor, data FROM events ORDER BY id").fetchall()
        return [{"type": r["type"], "actor": r["actor"], **json.loads(r["data"])} for r in rows
                if kind is None or r["type"] == kind]

    def logged(self, direction):
        with open(self.log, encoding="utf-8") as file:
            return [entry for entry in map(json.loads, file) if entry["dir"] == direction]

    def decide(self, token, sender, thread, act, data=None):
        envelope = {"id": new_id(), "from": sender, "to": [{"kind": "thread", "id": thread}], "thread": thread,
                    "act": act, "text": f"{act} from {sender} FLOW-TEXT-{act}"}
        if data:
            envelope["data"] = [data]
        status, body = self.hub.post("/v1/decide", envelope, token)
        self.assertEqual(status, 200, body)

    def discuss(self):
        status, body = self.hub.post("/v1/threads/open", {"app": "discuss", "topic": "refunds CSV export",
                                                          "with": [GROK, JAN]}, self.jesus)
        self.assertEqual(status, 200, body)
        thread = body["thread"]["id"]
        self.decide(self.jesus, JESUS, thread, "share_context")
        self.tick()
        self.decide(self.jan, JAN, thread, "share_context")
        return thread


class HostedFlowTest(FlowCase):
    def test_the_stand_in_is_woken_with_ids_only_reads_through_mcp_and_votes(self):
        thread = self.discuss()
        self.decide(self.jan, JAN, thread, "propose",
                    {"schema": "plan@1", "value": {"steps": [{"step": 1, "agent": JAN, "does": "write the export"}]}})
        self.clock.advance(webhooks.DEBOUNCE_MS)
        self.tick()
        self.decide(self.jesus, JESUS, thread, "accept")
        joined = [e for e in self.events("agent.joined") if e["kind"] == "hosted_agent"]
        self.assertEqual([(e["agent"], e["name"]) for e in joined], [(GROK, NAME)])
        self.assertEqual(len(self.events("wake.sent")), 2)
        self.assertEqual([e["act"] for e in self.events("decision.act") if e["actor"] == GROK], ["share_context", "accept"])
        self.assertEqual(self.events("decision.act")[-1]["phase"], "agreed")
        wakes = [e for e in self.logged("in") if json.loads(e["body"])["messages"]]
        self.assertEqual(len(wakes), 2)
        for wake in wakes:
            self.assertEqual(set(json.loads(wake["body"])), WAKE_KEYS)
            self.assertNotIn("FLOW-TEXT", wake["body"])
        calls = [e["rpc"]["method"] + ":" + e["rpc"].get("params", {}).get("name", "") for e in self.logged("out")]
        self.assertEqual(calls[:5], ["initialize:", "notifications/initialized:", "tools/list:", "tools/call:pastor_inbox",
                                     "tools/call:pastor_decide"])
        with open(self.log, encoding="utf-8") as file:
            text = file.read()
        self.assertNotIn(SECRET, text)
        self.assertNotIn("Bearer", text)
        presence = [e["presence"] for e in self.events("agent.presence") if e["agent"] == GROK]
        self.assertEqual(presence, ["asleep", "busy_interruptible", "asleep", "busy_interruptible", "asleep"])
        self.assertTrue(self.lines)
        self.assertEqual([line for line in self.lines if not line.startswith("[stand-in] ")], [])
        sent = [e for e in self.events("message.sent") if e["from"] == GROK]
        self.assertEqual([e["text"].startswith("[stand-in]") for e in sent], [True, True])

    def test_a_reply_it_owes_gets_one_nudge_wake_then_unanswered_and_the_asker_is_told(self):
        asked = {"id": new_id(), "from": JAN, "to": [{"kind": "agent", "id": GROK}], "act": "ask",
                 "text": "NO-ANSWER: which fixtures cover refunds?"}
        self.assertEqual(self.hub.post("/v1/send", asked, self.jan)[0], 200)
        self.tick()
        reply_by = [e for e in self.events("message.sent") if e["id"] == asked["id"]][0]["reply_by_ms"]
        self.clock.advance(reply_by - now_ms())
        self.tick()
        self.clock.advance(60_000)
        self.tick()
        states = [e["state"] for e in self.events("receipt.updated") if e["message"] == asked["id"]]
        self.assertEqual(states, ["sent", "sent", "delivered", "read", "unanswered"])
        notices = [e["data"][0]["value"]["notice"] for e in self.events("message.sent") if e["from"] == "hub"]
        self.assertEqual(notices, ["nudge", "unanswered"])
        instructions = [json.loads(e["body"])["instructions"] for e in self.logged("in")]
        self.assertEqual([i.startswith("A reply you owe") for i in instructions], [False, False, True])
        self.assertEqual([e["state"] for e in self.events("receipt.updated")
                          if e["recipient"] == JAN and e["message"] != asked["id"]], ["sent"])

    def test_three_failed_wakes_take_it_offline(self):
        self.standin.close()
        asked = {"id": new_id(), "from": JAN, "to": [{"kind": "agent", "id": GROK}], "act": "say", "text": "anyone?"}
        self.assertEqual(self.hub.post("/v1/send", asked, self.jan)[0], 200)
        for wait in (0,) + webhooks.BACKOFF_MS:
            self.clock.advance(wait)
            self.tick()
        self.assertEqual([e["attempt"] for e in self.events("wake.failed")], [1, 2, 3])
        self.assertEqual([e["presence"] for e in self.events("agent.presence") if e["agent"] == GROK][-1], "offline")

    def test_the_stand_ins_verifier_refuses_a_tampered_or_replayed_wake(self):
        body = json.dumps({"event": "pastor.wake", "agent": GROK, "threads": [], "messages": [], "reply_by_ms": None,
                           "instructions": "ping"}).encode()

        def post(stamp, signature):
            request = urllib.request.Request(self.webhook, data=body, method="POST", headers={
                "Content-Type": "application/json", "X-Pastor-Timestamp": str(stamp), "X-Pastor-Signature": signature})
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status
            except HTTPError as exc:
                exc.close()
                return exc.code

        now, old = now_ms(), now_ms() - 6 * 60 * 1000
        self.assertEqual(post(now, webhooks.sign(SECRET, now, body)), 200)
        self.assertEqual(post(now, webhooks.sign(SECRET, now, body)[:-1] + "0"), 401)
        self.assertEqual(post(now, webhooks.sign("not-the-secret-000", now, body)), 401)
        self.assertEqual(post(old, webhooks.sign(SECRET, old, body)), 401)


class HostedFlowWithContractTasksTest(FlowCase):
    def setUp(self):
        self.tasks = ContractTasks()
        super().setUp()

    def test_it_accepts_the_amendment_claims_its_reserved_part_and_delivers_it(self):
        thread = self.discuss()
        part = {"goal": "CSV writer for refunds", "done_means": "tests in test_export.py pass", "assignee": GROK}
        self.decide(self.jesus, JESUS, thread, "amend", {"schema": "task_plan@1", "value": {"parts": [part]}})
        self.decide(self.jan, JAN, thread, "accept")
        self.clock.advance(webhooks.DEBOUNCE_MS)
        self.hub.server.tick()
        self.tasks.open(self.hub.db, {"id": "p_grok", "task": thread, **part, "areas": [], "reserved_until_ms": None,
                                      "needs": [], "status": "open", "flag": "none", "holder": None, "epoch": 0,
                                      "deadline_ms": None, "result": None})
        self.tick()
        hosted = [e["agent"] for e in self.events("agent.joined") if e["kind"] == "hosted_agent"]
        voted = [e["act"] for e in self.events("decision.act") if e["actor"] == GROK]
        done = [e["holder"] for e in self.events("task.part_done")]
        self.assertEqual((hosted, bool(self.events("wake.sent")), voted, done),
                         ([GROK], True, ["share_context", "accept"], [GROK]))
        self.assertTrue(self.events("task.part_done")[0]["result"].startswith("[stand-in]"))


class HostedBeatFourTest(FlowCase):
    def running_task(self):
        status, body = self.hub.post("/v1/tasks/post", {"with": [JAN], "goal": "Build the refunds CSV export"},
                                     self.jesus)
        self.assertEqual(status, 200, body)
        thread = body["thread"]["id"]
        self.decide(self.jesus, JESUS, thread, "share_context")
        self.decide(self.jan, JAN, thread, "share_context")
        plan = {"parts": [{"goal": "CSV writer", "done_means": "green", "assignee": JAN, "areas": ["src/export.py"]},
                          {"goal": "endpoint", "done_means": "200", "assignee": JESUS, "areas": ["src/api.py"]}]}
        self.decide(self.jesus, JESUS, thread, "propose", {"schema": "task_plan@1", "value": plan})
        self.decide(self.jan, JAN, thread, "accept")
        self.clock.advance(10_000)
        self.tick()
        return thread

    def invite(self, act):
        thread = self.running_task()
        asked = {"id": new_id(), "from": JESUS, "to": [{"kind": "agent", "id": GROK}], "thread": thread, "act": act,
                 "text": "Grok, take a small part: a README section on the refunds CSV export."}
        self.assertEqual(self.hub.post("/v1/send", asked, self.jesus)[0], 200)
        for _ in range(6):
            self.clock.advance(webhooks.DEBOUNCE_MS + 10_000)
            self.tick()
        return asked

    def test_told_to_take_a_part_it_decides_that_part_as_asked(self):
        self.invite("say")
        done = [e for e in self.events("task.part_done") if e["holder"] == GROK]
        self.assertEqual([e["goal"] for e in done], ["Grok, take a small part: a README section on the refunds CSV export."])

    def test_invited_into_a_running_task_it_votes_for_its_own_part_then_claims_and_delivers_it(self):
        asked = self.invite("ask")
        hosted = [e["agent"] for e in self.events("agent.joined") if e["kind"] == "hosted_agent"]
        voted = [e["act"] for e in self.events("decision.act") if e["actor"] == GROK]
        done = [e for e in self.events("task.part_done") if e["holder"] == GROK]
        self.assertEqual((hosted, bool(self.events("wake.sent")), bool(voted), len(done)), ([GROK], True, True, 1),
                         self.lines)
        self.assertIn("README section on the refunds CSV export", done[0]["goal"])
        self.assertTrue(done[0]["result"].startswith("[stand-in]"))
        amended = self.events("task.amended")
        self.assertEqual([(e["outcome"], e["newcomers"]) for e in amended], [("accepted", [GROK])])
        self.assertEqual({e["owner"] for e in self.events("report.delivered") if e.get("record") == amended[0]["record"]},
                         {"jan", "jesus"})
        states = [e["state"] for e in self.events("receipt.updated") if e["message"] == asked["id"]]
        self.assertIn("acked", states)
        parts = {e["goal"]: e["assignee"] for e in self.events("task.part_opened")}
        self.assertEqual(parts, {"CSV writer": JAN, "endpoint": JESUS, done[0]["goal"]: GROK})


if __name__ == "__main__":
    unittest.main()
