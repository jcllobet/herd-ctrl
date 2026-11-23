import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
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


def _exact_diff(size: int) -> str:
    head = "diff --git a/data.csv b/data.csv\n--- a/data.csv\n+++ b/data.csv\n@@ -0,0 +1 @@\n+"
    return head + "x" * (size - len(head) - 1) + "\n"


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
                    "65,536 bytes": _sized(held["task"], 2, 65536),
                    "a 32,768-byte diff": record(held["task"], 3, diff=_exact_diff(32768))}
        refused = {"201 files": record(held["task"], 4, files=_files(201)),
                   "65,537 bytes": _sized(held["task"], 4, 65537),
                   "a 32,769-byte diff": record(held["task"], 4, diff=_exact_diff(32769))}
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
        self.top = top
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
        self.snaps = snapshot.Snapshots(os.path.join(top, "home"))

    def write(self, files: dict) -> None:
        for path, text in files.items():
            with open(os.path.join(self.root, path), "wb") as out:
                out.write(text if isinstance(text, bytes) else text.encode())

    def person(self) -> tuple:
        names = sorted(n for n in os.listdir(self.root) if n != ".git")
        content = {}
        for name in names:
            if os.path.isfile(os.path.join(self.root, name)):
                with open(os.path.join(self.root, name), "rb") as source:
                    content[name] = source.read()
        return (_git(self.root, "ls-files", "--others"), _git(self.root, "ls-files", "-s"),
                _git(self.root, "diff", "--cached"), _git(self.root, "rev-parse", "HEAD"), content)

    def stored(self) -> str:
        own = os.path.join(tempfile.mkdtemp(dir=self.top), "own.git")
        _git(self.top, "init", "-q", "--bare", own)
        shutil.rmtree(os.path.join(own, "objects"))
        shutil.copytree(os.path.join(self.snaps.project(self.root).store.dir, "objects"), os.path.join(own, "objects"))
        os.remove(os.path.join(own, "objects", "info", "alternates"))
        return "".join(subprocess.run(["git", "cat-file", "--batch-all-objects", "--batch"], cwd=where,
                                      capture_output=True, check=True).stdout.decode("utf-8", "replace")
                       for where in (self.origin, own))

    def test_a_snapshot_holds_the_tasks_changes_leaves_the_persons_work_alone_and_reaches_the_origin(self):
        self.write({".env": "API=hidden-env-value\n", "private.txt": "PRIVATE-LOCAL-COMMIT-NOTE\n"})
        _git(self.root, "add", ".env", "private.txt")
        _git(self.root, "commit", "-q", "-m", "local, never pushed")
        _git(self.root, "checkout", "-q", "-b", "wip")
        self.write({"wip.py": "w = 'PERSON-UNPUSHED-BRANCH'\n"})
        _git(self.root, "add", "wip.py")
        _git(self.root, "commit", "-q", "-m", "a branch never pushed")
        _git(self.root, "checkout", "-q", "main")
        self.write({"stashed.py": "s = 'PERSON-STASH'\n"})
        _git(self.root, "stash", "push", "-q", "-u")
        self.write({"staged.py": "c = 30\n", "unstaged.py": "d = 40\n", "untracked.py": "e = PERSON-UNTRACKED\n",
                    "README.md": "PERSON-EDIT-BEFORE-CLAIM\n", "debug.log": "PERSON-IGNORED-LOG\n"})
        _git(self.root, "add", "staged.py")
        index = os.path.join(self.root, ".git", "index")
        os.utime(index, ns=(os.stat(os.path.join(self.root, "staged.py")).st_mtime_ns,) * 2)
        marker = os.path.join(self.top, "hook-ran")
        with open(os.path.join(self.root, ".git", "config"), "a") as out:
            out.write(f'[filter "x=y"]\n\tclean = "echo filter >> {marker}; cat"\n\tprocess = "echo filter >> {marker}"\n')
        with open(os.path.join(self.root, ".git", "info", "attributes"), "w") as out:
            out.write("* filter=x=y\n")
        os.makedirs(os.path.join(self.root, ".husky"))
        for hook in ("pre-push", "post-index-change", "reference-transaction", "pre-commit"):
            self.write({f".husky/{hook}": f"#!/bin/sh\necho {hook} >> {marker}\nexit 1\n"})
            os.chmod(os.path.join(self.root, ".husky", hook), 0o755)
        _git(self.root, "config", "core.hooksPath", ".husky")
        _git(self.origin, "config", "core.hooksPath", os.devnull)
        with open(os.path.join(self.top, "gitconfig"), "w") as out:
            out.write(f"[core]\n\thooksPath = {os.path.join(self.root, '.husky')}\n")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.path.join(self.top, "gitconfig")}):
            since, baseline = self.snaps.baseline(self.root)
            for name in ("untracked.py", "README.md", ".env", "private.txt", "staged.py"):
                os.utime(os.path.join(self.root, name), (1, 1))
            self.write({"app.py": "a = 10\n", "new.py": "n = 1\n", "unstaged.py": "d = 41\n", ".gitignore": "",
                        "copied.py": "e = PERSON-UNTRACKED\n"})
            os.remove(os.path.join(self.root, "lib.py"))
            attributes = os.path.join(self.root, ".git", "info", "attributes")
            os.rename(attributes, attributes + ".away")
            _git(self.root, "-c", "core.hooksPath=/dev/null", "stash", "apply", "-q")
            _git(self.root, "-c", "core.hooksPath=/dev/null", "checkout", "-q", "wip", "--", "wip.py")
            os.rename(attributes + ".away", attributes)
            before = self.person()
            saved = self.snaps.save(self.root, "t_1", baseline, since)
            landed = self.snaps.push(self.root, "t_1", saved.commit)
        self.assertEqual(self.person(), before)
        self.assertFalse(os.path.exists(marker), open(marker).read() if os.path.exists(marker) else "")
        self.assertEqual((saved.base, landed), (self.base, "refs/pastor/work/t_1"))
        self.assertEqual(sorted((f["path"], f["change"]) for f in saved.files),
                         [(".gitignore", "modified"), ("app.py", "modified"), ("lib.py", "deleted"), ("new.py", "added")])
        self.assertEqual(sorted((w["path"], w["why"]) for w in saved.withheld),
                         [("copied.py", "before_claim"), ("debug.log", "ignored"), ("stashed.py", "before_claim"),
                          ("unstaged.py", "before_claim"), ("wip.py", "before_claim")])
        self.assertEqual((_git(self.origin, "show", f"{saved.commit}:app.py"),
                          _git(self.origin, "show", f"{saved.commit}:staged.py")), ("a = 10\n", "c = 3\n"))
        self.assertEqual(_git(self.origin, "rev-parse", "refs/pastor/work/t_1").strip(), saved.commit)
        for private in ("hidden-env-value", "PRIVATE-LOCAL-COMMIT-NOTE", "PERSON-UNTRACKED", "PERSON-EDIT-BEFORE-CLAIM",
                        "d = 41", "PERSON-UNPUSHED-BRANCH", "PERSON-STASH", "PERSON-IGNORED-LOG"):
            self.assertNotIn(private, self.stored())

    def test_each_hostile_path_is_included_withheld_or_skipped_before_a_byte_leaves(self):
        outside = os.path.join(os.path.dirname(self.root), "outside")
        os.makedirs(outside)
        planted = {"aws": "AKIA" + "IOSFODNN7EXAMPLE", "token": "q8ZtL2vX9mPf4RkW7sYbN3cHd6JgE1uA",
                   "key": "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2", "outside": "TEXT-FROM-OUTSIDE-THE-REPO",
                   "late": "ghp_" + "Zx9Yw8Vu7Ts6Rq5Po4Nm3Lk2Ji1Hg0FeDcBa", "netrc": "netrc-pass-Q7w",
                   "url": "url-pass-R4t", "glpat": "glpat-" + "Ab12Cd34Ef56Gh78Ij90", "slack": "T0001/B0002/XyZ123abc",
                   "pem": "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "npm": "npm_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"}
        with open(os.path.join(outside, "notes.txt"), "w") as out:
            out.write(planted["outside"])
        self.write({".gitattributes": "*.cfg -diff\n"})
        _git(self.root, "add", ".gitattributes")
        _git(self.root, "commit", "-q", "-m", "attributes")
        since, baseline = self.snaps.baseline(self.root)
        os.symlink(os.path.join(outside, "notes.txt"), os.path.join(self.root, "beta.py"))
        os.symlink(outside, os.path.join(self.root, "linkdir"))
        os.link(os.path.join(outside, "notes.txt"), os.path.join(self.root, "linked.txt"))
        os.mkfifo(os.path.join(self.root, "pipe"))
        os.makedirs(os.path.join(self.root, "nested", "inner"))
        os.makedirs(os.path.join(self.root, "d", ".git "))
        _git(os.path.join(self.root, "nested"), "init", "-q")
        self.write({"app.cfg": f'api_key = "{planted["key"]}"\n', "nul.py": b"x = 1\0\npassword = 'Zq8LmN2pR7vX4kT9'\n",
                    "latin.txt": b"caf\xe9\n", "logo.png": b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR", "blob.bin": b"\0\1\2\3",
                    "cloud.py": f"aws = '{planted['aws']}'\n", "settings.py": f'session_token = "{planted["token"]}"\n',
                    ".env": "API=" + planted["token"] + "\n", "id_rsa": "key material\n",
                    ".netrc": f"machine example.com\nlogin me\npassword {planted['netrc']}\n",
                    "deploy.sh": f"git clone https://me:{planted['url']}@example.com/r.git\n",
                    "gitlab.txt": planted["glpat"] + "\n", "slack.txt": f"https://hooks.slack.com/services/{planted['slack']}\n",
                    "key.txt": f"-----BEGIN PRIVATE KEY-----\n{planted['pem']}\n", "npm.txt": planted["npm"] + "\n",
                    "late.py": "".join(f"line_{i} = {i}\n" for i in range(400)) + f"token = '{planted['late']}'\n",
                    "big.txt": "x" * (5 * 1024 * 1024 + 1), "debug.log": planted["token"], "ok.py": "ok = 1\n",
                    '"x': "quote = 1\n", '"app.py"': "quoted = 1\n", "new\nline.py": "newline = 1\n",
                    "~notes.txt": "tilde = 1\n", "nested/inner/edit.py": "inside = 1\n",
                    "report.pdf": b"%PDF-1.4\n%\xe2\xe3\n" + planted["aws"].encode() + b"\n",
                    "slow.txt": "key" * 100_000 + " " + "a." * 100_000, "d/.git /x.txt": "dotgit = 1\n"})
        table = {"ok.py": ("include", None), "beta.py": ("include", None), "linkdir": ("include", None),
                 "logo.png": ("include", None), '"x': ("include", None), '"app.py"': ("include", None),
                 "new\nline.py": ("include", None), "linkdir/notes.txt": ("include", None),
                 "../outside/notes.txt": ("skip", "outside"), ".git/config": ("skip", "outside"),
                 "pipe": ("withhold", "unreadable"), "linked.txt": ("withhold", "hard_link"),
                 "~notes.txt": ("withhold", "unreadable"), "app.cfg": ("withhold", "secret"),
                 "cloud.py": ("withhold", "secret"), "settings.py": ("withhold", "secret"),
                 "late.py": ("withhold", "secret"), "deploy.sh": ("withhold", "secret"),
                 "gitlab.txt": ("withhold", "secret"), "slack.txt": ("withhold", "secret"),
                 "key.txt": ("withhold", "secret"), "npm.txt": ("withhold", "secret"),
                 "nul.py": ("withhold", "binary"), "latin.txt": ("withhold", "binary"), "blob.bin": ("withhold", "binary"),
                 ".env": ("withhold", "never_share"), "id_rsa": ("withhold", "never_share"),
                 ".netrc": ("withhold", "never_share"), "big.txt": ("withhold", "too_large"),
                 "report.pdf": ("withhold", "secret"), "slow.txt": ("include", None)}
        for path, verdict in table.items():
            with self.subTest(path):
                began = time.monotonic()
                decided = snapshot.decide(self.root, path)
                self.assertLess(time.monotonic() - began, 5)
                self.assertEqual(decided[1:3], verdict)
                self.assertNotIn(planted["outside"].encode(), decided.data or b"")
        with self.subTest("a folder swapped for a link while it is read"):
            os.makedirs(os.path.join(self.root, "swap"))
            self.write({"swap/f.txt": "swap = 1\n"})
            stop = threading.Event()

            def flip():
                while not stop.is_set():
                    os.rename(os.path.join(self.root, "swap"), os.path.join(self.root, "swap.real"))
                    os.symlink(outside, os.path.join(self.root, "swap"))
                    os.remove(os.path.join(self.root, "swap"))
                    os.rename(os.path.join(self.root, "swap.real"), os.path.join(self.root, "swap"))
            flipper = threading.Thread(target=flip)
            flipper.start()
            try:
                seen = {(v.verdict, v.data) for v in (snapshot.decide(self.root, "swap/f.txt") for _ in range(3000))}
            finally:
                stop.set()
                flipper.join()
            self.assertEqual(seen - {("include", b"swap = 1\n"), ("include", None)}, set())
        saved = self.snaps.save(self.root, "t_2", baseline, since)
        self.assertEqual(self.snaps.push(self.root, "t_2", saved.commit), "refs/pastor/work/t_2")
        self.assertEqual(sorted(f["path"] for f in saved.files),
                         sorted(['"app.py"', '"x', "beta.py", "linkdir", "logo.png", "new\nline.py", "ok.py",
                                 "slow.txt", "swap/f.txt"]))
        self.assertEqual((_git(self.origin, "show", f"{saved.commit}:app.py"),
                          _git(self.origin, "show", f'{saved.commit}:"app.py"')), ("a = 1\n", "quoted = 1\n"))
        expected = [(snapshot.decide(self.root, p).path, why) for p, (verdict, why) in table.items()
                    if verdict == "withhold" and p != "pipe"]
        self.assertEqual(sorted((w["path"], w["why"]) for w in saved.withheld),
                         sorted(expected + [("nested", "nested_repo"), ("d/.git /x.txt", "unreadable")]))
        made = snapshot.work_record(saved, task="t_2", repo="github.com/x/y", seq=1, kind="paused", agent="jesus",
                                    harness="claude-code", note="half done", snap=None, reason="usage_limit")
        for value in (*planted.values(), "Zq8LmN2pR7vX4kT9", "key material", "inside = 1"):
            self.assertNotIn(value, self.stored() + saved.diff + json.dumps(made))
        crowded = saved._replace(files=[{**saved.files[0], "path": f"{'d' * 900}/{i}.py"} for i in range(200)],
                                 withheld=[{"path": f"{'w' * 900}/{i}.py", "why": "secret"} for i in range(200)])
        made = snapshot.work_record(crowded, task="t_2", repo="github.com/x/y", seq=1, kind="paused", agent="jesus",
                                    harness="claude-code", note="n" * 4000, snap=None, reason="usage_limit")
        self.assertLessEqual(record_bytes(made), 65536)

    def test_a_snapshot_is_built_on_what_the_origin_has_now(self):
        self.write({"data.txt": "PURGED-FROM-ORIGIN\n"})
        _git(self.root, "add", "data.txt")
        _git(self.root, "commit", "-q", "-m", "a commit the origin later drops")
        _git(self.root, "push", "-q", "origin", "main")
        since, baseline = self.snaps.baseline(self.root)
        _git(self.origin, "update-ref", "refs/heads/main", self.base)
        _git(self.origin, "reflog", "expire", "--expire=now", "--all")
        _git(self.origin, "gc", "-q", "--prune=now")
        self.write({"app.py": "a = 13\n"})
        saved = self.snaps.save(self.root, "t_5", baseline, since)
        self.assertEqual(self.snaps.push(self.root, "t_5", saved.commit), "refs/pastor/work/t_5")
        self.assertEqual((saved.base, [f["path"] for f in saved.files]), (self.base, ["app.py"]))
        self.assertNotIn("PURGED-FROM-ORIGIN", self.stored())

    def test_more_changed_files_than_a_snapshot_holds_are_withheld_by_name_without_being_read(self):
        self.write({f"mine_{i}.txt": f"PERSON-UNREAD-{i}\n" for i in range(4)})
        with mock.patch.object(snapshot, "MAX_READS", 2):
            since, baseline = self.snaps.baseline(self.root)
        self.write({f"gen_{i}.py": f"generated = {i}\n" for i in range(5)})
        with mock.patch.object(snapshot, "MAX_PATHS", 3):
            saved = self.snaps.save(self.root, "t_4", baseline, since)
        self.assertEqual([f["path"] for f in saved.files], ["gen_0.py", "gen_1.py", "gen_2.py"])
        self.assertEqual(saved.withheld, [{"path": "gen_3.py", "why": "too_many"}, {"path": "gen_4.py", "why": "too_many"}])
        self.assertNotIn("generated = 4", self.stored())

    def test_a_push_the_origin_refuses_under_refs_pastor_lands_on_a_branch(self):
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        with open(hook, "w") as out:
            out.write("#!/bin/sh\nif grep -q ' refs/pastor/'; then exit 1; fi\n")
        os.chmod(hook, 0o755)
        since, baseline = self.snaps.baseline(self.root)
        self.write({"app.py": "a = 12\n"})
        saved = self.snaps.save(self.root, "t_3", baseline, since)
        self.assertEqual(self.snaps.push(self.root, "t_3", saved.commit), "refs/heads/pastor/work/t_3")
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
                self.edit(session, path, f"def refund(amount):\n    return amount\n\n\n{path[:-3]} = True\n")
                pushed = self.wait_for(lambda: self.ref(task))
                if restart:
                    self.daemon.close()
                follow_step(self.hub.db)
                self.hub.db.board._call("POST", f"/tasks/{self.task(task)['board_task']}/cancel", {"reason": "elsewhere"})
                follow_step(self.hub.db)
                self.assertEqual(self.task(task)["state"], "canceled")
                late_text = f"def refund(amount):\n    assert amount > 0\n    return amount\n\n\n{path[:-3]} = True\n"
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
