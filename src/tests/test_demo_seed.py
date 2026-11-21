import ast
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SETUP = Path(__file__).resolve().parents[1] / "demo" / "setup_demo.sh"


class DemoSeedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._folder = tempfile.TemporaryDirectory()
        cls.root = Path(cls._folder.name)
        cls.global_config = cls.root / "home" / ".gitconfig"
        cls.env = {**os.environ, "HOME": str(cls.root / "home"), "GIT_CONFIG_GLOBAL": str(cls.global_config),
                   "GIT_CONFIG_NOSYSTEM": "1"}
        cls.demo = cls.root / "demo"
        cls.setup_output = cls.setup()
        cls.remote = (cls.demo / "remote.git").resolve()
        cls.clones = {owner: cls.demo / f"{owner}-proj" for owner in ("jesus", "jan")}

    @classmethod
    def tearDownClass(cls):
        cls._folder.cleanup()

    @classmethod
    def setup(cls) -> str:
        done = subprocess.run(["bash", str(SETUP), str(cls.demo)], env=cls.env, capture_output=True, text=True)
        if done.returncode != 0:
            raise AssertionError(f"setup_demo.sh failed: {done.stderr}")
        return done.stdout

    def git(self, clone: Path, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(clone), "-c", "commit.gpgsign=false", *args],
                              env=self.env, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def test_both_clones_share_one_origin(self):
        origins = {owner: self.git(clone, "remote", "get-url", "origin") for owner, clone in self.clones.items()}
        self.assertEqual(origins, {"jesus": str(self.remote), "jan": str(self.remote)})
        self.assertEqual(self.git(self.remote, "rev-parse", "--is-bare-repository"), "true")

    def test_each_clone_commits_as_its_owner_without_global_config(self):
        for owner, name in (("jesus", "Jesus"), ("jan", "Jan")):
            with self.subTest(owner=owner):
                self.assertEqual(self.git(self.clones[owner], "config", "--local", "user.name"), name)
                self.assertEqual(self.git(self.clones[owner], "config", "--local", "user.email"),
                                 f"{owner}@pastor-demo.invalid")
        self.assertFalse(self.global_config.exists())

    def test_the_payments_tests_pass_in_each_clone(self):
        for owner, clone in self.clones.items():
            with self.subTest(owner=owner):
                done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=clone,
                                      env={**self.env, "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("OK", done.stderr)

    def test_refund_is_a_top_level_function_in_src_payments(self):
        for owner, clone in self.clones.items():
            with self.subTest(owner=owner):
                tree = ast.parse((clone / "src" / "payments.py").read_text(encoding="utf-8"))
                self.assertIn("refund", [node.name for node in tree.body if isinstance(node, ast.FunctionDef)])

    def test_a_pushed_commit_reaches_the_other_clone_and_a_rerun_keeps_it(self):
        jesus, jan = self.clones["jesus"], self.clones["jan"]
        (jesus / "NOTES.md").write_text("refund reasons go in the CSV\n", encoding="utf-8")
        self.git(jesus, "add", "NOTES.md")
        self.git(jesus, "commit", "-q", "-m", "Note refund reasons")
        self.git(jesus, "push", "-q", "origin", "main")
        self.git(jan, "pull", "-q", "--ff-only")
        self.assertEqual(self.git(jan, "log", "-1", "--format=%an %s"), "Jesus Note refund reasons")

        self.assertEqual(self.setup(), self.setup_output)
        self.assertEqual(self.git(jesus, "log", "-1", "--format=%s"), "Note refund reasons")
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", "main"), "Note refund reasons")


if __name__ == "__main__":
    unittest.main()
