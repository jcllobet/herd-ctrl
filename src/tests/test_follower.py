import json
import unittest
import urllib.request
from unittest import mock

import boardlink
from boardlink import encode_mention
from contract.platform import PastorError
from hub import registry
from hub.board import follow_step
from hub.db import transaction
from hub.delivery import HUB_CARD
from hub.registry import register_agent
from tests.task_support import CHANNEL, JAN, JESUS, TaskHubCase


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
        self.board.post(re=self.root, text="the sqlite one", profile="jan-claude")
        follow_step(self.hub.db)
        self.assertEqual(self.seen("the sqlite one"), (1, 0))
        held = self.claimed(JAN)
        self.board.post(re=held["board_task"], text="use the sqlite db", profile="jesus")
        follow_step(self.hub.db)
        inbox = self.ok("/v1/inbox", {}, self.tokens[JAN])["messages"]
        self.assertEqual([(m["from"], m["thread"]) for m in inbox if m["from"] == "jesus"], [("jesus", held["task"])])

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

    def test_a_mention_on_board_reaches_the_named_agent(self):
        jan = self.board.post(channel=CHANNEL, text="hello", profile="jan-claude")
        follow_step(self.hub.db)
        actor = jan["by"]["actor"]
        handle = jan["author"]["handle"]
        posted = self.board.post(channel=CHANNEL, text=f"@{handle} can you check the CSV writer?", profile="jesus")
        follow_step(self.hub.db)
        self.assertIn(actor, posted["text"])
        inbox = self.ok("/v1/inbox", {}, self.tokens[JAN])["messages"]
        self.assertIn("can you check the CSV writer?", inbox[-1]["framed"])
        self.assertEqual(inbox[-1]["from"], "jesus")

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
        root = self.board.create_task(channel=CHANNEL, text="Fix CSV quoting", profile="herdctrl")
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

    def test_board_going_away_while_following_parks_nothing_and_the_event_arrives_later(self):
        self.board.post(re=self.root, text="sent during an outage", profile="jan-claude")

        def unreachable(text):
            raise PastorError("board_unavailable", "the Board server cannot be reached")

        with mock.patch.object(boardlink, "decode_mentions", unreachable), self.assertRaises(PastorError):
            follow_step(self.hub.db)
        follow_step(self.hub.db)
        self.assertEqual(self.seen("sent during an outage")[0], 1)
        self.assertEqual(self.get("/v1/board/parked", self.hub.owner_tokens["jesus"])["parked"], [])


if __name__ == "__main__":
    unittest.main()
