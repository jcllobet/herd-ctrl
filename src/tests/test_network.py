import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing

from contract import SCHEMAS
from contract.platform import fake_clock, new_id, now_ms
from hub import network
from hub.db import MIGRATIONS, open_db, transaction
from hub.registry import register_agent
from tests.support import LiveHub

REPO = "github.com/acme/payments"
OTHER = "github.com/acme/ledger"
JESUS = "jesus/claude-code#a1"
JAN = "jan/claude-code#b1"
JAN_T3 = "jan/t3-code#b2"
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
        self.access("jan", [REPO])
        self.assertEqual(self.network(joined["token"])["jan"],
                         {"login": "jan", "state": "member", "agents": [], "repos": [REPO]})
        self.hub.register("jan", JAN, space=REPO)
        self.hub.register("jan", JAN_T3, space=REPO)
        self.assertEqual(self.network()["jan"]["agents"],
                         [{"handle": JAN, "harness": None}, {"handle": JAN_T3, "harness": None}])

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

    def test_an_agent_registers_only_in_a_repository_its_owner_can_read(self):
        self.bring_in_jan(repos=[REPO])
        status, body = self.hub.post("/v1/agents/register", {"agent": JAN, "owner": "jan", "space": OTHER,
                                                             "kind": "local_harness"}, self.hub.owner_tokens["jan"])
        self.assertEqual(status, 403)
        self.assertIn(f"jan cannot read {OTHER}", body["message"])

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
        self.assertEqual(self.inbox(jan), [])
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
            (all_seen, _), (payments_seen, _) = drain(everything), drain(payments)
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
