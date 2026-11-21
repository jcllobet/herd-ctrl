import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from taskboard_core.native import run_one, stop_process
    from taskboard_core.store import Board, BoardError


class NativeWorkers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.board = Board(self.root / "board.db")
        self.repo = self.root / "checkout with spaces"
        self.repo.mkdir()
        self.env = {**os.environ, "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                    "TASKBOARD_TOKEN": "test-secret", "TASKBOARD_CLAIM": "stale-secret"}

    def install(self, name, body):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n" + body)
        path.chmod(0o755)
        return str(path)

    def once(self, runtime, status=0):
        run = subprocess.run([sys.executable, ROOT / "taskboard", "--db", self.board.db, "work",
                              "--agent", "jan", "--runtime", runtime, "--cwd", self.repo, "--once", "--json"],
                             text=True, capture_output=True, env=self.env, timeout=10)
        self.assertEqual(run.returncode, status, run.stderr)
        return json.loads(run.stdout)

    def test_native_cli_claims_only_addressed_work_and_resumes_from_board_history(self):
        self.board.add("someone else's work", target="other")
        self.board.add("shared work")
        for runtime, args in (("pi", ["--print"]), ("codex", ["exec", "-"]),
                              ("claude", ["--print", "--output-format", "text"])):
            with self.subTest(runtime=runtime):
                self.install(runtime, """
import json, os, sys
from pathlib import Path
text = sys.stdin.read()
assert 'test-secret' not in text and 'stale-secret' not in text
assert not any(k.startswith('TASKBOARD_') for k in os.environ)
Path("args.json").write_text(json.dumps(sys.argv[1:]))
print(json.dumps({"done":"Used UTC"} if "Use UTC." in text else {"ask":"Which timezone?"}))
""")
                task = self.board.add("Resolve timezone", target="jan")["id"]
                pending = self.once(runtime)
                self.assertEqual(pending["state"], "waiting_for_human")
                self.assertEqual(json.loads((self.repo / "args.json").read_text()), args)
                self.board.answer(pending["request"]["id"], "Use UTC.", actor_type="human")
                self.assertEqual(self.once(runtime)["result"], "Used UTC")
                detail = self.board.show(task)
                self.assertEqual(detail["notes"][-1]["author"], "jan")
                self.assertIsNone(detail["wake"])
                self.assertIsNone(self.once(runtime))

    def test_invalid_output_and_nonzero_exit_fail_the_claim(self):
        for body, reason in (('print("Finished")', "invalid outcome"),
                             ('raise SystemExit(4)', "status 4"),
                             ('print(\'{"fail":"Tests failed"}\')', "Tests failed")):
            self.install("pi", body)
            self.board.add("Build", target="jan")
            result = self.once("pi", status=1)
            self.assertEqual(result["state"], "failed")
            self.assertIn(reason, result["result"])

    def test_lost_lease_stops_running_process_and_fences_results(self):
        exe = self.install("pi", "import time\ntime.sleep(30)")
        task = self.board.add("Wait", target="jan")["id"]
        refreshed = []

        def operation(name, **args):
            if name == "renew":
                refreshed.append(args["task"])
                raise BoardError("claim_lost", "claim replaced")
            return getattr(self.board, name)(**args)

        with patch("taskboard_core.native.stop_process", wraps=stop_process) as stop:
            with patch("taskboard_core.native.DEFAULT_LEASE_SECONDS", 1), self.assertRaises(BoardError):
                run_one(operation, "jan", [exe], self.repo)
        self.assertEqual(refreshed, [task])
        with self.assertRaises(ProcessLookupError):
            os.kill(stop.call_args.args[0].pid, 0)
        self.assertIsNone(self.board.show(task)["result"])
