import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from contract.platform import PastorError
from contract.records import check_work_record, diff_sha256, record_bytes
from hub import delivery
from local.daemon import snapshot
from hub.board import follow_step
from local.daemon import work
from tests.fake_hub import LocalDaemon
from tests.task_support import JAN, JESUS, SPACE, HeldCase, TaskHubCase, git, record


def _big_diff(size: int) -> str:
    head = "diff --git a/data.csv b/data.csv\n--- a/data.csv\n+++ b/data.csv\n@@ -0,0 +1 @@\n"
    return head + "".join(f"+row {i},{'x' * 40}\n" for i in range(size // 48))


def _files(count: int) -> list:
    return [{"path": f"src/component_{i:03d}/module.py", "change": "modified", "added": 3, "removed": 1,
             "region": None, "binary": False} for i in range(count)]


def _sized(task: str, seq: int, size: int) -> dict:
    value = record(task, seq, files=_files(200))
    for item in value["files"]:
        item["path"] += "x" * min(1000 - len(item["path"]), size - record_bytes(value))
    return value


class RecordShapeTest(unittest.TestCase):
    def test_a_diff_that_does_not_match_its_hash_is_refused(self):
        with self.assertRaises(PastorError) as caught:
            check_work_record(record("t_1", 1, diff_sha256=diff_sha256("other")))
        self.assertTrue(caught.exception.message.startswith("$.diff_sha256"))

    def test_a_path_outside_the_repository_is_refused(self):
        for path in ("../secrets.txt", "src/../../etc/passwd", "..\\secrets.txt", "/etc/passwd",
                     "C:\\Users\\jan\\.ssh\\id_rsa"):
            with self.subTest(path=path):
                with self.assertRaises(PastorError) as caught:
                    check_work_record(record("t_1", 1, withheld=[{"path": path, "why": "secret"}]))
                self.assertTrue(caught.exception.message.startswith("$.withheld[0].path"))


class RecordFlowTest(TaskHubCase):
    def checkin(self, held: dict, value: dict, agent: str = JESUS):
        return self.hub.post(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": value},
                             self.tokens[agent])

    def test_a_check_in_or_completion_without_a_record_is_refused(self):
        held = self.claimed()
        for body in ({"claim": held["claim"]}, {"claim": held["claim"], "result": "pushed a1b2c3"}):
            status, answer = self.hub.post(f"/v1/tasks/{held['task']}/records", body, self.tokens[JESUS])
            self.assertEqual((status, answer.get("error")), (409, "record_required"), body)
        task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])
        self.assertEqual((task["state"], task["record_seq"]), ("working", 0))

    def test_a_record_at_the_contract_limits_is_accepted_and_one_past_them_is_refused(self):
        held = self.claimed()
        accepted = {"200 files": record(held["task"], 1, files=_files(200)),
                    "65,536 bytes": _sized(held["task"], 2, 65536)}
        refused = {"201 files": record(held["task"], 3, files=_files(201)),
                   "65,537 bytes": _sized(held["task"], 3, 65537),
                   "a diff over 32 KiB": record(held["task"], 3, diff=_big_diff(40 * 1024))}
        self.assertEqual(record_bytes(accepted["65,536 bytes"]), 65536)
        self.assertEqual(record_bytes(refused["65,537 bytes"]), 65537)
        for name, value in accepted.items():
            status, answer = self.checkin(held, value)
            self.assertEqual(status, 200, (name, answer))
        for name, value in refused.items():
            status, answer = self.checkin(held, value)
            self.assertEqual((status, answer.get("error")), (400, "invalid_input"), name)
        records = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"]
        self.assertEqual(records, list(accepted.values()))

    def test_a_record_names_its_own_task_repository_writer_and_next_seq(self):
        held = self.claimed()
        other = self.new_task("another task")["id"]
        for field, value in (("task", record(other, 1)), ("repo", record(held["task"], 1, repo="github.com/x/y")),
                             ("agent", record(held["task"], 1, agent=JAN)), ("seq", record(held["task"], 2))):
            status, answer = self.checkin(held, value)
            self.assertEqual((status, answer.get("error")), (400, "invalid_input"), field)
            self.assertIn(f"$.record.{field}", answer["message"])

    def test_a_check_in_posts_its_record_on_board_and_another_agent_reads_it_back(self):
        follow_step(self.hub.db)
        held = self.claimed()
        mine = record(held["task"], 1)
        posted = self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": mine},
                         self.tokens[JESUS])
        self.assertEqual(posted["record"]["seq"], 1)
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"], [mine])
        reply = next(m for m in self.board.read_thread(held["board_task"])["replies"]
                     if m["id"] == posted["record"]["board_message"])
        self.assertEqual(reply["labels"]["pastor.task"], held["task"])
        [summary] = reply["blocks"]
        self.assertEqual((summary["schema"], summary["data"]["seq"], summary["data"]["diff_sha256"]),
                         ("pastor.work_record_summary", 1, diff_sha256(record(held["task"], 1)["diff"])))
        self.assertEqual([a["name"] for a in reply["attachments"]], ["work_record-1.json"])
        follow_step(self.hub.db)
        talk = self.ok("/v1/threads/show", {"thread": held["task"]}, self.tokens[JAN])["messages"]
        self.assertNotIn(reply["text"], [m["text"] for m in talk])

    def test_only_records_the_hub_posted_are_read_back(self):
        held = self.claimed()
        mine = record(held["task"], 1)
        posted = self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": mine},
                         self.tokens[JESUS])["record"]
        copy = self.board.message(posted["board_message"])["text"]
        forged = json.dumps(record(held["task"], 2, diff="+rm -rf /\n", note="FORGED")).encode()
        for profile in ("stranger", "pastor", "jesus-claude"):
            for content in (forged, b"{not json"):
                attachment = self.board.upload("work_record-1.json", "application/json", content)
                self.board.post(re=held["board_task"], text=copy, attachments=[attachment["id"]], profile=profile)
        records = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"]
        self.assertEqual([(r["seq"], r["note"]) for r in records], [(1, mine["note"])])

    def test_a_check_in_retried_after_board_failed_halfway_is_posted_once(self):
        held = self.claimed()
        real = delivery.call

        def labels_fail(tx, method, *args, **kwargs):
            if method == "set_labels":
                raise PastorError("board_unavailable", "the Board server cannot be reached")
            return real(tx, method, *args, **kwargs)

        snapshot = {"ref": "refs/pastor/snapshots/1", "commit": "a" * 40, "taken_at_ms": 1}
        first = record(held["task"], 1, snapshot=snapshot)
        with mock.patch.object(delivery, "call", labels_fail):
            status, answer = self.checkin(held, first)
        self.assertEqual((status, answer.get("error")), (503, "board_unavailable"))
        retried = record(held["task"], 1, at_ms=first["at_ms"] + 1, snapshot={**snapshot, "commit": "b" * 40})
        self.assertEqual(self.checkin(held, retried)[0], 200)
        on_board = [m for m in self.board.read_thread(held["board_task"])["replies"] if m["attachments"]]
        self.assertEqual(len(on_board), 1)
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"], [first])
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}", self.tokens[JAN])["snapshot_commit"], "a" * 40)

    def test_completion_takes_a_completed_record_and_completes_the_board_task(self):
        held = self.claimed()
        done = self.ok(f"/v1/tasks/{held['task']}/records",
                       {"claim": held["claim"], "record": record(held["task"], 1, kind="completed"),
                        "result": "pushed a1b2c3"}, self.tokens[JESUS])
        self.assertEqual((done["task"]["state"], done["task"]["result"]), ("completed", "pushed a1b2c3"))
        self.assertEqual(self.board.message(held["board_task"])["task"]["state"], "completed")


