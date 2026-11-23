import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from unittest import mock

import boardlink
from boardlink import Board

from contract import SCHEMAS
from contract.platform import fake_clock, new_id, now_ms
from hub import network
from hub.board import follow_step
from hub.db import MIGRATIONS, open_db, transaction
from hub.registry import board_profile, register_agent
from tests.support import LiveHub
from tests.task_support import record
from tests.test_remote_mcp import Client

REPO = "github.com/acme/payments"
OTHER = "github.com/acme/ledger"
JESUS = "jesus/claude-code#a1"
JAN = "jan/claude-code#b1"
SECRET = "POST-REMOVAL-SECRET-GOAL"
DAY_MS = 24 * 60 * 60 * 1000


def drain(events):
    seen = []
    try:
        while True:
            frame = events.next()
            if "event" in frame:
                seen.append(frame["event"])
    except EOFError:
        return seen, True
    except OSError:
        return seen, False


def both(path, body):
    return {"owner": (path, body), "agent": (path, body)}


class NetworkTest(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub(owners=("jesus",))
        self.frontend = self.hub.frontend_tokens["jesus"]

    def tearDown(self):
        self.hub.close()

    def invite(self, login, token=None):
        return self.hub.post("/v1/network/invite", {"login": login}, token or self.hub.owner_tokens["jesus"])

    def join(self, login):
        status, body = self.hub.post("/v1/network/join", {"login": login}, self.frontend)
        if status == 200:
            self.hub.owner_tokens[login] = body["token"]
        return status, body

    def access(self, login, repos):
        return self.hub.post("/v1/network/access", {"login": login, "repos": repos}, self.frontend)

    def remove(self, login):
        return self.hub.post("/v1/network/remove", {"login": login}, self.hub.owner_tokens["jesus"])

    def network(self, token=None):
        status, body = self.hub.get("/v1/network", token or self.hub.owner_tokens["jesus"])
        self.assertEqual(status, 200, body)
        return {row["login"]: row for row in body}

    def bring_in_jan(self, repos=(REPO,)):
        self.assertEqual(self.invite("jan")[0], 200)
        self.assertEqual(self.join("jan")[0], 200)
        self.assertEqual(self.access("jan", list(repos))[0], 200)

    def agents(self, space=REPO):
        jesus = self.hub.register("jesus", JESUS, space=space, kind="local_harness")
        jan = self.hub.register("jan", JAN, space=space, kind="local_harness")
        return jesus, jan

    def send(self, token, sender, to, text="Which test database do the refunds tests use?"):
        return self.hub.post("/v1/send", {"id": str(uuid.uuid4()), "from": sender, "to": [{"kind": "agent", "id": to}],
                                          "act": "ask", "text": text}, token)

    def inbox(self, token):
        status, body = self.hub.post("/v1/inbox", {}, token)
        self.assertEqual(status, 200, body)
        return body["messages"]

    def receipt(self, message, recipient):
        with transaction(self.hub.db, write=False) as tx:
            row = tx.execute("SELECT state FROM receipts WHERE message = ? AND recipient = ?",
                             (message, recipient)).fetchone()
        return row["state"]

    def stream_messages(self, token):
        with self.hub.stream(token, timeout=1.0) as events:
            seen = []
            try:
                while True:
                    frame = events.next()
                    if frame.get("ping") and "event" not in frame and seen:
                        break
                    if "event" in frame:
                        seen.append(frame["event"])
            except OSError:
                pass
        return seen

    def test_a_member_invites_and_the_person_joins_with_an_owner_token(self):
        status, invited = self.invite("jan")
        self.assertEqual((status, invited["login"], invited["state"]), (200, "jan", "invited"))
        self.assertEqual(self.network()["jan"]["state"], "invited")
        status, joined = self.join("jan")
        self.assertEqual((status, joined["login"], joined["state"]), (200, "jan", "member"))
        self.assertEqual(self.network(joined["token"])["jan"]["state"], "member")

    def test_each_change_streams_a_network_event(self):
        with self.hub.stream(self.frontend) as events:
            self.assertEqual(events.next(), {"ping": True})
            self.bring_in_jan()
            self.remove("jan")
            seen = [events.next_event() for _ in range(4)]
        self.assertEqual([(e["type"], e["data"]["login"], e["space"]) for e in seen],
                         [("network.invited", "jan", "network"), ("network.joined", "jan", "network"),
                          ("network.access", "jan", "network"), ("network.removed", "jan", "network")])

    def test_a_person_without_an_invite_cannot_join(self):
        status, body = self.join("eve")
        self.assertEqual((status, body["error"]), (403, "forbidden"))
        self.assertNotIn("eve", self.network())

    def test_an_invite_expires_after_seven_days_and_a_new_invite_renews_it(self):
        with fake_clock() as clock:
            self.invite("jan")
            clock.advance(7 * DAY_MS + 1)
            self.assertEqual(self.join("jan")[0], 403)
            self.invite("jan")
            self.assertEqual(self.join("jan")[0], 200)

    def test_only_a_member_invites_or_removes(self):
        self.bring_in_jan()
        jan_agent = self.hub.register("jan", JAN, space=REPO)
        self.assertEqual(self.invite("eve", jan_agent)[0], 403)
        self.assertEqual(self.hub.post("/v1/network/remove", {"login": "jesus"}, jan_agent)[0], 403)
        self.assertEqual(self.invite("eve", self.hub.owner_tokens["jan"])[0], 200)

    def test_a_token_whose_person_is_not_a_member_is_refused(self):
        with transaction(self.hub.db) as tx:
            eve = register_agent(tx, {"agent": "eve", "owner": "eve", "kind": "human"}, "owner")
        status, body = self.hub.get("/v1/network", eve)
        self.assertEqual((status, body["error"]), (403, "forbidden"))
        self.assertEqual(self.hub.post("/v1/agents/register", {"agent": "eve/claude-code#e1", "owner": "eve",
                                                               "space": REPO, "kind": "local_harness"}, eve)[0], 403)

    def test_removing_a_member_revokes_their_tokens_and_agents(self):
        self.bring_in_jan()
        jan_agent = self.hub.register("jan", JAN, space=REPO)
        status, body = self.remove("jan")
        self.assertEqual((status, body["state"]), (200, "removed"))
        self.assertEqual(self.hub.get("/v1/network", self.hub.owner_tokens["jan"])[0], 401)
        self.assertEqual(self.hub.post("/v1/agents/signal", {"signal": "heartbeat"}, jan_agent)[0], 401)
        self.assertEqual(self.network()["jan"], {"login": "jan", "state": "removed", "agents": [], "repos": []})

    def test_the_last_member_cannot_be_removed(self):
        status, body = self.remove("jesus")
        self.assertEqual((status, body["error"]), (409, "invalid_state"))
        self.assertEqual(self.network()["jesus"]["state"], "member")

    def test_a_removed_members_message_in_flight_is_dropped_at_delivery(self):
        self.bring_in_jan()
        jesus, jan = self.agents()
        status, sent = self.send(jan, JAN, JESUS)
        self.assertEqual(status, 200, sent)
        self.remove("jan")
        self.assertEqual(self.inbox(jesus), [])
        self.assertEqual(self.receipt(sent["message"]["id"], JESUS), "dropped")

    def test_a_removed_members_message_in_flight_is_left_out_of_the_event_stream(self):
        self.bring_in_jan()
        _, jan = self.agents()
        status, sent = self.send(jan, JAN, JESUS)
        self.assertEqual(status, 200, sent)
        self.remove("jan")
        streamed = self.stream_messages(self.hub.owner_tokens["jesus"])
        self.assertIn("network.removed", [e["type"] for e in streamed])
        self.assertNotIn(sent["message"]["id"], [e["data"].get("id") for e in streamed if e["type"] == "message.sent"])

    def test_a_message_sent_before_a_removal_is_dropped_even_after_the_member_rejoins(self):
        self.bring_in_jan()
        _, jan = self.agents()
        with fake_clock() as clock:
            status, sent = self.send(jan, JAN, JESUS)
            self.assertEqual(status, 200, sent)
            clock.advance(1000)
            self.remove("jan")
            self.bring_in_jan()
            jesus, _ = self.agents()
            self.assertEqual(self.inbox(jesus), [])
        self.assertEqual(self.receipt(sent["message"]["id"], JESUS), "dropped")

    def test_a_message_to_a_removed_member_is_dropped_and_the_sender_sees_it(self):
        self.bring_in_jan()
        jesus, _ = self.agents()
        status, sent = self.send(jesus, JESUS, JAN)
        self.assertEqual(status, 200, sent)
        self.remove("jan")
        self.assertEqual(self.receipt(sent["message"]["id"], JAN), "dropped")
        notices = [m["framed"] for m in self.inbox(jesus)]
        self.assertTrue(any(sent["message"]["id"] in text and "jan was removed" in text for text in notices), notices)

    def test_a_removed_member_is_invited_again_and_delivery_works(self):
        self.bring_in_jan()
        self.agents()
        self.remove("jan")
        self.bring_in_jan()
        jesus, jan = self.agents()
        status, sent = self.send(jesus, JESUS, JAN)
        self.assertEqual(status, 200, sent)
        self.assertEqual([m["id"] for m in self.inbox(jan)], [sent["message"]["id"]])
        self.assertEqual(self.network()["jan"]["state"], "member")

    def ledger_work(self):
        self.bring_in_jan(repos=[REPO, OTHER])
        jesus, jan = (self.hub.register(owner, f"{owner}/a#led", space=OTHER) for owner in ("jesus", "jan"))
        self.hub.register("jan", "jan/grok", space=OTHER, kind="hosted_agent")
        for token in (jesus, jan):
            self.assertEqual(self.hub.post("/v1/agents/signal", {"signal": "session_start"}, token)[0], 200)
        status, opened = self.hub.post("/v1/threads/open", {"app": "discuss", "topic": SECRET, "with": ["jan/a#led"]},
                                       jesus)
        self.assertEqual(status, 200, opened)
        status, task = self.hub.post("/v1/tasks", {"text": SECRET}, jesus)
        self.assertEqual(status, 200, task)
        act = {"id": "01LEDGERACT", "from": "jan/a#led", "act": "share_context", "text": SECRET,
               "thread": opened["thread"]["id"], "to": [{"kind": "thread", "id": opened["thread"]["id"]}]}
        self.assertEqual(self.hub.post("/v1/decide", act, jan)[0], 200)
        edits = [{"file": "ledger/SECRET_FILE.py", "regions": ["settle"]}]
        status, held = self.hub.post("/v1/tasks", {"text": SECRET + " intent"}, jesus)
        self.assertEqual(status, 200, held)
        claim = self.hub.post(f"/v1/tasks/{held['id']}/claim", {}, jesus)[1]["claim"]
        intent = {"task": held["id"], "claim": claim, "edits": edits}
        self.assertEqual(self.hub.post("/v1/intents/request", intent, jesus)[1]["granted"], True)
        return jan, {"thread": opened["thread"]["id"], "decision": opened["decision"]["id"], "task": task["id"],
                     "act": act, "intent": intent, "jesus": jesus, "root": opened["thread"]["board_root"]}

    def park_in_ledger(self, root):
        follow_step(self.hub.db)
        with transaction(self.hub.db) as tx:
            profile = board_profile(tx, "jesus/a#led")
        Board(self.hub.board.url, self.hub.board.token).post(re=root, text=SECRET, profile=profile)
        decode = boardlink.decode_mentions

        def breaks(text):
            if text == SECRET:
                raise RuntimeError(SECRET)
            return decode(text)

        with mock.patch.object(boardlink, "decode_mentions", breaks):
            follow_step(self.hub.db)

    def test_no_route_serves_a_repository_to_a_member_who_lost_it(self):
        jan_agent, work = self.ledger_work()
        held = self.hub.post(f"/v1/tasks/{work['task']}/claim", {}, work["jesus"])[1]
        self.assertEqual(self.hub.post(f"/v1/tasks/{work['task']}/records", {"claim": held["claim"], "record": record(
            work["task"], 1, "jesus/a#led", repo=OTHER, note=SECRET)}, work["jesus"])[0], 200)
        self.park_in_ledger(work["root"])
        thread, task, claim = {"thread": work["thread"]}, f"/v1/tasks/{work['task']}", {"claim": "c"}
        suggested = self.hub.post("/v1/suggestions", {"repo": OTHER, "kind": "task", "title": SECRET},
                                  self.hub.register("jesus", "jesus/a#elsewhere", space=REPO))[1]["id"]
        self.assertEqual(self.access("jan", [REPO])[0], 200)
        status, landed = self.hub.post("/v1/suggestions", {"repo": OTHER, "kind": "task", "title": "a suggestion"},
                                       self.hub.owner_tokens["jan"])
        self.assertEqual((status, landed["state"]), (200, "suggested"))

        parked = {login: self.hub.get("/v1/board/parked", self.hub.owner_tokens[login])[1]["parked"]
                  for login in ("jesus", "jan")}
        self.assertEqual(([p["space"] for p in parked["jesus"]], parked["jan"]), ([OTHER], []))
        led, chat = f"?space={OTHER}", {"app": "chat", "topic": "t", "with": ["jesus/a#led"]}
        send = {"id": "m-led", "from": "jan/a#led", "act": "say", "text": "t",
                "to": [{"kind": "agent", "id": "jesus/a#led"}]}
        requests = {
            ("GET", "/v1/events"): {"owner": (f"/v1/events{led}", None), "agent": ("/v1/events", None)},
            ("POST", "/mcp"): {"agent": ("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})},
            ("GET", "/mcp"): {"agent": ("/mcp", None)},
            ("POST", "/v1/agents/register"): {"owner": ("/v1/agents/register", {
                "agent": "jan/a#new", "owner": "jan", "space": OTHER, "kind": "local_harness"})},
            ("POST", "/v1/agents/signal"): {"agent": ("/v1/agents/signal", {"signal": "prompt"})},
            ("GET", "/v1/presence"): {"owner": (f"/v1/presence{led}", None), "agent": ("/v1/presence", None)},
            ("POST", "/v1/threads/show"): both("/v1/threads/show", thread),
            ("POST", "/v1/threads/open"): both("/v1/threads/open", chat),
            ("POST", "/v1/send"): {"agent": ("/v1/send", send)},
            ("POST", "/v1/inbox"): {"agent": ("/v1/inbox", {"after_seq": 0})},
            ("POST", "/v1/receipts"): {"agent": ("/v1/receipts", {"message": "m-led", "state": "read"})},
            ("POST", "/v1/decide"): {"agent": ("/v1/decide", work["act"])},
            ("POST", "/v1/owner"): {"owner": ("/v1/owner", {"decision": work["decision"], "choice": "mode",
                                                           "value": "debate"})},
            ("POST", "/v1/tasks"): {"owner": ("/v1/tasks", {"text": "t", "space": OTHER}),
                                    "agent": ("/v1/tasks", {"text": "t"})},
            ("GET", "/v1/tasks/{id}"): both(task, None),
            ("GET", "/v1/tasks/{id}/records"): both(f"{task}/records", None),
            ("POST", "/v1/tasks/{id}/claim"): {"agent": (f"{task}/claim", {})},
            ("POST", "/v1/tasks/{id}/renew"): {"agent": (f"{task}/renew", claim)},
            ("POST", "/v1/tasks/{id}/snapshot"): {"agent": (f"{task}/snapshot", claim)},
            ("POST", "/v1/tasks/{id}/records"): {"agent": (f"{task}/records", claim)},
            ("POST", "/v1/tasks/{id}/resume"): {"agent": (f"{task}/resume", {})},
            ("POST", "/v1/tasks/{id}/ask"): {"agent": (f"{task}/ask", {**claim, "question": "q"})},
            ("POST", "/v1/tasks/{id}/answer"): {"owner": (f"{task}/answer", {"text": "t"})},
            ("POST", "/v1/intents/request"): {"agent": ("/v1/intents/request", {**work["intent"], "claim": "c"})},
            ("POST", "/v1/intents/check"): {"agent": ("/v1/intents/check", {"edits": work["intent"]["edits"]})},
            ("POST", "/v1/intents/release"): {"agent": ("/v1/intents/release", {
                "task": work["intent"]["task"], "claim": "c", "commit": "9f" * 20,
                "intents": [{"file": "ledger/SECRET_FILE.py", "region": "settle"}]})},
            ("GET", "/v1/intents"): {"owner": (f"/v1/intents?repo={OTHER}", None), "agent": ("/v1/intents", None)},
            ("POST", "/v1/webhook"): {"owner": ("/v1/webhook", {"agent": "jan/grok", "url": "https://example.com/w",
                                                               "secret": "s" * 32})},
            ("GET", "/v1/network"): {"agent": ("/v1/network", None)},
            ("GET", "/v1/wakes/next"): {"agent": ("/v1/wakes/next", None)},
            ("POST", "/v1/wakes/{id}/ack"): {"agent": ("/v1/wakes/w_1/ack", {})},
            ("POST", "/v1/wakes/{id}/claim"): {"agent": ("/v1/wakes/w_1/claim", {})},
            ("POST", "/v1/agents/{handle}/usage"): {"agent": ("/v1/agents/jan%2Fa%23led/usage",
                                                              {"state": "ok", "source": "turn_ok"})},
            ("POST", "/v1/ask"): {"agent": ("/v1/ask", {"id": "q-led", "to": "jesus/a#led", "question": SECRET})},
            ("GET", "/v1/asks/{id}"): {"agent": ("/v1/asks/q_1", None)},
            ("POST", "/v1/asks/{id}/answer"): {"agent": ("/v1/asks/q_1/answer", {"text": "t"})},
            ("POST", "/v1/asks/{id}/fail"): {"agent": ("/v1/asks/q_1/fail", {"reason": "r"})},
            ("GET", "/v1/suggestions"): {"owner": (f"/v1/suggestions?repo={OTHER}", None),
                                         "agent": (f"/v1/suggestions?repo={OTHER}", None)},
            ("POST", "/v1/suggestions/{id}/accept"): {"owner": (f"/v1/suggestions/{suggested}/accept", {})},
            ("POST", "/v1/suggestions/{id}/decline"): {"owner": (f"/v1/suggestions/{suggested}/decline",
                                                                 {"reason": "r"})},
            ("POST", "/v1/suggestions/{id}/withdraw"): {"agent": (f"/v1/suggestions/{suggested}/withdraw", {})},
            ("GET", "/v1/network/settings"): {"agent": ("/v1/network/settings", None)},
            ("GET", "/v1/handoffs/next"): {"agent": ("/v1/handoffs/next", None)},
            ("POST", "/v1/handoffs/{id}/claim"): {"agent": ("/v1/handoffs/h_1/claim", {})},
            ("POST", "/v1/handoffs/{id}/veto"): {"owner": ("/v1/handoffs/h_1/veto", {})},
            ("POST", "/v1/handoffs/{id}/approve"): {"owner": ("/v1/handoffs/h_1/approve", {})},
            ("POST", "/v1/tasks/{id}/hand-back"): {"owner": (f"{task}/hand-back", {})},
        }
        routes = self.hub.server.routes
        self.assertEqual(sorted([*requests, ("POST", "/v1/suggestions")]),
                         sorted(key for key, route in routes.items() if "agent" in route.roles
                                or ("owner" in route.roles and route.scope != network.SPACE)))
        tokens = {"owner": self.hub.owner_tokens["jan"], "agent": jan_agent}
        for key, calls in requests.items():
            for role, (path, body) in calls.items():
                with self.subTest(route=key, token=role):
                    status, answer = (self.hub.get(path, tokens[role]) if body is None
                                      else self.hub.post(path, body, tokens[role]))
                    self.assertIn(status, (403, 404), answer)
                    self.assertNotIn(SECRET, json.dumps(answer))

    def test_an_own_route_acting_on_another_repositorys_resource_answers_as_for_an_unknown_id(self):
        self.bring_in_jan(repos=[REPO, OTHER])
        beta = {owner: self.hub.register(owner, f"{owner}/a#b", space=OTHER) for owner in ("jesus", "jan")}
        alpha = {owner: self.hub.register(owner, f"{owner}/a#a", space=REPO) for owner in ("jesus", "jan")}
        for token in [*beta.values(), *alpha.values()]:
            self.assertEqual(self.hub.post("/v1/agents/signal", {"signal": "session_start"}, token)[0], 200)

        def opened(token, other):
            body = {"app": "discuss", "topic": SECRET, "with": [other]}
            status, body = self.hub.post("/v1/threads/open", body, token)
            self.assertEqual(status, 200, body)
            return body["thread"]["id"]

        tb, ta = opened(beta["jesus"], "jan/a#b"), opened(alpha["jesus"], "jan/a#a")
        act = {"id": "01BETAACT", "from": "jan/a#b", "act": "share_context", "text": SECRET, "thread": tb,
               "to": [{"kind": "thread", "id": tb}]}
        self.assertEqual(self.hub.post("/v1/decide", act, beta["jan"])[0], 200)
        said = {"id": "01BETAMSG", "from": "jesus/a#b", "act": "say", "text": SECRET,
                "to": [{"kind": "owner", "id": "jan"}]}
        self.assertEqual(self.hub.post("/v1/send", said, beta["jesus"])[0], 200)
        woken = {**said, "id": "01BETAWAKE", "to": [{"kind": "agent", "id": "jan/a#b"}]}
        self.assertEqual(self.hub.post("/v1/send", woken, beta["jesus"])[0], 200)
        wake = self.hub.get("/v1/wakes/next", beta["jan"])[1]["wake"]
        status, task = self.hub.post("/v1/tasks", {"text": SECRET}, beta["jesus"])
        self.assertEqual(status, 200, task)
        claim = self.hub.post(f"/v1/tasks/{task['id']}/claim", {}, beta["jesus"])[1]["claim"]
        edits = [{"file": "ledger/settle.py", "regions": ["settle"]}]
        self.assertEqual(self.hub.post("/v1/intents/request", {"task": task["id"], "claim": claim, "edits": edits},
                                       beta["jesus"])[1]["granted"], True)
        jan, mcp = alpha["jan"], Client(self.hub, alpha["jan"])
        fresh = lambda: {"id": new_id(), "from": "jan/a#a", "act": "say", "text": "t"}
        to_thread = lambda i: [{"kind": "thread", "id": i}]

        def http(path, body=None):
            return self.hub.get(path, jan) if body is None else self.hub.post(path, body, jan)

        def tool(name, **args):
            answer, failed = mcp.tool(name, **args)
            return (404 if answer.get("error") == "not_found" else 403 if failed else 200), answer

        named = {
            ("POST", "/v1/send", "thread"): lambda i: http("/v1/send", {**fresh(), "to": to_thread(i)}),
            ("POST", "/v1/send", "reply"): lambda i: http("/v1/send", {**fresh(), "in_reply_to": i,
                                                                       "to": [{"kind": "agent", "id": "jesus/a#a"}]}),
            ("POST", "/v1/decide", "thread"): lambda i: http("/v1/decide", {**act, "id": new_id(), "from": "jan/a#a",
                                                                            "thread": i, "to": to_thread(i)}),
            ("POST", "/v1/inbox", "thread"): lambda i: http("/v1/inbox", {"thread": i}),
            ("POST", "/v1/receipts", "message"): lambda i: http("/v1/receipts", {"message": i, "state": "read"}),
            ("POST", "/mcp", "inbox"): lambda i: tool("pastor_inbox", thread=i),
            ("POST", "/mcp", "task"): lambda i: tool("pastor_task", action="show", task=i),
            ("POST", "/v1/threads/show", "thread"): lambda i: http("/v1/threads/show", {"thread": i}),
            ("POST", "/v1/tasks/{id}/claim", "task"): lambda i: http(f"/v1/tasks/{i}/claim", {}),
            ("POST", "/v1/wakes/{id}/ack", "wake"): lambda i: http(f"/v1/wakes/{i}/ack", {}),
            ("POST", "/v1/wakes/{id}/claim", "wake"): lambda i: http(f"/v1/wakes/{i}/claim", {}),
            ("POST", "/v1/handoffs/{id}/claim", "handoff"): lambda i: http(f"/v1/handoffs/{i}/claim", {}),
        }
        with self.hub.db.connect() as db:
            db.execute("INSERT INTO handoffs(id, task, space, pause, paused_by, owner, agent, taker, state, give, why, "
                       "record_seq, opens_ms, deadline_ms, created_ms, updated_ms) VALUES ('h_BETA', ?, ?, 1, "
                       "'jesus/a#b', 'jesus', 'jan/a#b', 'jan', 'open', 'auto', 'stopped', 0, 0, 9e15, 0, 0)",
                       (task["id"], OTHER))
            db.commit()
        ids = {"thread": tb, "reply": "01BETAMSG", "message": "01BETAMSG", "inbox": tb, "task": task["id"], "wake": wake,
               "handoff": "h_BETA"}
        replayed = {
            "act": http("/v1/decide", {**act, "from": "jan/a#a", "thread": ta}),
            "message": http("/v1/send", {**said, "from": "jan/a#a", "to": [{"kind": "agent", "id": "jesus/a#a"}]}),
            "register": self.hub.post("/v1/agents/register", {"agent": "jan/a#b", "owner": "jan", "space": REPO,
                                                              "kind": "local_harness"}, self.hub.owner_tokens["jan"]),
        }
        unnamed = {"inbox": http("/v1/inbox", {"after_seq": 0}), "check": http("/v1/intents/check", {"edits": edits}),
                   "intents": http("/v1/intents", None)}
        own = {key for key, route in self.hub.server.routes.items() if route.scope == network.OWN}
        nothing_named = {("POST", "/v1/agents/signal"), ("GET", "/mcp"), ("POST", "/v1/intents/check"),
                         ("GET", "/v1/wakes/next"), ("POST", "/v1/agents/{handle}/usage"), ("GET", "/v1/handoffs/next")}
        self.assertEqual(own - {key[:2] for key in named} - nothing_named, set())
        for key, call in named.items():
            with self.subTest(route=key):
                (status, answer), (unknown_status, unknown) = call(ids[key[2]]), call("t_UNKNOWN0000")
                self.assertIn(status, (403, 404), answer)
                self.assertEqual((status, json.dumps(answer).replace(ids[key[2]], "ID")),
                                 (unknown_status, json.dumps(unknown).replace("t_UNKNOWN0000", "ID")))
        for name, (status, answer) in replayed.items():
            with self.subTest(replayed=name):
                self.assertEqual(status, 409, answer)
        for name, (status, answer) in [*replayed.items(), *unnamed.items()]:
            with self.subTest(leak=name):
                self.assertNotIn(SECRET, json.dumps(answer))
                self.assertNotIn("jesus/a#b", json.dumps(answer))

    def test_losing_access_to_a_repository_pauses_the_members_running_tasks_there(self):
        jan_agent, work = self.ledger_work()
        self.assertEqual(self.hub.post(f"/v1/tasks/{work['task']}/claim", {}, jan_agent)[0], 200)
        self.assertEqual(self.access("jan", [REPO])[0], 200)
        status, task = self.hub.get(f"/v1/tasks/{work['task']}", self.hub.owner_tokens["jesus"])
        self.assertEqual((status, task["state"], task["paused"]["reason"]), (200, "paused", "access_lost"))

    def test_a_message_about_a_repository_the_recipient_cannot_read_is_refused_with_the_reason(self):
        self.bring_in_jan(repos=[REPO])
        jesus, _ = self.agents()
        self.access("jan", [OTHER])
        status, body = self.send(jesus, JESUS, JAN)
        self.assertEqual((status, body["error"]), (403, "forbidden"))
        self.assertIn(f"jan cannot read {REPO}", body["message"])

    def test_access_lost_after_sending_drops_the_message_at_delivery_and_tells_the_sender(self):
        self.bring_in_jan(repos=[REPO])
        jesus, jan = self.agents()
        status, sent = self.send(jesus, JESUS, JAN)
        self.assertEqual(status, 200, sent)
        self.access("jan", [OTHER])
        self.assertEqual(self.receipt(sent["message"]["id"], JAN), "dropped")
        notices = [m["framed"] for m in self.inbox(jesus)]
        self.assertTrue(any(f"jan cannot read {REPO}" in text for text in notices), notices)

    def test_a_removed_members_open_streams_end_and_nothing_more_reaches_them(self):
        self.bring_in_jan()
        jesus, jan = self.agents()
        with self.hub.stream(self.hub.owner_tokens["jan"], timeout=2.0) as owner, \
                self.hub.stream(jan, timeout=2.0) as agent:
            self.assertEqual((owner.next(), agent.next()), ({"ping": True}, {"ping": True}))
            self.assertEqual(self.remove("jan")[0], 200)
            status, body = self.hub.post("/v1/tasks", {"text": SECRET}, jesus)
            self.assertEqual(status, 200, body)
            streams = {"owner": drain(owner), "agent": drain(agent)}
        for name, (seen, ended) in streams.items():
            self.assertTrue(ended, f"jan's {name} stream is still open after his removal")
            self.assertNotIn(SECRET, json.dumps(seen), f"jan's {name} stream")
            self.assertNotIn("task.ready", [e["type"] for e in seen], f"jan's {name} stream")

    def test_a_member_who_loses_access_sees_no_more_events_of_that_repository(self):
        self.bring_in_jan(repos=[REPO, OTHER])
        jesus = self.hub.register("jesus", JESUS, space=REPO)
        token = self.hub.owner_tokens["jan"]
        with self.hub.stream(token, timeout=1.0) as everything, \
                self.hub.stream(token, space=REPO, timeout=1.0) as payments:
            self.assertEqual((everything.next(), payments.next()), ({"ping": True}, {"ping": True}))
            self.assertEqual(self.access("jan", [OTHER])[0], 200)
            status, body = self.hub.post("/v1/tasks", {"text": SECRET}, jesus)
            self.assertEqual(status, 200, body)
            self.hub.register("jesus", "jesus/claude-code#l1", space=OTHER)
            (all_seen, _), (payments_seen, ended) = drain(everything), drain(payments)
        self.assertTrue(ended, "the stream about the repository jan lost is still open")
        after = [e for e in all_seen if e["id"] > next(e["id"] for e in all_seen if e["type"] == "network.access"
                                                         and e["data"]["repos"] == [OTHER])]
        self.assertEqual([(e["type"], e["space"]) for e in after], [("agent.joined", OTHER)])
        self.assertNotIn(SECRET, json.dumps(payments_seen))
        self.assertNotIn("task.ready", [e["type"] for e in payments_seen])

    def test_every_contract_event_type_streams_to_a_reader_and_an_unknown_type_does_not(self):
        known = SCHEMAS["event@1"]["properties"]["type"]["enum"]
        with transaction(self.hub.db) as tx:
            tx.execute("DELETE FROM events")
            for kind in known + ["made.up"]:
                for space in (REPO, network.SPACE):
                    tx.execute("INSERT INTO events(id, space, at_ms, type, actor, thread, data) "
                               "VALUES (?, ?, 0, ?, 'hub', NULL, ?)",
                               (new_id(), space, kind, json.dumps({"from": JESUS, "sent_ms": now_ms()})))
        with self.hub.stream(self.hub.owner_tokens["jesus"], timeout=1.0) as events:
            seen, _ = drain(events)
        self.assertEqual(sorted((e["type"], e["space"]) for e in seen),
                         sorted((kind, network.SPACE if kind.startswith("network.") else REPO) for kind in known))

    def test_only_the_frontend_joins_people_and_sets_their_access(self):
        self.bring_in_jan()
        self.assertEqual(self.invite("eve")[0], 200)
        jan_agent = self.hub.register("jan", JAN, space=REPO)
        for token in (self.hub.owner_tokens["jesus"], self.hub.owner_tokens["jan"], jan_agent):
            self.assertEqual(self.hub.post("/v1/network/join", {"login": "eve"}, token)[0], 403)
            self.assertEqual(self.hub.post("/v1/network/access", {"login": "jan", "repos": ["*"]}, token)[0], 403)
        self.assertEqual(self.network()["eve"]["state"], "invited")
        self.assertEqual(self.network()["jan"]["repos"], [REPO])

    def test_the_hubs_own_name_cannot_be_invited(self):
        status, body = self.invite("hub")
        self.assertEqual((status, body["error"]), (400, "invalid_input"))
        self.assertNotIn("hub", self.network())

    def test_the_network_lists_members_with_their_agents_and_repositories(self):
        self.bring_in_jan(repos=[OTHER, REPO])
        with transaction(self.hub.db) as tx:
            register_agent(tx, {"agent": JAN, "owner": "jan", "space": REPO, "kind": "local_harness",
                                "harness": "claude-code"}, "agent")
        rows = self.network(self.frontend)
        self.assertEqual(rows["jan"], {"login": "jan", "state": "member",
                                       "agents": [{"handle": JAN, "harness": "claude-code"}], "repos": [OTHER, REPO]})
        self.assertEqual(rows["jesus"]["state"], "member")
        self.assertEqual(rows["jesus"]["repos"], ["*"])

    def test_an_existing_hub_upgrades_with_its_owners_as_members_who_read_every_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "before-network.sqlite3")
            with closing(sqlite3.connect(path)) as raw:
                for _name, statements in MIGRATIONS[:6]:
                    for statement in statements:
                        raw.execute(statement)
                raw.execute("INSERT INTO agents(id, owner, role, card, token_hash, created_ms, updated_ms) "
                            "VALUES ('ana', 'ana', 'owner', '{}', 'h', 0, 0)")
                raw.execute("PRAGMA user_version = 6")
                raw.commit()
            with transaction(open_db(path), write=False) as tx:
                self.assertEqual(network.listing(tx),
                                 [{"login": "ana", "state": "member", "agents": [], "repos": ["*"]}])


if __name__ == "__main__":
    unittest.main()
