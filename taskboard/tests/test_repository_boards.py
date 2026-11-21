import importlib.util
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from taskboard_core.github import GitHubApp
    from taskboard_core.remote import ACTIONS, call_remote, create_server, post_json
    from taskboard_core.store import Board, BoardError
    if importlib.util.find_spec("jwt"):
        from taskboard_core.hosted import RepositoryBoards


class Creation(unittest.TestCase):
    def test_retries_with_same_key_create_one_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = Board(Path(tmp) / "tasks.db")
            with ThreadPoolExecutor(8) as pool:
                ids = list(pool.map(lambda _: board.add("task", key="part-1")["id"], range(16)))
            self.assertEqual(set(ids), {1})
            with self.assertRaises(BoardError):
                board.add("different task", key="part-1")
            self.assertEqual(board.add("task")["id"], 2)


class GitHubPermissions(unittest.TestCase):
    def test_installation_and_user_repo_membership_are_both_required(self):
        app = GitHubApp("herd-ctrl", "client", "test")
        for installed, collaborator in ((True, True), (False, True), (True, False)):
            with self.subTest(installed=installed, collaborator=collaborator):
                def github(url, token):
                    self.assertEqual(token, "user-token")
                    if url.endswith("/user"):
                        return {"login": "jan", "id": 1}
                    if url.endswith("/repos/org/team"):
                        return {"id": 7, "owner": {"id": 8}, "private": False}
                    if "/installation" in url and "/repositories?" in url:
                        return {"repositories": [{"id": 7}] if installed else []}
                    if "/user/installations?" in url:
                        return {"installations": [{"app_slug": "herd-ctrl", "id": 4, "account": {"id": 8}}]}
                    self.assertIn("/user/repos?", url)
                    return [{"id": 7}] if collaborator else []
                with patch("taskboard_core.github.github", side_effect=github):
                    if installed and collaborator:
                        self.assertEqual(app.membership("user-token", "org/team")[1], 7)
                    else:
                        with self.assertRaises(BoardError):
                            app.membership("user-token", "org/team")


