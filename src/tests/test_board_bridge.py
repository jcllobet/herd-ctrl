import os
import secrets
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from hub.db import transaction
from tests.test_tasks import JAN, JESUS, REFUNDS, TaskCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "taskboard"))
from taskboard_core.remote import create_server  # noqa: E402
from taskboard_core.store import Board  # noqa: E402


class BoardBridgeCase(TaskCase):
    def setUp(self):
        super().setUp()
        self.folder = tempfile.TemporaryDirectory()
        token = secrets.token_urlsafe(16)
        self.token_file = os.path.join(self.folder.name, "board.token")
        Path(self.token_file).write_text(token)
        self.board = Board(os.path.join(self.folder.name, "board.sqlite3"))
        self.board_server = create_server(self.board, "127.0.0.1", 0, token)
        threading.Thread(target=self.board_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.board_url = "http://127.0.0.1:%d" % self.board_server.server_address[1]
        self.bridge_env = mock.patch.dict(os.environ, {"PASTOR_BOARD_URL": self.board_url,
                                                       "PASTOR_BOARD_TOKEN_FILE": self.token_file})
        self.bridge_env.start()

    def tearDown(self):
        self.bridge_env.stop()
        self.board_server.shutdown()
        self.board_server.server_close()
        self.folder.cleanup()
        super().tearDown()

    def rows(self):
        return {row["instruction"].rsplit("Pastor part ", 1)[1].split(" ")[0]: row for row in self.board.list()}


class PartsOnTheBoardTest(BoardBridgeCase):
    def test_parts_appear_get_claimed_in_any_order_and_complete(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.tick()
        rows = self.rows()
        self.assertEqual(set(rows), {endpoint, writer, tests})
        self.assertEqual({row["state"] for row in rows.values()}, {"open"})
        self.assertEqual([n["id"] for n in self.board.show(rows[tests]["id"])["needs"]],
                         [rows[endpoint]["id"], rows[writer]["id"]])

        self.assertEqual(self.desk.claim(JAN, writer)[0], 200)
        self.tick()
        self.assertEqual(self.board.show(rows[endpoint]["id"])["notes"], [])
        self.assertEqual(self.desk.claim(JESUS, endpoint)[0], 200)
        self.tick()
        rows = self.rows()
        self.assertEqual((rows[writer]["state"], rows[writer]["worker"]), ("running", JAN))
        self.assertEqual((rows[endpoint]["state"], rows[endpoint]["worker"]), ("running", JESUS))
        notes = self.board.show(rows[endpoint]["id"])["notes"]
        self.assertEqual([(n["actor_type"], n["author"], n["text"]) for n in notes],
                         [("agent", JESUS, "Claimed task.")])
        self.assertEqual(len(self.board.list()), 3)

        self.assertEqual(self.desk.do(JAN, writer, "step_done", "writer merged")[0], 200)
        self.tick()
        rows = self.rows()
        self.assertEqual((rows[writer]["state"], rows[writer]["result"]), ("done", "writer merged"))
        self.assertEqual(rows[endpoint]["state"], "running")

    def test_a_released_part_is_open_again_on_the_board(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.desk.claim(JAN, writer)
        self.tick()
        self.assertEqual(self.desk.do(JAN, writer, "release")[0], 200)
        self.tick()
        row = self.rows()[writer]
        self.assertEqual((row["state"], row["worker"], row["ready"]), ("open", None, True))
        reopened = self.board.show(row["id"])["notes"][-1]
        self.assertEqual((reopened["text"], reopened["actor_type"], reopened["author"]),
                         ("Reopened task.", "automation", "pastor"))

    def test_unclaimed_escalation_is_attributed_to_the_bridge(self):
        _, (part,) = self.planned([("endpoint", "200", JESUS, [])])
        self.tick(1800)
        note = self.board.show(self.rows()[part]["id"])["notes"][-1]
        self.assertIn("Pastor asked the owners", note["text"])
        self.assertEqual((note["actor_type"], note["author"]), ("automation", "pastor"))

    def test_an_unreachable_board_loses_nothing_and_adds_nothing_twice(self):
        with mock.patch.dict(os.environ, {"PASTOR_BOARD_URL": "http://127.0.0.1:9"}):
            thread, parts = self.planned()
            self.tick()
        self.assertEqual(self.board.list(), [])
        self.tick()
        self.tick()
        self.assertEqual(sorted(self.rows()), sorted(parts))

    def test_retry_after_lost_creation_response_reuses_the_board_task(self):
        from hub import board as bridge
        with mock.patch.dict(os.environ, {"PASTOR_BOARD_URL": ""}):
            _, (part,) = self.planned([("endpoint", "200", JESUS, [])])
        client = bridge.configured()
        real_post = client._post

        def lose_response(url, token, params):
            real_post(url, token, params)
            raise bridge.BoardError("remote_error", "response lost after commit")

        with mock.patch.object(client, "_post", side_effect=lose_response):
            with self.assertRaises(bridge.BoardError):
                bridge.push_parts(self.hub.db, client)
        self.assertEqual(len(self.board.list()), 1)
        bridge.push_parts(self.hub.db, client)
        self.assertEqual([r["id"] for r in self.board.list()], [self.rows()[part]["id"]])

    def test_repository_bridge_only_mirrors_its_own_space(self):
        from hub import board as bridge
        with mock.patch.dict(os.environ, {"PASTOR_BOARD_URL": ""}):
            _, (part,) = self.planned([("endpoint", "200", JESUS, [])])
        client = bridge.configured()
        with mock.patch.object(client, "space", "github.com/another/private"):
            bridge.push_parts(self.hub.db, client)
        self.assertEqual(self.board.list(), [])
        bridge.push_parts(self.hub.db, client)
        self.assertEqual(set(self.rows()), {part})

    def test_the_bridge_is_off_without_a_board_url(self):
        with mock.patch.dict(os.environ, {"PASTOR_BOARD_URL": ""}):
            self.planned()
            self.tick()
        self.assertEqual(self.board.list(), [])


class HumanInputTest(BoardBridgeCase):
    def test_a_question_reaches_the_owner_through_pastor_and_the_answer_reaches_the_agent(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.desk.claim(JAN, writer)
        self.tick()
        status, body = self.hub.post("/v1/board/ask", {"part": writer, "question": "Quote every field?",
                                                       "destination": "session:pastor"}, self.desk.tokens[JAN])
        self.assertEqual(status, 200, body)
        self.tick()
        self.assertEqual(self.rows()[writer]["state"], "waiting_for_human")
        notices = self.desk.notices(JAN, "board_question")
        self.assertEqual(len(notices), 1)
        self.assertIn("--as human --name=jan", notices[0]["framed"])
        question = [d["value"] for d in notices[0]["data"]]
        self.assertEqual(len(question), 1)

        status, body = self.hub.post("/v1/board/answer", {"request": question[0]["request"], "text": "Yes, RFC 4180."},
                                     self.hub.owner_tokens["jan"])
        self.assertEqual(status, 200, body)
        self.tick()
        answers = self.desk.notices(JAN, "board_answer")
        self.assertEqual(len(answers), 1)
        self.assertIn("Yes, RFC 4180.", answers[0]["framed"])
        row = self.rows()[writer]
        self.assertEqual((row["state"], row["worker"]), ("running", JAN))
        notes = self.board.show(row["id"])["notes"]
        dialogue = [(n["kind"], n["actor_type"], n["author"]) for n in notes if n.get("kind")]
        self.assertEqual(dialogue, [("question", "agent", JAN), ("answer", "human", "jan")])
        with transaction(self.hub.db, write=False) as tx:
            self.assertEqual(tx.execute("SELECT state FROM escalations").fetchone()["state"], "applied")

        self.assertEqual(self.desk.do(JAN, writer, "step_done", "quoted")[0], 200)
        self.tick()
        self.assertEqual(self.rows()[writer]["state"], "done")

    def test_only_the_holder_asks_and_only_the_asking_owner_answers(self):
        thread, (endpoint, writer, tests) = self.planned()
        self.desk.claim(JAN, writer)
        self.tick()
        self.refused(self.hub.post("/v1/board/ask", {"part": writer, "question": "?"}, self.desk.tokens[JESUS]),
                     403, "forbidden")
        self.refused(self.hub.post("/v1/board/ask", {"part": writer, "question": "?", "destination": "email"},
                                   self.desk.tokens[JAN]), 400, "invalid_input")
        self.hub.post("/v1/board/ask", {"part": writer, "question": "Quote?", "destination": "session:pastor"},
                      self.desk.tokens[JAN])
        self.tick()
        request = self.board.list(waiting=True)[0]["request"]["id"]
        self.refused(self.hub.post("/v1/board/answer", {"request": request, "text": "no"}, self.hub.owner_tokens["jesus"]),
                     404, "not_found")


if __name__ == "__main__":
    unittest.main()
