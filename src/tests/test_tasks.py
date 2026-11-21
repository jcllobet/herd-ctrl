import itertools
import json
import os
import unittest
from unittest import mock

from contract import parse
from hub.db import transaction
from hub.registry import record_signal
from hub.tasks import rules
from contract.platform import PastorError, fake_clock, now_ms
from tests.support import LiveHub

SPACE = "github.com/jcllobet/pastor-ai"
JESUS, JAN, GROK = "jesus/codex#1", "jan/claude-code#1", "jesus/grok"
OPENED_MS = 1_795_238_900_000
POLICY = {"PASTOR_LOG": "off", "PASTOR_VETO_WINDOW_S": "10", "PASTOR_OWNER_SILENCE_S": "1800",
          "PASTOR_DECISION_DEADLINE_S": "600", "PASTOR_DECISION_QUOTA": "3", "PASTOR_DEBATE_ROUNDS": "2",
          "PASTOR_LEASE_S": "900", "PASTOR_RESERVATION_S": "300", "PASTOR_PART_STUCK_S": "1800"}
REFUNDS = [("endpoint", "GET /refunds.csv returns 200", JESUS, []), ("CSV writer", "writer tests pass", JAN, []),
           ("tests", "the export suite is green", JESUS, [0, 1])]


def split(*parts):
    return {"parts": [{"goal": goal, "done_means": done, "assignee": who, "needs": needs, "areas": [f"src/{goal}.py"]}
                      for goal, done, who, needs in parts]}


class Desk:

    def __init__(self, hub, agents=(JESUS, JAN)):
        self.hub = hub
        self.tokens, self.claims = {}, {}
        self.ids = itertools.count(1)
        for agent in agents:
            self.add(agent)

    def add(self, agent, kind="local_harness", reply_s=None):
        card = {"agent": agent, "owner": agent.split("/")[0], "space": SPACE, "kind": kind}
        if reply_s:
            card["reach"] = {"inbound": ["webhook"], "outbound": ["mcp_remote"], "typical_reply_s": reply_s}
        status, body = self.hub.post("/v1/agents/register", card, self.hub.owner_tokens[card["owner"]])
        assert status == 200, body
        self.tokens[agent] = body["token"]
        self.signal(agent, "webhook_healthy" if kind == "hosted_agent" else "session_start")

    def signal(self, agent, signal):
        with transaction(self.hub.db) as tx:
            record_signal(tx, agent, signal)

    def post(self, names=(JAN,), by=JESUS, goal="Build the refunds CSV export", **extra):
        token = self.tokens[by] if "/" in by else self.hub.owner_tokens[by]
        status, body = self.hub.post("/v1/tasks/post", {"with": list(names), "goal": goal, **extra}, token)
        assert status == 200, body
        return body["thread"]["id"], body["decision"]

    def act(self, agent, act, thread, **extra):
        envelope = {"id": f"01ACT{next(self.ids):021d}", "from": agent, "to": [{"kind": "thread", "id": thread}],
                    "act": act, "text": f"{agent} {act}", "thread": thread, **extra}
        return self.hub.post("/v1/decide", envelope, self.tokens[agent])

    def ok(self, agent, act, thread, **extra):
        status, body = self.act(agent, act, thread, **extra)
        assert status == 200, (agent, act, body)
        return body

    def propose(self, thread, value, by=JESUS, parties=(JESUS, JAN), act="propose"):
        if self.show(thread)["decision"]["phase"] in ("open", "context"):
            for agent in parties:
                self.ok(agent, "share_context", thread)
        return self.ok(by, act, thread, data=[{"schema": "task_plan@1", "value": value}])

    def agree(self, thread, value, by=JESUS, parties=(JESUS, JAN), act="propose"):
        self.propose(thread, value, by, parties, act)
        proposal = [m for m in self.show(thread)["messages"] if m["act"] == act][-1]["id"]
        for agent in parties:
            if agent != by:
                self.ok(agent, "accept", thread, in_reply_to=proposal)

    def show(self, thread, token=None):
        status, body = self.hub.post("/v1/threads/show", {"thread": thread}, token or self.hub.owner_tokens["jesus"])
        assert status == 200, body
        return body

    def parts(self, thread):
        return self.show(thread)["parts"]

    def claim(self, agent, part):
        status, body = self.hub.post("/v1/tasks/claim", {"part": part}, self.tokens[agent])
        if status == 200:
            self.claims[(agent, part)] = (body["claim"], body["epoch"])
        return status, body

    def do(self, agent, part, act, result=None, claim=None, epoch=None):
        held, at = self.claims.get((agent, part), ("pt_none", 0))
        body = {"part": part, "claim": claim or held, "epoch": at if epoch is None else epoch, "act": act}
        if result is not None:
            body["result"] = result
        return self.hub.post("/v1/tasks/act", body, self.tokens[agent])

    def owner(self, owner, part, choice):
        return self.hub.post("/v1/owner", {"part": part, "choice": choice}, self.hub.owner_tokens[owner])

    def veto(self, owner, thread):
        return self.hub.post("/v1/tasks/veto", {"thread": thread}, self.hub.owner_tokens[owner])

    def events(self, *kinds, thread=None):
        with transaction(self.hub.db, write=False) as tx:
            rows = tx.execute("SELECT type, actor, thread, data FROM events ORDER BY id").fetchall()
        return [(r["type"], r["actor"], json.loads(r["data"])) for r in rows
                if (not kinds or r["type"] in kinds) and (thread is None or r["thread"] == thread)]

    def inbox(self, agent):
        status, body = self.hub.post("/v1/inbox", {}, self.tokens[agent])
        assert status == 200, body
        return body if isinstance(body, list) else body.get("messages", [])

    def notices(self, agent, kind):
        return [m for m in self.inbox(agent) if any(d.get("value", {}).get("notice") == kind for d in m.get("data", []))]


