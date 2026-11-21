import concurrent.futures
import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from threading import Thread
import unittest
from contextlib import closing, contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
CLI = str(ROOT / "taskboard")


class Workflow(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = str(Path(directory.name) / "board.sqlite3")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("TASKBOARD_")}
        self.env["TASKBOARD_DB"] = self.db

    def cli(self, *args, error=None, stdin=None):
        run = subprocess.run([sys.executable, CLI, *map(str, args), "--json"], env=self.env,
                             capture_output=True, text=True, input=stdin, timeout=20)
        if error is not None:
            self.assertEqual(run.returncode, 1, run.stderr)
            payload = json.loads(run.stderr)
            self.assertEqual(payload["error"], error)
            return payload
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_command_discovery_works_offline_without_exposing_credentials(self):
        self.env["TASKBOARD_URL"] = "http://127.0.0.1:1"
        self.env["TASKBOARD_CLAIM"] = secrets.token_urlsafe()
        self.env["TASKBOARD_TOKEN"] = secrets.token_urlsafe()
        catalog = self.cli("commands")
        self.assertFalse(Path(self.db).exists())
        for key in ("TASKBOARD_CLAIM", "TASKBOARD_TOKEN"):
            self.assertNotIn(self.env[key], json.dumps(catalog))
        commands = catalog["commands"]
        for name, flag, field in (("note", "--file", "text"), ("done", "--result-file", "result"),
                                  ("fail", "--reason-file", "reason")):
            arguments = {arg["name"]: arg for arg in commands[name]["arguments"]}
            self.assertIn(flag, arguments["input_file"]["flags"])
            self.assertIn({"required": True, "members": [field, "input_file"]},
                          commands[name]["exclusive_groups"])
            self.assertEqual(arguments["claim"].get("required_unless_env"),
                             None if name == "note" else "TASKBOARD_CLAIM")
        self.assertIn("serve", commands)
        self.assertIn("commands", commands)
        actor = next(arg for arg in commands["note"]["arguments"] if arg["name"] == "actor_type")
        self.assertEqual(set(actor["choices"]), {"agent", "human", "automation"})

    def test_multiline_inputs_and_recovery_hints(self):
        task = self.cli("add", "Capture diagnostics")["id"]
        self.env["TASKBOARD_CLAIM"] = self.cli("claim", "--worker", "A")["claim"]
        path = Path(self.db).with_name("worker output.txt")
        body = "1. Résumé\r\n\r\n  `$HOME`\n"
        path.write_bytes(body.encode())
        self.cli("note", task, "--file", path)
        self.cli("note", task, "--file", "-", stdin="second note\n")
        self.cli("fail", task, "--reason-file", "-",
                 stdin="checkout\n  AssertionError\n")
        detail = self.cli("show", task)
        self.assertEqual(detail["result"], "checkout\n  AssertionError\n")
        self.assertEqual([n["text"] for n in detail["notes"][1:3]], [body, "second note\n"])
        stale = self.cli("done", task, "--result-file", path, error="claim_lost")
        self.assertIn(f"taskboard show {task} --json", stale["hint"])
        human = subprocess.run([sys.executable, CLI, "renew", str(task)], env=self.env,
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(human.returncode, 1)
        self.assertIn(stale["hint"], human.stderr)
        self.cli("reopen", task, "--as", "human")
        self.env["TASKBOARD_CLAIM"] = self.cli("claim", "--worker", "B")["claim"]
        self.assertEqual(self.cli("done", task, "--result-file", path)["result"], body)

    def test_invalid_inputs_leave_the_task_untouched(self):
        task = self.cli("add", "Keep claim live")["id"]
        self.env["TASKBOARD_CLAIM"] = self.cli("claim", "--worker", "A")["claim"]
        path = Path(self.db).with_name("body.txt")
        self.cli("done", task, "--result-file", path, error="invalid_input")
        path.write_bytes(b"\xff")
        self.cli("fail", task, "--reason-file", path, error="invalid_input")
        self.cli("note", task, "--file", "-", stdin="  \n", error="invalid_input")
        for args in (["note", "inline", "--file", "-"], ["done", "--result", "inline", "--result-file", "-"],
                     ["fail", "--reason", "inline", "--reason-file", "-"], ["note"], ["done"], ["fail"]):
            with self.subTest(args=args):
                run = subprocess.run([sys.executable, CLI, args[0], str(task), *args[1:]], env=self.env,
                                     capture_output=True, input="duplicate", text=True, timeout=10)
                self.assertEqual(run.returncode, 2, run.stderr)
        detail = self.cli("show", task)
        self.assertEqual(detail["state"], "running")
        self.assertEqual(len(detail["notes"]), 1)

    def test_note_attribution_is_required_and_claims_supply_the_worker(self):
        task = self.cli("add", "Track the release")["id"]
        error = self.cli("note", task, "Missing type", "--name", "ci", error="invalid_input")
        self.assertIn("--as automation --name", error["hint"])
        self.cli("note", task, "Missing name", "--as", "automation", error="invalid_input")
        self.cli("note", task, "Missing name", "--as", "agent", error="invalid_input")
        self.cli("note", task, "Tests passed", "--as", "automation", "--name", "ci")
        self.cli("note", task, "Reviewed", "--as", "human")
        self.cli("note", task, "Checked the diff", "--as", "agent", "--name", "reviewer")
        self.env["TASKBOARD_CLAIM"] = self.cli("claim", "--worker", "builder")["claim"]
        self.cli("note", task, "Wrong actor", "--as", "human", error="invalid_input")
        self.cli("note", task, "Building")
        self.cli("fail", task, "--reason", "Retry")
        self.cli("reopen", task, error="invalid_input")
        self.assertEqual(self.cli("show", task)["state"], "failed")
        self.cli("reopen", task, "--as", "human", "--name", "Maya")
        notes = self.cli("show", task)["notes"]
        self.assertEqual([(n["actor_type"], n["author"]) for n in notes],
                         [("automation", "ci"), ("human", "operator"), ("agent", "reviewer"),
                          ("agent", "builder"), ("agent", "builder"), ("agent", "builder"), ("human", "Maya")])
        self.assertEqual({n["via"] for n in notes}, {"cli"})

    def test_direct_http_rejects_unspecified_and_preserves_pending_questions(self):
        with self.server() as url:
            task = self.cli("add", "Publish the release")["id"]
            claim = self.cli("claim", "--worker", "publisher")["claim"]
            request = self.cli("ask", task, "Ship now?", "--claim", claim)["request"]["id"]

            def answer(**fields):
                body = json.dumps({"request": request, "text": "Yes", **fields}).encode()
                headers = {"Authorization": "Bearer " + self.env["TASKBOARD_TOKEN"],
                           "User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0"}
                with urlopen(Request(url + "/v1/answer", data=body, headers=headers), timeout=5) as response:
                    return json.load(response)

            for fields in ({}, {"actor_type": "unspecified"}, {"actor_type": "invalid"}, {"actor_type": "automation"}):
                with self.assertRaises(HTTPError) as rejected:
                    answer(**fields)
                self.assertEqual(rejected.exception.code, 400)
                rejected.exception.close()
            self.assertEqual(self.cli("show", task)["request"]["id"], request)
            self.assertEqual(answer(actor_type="human", author="Maya")["state"], "open")
            notes = self.cli("show", task)["notes"]
            self.assertEqual([(n["actor_type"], n["via"]) for n in notes],
                             [("agent", "cli"), ("agent", "cli"), ("human", "api")])

    def test_claim_by_id_only_touches_the_requested_ready_task(self):
        first = self.cli("add", "Earlier work")["id"]
        blocked = self.cli("add", "Depends on earlier work", "--needs", first)["id"]
        ready = self.cli("add", "Independent work")["id"]

        def claim(task):
            return self.cli("claim", "--worker", "writer", "--task", task)

        self.assertIsNone(claim(blocked))
        self.assertIsNone(claim(999))
        self.cli("claim", "--worker", "writer", "--task", -1, error="invalid_input")
        self.assertEqual(claim(ready)["id"], ready)
        self.assertIsNone(claim(ready))
        self.assertEqual(self.cli("show", first)["notes"], [])
        self.assertEqual(self.cli("show", blocked)["notes"], [])
        self.assertEqual(self.cli("claim", "--worker", "next")["id"], first)

    def test_twenty_worker_processes_compete(self):
        task = self.cli("add", "Handle checkout")
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
            results = list(executor.map(lambda i: self.cli("claim", "--worker", f"worker-{i}"),
                                        range(20)))
        winners = [r for r in results if r is not None]
        self.assertEqual(len(winners), 1)
        winner = winners[0]
        self.assertEqual(task["id"], winner["id"])
        self.cli("done", task["id"], "--claim", winner["claim"], "--result", "Fixed")
        self.assertIsNone(self.cli("claim", "--worker", "later"))
        self.assertNotIn(winner["claim"], json.dumps(self.cli("show", task["id"])))

    def test_crash_restart_fencing_and_readiness(self):
        first = self.cli("add", "Fix checkout")["id"]
        second = self.cli("add", "Review fix", "--needs", first)["id"]
        worker = subprocess.Popen(
            [sys.executable, "-u", "-c",
             "import time; from taskboard_core.cli import main; "
             "raise SystemExit(main(['claim','--worker','A','--lease','2','--json']) "
             "or time.sleep(60))"],
            cwd=ROOT, env=self.env, stdout=subprocess.PIPE, text=True,
        )
        try:
            original = json.loads(worker.stdout.readline())
            self.cli("note", first, "Reproduced failure", "--claim", original["claim"])
            self.assertEqual(self.cli("list", "--ready"), [])
        finally:
            worker.kill()
            worker.wait(timeout=5)
            worker.stdout.close()
        time.sleep(max(0, original["deadline_ms"] / 1000 - time.time()) + .05)
        self.cli("renew", first, "--claim", original["claim"], error="claim_lost")
        self.assertEqual([r["id"] for r in self.cli("list", "--ready")], [first])
        replacement = self.cli("claim", "--worker", "B", "--lease", 60)
        self.assertEqual(replacement["id"], first)
        self.assertNotEqual(original["claim"], replacement["claim"])
        for action in [("done", "--result", "Stale"), ("fail", "--reason", "Stale"),
                       ("note", "Stale"), ("renew",)]:
            self.cli(action[0], first, "--claim", original["claim"], *action[1:], error="claim_lost")
        self.assertFalse(self.cli("show", second)["ready"])
        self.assertEqual(self.cli("show", first)["notes"][1]["text"], "Reproduced failure")
        self.cli("done", first, "--claim", replacement["claim"], "--result", "Fixed")
        self.assertEqual(self.cli("claim", "--worker", "C")["id"], second)

    def test_dependencies_failure_reopen_and_atomic_input(self):
        a = self.cli("add", "One")["id"]
        b = self.cli("add", "Two")["id"]
        self.cli("add", "Bad graph", "--needs", a, 999, error="not_found")
        self.assertEqual(len(self.cli("list")), 2)
        child = self.cli("add", "Join", "--needs", a, b, b)["id"]
        x = self.cli("claim", "--worker", "X")
        y = self.cli("claim", "--worker", "Y")
        self.cli("done", a, "--claim", x["claim"], "--result", "ok")
        self.cli("fail", b, "--claim", y["claim"], "--reason", "test failed")
        self.assertIsNone(self.cli("claim", "--worker", "Z"))
        self.assertEqual([p["state"] for p in self.cli("show", child)["needs"]], ["done", "failed"])
        self.cli("reopen", b, "--as", "human")
        retry = self.cli("claim", "--worker", "Y")
        self.cli("done", b, "--claim", retry["claim"], "--result", "fixed")
        self.assertTrue(self.cli("show", child)["ready"])
        self.cli("claim", "--worker", "Z")
        self.cli("reopen", a, error="invalid_state")

    @contextmanager
    def server(self):
        self.env.setdefault("TASKBOARD_TOKEN", secrets.token_urlsafe())
        with subprocess.Popen([sys.executable, CLI, "--db", self.db, "serve", "--port", "0"], env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as server:
            try:
                url = server.stdout.readline().strip()
                self.assertTrue(url.startswith("http://127.0.0.1:"))
                self.env["TASKBOARD_URL"] = url
                yield url
            finally:
                server.terminate()

    def test_addressed_claim_skips_shared_and_blocked_work_and_fences_a_queued_wake(self):
        with self.server():
            shared = self.cli("add", "Shared prerequisite")["id"]
            blocked = self.cli("add", "Review", "--to", "jan", "--needs", shared)["id"]
            first = self.cli("add", "Build", "--to", "jan")["id"]
            self.cli("add", "Test", "--to", "jan")
            from unittest.mock import patch
            with patch.object(sys, "path", [str(ROOT), *sys.path]):
                from taskboard_core.store import Board
            board = Board(self.db)
            board.queue_wakes()
            wake = board.next_wake("jan")["id"]
            claim = self.cli("claim", "--worker", "jan", "--addressed-only")
            self.assertEqual(claim["id"], first)
            self.assertEqual(claim["notes"], self.cli("show", first)["notes"])
            self.assertIsNone(self.cli("claim", "--worker", "jan", "--wake", wake))
            plain = self.cli("claim", "--worker", "jan")
            self.assertEqual(plain["id"], shared)
            self.cli("done", shared, "--claim", plain["claim"], "--result", "Ready")
            review = self.cli("claim", "--worker", "jan", "--addressed-only")
            self.assertEqual(review["id"], blocked)
            self.assertEqual(review["needs"][0]["state"], "done")

    def test_remote_workers_share_the_local_queue(self):
        with self.server() as url:
            task = self.cli("add", "From remote")["id"]
            lease = self.cli("--db", self.db, "claim", "--worker", "local", "--lease", 5)
            renewed = self.cli("renew", task, "--claim", lease["claim"], "--lease", 60)
            self.assertGreater(renewed["deadline_ms"], lease["deadline_ms"])
            error = self.cli("done", task, "--claim", "wrong", "--result", "bad", error="claim_lost")
            self.assertIn(f"taskboard show {task} --json", error["hint"])
            self.env["TASKBOARD_CLAIM"] = lease["claim"]
            self.cli("note", task, "--file", "-", stdin="Testing")
            result_file = Path(self.db).with_suffix(".md")
            result_file.write_text("Done remotely\n", encoding="utf-8")
            self.cli("done", task, "--result-file", result_file)
            result = self.cli("--db", self.db, "show", task)
            self.assertEqual(result["result"], "Done remotely\n")
            self.assertEqual(result["notes"][1]["author"], "local")
            self.assertNotIn("claim_hash", result)
            bad = Request(url + "/v1/claim", data=b'{"worker":"x","lease":false}', headers={
                "Authorization": "Bearer " + self.env["TASKBOARD_TOKEN"],
                "User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0",
            })
            with self.assertRaises(HTTPError) as rejected:
                urlopen(bad, timeout=5)
            self.assertEqual(rejected.exception.code, 400)
            rejected.exception.close()
            self.env["TASKBOARD_TOKEN"] = "incorrect"
            self.cli("list", error="unauthorized")

    def test_wait_answer_fencing_and_dependency_readiness(self):
        task = self.cli("add", "Fix export date")["id"]
        dependent = self.cli("add", "Verify the fix", "--needs", task)["id"]
        self.cli("add", "Document columns")
        claim = self.cli("claim", "--worker", "maya")["claim"]
        self.cli("ask", task, "Too early?", "--claim", "wrong", error="claim_lost")
        waiting = self.cli("ask", task, "--claim", claim, "--file", "-", stdin="Local date or UTC?")
        request = waiting["request"]["id"]
        self.assertEqual(waiting["state"], "waiting_for_human")
        self.assertIsNone(waiting["worker"])
        self.assertIsNone(waiting["deadline_ms"])
        self.assertEqual(self.cli("list", "--waiting")[0]["request"]["id"], request)
        self.cli("renew", task, "--claim", claim, error="claim_lost")
        self.cli("done", task, "--claim", claim, "--result", "late", error="claim_lost")
        self.cli("note", task, "Just a note.", "--as", "human")
        independent = self.cli("claim", "--worker", "leo")
        self.assertEqual(independent["instruction"], "Document columns")
        self.assertIsNone(self.cli("claim", "--worker", "other"))
        blocked = self.cli("show", dependent)
        self.assertFalse(blocked["ready"])
        self.assertEqual(blocked["needs"][0]["state"], "waiting_for_human")
        self.assertEqual(self.cli("answer", request, "Local date.", "--as", "human", "--author", "Maya")["state"], "open")
        self.assertEqual(self.cli("list", "--waiting"), [])
        again = self.cli("claim", "--worker", "leo")
        self.assertEqual(again["id"], task)
        self.assertNotEqual(claim, again["claim"])
        detail = self.cli("show", task)
        dialogue = [(n["kind"], n["author"], n["text"]) for n in detail["notes"] if n.get("request_id") == request]
        self.assertEqual(dialogue, [("question", "maya", "Local date or UTC?"), ("answer", "Maya", "Local date.")])
        newer = self.cli("ask", task, "Which locale?", "--claim", again["claim"], "--session", "maya")
        self.cli("answer", request, "Old reply", error="invalid_state")
        self.assertEqual(self.cli("show", task)["request"], newer["request"])
        self.cli("answer", newer["request"]["id"], "Madrid", "--as", "human")
        final = self.cli("claim", "--worker", "maya")
        self.cli("done", task, "--claim", final["claim"], "--result", "Fixed")
        self.assertTrue(self.cli("show", dependent)["ready"])

    def test_live_version_one_database_migrates_once(self):
        token = secrets.token_urlsafe()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("""
                CREATE TABLE tasks(id INTEGER PRIMARY KEY, instruction TEXT NOT NULL,
                  state TEXT DEFAULT 'open' CHECK(state IN ('open','running','done','failed')),
                  worker TEXT, claim_hash TEXT, deadline_ms INTEGER, result TEXT);
                CREATE TABLE needs(task_id INTEGER REFERENCES tasks(id), prerequisite_id INTEGER REFERENCES tasks(id),
                  PRIMARY KEY(task_id, prerequisite_id));
                CREATE TABLE notes(id INTEGER PRIMARY KEY, task_id INTEGER REFERENCES tasks(id),
                  at_ms INTEGER, author TEXT, text TEXT);
                PRAGMA user_version=1;
            """)
            db.execute("INSERT INTO tasks VALUES (1,'Fix','running','maya',?,?,NULL)",
                       (hashlib.sha256(token.encode()).hexdigest(), int(time.time() * 1000) + 60000))
            db.execute("INSERT INTO tasks(id,instruction) VALUES(2,'Verify')")
            db.execute("INSERT INTO needs VALUES(2,1)")
            db.execute("INSERT INTO notes VALUES(11,1,123,'maya','Existing note')")
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            states = list(pool.map(lambda _: self.cli("show", 2)["needs"][0]["state"], range(6)))
        self.assertEqual(states, ["running"] * 6)
        self.cli("ask", 1, "Continue?", f"--claim={token}")
        self.assertEqual(self.cli("show", 1)["notes"][0], {"at_ms": 123, "author": "maya",
                             "text": "Existing note", "actor_type": "unspecified", "via": None})
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_slack_retries_after_restart(self):
        deliveries = Queue()

        class Webhook(BaseHTTPRequestHandler):
            status = 503

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                deliveries.put((body, self.headers.get("Authorization"), self.headers["User-Agent"]))
                self.send_response(self.status)
                self.end_headers()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Webhook) as endpoint:
            thread = Thread(target=endpoint.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(endpoint.shutdown)
            self.env["TASKBOARD_SLACK_WEBHOOK_URL"] = f"http://127.0.0.1:{endpoint.server_port}/hook"
            with self.server():
                task = self.cli("add", "Fix export")["id"]
                first = self.cli("claim", "--worker", "maya")
                asked = self.cli("ask", task, "Local or UTC?", "--claim", first["claim"])["request"]
                body, auth, agent = deliveries.get(timeout=10)
                self.assertIn("Local or UTC?", body["text"])
                self.assertIn(f"answer {asked['id']}", body["text"])
                self.assertIsNone(auth)
                self.assertEqual(agent, "OpenAI File Downloader, XaiImageApiFetch/1.0")
                self.assertNotIn(first["claim"], json.dumps(body))
            with closing(sqlite3.connect(self.db)) as db, db:
                self.assertIsNone(db.execute("SELECT notified_ms FROM human_requests").fetchone()[0])
                db.execute("UPDATE human_requests SET next_notify_ms = 0")
            Webhook.status = 200
            with self.server():
                self.assertEqual(deliveries.get(timeout=10)[0], body)
                self.wait_for_delivery(task)
                self.cli("answer", asked["id"], "Use local dates.", "--as", "human")

    def test_offline_agent_dispatch_survives_restart_and_resumes_after_answer(self):
        directory = Path(self.db).parent
        log = directory / "deliveries"
        fake = directory / "t3"
        fake.write_text(f"#!{sys.executable}\nimport json, sys\n"
                        f"with open({str(log)!r}, 'a') as out:\n"
                        "    print(json.dumps([sys.argv[1:], sys.stdin.read()]), file=out)\n")
        fake.chmod(0o755)
        self.env["PATH"] = str(directory) + os.pathsep + self.env["PATH"]

        def wait_wake(task, field, previous=None):
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                wake = self.cli("show", task)["wake"]
                if wake and wake["id"] != previous and wake[field] is not None:
                    return wake["id"]
                time.sleep(.1)
            self.fail(f"Task {task} did not reach {field}")

        with self.server():
            task = self.cli("add", "Read a private task instruction", "--to", "jan-dev")["id"]
            review = self.cli("add", "Review", "--needs", task, "--to", "reviewer")["id"]
            self.assertIsNone(self.cli("claim", "--worker", "reviewer", "--task", task))
            wake = wait_wake(task, "queued_ms")
            self.assertIsNone(self.cli("show", task)["wake"]["delivered_ms"])
            self.assertIsNone(self.cli("show", review)["wake"])
            self.assertIsNone(self.cli("claim", "--worker", "other"))
        with self.server():
            listener = subprocess.Popen([CLI, "listen", "--agent", "jan-dev", "--thread", "jan-thread"],
                                        env=self.env)
            try:
                self.assertEqual(wait_wake(task, "delivered_ms"), wake)
                args, prompt = json.loads(log.read_text().splitlines()[0])
                self.assertEqual(args, ["thread", "send", "--", "jan-thread", "-"])
                self.assertNotIn(self.env["TASKBOARD_TOKEN"], prompt)
                self.assertNotIn("private task instruction", prompt)
                self.assertIn(f"claim --worker=jan-dev --wake {wake} --json", prompt)
                self.assertIsNone(self.cli("claim", "--worker", "reviewer", "--wake", wake))
                with concurrent.futures.ThreadPoolExecutor(2) as workers:
                    attempts = list(workers.map(lambda _: self.cli("claim", "--worker", "jan-dev", "--wake", wake),
                                                range(2)))
                winners = [attempt for attempt in attempts if attempt]
                self.assertEqual(len(winners), 1)
                self.assertEqual(winners[0]["id"], task)
                question = self.cli("ask", task, "Ship?", "--claim", winners[0]["claim"])["request"]
                self.assertIsNone(self.cli("claim", "--worker", "jan-dev"))
                self.cli("answer", question["id"], "Yes", "--as", "human")
                again = wait_wake(task, "delivered_ms", previous=wake)
                self.assertIsNone(self.cli("claim", "--worker", "jan-dev", "--wake", wake))
                resumed = self.cli("claim", "--worker", "jan-dev", "--wake", again)
                self.cli("done", task, "--result", "Shipped", "--claim", resumed["claim"])
                self.assertEqual(len(log.read_text().splitlines()), 2)
                self.assertIsNotNone(wait_wake(review, "queued_ms"))
                self.assertIsNone(self.cli("claim", "--worker", "jan-dev"))
            finally:
                listener.terminate()
                listener.wait(timeout=5)

    def test_wake_retry_and_expired_claim_never_reuse_an_old_dispatch(self):
        from unittest.mock import patch
        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from taskboard_core.store import Board, BoardError

        board = Board(self.db)
        task = board.add("Investigate", target="worker")["id"]
        with patch("taskboard_core.store.now_ms") as clock:
            clock.return_value = 1000
            board.queue_wakes()
            first = board.next_wake("worker")["id"]
            self.assertIsNone(board.next_wake("worker"))
            clock.return_value += 60_000
            self.assertEqual(board.next_wake("worker")["id"], first)
            board.ack_wake(first, "worker")
            clock.return_value += 899_999
            self.assertIsNone(board.next_wake("worker"))
            clock.return_value += 1
            self.assertEqual(board.next_wake("worker")["id"], first)
            old = board.claim("worker", wake=first, lease=1)["claim"]
            clock.return_value += 1000
            board.queue_wakes()
            second = board.next_wake("worker")["id"]
            self.assertNotEqual(first, second)
            board.ack_wake(first, "worker")
            self.assertIsNone(board.show(task)["wake"]["delivered_ms"])
            self.assertIsNone(board.claim("worker", wake=first))
            new = board.claim("worker", wake=second)["claim"]
            with self.assertRaises(BoardError) as lost:
                board.done(task, old, "late")
            self.assertEqual(lost.exception.code, "claim_lost")
            board.done(task, new, "finished")
            board.queue_wakes()
            self.assertIsNone(board.next_wake("worker"))

    def test_named_session_receives_question_and_answers(self):
        with self.server() as url:
            task = self.cli("add", "Fix export")["id"]
            client = self.cli("claim", "--worker", "maya")
            private_question = "Send UTC in the filename?"
            request = self.cli("ask", task, private_question, "--claim", client["claim"],
                               "--session", "maya")["request"]
            self.assertEqual(request["destination"], "session:maya")
            for destination in ("slack", "session:leo"):
                poll = Request(url + "/v1/next_notification",
                               data=json.dumps({"destination": destination}).encode(), headers={
                                   "Authorization": "Bearer " + self.env["TASKBOARD_TOKEN"],
                                   "User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0",
                               })
                with urlopen(poll, timeout=5) as response:
                    self.assertIsNone(json.load(response))
            fake = Path(self.db).parent / "t3"
            message = fake.with_name("message")
            fake.write_text(f"#!{sys.executable}\nimport json, sys\nfrom pathlib import Path\n"
                            f"Path({str(message)!r}).write_text(json.dumps([sys.argv[1:], sys.stdin.read()]))\n")
            fake.chmod(0o755)
            self.env["PATH"] = str(fake.parent) + os.pathsep + self.env["PATH"]
            self.env["T3CODE_THREAD_ID"] = "target-thread"
            listener = subprocess.Popen([sys.executable, CLI, "listen", "--session", "maya"], env=self.env)
            try:
                self.wait_for_delivery(task)
                args, prompt = json.loads(message.read_text())
                self.assertEqual(args, ["thread", "send", "--", "target-thread", "-"])
                self.assertIn(f"show {task} --json", prompt)
                self.assertIn(f"answer {request['id']} --as human --via t3 --name maya --file -", prompt)
                self.assertNotIn(private_question, prompt)
                self.assertNotIn(self.env["TASKBOARD_TOKEN"], prompt)
                reopened = self.cli("answer", request["id"], "--as", "human", "--via", "t3",
                                    "--name", "maya", "--file", "-", stdin="Yes.")
                self.assertEqual(reopened["state"], "open")
                reply = self.cli("show", task)["notes"][-1]
                self.assertEqual((reply["actor_type"], reply["author"], reply["via"]), ("human", "maya", "t3"))
            finally:
                listener.terminate()
                listener.wait(timeout=5)

    def wait_for_delivery(self, task):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.cli("show", task)["request"]["notified_ms"] is not None:
                return
            time.sleep(.05)
        self.fail("notification was not acknowledged")


if __name__ == "__main__":
    unittest.main()
