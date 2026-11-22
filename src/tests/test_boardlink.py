import os
import socket
import tempfile
import threading
import time
import unittest
import uuid

from boardlink import Board, BoardError, block, blocks_of, decode_mentions, encode_mention
from tests.board_serve import SKIP_MESSAGE, RealBoard, board_cli
from tests.fake_board import FakeBoard

SCHEMA = {"type": "object", "required": ["n"], "properties": {"n": {"type": "integer"}}}


class BoardContract:
    board: Board

    def setUp(self):
        self.channel = "contract/" + self._testMethodName.replace("_", "-")
        self.board.ensure_channel(self.channel)

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(BoardError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, caught.exception.message)
        return caught.exception

    def test_root_and_replies_read_back_in_order(self):
        root = self.board.post(channel=self.channel, text="root", profile="writer")
        for n in range(5):
            self.board.post(re=root["id"], text="reply %d" % n)
        self.board.page_size = 2
        thread = self.board.read_thread(root["id"])
        self.assertEqual(thread["message"]["id"], root["id"])
        self.assertEqual([reply["text"] for reply in thread["replies"]], ["reply %d" % n for n in range(5)])
        self.assertTrue(all(reply["re"] == root["id"] for reply in thread["replies"]))
        self.assertEqual(root["by"]["actor"], self.board.me(profile="writer")["actor"])

    def test_events_after_a_cursor_come_once_in_order_and_replay(self):
        start = self.board.head()
        root = self.board.post(channel=self.channel, text="one")
        posted = [root["id"]] + [self.board.post(re=root["id"], text=t)["id"] for t in ("two", "three")]
        first, cursor = self.board.events(after=start, channel=self.channel)
        self.assertEqual([(e["type"], e["message"]["id"]) for e in first], [("message.posted", id) for id in posted])
        again, again_cursor = self.board.events(after=start, channel=self.channel)
        self.assertEqual([e["cursor"] for e in again], [e["cursor"] for e in first])
        self.assertEqual(again_cursor, cursor)
        rest, _ = self.board.events(after=first[0]["cursor"], channel=self.channel)
        self.assertEqual([e["cursor"] for e in rest], [e["cursor"] for e in first[1:]])
        self.assertEqual(self.board.events(after=cursor, channel=self.channel)[0], [])
        only_thread, _ = self.board.events(after=start, re=root["id"])
        self.assertEqual([e["message"]["id"] for e in only_thread], posted)

    def test_long_poll_wakes_on_a_post(self):
        head = self.board.head()
        timer = threading.Timer(0.3, lambda: self.board.post(channel=self.channel, text="wake"))
        started = time.monotonic()
        timer.start()
        events, _ = self.board.events(after=head, wait=10, channel=self.channel)
        timer.join()
        self.assertEqual([e["message"]["text"] for e in events], ["wake"])
        self.assertLess(time.monotonic() - started, 5)

    def test_same_id_twice_is_one_message_and_one_event(self):
        head = self.board.head()
        key = "contract-" + uuid.uuid4().hex
        first = self.board.post(channel=self.channel, text="once", id=key)
        second = self.board.post(channel=self.channel, text="once", id=key)
        self.assertEqual(second["id"], first["id"])
        events, _ = self.board.events(after=head, channel=self.channel)
        self.assertEqual([e["message"]["id"] for e in events], [first["id"]])

    def test_labels_set_unset_and_a_failed_if_changes_nothing(self):
        message = self.board.post(channel=self.channel, text="labeled", labels={"stage": "open"})
        self.board.set_labels(message["id"], set={"owner": "ana"}, unset=["stage"])
        self.assertEqual(self.board.message(message["id"])["labels"], {"owner": "ana"})
        self.refused("label_conflict", self.board.set_labels, message["id"], set={"owner": "bo"}, if_={"owner": "zed"})
        self.refused("label_conflict", self.board.set_labels, message["id"], set={"owner": "bo"}, if_={"owner": None})
        self.assertEqual(self.board.message(message["id"])["labels"], {"owner": "ana"})
        self.board.set_labels(message["id"], set={"owner": "bo"}, if_={"owner": "ana", "stage": None})
        self.assertEqual(self.board.message(message["id"])["labels"], {"owner": "bo"})

    def test_a_handle_that_has_written_becomes_its_actor_mention(self):
        self.board.post(channel=self.channel, text="hello", profile="mentioned")
        actor = self.board.me(profile="mentioned")
        message = self.board.post(channel=self.channel, text="over to @%s, not `@%s`" % (actor["handle"], actor["handle"]))
        self.assertIn(encode_mention(actor["actor"]), message["text"])
        self.assertEqual(decode_mentions(message["text"]), [actor["actor"]])
        self.assertEqual(decode_mentions(self.board.message(message["id"])["text"]), [actor["actor"]])

    def test_blocks_are_checked_against_registered_schemas(self):
        schema = self.board.register_schema("pastor.contract", 1, SCHEMA)
        self.assertEqual(schema["id"], "pastor.contract@1")
        message = self.board.post(channel=self.channel, text="data\n" + block("pastor.contract@1", {"n": 3}))
        expected = [{"schema": "pastor.contract", "version": 1, "data": {"n": 3}}]
        self.assertEqual(blocks_of(message), expected)
        self.assertEqual(blocks_of(self.board.message(message["id"])), expected)
        self.refused("invalid_block", self.board.post, channel=self.channel, text=block("pastor.contract@1", {"n": "x"}))
        self.refused("invalid_block", self.board.post, channel=self.channel, text=block("pastor.contract@1", [1]))
        self.refused("schema_not_found", self.board.post, channel=self.channel, text=block("pastor.missing@1", {}))

    def test_text_over_ten_thousand_characters_is_refused(self):
        self.board.post(channel=self.channel, text="x" * 10000)
        error = self.refused("text_too_long", self.board.post, channel=self.channel, text="x" * 10001)
        self.assertEqual(error.status, 400)

    def test_a_claim_race_has_exactly_one_winner(self):
        task = self.board.create_task(channel=self.channel, text="race")
        self.assertEqual(task["task"]["state"], "ready")
        barrier = threading.Barrier(2)
        outcomes = []

        def claim(profile):
            barrier.wait()
            try:
                outcomes.append(self.board.claim(task["id"], 300, profile=profile)["claim"]["epoch"])
            except BoardError as exc:
                outcomes.append(exc.code)

        racers = [threading.Thread(target=claim, args=(name,)) for name in ("racer-a", "racer-b")]
        for racer in racers:
            racer.start()
        for racer in racers:
            racer.join()
        self.assertEqual(sorted(outcomes, key=str), [1, "task_claimed"])

    def test_stale_claims_are_lost_and_complete_ends_the_task(self):
        task = self.board.create_task(channel=self.channel, text="fenced", labels={"kind": "fix"})
        first = self.board.claim(task["id"], 300)["claim"]
        self.refused("claim_lost", self.board.renew, task["id"], first["epoch"], "not-the-token", 300)
        self.assertEqual(self.board.renew(task["id"], first["epoch"], first["token"], 600)["task"]["task"]["state"],
                         "claimed")
        self.assertEqual(self.board.release(task["id"], first["epoch"], first["token"])["task"]["state"], "ready")
        self.refused("claim_lost", self.board.complete, task["id"], first["epoch"], first["token"])
        second = self.board.claim(task["id"], 300)["claim"]
        self.assertEqual(second["epoch"], first["epoch"] + 1)
        self.refused("claim_lost", self.board.complete, task["id"], first["epoch"], second["token"])
        done = self.board.complete(task["id"], second["epoch"], second["token"], result="merged")
        self.assertEqual((done["task"]["state"], done["task"]["result"], done["labels"]["board.task"]),
                         ("completed", "merged", "completed"))
        self.refused("task_finished", self.board.claim, task["id"], 300)
        self.assertNotIn(task["id"], [t["message"]["id"] for t in self.board.tasks(self.channel)])
        self.assertIn(task["id"], [t["message"]["id"] for t in self.board.tasks(self.channel, state="all")])

    def test_block_and_unblock(self):
        task = self.board.create_task(channel=self.channel, text="held")
        claim = self.board.claim(task["id"], 300)["claim"]
        self.refused("task_claimed", self.board.block, task["id"], "a question")
        held = self.board.block(task["id"], "a question", kind="question", epoch=claim["epoch"], token=claim["token"])
        self.assertEqual((held["task"]["state"], held["task"]["blocked"]), ("blocked", {"kind": "question",
                                                                                         "reason": "a question"}))
        self.refused("task_blocked", self.board.claim, task["id"], 300)
        self.assertEqual(self.board.unblock(task["id"])["task"]["state"], "ready")

    def test_task_events_follow_the_task(self):
        head = self.board.head()
        task = self.board.create_task(channel=self.channel, text="watched")
        claim = self.board.claim(task["id"], 300)["claim"]
        self.board.complete(task["id"], claim["epoch"], claim["token"])
        events, _ = self.board.events(after=head, re=task["id"])
        self.assertEqual([e["type"] for e in events], ["message.posted", "task.created", "task.claimed", "task.completed"])
        self.assertEqual((events[0]["message"].get("task"), events[0]["message"]["labels"]), (None, {}))
        self.assertEqual(events[2]["payload"]["epoch"], 1)

    def test_an_attachment_round_trips_byte_for_byte(self):
        data = bytes(range(256)) * 4 + b"{}"
        attachment = self.board.upload("notes v1.bin", "application/json", data)
        self.assertEqual((attachment["name"], attachment["size"]), ("notes v1.bin", len(data)))
        self.assertEqual(self.board.attachment(attachment["id"]), data)
        message = self.board.post(channel=self.channel, text="", attachments=[attachment["id"]])
        self.assertEqual([a["id"] for a in message["attachments"]], [attachment["id"]])
        self.refused("attachment_not_found", self.board.attachment, "missing")

    def test_a_wrong_token_is_unauthorized(self):
        error = self.refused("unauthorized", Board(self.board.url, "wrong").me)
        self.assertEqual(error.status, 401)

    def test_an_unreachable_board_is_board_unavailable(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        error = self.refused("board_unavailable", Board("http://127.0.0.1:%d/api/board" % port, "x", timeout=2).me)
        self.assertEqual(error.status, 0)


class FakeBoardContract(BoardContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = FakeBoard()
        cls.board = Board(cls.fake.url, cls.fake.token)

    @classmethod
    def tearDownClass(cls):
        cls.fake.close()

    def setUp(self):
        self.board.page_size = Board.page_size
        super().setUp()

    def test_a_token_rotated_in_its_file_is_read_again_when_board_answers_unauthorized(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "board-token")
        with open(path, "w") as out:
            out.write(self.fake.token)
        linked = Board.from_token_file(self.fake.url, path)
        before = self.fake.token
        self.addCleanup(setattr, self.fake, "token", before)
        self.fake.token = "rotated-" + before
        with open(path, "w") as out:
            out.write(self.fake.token)
        self.assertEqual(linked.me()["principal"], Board(self.fake.url, self.fake.token).me()["principal"])

    def test_lease_expiry_fake_clock(self):
        task = self.board.create_task(channel=self.channel, text="slow worker")
        head = self.board.head()
        claim = self.board.claim(task["id"], 30, profile="slow")["claim"]
        self.refused("task_claimed", self.board.claim, task["id"], 30)
        self.fake.advance(31)
        self.assertIn(task["id"], [t["message"]["id"] for t in self.board.tasks(self.channel, state="ready")])
        self.refused("claim_lost", self.board.renew, task["id"], claim["epoch"], claim["token"], 30)
        taken = self.board.claim(task["id"], 30, profile="fast")
        self.assertEqual(taken["claim"]["epoch"], 2)
        events, _ = self.board.events(after=head, re=task["id"])
        self.assertEqual([e["type"] for e in events], ["task.claimed", "task.expired", "task.claimed"])


class RealBoardContract(BoardContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if board_cli() is None:
            raise unittest.SkipTest(SKIP_MESSAGE)
        cls.real = RealBoard()
        cls.real.__enter__()
        cls.board = Board.from_token_file(cls.real.url, cls.real.token_file)

    @classmethod
    def tearDownClass(cls):
        cls.real.__exit__(None, None, None)

    def setUp(self):
        self.board.page_size = Board.page_size
        super().setUp()


if __name__ == "__main__":
    unittest.main()