class TaskCase(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, POLICY)
        self.env.start()
        self.clock_context = fake_clock(OPENED_MS)
        self.clock = self.clock_context.__enter__()
        self.hub = LiveHub()
        self.desk = Desk(self.hub)

    def tearDown(self):
        self.hub.close()
        self.clock_context.__exit__(None, None, None)
        self.env.stop()

    def tick(self, seconds=0):
        self.clock.advance(int(seconds * 1000))
        self.hub.server.tick()

    def refused(self, response, status, error):
        self.assertEqual((response[0], response[1].get("error")), (status, error), response[1])
        return response[1]

    def planned(self, parts=REFUNDS, names=(JAN,), parties=(JESUS, JAN)):
        thread, _ = self.desk.post(names)
        self.desk.agree(thread, split(*parts), parties=parties)
        self.tick(10)
        return thread, [p["id"] for p in self.desk.parts(thread)]


class SplitCheckTest(TaskCase):
    def test_a_split_that_names_a_stranger_or_needs_a_later_part_is_refused_when_proposed(self):
        thread, _ = self.desk.post()
        self.desk.ok(JESUS, "share_context", thread)
        self.desk.ok(JAN, "share_context", thread)
        for label, value in (("stranger", split(("endpoint", "200", "jan/codex#9", []))),
                             ("later need", split(("endpoint", "200", JESUS, [1]), ("writer", "green", JAN, [])))):
            with self.subTest(label):
                refused = self.refused(self.desk.act(JESUS, "propose", thread,
                                                     data=[{"schema": "task_plan@1", "value": value}]), 400, "invalid_input")
                self.assertIn("$.data[0].value.parts[", refused["message"])
        self.assertEqual(self.desk.show(thread)["decision"]["quota_used"], {})

    def test_an_owner_name_as_assignee_stands_for_that_owners_only_party(self):
        thread, _ = self.desk.post()
        self.desk.agree(thread, {"parts": [{"goal": "CSV writer", "done_means": "green", "assignee": "jan"}]})
        self.tick(10)
        self.assertEqual([p["assignee"] for p in self.desk.parts(thread)], [JAN])


