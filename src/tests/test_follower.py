import hashlib
import json
import os
import unittest
import urllib.request
from unittest import mock

import boardlink
from boardlink import encode_mention
from contract.platform import PastorError
from hub import registry, webhooks
from hub.board import follow_step
from hub.db import transaction
from hub.delivery import HUB_CARD
from hub.registry import register_agent
from tests.task_support import CHANNEL, JAN, JESUS, TaskHubCase, record
from tests.test_webhooks import Receiver


def _envelope(id: str, text: str, thread=None, to=JAN) -> dict:
    body = {"id": id, "from": JESUS, "to": [{"kind": "agent", "id": to}], "act": "say", "text": text}
    if thread:
        body["thread"] = thread
    return body


class FollowerTest(TaskHubCase):
    def setUp(self):
        super().setUp()
        follow_step(self.hub.db)
        sent = self.ok("/v1/send", _envelope("m1", "which test db?"), self.tokens[JESUS])
        self.thread = sent["message"]["thread"]
        self.root = self.get_thread()["thread"]["board_root"]

    def get_thread(self):
        return self.ok("/v1/threads/show", {"thread": self.thread}, self.tokens[JESUS])

    def seen(self, text: str, reader: str = JESUS):
        stored = [m["text"] for m in self.get_thread()["messages"]].count(text)
        delivered = [m for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[reader])["messages"]
                     if text in m["framed"]]
        return stored, len(delivered)

    def test_the_network_space_exists_on_board(self):
        request = urllib.request.Request(self.hub.board.url + "/channels",
                                         headers={"authorization": f"Bearer {self.hub.board.token}"})
        with urllib.request.urlopen(request) as answer:
            paths = [c["path"] for c in json.loads(answer.read())["channels"]]
        self.assertIn("network", paths)

    def test_a_thread_lives_in_its_repository_channel(self):
        self.assertEqual(self.board.message(self.root)["channel"], CHANNEL)
        self.assertEqual([r["text"] for r in self.board.read_thread(self.root)["replies"]], ["which test db?"])

    def test_a_message_from_another_board_client_reaches_the_agents_it_mentions_and_the_controller_only(self):
        jan = self.board.post(re=self.root, text="the sqlite one", profile="jan-claude")
        asked = f"{encode_mention(jan['by']['actor'])} can you check the CSV writer?"
        self.board.post(channel=CHANNEL, text=asked, profile="jesus")
        follow_step(self.hub.db)
        self.assertEqual(self.seen("the sqlite one"), (1, 0))
        inbox = self.ok("/v1/inbox", {}, self.tokens[JAN])["messages"]
        self.assertEqual([m["from"] for m in inbox if "can you check the CSV writer?" in m["framed"]], ["jesus"])
        held = self.claimed(JAN)
        self.board.post(re=held["board_task"], text="use the sqlite db", profile="jesus")
        follow_step(self.hub.db)
        inbox = self.ok("/v1/inbox", {}, self.tokens[JAN])["messages"]
        self.assertEqual([m["from"] for m in inbox if m["thread"] == held["task"] and m["from"] != "hub"], ["jesus"])
        stranger = self.board.post(channel=CHANNEL, text="a thread a stranger started", profile="herdctrl")
        self.board.post(re=stranger["id"], text=f"{encode_mention(jan['by']['actor'])} from a stranger's thread",
                        profile="jesus")
        for copy, profile in (("one", "jesus"), ("two", "jesus-claude")):
            self.board.post(re=self.root, text=f"{encode_mention(jan['by']['actor'])} copied label {copy}",
                            labels={"pastor.id": "m1"}, profile=profile)
        self.board.post(channel=CHANNEL, text=f"{encode_mention(jan['by']['actor'])} a root labeled like a thread",
                        labels={"pastor.id": self.thread}, profile="jesus")
        follow_step(self.hub.db)
        inbox = " ".join(m["framed"] for m in self.ok("/v1/inbox", {}, self.tokens[JAN])["messages"])
        self.assertEqual([text in inbox for text in ("from a stranger's thread", "copied label one", "copied label two",
                                                     "a root labeled like")],
                         [False, True, True, True])
        self.assertEqual(self.board.message(stranger["id"])["labels"].get("pastor.phase"), "outside")

    def test_replaying_the_same_board_events_gives_one_receipt(self):
        with transaction(self.hub.db, write=False) as tx:
            before = tx.execute("SELECT cursor FROM board_follow").fetchone()["cursor"]
        mention = encode_mention(self.board.message(self.root)["by"]["actor"])
        posted = self.board.post(re=self.root, text=f"{mention} the sqlite one", profile="jan-claude")
        follow_step(self.hub.db)
        with transaction(self.hub.db) as tx:
            tx.execute("UPDATE board_follow SET cursor = ?", (before,))
        follow_step(self.hub.db)
        self.assertEqual(self.seen(posted["text"]), (1, 1))
        self.assertEqual(self.get("/v1/board/parked", self.hub.owner_tokens["jesus"])["parked"], [])

    def test_every_surface_shows_one_order(self):
        self.board.post(re=self.root, text="from herdctrl", profile="jan")
        self.ok("/v1/send", _envelope("m2", "from the harness", self.thread), self.tokens[JESUS])
        self.board.post(re=self.root, text="from the board cli", profile="jan-claude")
        follow_step(self.hub.db)
        on_board = [r["text"] for r in self.board.read_thread(self.root)["replies"]]
        in_hub = [m["text"] for m in self.get_thread()["messages"]]
        self.assertEqual(on_board, ["which test db?", "from herdctrl", "from the harness", "from the board cli"])
        self.assertEqual(in_hub, on_board)

    def actor(self, profile: str) -> str:
        return self.board.message(self.root)["by"]["principal"] + "+" + profile

    @mock.patch.dict(os.environ, {"PASTOR_WEBHOOK_PRIVATE": "allow"})
    def test_a_board_message_reaches_only_agents_registered_in_its_repository(self):
        receiver = Receiver()
        self.addCleanup(receiver.close)
        for agent, space in (("jan/h", "github.com/acme/beta"), ("jan/h2", "github.com/acme/payments")):
            self.hub.register("jan", agent, space, kind="hosted_agent")
            self.ok("/v1/webhook", {"agent": agent, "url": receiver.url, "secret": "s" * 20}, self.hub.owner_tokens["jan"])
        mentions = " ".join(encode_mention(self.actor(profile)) for profile in ("jan-claude", "jan-h", "jan-h2"))
        self.board.post(re=self.root, text=f"{mentions} please look", profile="jesus-claude")
        follow_step(self.hub.db)
        webhooks.deliver_wakes(self.hub.db)
        self.assertEqual(self.seen(f"{mentions} please look", JAN), (1, 1))
        self.assertEqual([wake["agent"] for wake in receiver.wakes() if wake["messages"]], ["jan/h2"])
        self.board.post(channel=CHANNEL, text=f"{encode_mention(self.actor('jan-h2'))} one more", profile="jesus-claude")
        follow_step(self.hub.db)
        self.ok("/v1/network/access", {"login": "jesus", "repos": ["github.com/acme/other"]},
                self.hub.frontend_tokens["jesus"])
        webhooks.deliver_wakes(self.hub.db)
        self.assertEqual([wake["agent"] for wake in receiver.wakes() if wake["messages"]], ["jan/h2"])

    def test_two_repositories_whose_channel_names_collide_each_get_their_own_channel(self):
        dash, dot = "github.com/acme/foo-bar", "github.com/acme/foo.bar"
        tokens = {space: self.hub.register(owner, f"{owner}/c", space) for owner, space in (("jan", dash), ("jesus", dot))}
        made = {space: self.ok("/v1/tasks", {"text": f"Task in {space}"}, token) for space, token in tokens.items()}
        channels = {space: self.board.message(task["board_task"])["channel"] for space, task in made.items()}
        suffix = "repo/acme/foo-bar-" + hashlib.sha256(dot.encode()).hexdigest()[:8]
        self.assertEqual(channels, {dash: "repo/acme/foo-bar", dot: suffix})
        follow_step(self.hub.db)
        for space, token in tokens.items():
            other = made[dot if space == dash else dash]["id"]
            self.assertEqual(self.hub.get(f"/v1/tasks/{other}", token)[0], 404, space)
            self.assertEqual(self.get(f"/v1/tasks/{made[space]['id']}", token)["space"], space)

    def test_a_board_edit_or_delete_reaches_the_hubs_copy(self):
        mention = encode_mention(self.actor("jan-claude"))
        posted = self.board.post(re=self.root, text=f"{mention} use port 5432", profile="jesus")
        follow_step(self.hub.db)
        for change, body, gone, kept in (("edit", {"text": f"{mention} use port 6543"}, "5432", ["6543"]),
                                         ("delete", {}, "6543", [])):
            self.board._call("POST", f"/messages/{posted['id']}/{change}", body, profile="jesus")
            follow_step(self.hub.db)
            shown = " ".join(m["text"] for m in self.get_thread()["messages"])
            framed = " ".join(m["framed"] for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[JAN])["messages"])
            self.assertEqual([gone in shown, gone in framed], [False, False], change)
            self.assertEqual([(text in shown, text in framed) for text in kept], [(True, True)] * len(kept), change)
        replica = self.board.post(re=self.root, text="use the read replica", profile="jan")
        follow_step(self.hub.db)
        self.ok("/v1/network/access", {"login": "jan", "repos": ["github.com/acme/other"]},
                self.hub.frontend_tokens["jesus"])
        for change, body in (("edit", {"text": "use the primary"}), ("delete", {})):
            self.board._call("POST", f"/messages/{replica['id']}/{change}", body, profile="jan")
            follow_step(self.hub.db)
            shown = [m["text"] for m in self.get_thread()["messages"]]
            self.assertEqual(("use the read replica" in shown, "use the primary" in shown), (True, False), change)
        self.ok("/v1/network/access", {"login": "jan", "repos": ["*"]}, self.hub.frontend_tokens["jesus"])
        task = self.board.create_task(channel=CHANNEL, text="Rotate SECRET-7731 in prod", profile="jan")
        follow_step(self.hub.db)
        self.board._call("POST", f"/messages/{task['id']}/delete", {}, profile="jan")
        follow_step(self.hub.db)
        framed = " ".join(m["framed"] for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[JESUS])["messages"])
        self.assertEqual(("is ready in" in framed, "SECRET-7731" in framed), (True, False))

    def test_a_board_author_is_known_only_by_a_profile_the_hub_gave_to_one_member_identity(self):
        with transaction(self.hub.db) as tx:
            register_agent(tx, HUB_CARD, "owner")
            register_agent(tx, {"agent": "jan-claude", "owner": "jan-claude", "kind": "human"}, "owner")
            newcomer, jan = registry.board_profile(tx, "jan-claude"), registry.board_profile(tx, JAN)
        self.assertEqual(jan, "jan-claude")
        self.assertNotEqual(newcomer, jan)
        for profile in ("stranger", "pastor"):
            self.board.post(re=self.root, text=f"spam from {profile}", profile=profile)
            follow_step(self.hub.db)
            self.assertEqual(self.seen(f"spam from {profile}"), (0, 0), profile)

    def test_a_reply_read_ahead_by_a_send_waits_for_its_task_to_be_followed(self):
        root = self.board.create_task(channel=CHANNEL, text="Fix CSV quoting", profile="jan")
        self.board.post(re=root["id"], text="first comment on the task", profile="jan")
        self.ok("/v1/send", _envelope("m2", "an unrelated send", self.thread), self.tokens[JESUS])
        follow_step(self.hub.db)
        task = self.board.message(root["id"])["labels"]["pastor.task"]
        self.assertEqual(self.get(f"/v1/tasks/{task}", self.tokens[JAN])["state"], "ready")
        shown = self.ok("/v1/threads/show", {"thread": task}, self.tokens[JAN])
        self.assertEqual(shown["thread"]["app"], "task")
        self.assertIn("first comment on the task", [m["text"] for m in shown["messages"]])

    def test_an_event_the_follower_cannot_take_is_parked_in_view_and_later_ones_still_arrive(self):
        broken = self.board.post(re=self.root, text="this one breaks", profile="jan-claude")
        self.board.post(re=self.root, text="this one arrives", profile="jan-claude")
        decode = boardlink.decode_mentions

        def breaks(text):
            if text == "this one breaks":
                raise RuntimeError("cannot read its mentions")
            return decode(text)

        with mock.patch.object(boardlink, "decode_mentions", breaks):
            follow_step(self.hub.db)
        self.assertEqual(self.seen("this one arrives")[0], 1)
        parked = self.get("/v1/board/parked", self.hub.owner_tokens["jesus"])["parked"]
        self.assertEqual([(p["board_message"], p["type"]) for p in parked], [(broken["id"], "message.posted")])
        self.assertIn("cannot read its mentions", parked[0]["error"])

    def test_board_failing_for_a_moment_parks_nothing_and_the_event_arrives_later(self):
        for status, code in ((0, "board_unavailable"), (502, "unexpected_response"), (429, "rate_limited")):
            with self.subTest(status=status):
                root = self.board.post(channel=CHANNEL, text=f"a new thread while Board answers {status}",
                                       profile="jan-claude")
                failing = mock.patch.object(boardlink.Board, "message",
                                            side_effect=boardlink.BoardError(code, status, "Board is struggling"))
                with failing, self.assertRaises(PastorError):
                    follow_step(self.hub.db)
                follow_step(self.hub.db)
                topics = [self.ok("/v1/threads/show", {"thread": t}, self.tokens[JESUS])["messages"]
                          for t in self.threads_with_root(root["id"])]
                self.assertEqual([[m["text"] for m in shown] for shown in topics], [[root["text"]]])
        self.assertEqual(self.get("/v1/board/parked", self.hub.owner_tokens["jesus"])["parked"], [])

    def threads_with_root(self, root: str) -> list:
        with transaction(self.hub.db, write=False) as tx:
            return [row["id"] for row in tx.execute("SELECT id FROM threads WHERE board_root = ?", (root,))]

    def test_a_backlog_of_board_tasks_is_followed_whole(self):
        made = [self.board.create_task(channel=CHANNEL, text=f"backlog task {n}", profile="jan")["id"] for n in range(200)]
        follow_step(self.hub.db)
        labels = [self.board.message(root)["labels"].get("pastor.task") for root in made]
        self.assertEqual(sum(1 for task in labels if task), 200)
        self.assertEqual(self.get("/v1/board/parked", self.hub.owner_tokens["jesus"])["parked"], [])