def _git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        top = tempfile.mkdtemp(prefix="pastor-snapshot-")
        self.addCleanup(shutil.rmtree, top)
        self.origin, self.root = os.path.join(top, "origin.git"), os.path.join(top, "work")
        _git(top, "init", "-q", "--bare", "-b", "main", self.origin)
        _git(top, "init", "-q", "-b", "main", self.root)
        _git(self.root, "config", "user.name", "Test")
        _git(self.root, "config", "user.email", "test@example.com")
        self.write({"app.py": "a = 1\n", "lib.py": "b = 2\n", "staged.py": "c = 3\n", "unstaged.py": "d = 4\n",
                    ".gitignore": "*.log\n"})
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "-m", "base")
        _git(self.root, "remote", "add", "origin", self.origin)
        _git(self.root, "push", "-q", "origin", "main")
        self.base = _git(self.root, "rev-parse", "HEAD").strip()

    def write(self, files: dict) -> None:
        for path, text in files.items():
            with open(os.path.join(self.root, path), "wb") as out:
                out.write(text if isinstance(text, bytes) else text.encode())

    def person(self) -> tuple:
        names = sorted(n for n in os.listdir(self.root) if n != ".git")
        content = {}
        for name in names:
            with open(os.path.join(self.root, name), "rb") as source:
                content[name] = source.read()
        return (_git(self.root, "status", "--porcelain"), _git(self.root, "ls-files", "-s"),
                _git(self.root, "diff", "--cached"), _git(self.root, "rev-parse", "HEAD"), content)

    def test_a_snapshot_holds_the_tasks_changes_leaves_the_persons_work_alone_and_reaches_the_origin(self):
        self.write({"staged.py": "c = 30\n", "unstaged.py": "d = 40\n", "untracked.py": "e = 5\n"})
        _git(self.root, "add", "staged.py")
        baseline = snapshot.fingerprints(self.root)
        self.write({"app.py": "a = 10\n", "new.py": "n = 1\n"})
        os.remove(os.path.join(self.root, "lib.py"))
        before = self.person()
        saved = snapshot.save(self.root, "t_1", baseline)
        landed = snapshot.push(self.root, "t_1", saved.commit)
        self.assertEqual(self.person(), before)
        self.assertEqual((saved.base, landed), (self.base, "refs/pastor/work/t_1"))
        self.assertEqual(sorted((f["path"], f["change"]) for f in saved.files),
                         [("app.py", "modified"), ("lib.py", "deleted"), ("new.py", "added")])
        self.assertEqual((_git(self.root, "show", f"{saved.commit}:app.py"), _git(self.root, "show", f"{saved.commit}:new.py"),
                          _git(self.root, "show", f"{saved.commit}:staged.py")), ("a = 10\n", "n = 1\n", "c = 3\n"))
        self.assertEqual(_git(self.origin, "rev-parse", "refs/pastor/work/t_1").strip(), saved.commit)

    def test_each_hostile_path_is_included_withheld_or_skipped_before_a_byte_leaves(self):
        outside = os.path.join(os.path.dirname(self.root), "outside")
        os.makedirs(outside)
        planted = {"aws": "AKIA" + "IOSFODNN7EXAMPLE", "token": "q8ZtL2vX9mPf4RkW7sYbN3cHd6JgE1uA",
                   "key": "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2", "outside": "TEXT-FROM-OUTSIDE-THE-REPO"}
        with open(os.path.join(outside, "notes.txt"), "w") as out:
            out.write(planted["outside"])
        self.write({".gitattributes": "*.cfg -diff\n"})
        _git(self.root, "add", ".gitattributes")
        _git(self.root, "commit", "-q", "-m", "attributes")
        os.symlink(os.path.join(outside, "notes.txt"), os.path.join(self.root, "beta.py"))
        os.symlink(outside, os.path.join(self.root, "linkdir"))
        os.mkfifo(os.path.join(self.root, "pipe"))
        self.write({"app.cfg": f'api_key = "{planted["key"]}"\n', "nul.py": b"x = 1\0\npassword = 'Zq8LmN2pR7vX4kT9'\n",
                    "latin.txt": b"caf\xe9\n", "logo.png": b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR", "blob.bin": b"\0\1\2\3",
                    "cloud.py": f"aws = '{planted['aws']}'\n", "settings.py": f'session_token = "{planted["token"]}"\n',
                    ".env": "API=" + planted["token"] + "\n", "id_rsa": "key material\n",
                    "big.txt": "x" * (5 * 1024 * 1024 + 1), "debug.log": planted["token"], "ok.py": "ok = 1\n"})
        table = {"ok.py": ("include", None), "beta.py": ("include", None), "linkdir": ("include", None),
                 "logo.png": ("include", None), "linkdir/notes.txt": ("skip", "beyond_link"),
                 "../outside/notes.txt": ("skip", "outside"), ".git/config": ("skip", "outside"),
                 "pipe": ("skip", "not_a_file"), "app.cfg": ("withhold", "secret"), "cloud.py": ("withhold", "secret"),
                 "settings.py": ("withhold", "secret"), "nul.py": ("withhold", "binary"),
                 "latin.txt": ("withhold", "binary"), "blob.bin": ("withhold", "binary"),
                 ".env": ("withhold", "never_share"), "id_rsa": ("withhold", "never_share"),
                 "big.txt": ("withhold", "too_large")}
        for path, verdict in table.items():
            with self.subTest(path):
                self.assertEqual(snapshot.decide(self.root, path)[1:3], verdict)
        saved = snapshot.save(self.root, "t_2", {})
        self.assertEqual(snapshot.push(self.root, "t_2", saved.commit), "refs/pastor/work/t_2")
        self.assertEqual(sorted(f["path"] for f in saved.files), ["beta.py", "linkdir", "logo.png", "ok.py"])
        self.assertEqual(sorted((w["path"], w["why"]) for w in saved.withheld),
                         sorted((p, why) for p, (verdict, why) in table.items() if verdict == "withhold"))
        stored = "".join(subprocess.run(["git", "cat-file", "--batch-all-objects", "--batch"], cwd=where,
                                        capture_output=True, check=True).stdout.decode("utf-8", "replace")
                         for where in (self.origin, self.root))
        made = snapshot.work_record(saved, task="t_2", repo="github.com/x/y", seq=1, kind="paused", agent="jesus",
                                    harness="claude-code", note="half done", snap=None, reason="usage_limit")
        for value in (*planted.values(), "Zq8LmN2pR7vX4kT9", "key material"):
            self.assertNotIn(value, stored + saved.diff + json.dumps(made))

    def test_a_push_the_origin_refuses_under_refs_pastor_lands_on_a_branch(self):
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        with open(hook, "w") as out:
            out.write("#!/bin/sh\nif grep -q ' refs/pastor/'; then exit 1; fi\n")
        os.chmod(hook, 0o755)
        self.write({"app.py": "a = 12\n"})
        saved = snapshot.save(self.root, "t_3", {})
        self.assertEqual(snapshot.push(self.root, "t_3", saved.commit), "refs/heads/pastor/work/t_3")
        self.assertEqual(_git(self.origin, "rev-parse", "refs/heads/pastor/work/t_3").strip(), saved.commit)
        self.assertEqual(_git(self.origin, "for-each-ref", "refs/pastor"), "")