class ClaimTest(TaskCase):
    def test_nobody_claims_before_both_owners_heard_the_plan(self):
        thread, _ = self.desk.post()
        self.desk.agree(thread, split(*REFUNDS))
        self.assertEqual(self.desk.parts(thread), [])
        self.tick(10)
        reported = [kind for kind, _, _ in self.desk.events("report.delivered", "task.plan_reported", "task.part_opened")]
        self.assertEqual(reported, ["report.delivered"] * 2 + ["task.plan_reported"] + ["task.part_opened"] * 3)

    def test_only_a_party_in_the_space_claims(self):
        thread, (endpoint, _, _) = self.planned()
        self.desk.add("jan/claude-code#2")
        self.refused(self.desk.claim("jan/claude-code#2", endpoint), 403, "forbidden")
        self.refused(self.desk.claim(JESUS, "p_unknown"), 404, "not_found")

    def test_a_reserved_part_goes_to_its_assignee_until_its_window_lapses(self):
        thread, (endpoint, writer, _) = self.planned()
        self.refused(self.desk.claim(JAN, endpoint), 409, "reserved")
        self.tick(299)
        self.refused(self.desk.claim(JAN, endpoint), 409, "reserved")
        self.tick(1)
        status, body = self.desk.claim(JAN, endpoint)
        self.assertEqual((status, body["part"]["holder"], body["epoch"]), (200, JAN, 1))

    def test_a_held_part_answers_part_claimed_and_keeps_its_holder(self):
        thread, (endpoint, _, _) = self.planned()
        self.assertEqual(self.desk.claim(JESUS, endpoint)[0], 200)
        self.tick(300)
        self.refused(self.desk.claim(JAN, endpoint), 409, "part_claimed")
        self.assertEqual(self.desk.parts(thread)[0]["holder"], JESUS)

    def test_a_part_that_needs_others_waits_then_opens_with_a_fresh_window_for_its_assignee(self):
        thread, (endpoint, writer, tests) = self.planned()
        waiting = self.desk.parts(thread)[2]
        self.assertEqual((waiting["needs"], waiting["reserved_until_ms"]), ([endpoint, writer], None))
        self.refused(self.desk.claim(JESUS, tests), 409, "invalid_state")
        for agent, part in ((JESUS, endpoint), (JAN, writer)):
            self.desk.claim(agent, part)
            self.tick(600)
            self.assertEqual(self.desk.do(agent, part, "step_done", "shipped")[0], 200)
        opened = self.desk.parts(thread)[2]
        self.assertEqual((opened["needs"], opened["reserved_until_ms"]), ([endpoint, writer], now_ms() + 300_000))
        self.refused(self.desk.claim(JAN, tests), 409, "reserved")
        self.assertTrue(any(tests in m["framed"] for m in self.desk.notices(JESUS, "part_open")))

    def test_the_claim_token_is_only_in_the_claim_response(self):
        thread, (endpoint, _, _) = self.planned()
        token = self.desk.claim(JESUS, endpoint)[1]["claim"]
        with transaction(self.hub.db, write=False) as tx:
            stored = [row["data"] for row in tx.execute("SELECT data FROM events")]
            hashes = [row["claim_hash"] for row in tx.execute("SELECT claim_hash FROM task_parts")]
        self.assertFalse(any(token in data for data in stored))
        self.assertNotIn(token, json.dumps(self.desk.show(thread)))
        self.assertNotIn(token, hashes)


class HolderActsTest(TaskCase):
    def test_only_the_live_claim_acts_on_a_part(self):
        thread, (endpoint, _, _) = self.planned()
        self.desk.claim(JESUS, endpoint)
        claim, epoch = self.desk.claims[(JESUS, endpoint)]
        self.refused(self.desk.do(JESUS, endpoint, "renew", epoch=epoch + 1), 409, "claim_lost")
        self.refused(self.desk.do(JESUS, endpoint, "renew", claim="pt_guess"), 409, "claim_lost")
        self.refused(self.desk.do(JAN, endpoint, "step_done", claim=claim, epoch=epoch), 409, "claim_lost")
        self.assertEqual(self.desk.parts(thread)[0]["status"], "claimed")

    def test_a_blocked_part_shows_as_working_with_flag_blocked_and_both_owners_hear_why(self):
        thread, (endpoint, _, _) = self.planned()
        self.desk.claim(JESUS, endpoint)
        status, part = self.desk.do(JESUS, endpoint, "block", "the refunds table has no export index")
        self.assertEqual((status, part["status"], part["flag"]), (200, "working", "blocked"))
        self.assertTrue(self.desk.notices(JAN, "part_blocked"))
        status, part = self.desk.do(JESUS, endpoint, "clear")
        self.assertEqual((part["status"], part["flag"]), ("working", "none"))
        self.refused(self.desk.do(JESUS, endpoint, "clear"), 409, "invalid_state")

    def test_finishing_twice_returns_the_done_part_with_its_finisher(self):
        thread, (endpoint, _, _) = self.planned()
        self.desk.claim(JESUS, endpoint)
        first = self.desk.do(JESUS, endpoint, "step_done", "GET /refunds.csv added")[1]
        again = self.desk.do(JESUS, endpoint, "step_done", "GET /refunds.csv added")
        self.assertEqual(again, (200, first))
        self.assertEqual((first["status"], first["holder"], first["result"]), ("done", JESUS, "GET /refunds.csv added"))
        self.assertEqual(len(self.desk.events("task.part_done")), 1)

    def test_a_release_opens_the_part_to_any_party(self):
        thread, (endpoint, _, _) = self.planned()
        self.desk.claim(JESUS, endpoint)
        self.assertEqual(self.desk.do(JESUS, endpoint, "release")[1]["status"], "open")
        self.assertEqual(self.desk.claim(JAN, endpoint)[1]["epoch"], 2)