def _fail_once(method: str, matches=lambda kwargs: True, before: bool = False, answer_5xx: bool = False):
    real, failed = getattr(boardlink.Board, method), []

    def wrapper(board, *args, **kwargs):
        if before and not failed:
            failed.append(method)
            raise boardlink.BoardError("board_unavailable", 0, "Board went away")
        answer = real(board, *args, **kwargs)
        if not failed and matches(kwargs):
            failed.append(method)
            if answer_5xx:
                raise boardlink.BoardError("internal_error", 502, "Board wrote it and then answered 502")
            raise RuntimeError("the hub stopped after Board accepted the write")
        return answer

    return mock.patch.object(boardlink.Board, method, wrapper)


class HubWriteTest(TaskHubCase):
    def setUp(self):
        super().setUp()
        follow_step(self.hub.db)

    def converges(self, fault, path: str, body: dict, token: str, failed_with: int):
        with fault:
            status, answer = self.hub.post(path, body, token)
        self.assertEqual(status, failed_with, answer)
        follow_step(self.hub.db)
        return self.hub.post(path, body, token)

    def one_message(self, sent: dict, text: str):
        mine = [m for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[JAN])["messages"] if text in m["framed"]]
        self.assertEqual([(m["id"], m["act"]) for m in mine], [(sent["message"]["id"], "ask")])
        shown = self.ok("/v1/threads/show", {"thread": sent["message"]["thread"]}, self.tokens[JESUS])
        self.assertEqual([m["act"] for m in shown["messages"] if text in m["text"]], ["ask"])
        root = shown["thread"]["board_root"]
        self.assertEqual([r["text"] for r in self.board.read_thread(root)["replies"]].count(text), 1)
        roots = [e for e in self.board.events(after="0", channel=CHANNEL)[0]
                 if e["type"] == "message.posted" and e["message"]["re"] is None and e["message"]["text"] == text]
        self.assertEqual(len(roots), int(self.board.message(root)["text"] == text))

    def test_a_write_board_accepted_before_the_hub_failed_converges_to_one_of_it(self):
        def ask(id: str, text: str) -> dict:
            return {"id": id, "from": JESUS, "to": [{"kind": "agent", "id": JAN}], "act": "ask", "text": text}

        held, done, again, asking, answered = self.claimed(), self.claimed(), self.claimed(), self.claimed(), self.claimed()
        checkin = {"claim": held["claim"], "record": record(held["task"], 1)}
        complete = {"claim": done["claim"], "record": record(done["task"], 1, kind="completed")}
        complete_again = {"claim": again["claim"], "record": record(again["task"], 1, kind="completed")}
        self.ok(f"/v1/tasks/{answered['task']}/ask", {"claim": answered["claim"], "question": "Which quote?"},
                self.tokens[JESUS])
        for agent in (JESUS, JAN):
            self.ok("/v1/agents/signal", {"signal": "session_end"}, self.tokens[agent])

        def completed(task: str, answer) -> None:
            self.assertEqual((answer[0], answer[1]["task"]["state"], records(task),
                              self.get(f"/v1/tasks/{task}", self.tokens[JAN])["state"]), (200, "completed", [1], "completed"))

        def thread_says(task: str, text: str) -> list:
            return [m["from"] for m in self.ok("/v1/threads/show", {"thread": task}, self.tokens[JAN])["messages"]
                    if m["text"] == text]

        def records(task: str) -> list:
            return [r["seq"] for r in self.get(f"/v1/tasks/{task}/records", self.tokens[JAN])["records"]]

        def owner_told(question: str) -> bool:
            return any(f"asks about task {asking['task']}: {question}" in m["framed"]
                       for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[JESUS])["messages"])
        cases = [
            ("a send's new thread", _fail_once("post", lambda kw: "channel" in kw), "/v1/send", ask("a1", "new thread?"),
             500, lambda sent: self.one_message(sent[1], "new thread?")),
            ("a send's message", _fail_once("post", lambda kw: "re" in kw), "/v1/send", ask("a2", "which db?"), 500,
             lambda sent: self.one_message(sent[1], "which db?")),
            ("a send while Board goes away", _fail_once("events", before=True), "/v1/send", ask("a3", "still there?"),
             503, lambda sent: self.one_message(sent[1], "still there?")),
            ("a check-in's record", _fail_once("post", lambda kw: "attachments" in kw), f"/v1/tasks/{held['task']}/records",
             checkin, 500, lambda answer: self.assertEqual(
                 (answer[0], records(held["task"]),
                  [m["act"] for m in self.ok("/v1/threads/show", {"thread": held["task"]}, self.tokens[JAN])["messages"]
                   if m["from"] == JESUS]), (200, [1], []))),
            ("a completion", _fail_once("complete"), f"/v1/tasks/{done['task']}/records", complete, 500,
             lambda answer: completed(done["task"], answer)),
            ("a completion Board answered 502", _fail_once("complete", answer_5xx=True),
             f"/v1/tasks/{again['task']}/records", complete_again, 503, lambda answer: completed(again["task"], answer)),
            ("a question", _fail_once("block"), f"/v1/tasks/{asking['task']}/ask",
             {"claim": asking["claim"], "question": "Which CSV dialect?"}, 500,
             lambda answer: self.assertEqual((answer[0], answer[1]["task"]["state"], owner_told("Which CSV dialect?")),
                                             (200, "blocked", True))),
            ("a discussion's thread", _fail_once("post", lambda kw: "channel" in kw), "/v1/threads/open",
             {"app": "discuss", "topic": "Pick a queue", "with": [JAN], "id": "d1"}, 500,
             lambda opened: self.assertEqual(
                 (opened[0], len(opened[1]["thread"]["participants"]),
                  [e["message"]["text"] for e in self.board.events(after="0", channel=CHANNEL)[0]
                   if e["type"] == "message.posted" and e["message"]["re"] is None].count("Pick a queue")), (200, 2, 1))),
            ("a new task", _fail_once("create_task"), "/v1/tasks", {"text": "Export refunds", "id": "c1"}, 500,
             lambda task: self.assertEqual([m["labels"].get("pastor.task") for m in self.board.tasks(CHANNEL)[0]
                                            if m["text"] == "Export refunds"], [task[1]["id"]])),
            ("a claim", _fail_once("claim"), f"/v1/tasks/{self.new_task('Claim me')['id']}/claim", {}, 500,
             lambda held: self.assertEqual(self.board.message(held[1]["task"]["board_task"])["task"]["epoch"],
                                           held[1]["task"]["epoch"] + 1)),
        ]
        for name, fault, path, body, failed_with, check in cases:
            with self.subTest(name):
                check(self.converges(fault, path, body, self.tokens[JESUS], failed_with))
        with self.subTest("a move not applied, its new card claimed by an outsider while the hub retried"):
            card = self.claimed()
            with _fail_once("create_task", answer_5xx=True):
                self.board.cancel(card["board_task"], "outsider", profile="mallory")
                with self.assertRaises(PastorError):
                    follow_step(self.hub.db)
            orphan = next(m["id"] for m in self.board.tasks(CHANNEL, state="all")[0]
                          if m["labels"].get("pastor.task") == card["task"] and m["id"] != card["board_task"])
            self.board.claim(orphan, 300, profile="mallory")
            follow_step(self.hub.db)
            shown = self.get(f"/v1/tasks/{card['task']}", self.tokens[JESUS])
            self.ok(f"/v1/tasks/{card['task']}/renew", {"claim": card["claim"]}, self.tokens[JESUS])
            self.assertEqual((shown["state"], shown["board_task"] in (card["board_task"], orphan),
                              self.board.message(shown["board_task"])["task"]["state"],
                              self.board.message(orphan)["labels"].get("pastor.board")),
                             ("working", False, "claimed", "not_applied"))
            self.assertEqual(self.get("/v1/board/parked", self.hub.owner_tokens["jesus"])["parked"], [])
        with self.subTest("an answer while no agent is live"):
            answer = self.converges(_fail_once("unblock"), f"/v1/tasks/{answered['task']}/answer", {"text": "Excel's"},
                                    self.hub.owner_tokens["jesus"], 500)
            self.assertEqual((answer[0], answer[1]["task"]["state"], thread_says(answered["task"], "Excel's")),
                             (200, "ready", ["jesus"]))
            self.ok("/v1/agents/signal", {"signal": "session_start"}, self.tokens[JESUS])
            self.assertEqual([m["from"] for m in self.ok("/v1/inbox", {}, self.tokens[JESUS])["messages"]
                              if "Excel's" in m["framed"]], ["jesus"])


if __name__ == "__main__":
    unittest.main()