@unittest.skipUnless(importlib.util.find_spec("jwt"), "install the hosted extra to test signed repository sessions")
class RepositoryIsolation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        app = GitHubApp("herd-ctrl", "client", "test")
        self.members = {"team": {"jan", "jesus"}, "private": {"jan"}}
        def membership(token, repo):
            name = repo.split("/")[-1]
            if token not in self.members[name]:
                raise BoardError("forbidden", "not a collaborator")
            return {"login": token, "id": {"jan": 11, "jesus": 22}[token]}, {"team": 1, "private": 2}[name]
        app.membership = membership
        app.exchange = lambda **params: {"access_token": params["device_code"]}
        self.host = RepositoryBoards(Path(self.temp.name) / "legacy.db", "https://board.example",
                                    "k" * 40, app, legacy_repo=1, bridges={"1": 11})
        self.server = create_server(None, "127.0.0.1", 0, hosted=self.host)
        t = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01})
        t.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(t.join)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%s" % self.server.server_port

    def login(self, who, repo, **fields):
        return post_json(self.base + "/auth/login", "", {"repo": "org/" + repo, "device_code": who, **fields})

    def call(self, login, rid, action, **args):
        return call_remote(self.base + "/boards/" + str(rid), login["access_token"], action, args)

    def test_two_people_share_one_board_and_every_action_rejects_the_wrong_audience(self):
        jan = self.login("jan", "team")
        jesus = self.login("jesus", "team")
        private = self.login("jan", "private")
        Board(self.host.database).add("existing team history")
        self.call(private, 2, "add", instruction="private")
        self.assertEqual(self.call(jesus, 1, "show", task=1)["instruction"], "existing team history")
        self.call(jesus, 1, "note", task=1, text="reviewed", author="jan")
        note = self.call(jan, 1, "show", task=1)["notes"][0]
        self.assertEqual((note["author"], note["github_user_id"]), ("jesus", 22))
        for action in ACTIONS:
            with self.subTest(action=action), self.assertRaises(BoardError) as denied:
                self.call(jesus, 2, action, task=1)
            self.assertEqual(denied.exception.code, "unauthorized")
        with self.assertRaises(BoardError):
            self.login("jesus", "private")
        with self.assertRaises(BoardError):
            self.login("jesus", "team", name="pastor", kind="bridge")
        with self.assertRaises(BoardError):
            call_remote(self.base, "old-shared-token", "list", {})
        self.members["team"].remove("jesus")
        with self.assertRaises(BoardError):
            post_json(self.base + "/auth/refresh", jesus["session"], {})
        fresh = post_json(self.base + "/auth/refresh", jan["session"], {})
        self.assertEqual(self.call(fresh, 1, "show", task=1)["id"], 1)
        post_json(self.base + "/auth/logout", jan["session"], {})
        with self.assertRaises(BoardError):
            post_json(self.base + "/auth/refresh", jan["session"], {})

    def test_configured_lifetime_applies_to_login_and_renewal(self):
        env = {"TASKBOARD_CLIENT_ID": "client", "TASKBOARD_CLIENT_SECRET": "secret",
               "TASKBOARD_ORIGIN": self.host.origin, "TASKBOARD_JWT_SECRET": self.host.key}
        now = int(time.time())
        for minutes in (15, 360, 720):
            with self.subTest(minutes=minutes), patch.dict("os.environ", env, clear=True):
                if minutes != 720:
                    os.environ["TASKBOARD_JWT_TTL_MINUTES"] = str(minutes)
                host = RepositoryBoards.configured(self.host.database)
                host.github = self.host.github
                with patch("taskboard_core.hosted.time.time", return_value=now):
                    login = host.login("org/team", "jan")
                    renewed = host.refresh(login["session"])
                for issued in (login, renewed):
                    expiry = host.authorize(1, issued["access_token"])["exp"]
                    self.assertEqual(expiry, now + minutes * 60)
                    self.assertEqual(issued["expires"], expiry)

    def test_worker_can_claim_renew_and_finish_during_a_github_outage(self):
        worker = self.login("jan", "team", name="dev", kind="agent")
        task = self.call(worker, 1, "add", instruction="work")["id"]
        outage = BoardError("upstream_error", "GitHub is unavailable")
        with patch.object(self.host.github, "membership", side_effect=outage) as membership:
            with patch("taskboard_core.store.now_ms", return_value=0):
                lease = self.call(worker, 1, "claim", task=task, worker="jan/dev")
            self.assertEqual(lease["deadline_ms"], 900_000)
            attempt = {"task": task, "claim": lease["claim"]}
            with patch("taskboard_core.store.now_ms", return_value=300_000):
                renewed = self.call(worker, 1, "renew", **attempt)
                self.assertEqual(renewed["deadline_ms"], 1_200_000)
                self.assertEqual(self.call(worker, 1, "done", **attempt, result="done")["state"], "done")
            membership.assert_not_called()
            with self.assertRaises(BoardError) as denied:
                post_json(self.base + "/auth/refresh", worker["session"], {})
            self.assertEqual(denied.exception.code, "upstream_error")

    def test_scoped_client_renews_and_revokes_its_own_login(self):
        from taskboard_core import session
        device = {"verification_uri": "https://github.com/login/device", "user_code": "fixture",
                  "device_code": "jan", "expires_in": 120, "interval": 0}
        self.host.github.device = lambda: device
        path = Path(self.temp.name) / "client" / "login.json"

        def transport(url, token, params):
            return post_json(url.replace(self.host.origin, self.base), token, params)

        with patch.dict("os.environ", {"TASKBOARD_SESSION_FILE": str(path)}), patch.object(session, "post_json", transport):
            issued = session.login(self.host.origin, "org/team", "", "human")
            self.assertEqual(issued["url"], self.host.audience(1))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("github", session.read())
            session.save({**session.read(), "expires": 0})
            url, token = session.credential(issued["url"])
            self.assertEqual(self.host.authorize(1, token)["login"], "jan")
            with self.assertRaises(BoardError):
                session.credential(self.host.audience(2))
            session.logout()
            self.assertFalse(path.exists())

    def test_expiry_worker_binding_and_colliding_requests(self):
        sessions = [self.login("jan", repo, name="dev", kind="agent") for repo in ("team", "private")]
        other = self.login("jesus", "team", name="dev", kind="agent")
        for rid, session in enumerate(sessions, 1):
            self.call(session, rid, "add", instruction="work", target="jan/dev")
            self.host.board(rid).queue_wakes()
            self.assertIsNotNone(self.call(session, rid, "next_wake", destination="jan/dev"))
            lease = self.call(session, rid, "claim", worker="jan/dev", task=1)
            if rid == 1:
                with self.assertRaises(BoardError):
                    self.call(other, 1, "claim", worker="jan/dev")
                with self.assertRaises(BoardError):
                    self.call(other, 1, "done", task=1, claim=lease["claim"], result="wrong")
            self.call(session, rid, "ask", task=1, claim=lease["claim"], question=f"board {rid}", session="same")
        note = self.call(other, 1, "next_notification", destination="session:same")
        self.assertEqual(note["question"], "board 1")
        self.call(other, 1, "answer", request=note["id"], text="yes")
        self.assertEqual(self.call(sessions[1], 2, "show", task=1)["state"], "waiting_for_human")
        with patch("taskboard_core.hosted.time.time", return_value=1):
            expired = self.login("jan", "team")
        with self.assertRaises(BoardError):
            self.call(expired, 1, "list")