class LeaseTest(TaskCase):
    def test_a_lease_lapses_on_a_missed_renewal_while_its_holder_stays_online(self):
        thread, (endpoint, _, _) = self.planned()
        self.desk.claim(JESUS, endpoint)
        self.tick(600)
        self.assertEqual(self.desk.do(JESUS, endpoint, "renew")[1]["deadline_ms"], now_ms() + 900_000)
        self.tick(899)
        self.assertEqual(self.desk.parts(thread)[0]["holder"], JESUS)
        self.tick(1)
        part = self.desk.parts(thread)[0]
        self.assertEqual((part["status"], part["holder"]), ("open", None))
        self.assertEqual([kind for kind, _, _ in self.desk.events("task.part_lease_lapsed")], ["task.part_lease_lapsed"])
        self.assertTrue(self.desk.notices(JESUS, "claim_lost"))
        self.refused(self.desk.do(JESUS, endpoint, "step_done", "late"), 409, "claim_lost")

    def test_a_lease_is_never_shorter_than_three_typical_replies_of_its_holder(self):
        with mock.patch.dict(os.environ, {"PASTOR_LEASE_S": "20", "PASTOR_RESERVATION_S": "20"}):
            self.desk.add(GROK, kind="hosted_agent", reply_s=60)
            thread, _ = self.desk.post([GROK])
            self.desk.agree(thread, split(("docs", "the export is documented", GROK, [])), parties=(JESUS, GROK))
            self.tick(10)
            docs = self.desk.parts(thread)[0]
            self.assertEqual(docs["reserved_until_ms"], now_ms() + 180_000)
            self.assertEqual(self.desk.claim(GROK, docs["id"])[1]["deadline_ms"], now_ms() + 180_000)