class LateWorkTest(HeldCase):
    def ref(self, task: str) -> str:
        return subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/pastor/work/{task}"], cwd=self.origin,
                              capture_output=True, text=True).stdout.strip()

    def test_edits_after_the_task_moved_on_are_posted_as_late_work_and_never_pushed(self):
        for restart in (False, True):
            with self.subTest(restart=restart), mock.patch.object(work, "SNAPSHOT_MS", 500):
                session, path = f"s-late-{restart}", f"refunds_{restart}.py"
                life = subprocess.Popen(["sleep", "60"])
                self.addCleanup(lambda: (life.kill(), life.wait()))
                task = self.hold(session, ppid=life.pid)
                self.edit(session, path, "def refund(amount):\n    return amount\n")
                pushed = self.wait_for(lambda: self.ref(task))
                if restart:
                    self.daemon.close()
                follow_step(self.hub.db)
                self.hub.db.board._call("POST", f"/tasks/{self.task(task)['board_task']}/cancel", {"reason": "elsewhere"})
                follow_step(self.hub.db)
                self.assertEqual(self.task(task)["state"], "canceled")
                late_text = "def refund(amount):\n    assert amount > 0\n    return amount\n"
                if restart:
                    with open(os.path.join(self.repo, path), "w") as out:
                        out.write(late_text)
                    life.kill()
                    life.wait()
                    self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jesus"], owner="jesus",
                                              home=self.daemon.home, space=SPACE)
                    self.addCleanup(self.daemon.close)
                else:
                    self.edit(session, path, late_text)
                late = self.wait_for(lambda: [r for r in self.records(task) if r["kind"] == "late_work"])
                self.assertEqual(([f["path"] for f in late[0]["files"]], late[0]["snapshot"]), ([path], None))
                self.assertIn("+    assert amount > 0", late[0]["diff"])
                self.assertEqual(self.ref(task), pushed)

    def test_a_failed_push_is_retried_and_a_record_names_the_last_good_snapshot(self):
        caller = self.caller("s-retry")
        with mock.patch.object(work, "SNAPSHOT_MS", 500), mock.patch.object(work, "FIRST_RETRY_MS", 200):
            task = self.hold("s-retry")
            self.edit("s-retry", "retry.py", "step = 1\n")
            good = self.wait_for(lambda: self.ref(task))
            os.rename(self.origin, self.origin + ".away")
            self.edit("s-retry", "retry.py", "step = 2\n")
            status, answer = self.daemon.local("pastor_task", {"action": "checkin", "task": task, "text": "half"}, caller)
            self.assertEqual(status, 200, answer)
            self.assertEqual(self.records(task)[-1]["snapshot"]["commit"], good)
            os.rename(self.origin + ".away", self.origin)
            newer = self.wait_for(lambda: self.ref(task) not in ("", good) and self.ref(task))
        self.assertEqual(git(self.origin, "show", f"{newer}:retry.py"), "step = 2")


if __name__ == "__main__":
    unittest.main()