class EscalationTest(TaskCase):
    def test_a_part_nobody_claims_escalates_and_silent_owners_drop_it_letting_what_needs_it_go_ahead(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.desk.claim(JAN, writer)
        self.desk.do(JAN, writer, "step_done", "writer done")
        self.tick(1799)
        self.assertEqual(self.desk.parts(thread)[0]["flag"], "none")
        self.tick(1)
        self.assertEqual(self.desk.parts(thread)[0]["flag"], "escalated")
        self.assertTrue(self.desk.notices(JAN, "part_escalated"))
        self.tick(1800)
        endpoint_part, _, tests_part = self.desk.parts(thread)
        self.assertEqual((endpoint_part["status"], tests_part["needs"]), ("dropped", [writer]))
        self.assertEqual(self.desk.claim(JESUS, tests)[0], 200)
        self.assertTrue(any("provisionally" in m["framed"] for m in self.desk.notices(JAN, "part_dropped")))

    def test_owners_unblock_an_escalated_part_or_drop_it_with_or_without_what_needs_it(self):
        for choice, tests_after in (("unblock", "open"), ("drop", "dropped"), ("lift", "open")):
            with self.subTest(choice):
                thread, (endpoint, writer, tests) = self.planned()
                self.refused(self.desk.owner("jan", endpoint, choice), 409, "invalid_state")
                self.tick(1800)
                status, part = self.desk.owner("jan", endpoint, choice)
                self.assertEqual((status, part["status"]), (200, "open" if choice == "unblock" else "dropped"))
                self.assertEqual(self.desk.parts(thread)[2]["status"], tests_after)
                if choice == "lift":
                    self.assertEqual(self.desk.parts(thread)[2]["needs"], [writer])

    def test_only_an_owner_of_the_tasks_parties_decides_its_parts(self):
        self.desk.add("jesus/claude-code#2")
        thread, (part,) = self.planned([("endpoint", "200", JESUS, [])], names=["jesus/claude-code#2"],
                                       parties=(JESUS, "jesus/claude-code#2"))
        self.tick(1800)
        self.refused(self.desk.owner("jan", part, "drop"), 403, "forbidden")
        self.assertEqual(self.desk.owner("jesus", part, "drop")[0], 200)


class VetoTest(TaskCase):
    def test_an_owner_vetoes_the_plan_once_and_the_rest_is_planned_again(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.desk.claim(JESUS, endpoint)
        self.desk.do(JESUS, endpoint, "step_done", "endpoint added")
        self.desk.claim(JAN, writer)
        self.refused(self.hub.post("/v1/tasks/veto", {"thread": thread}, self.desk.tokens[JAN]), 403, "forbidden")
        status, vetoed = self.desk.veto("jan", thread)
        self.assertEqual((status, vetoed["decision"]["phase"]), (200, "open"))
        parts = self.desk.parts(thread)
        self.assertEqual([(p["status"], p["holder"]) for p in parts], [("done", JESUS), ("open", None), ("open", None)])
        self.assertEqual([p["reserved_until_ms"] for p in parts[1:]], [None, None])
        self.assertTrue(self.desk.notices(JAN, "claim_lost"))
        self.refused(self.desk.claim(JAN, writer), 409, "invalid_state")
        self.refused(self.desk.veto("jesus", thread), 409, "invalid_state")
        self.assertEqual(self.desk.show(thread)["decision"]["id"], vetoed["decision"]["id"])
        self.desk.agree(thread, split(("CSV writer", "writer tests pass", JESUS, []), ("tests", "green", JAN, [0])))
        self.tick(10)
        replanned = [(p["goal"], p["assignee"], p["needs"]) for p in self.desk.parts(thread)]
        self.assertEqual(replanned, [("endpoint", JESUS, []), ("CSV writer", JESUS, []), ("tests", JAN, [writer])])
        self.assertEqual(self.desk.claim(JESUS, writer)[1]["epoch"], 2)


class PolicyTest(unittest.TestCase):
    def test_timings_come_from_the_environment_and_nonsense_is_refused(self):
        self.assertEqual(rules.policy({}), rules.Policy(900_000, 300_000, 1_800_000, 1_800_000))
        self.assertEqual(rules.policy({"PASTOR_LEASE_S": "30"}).lease_ms, 30_000)
        for name, value in (("PASTOR_LEASE_S", "3601"), ("PASTOR_LEASE_S", "0"), ("PASTOR_RESERVATION_S", "nan"),
                            ("PASTOR_PART_STUCK_S", "soon")):
            with self.subTest(f"{name}={value}"), self.assertRaises(PastorError) as refused:
                rules.policy({name: value})
            self.assertEqual(refused.exception.code, "invalid_input")


class WireTest(TaskCase):
    def test_every_part_event_carries_a_task_part_the_contract_parses(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.desk.claim(JESUS, endpoint)
        self.desk.do(JESUS, endpoint, "start")
        self.desk.do(JESUS, endpoint, "block", "waiting on an index")
        self.desk.do(JESUS, endpoint, "release")
        self.tick(1800)
        self.desk.owner("jan", endpoint, "unblock")
        kinds = set()
        for kind, _, data in self.desk.events(thread=thread):
            if kind.startswith("task.part_"):
                parse("task_part@1", data)
                kinds.add(kind)
        self.assertEqual(kinds, {"task.part_opened", "task.part_claimed", "task.part_started", "task.part_blocked",
                                 "task.part_released", "task.part_escalated", "task.part_unblocked"})


if __name__ == "__main__":
    unittest.main()
