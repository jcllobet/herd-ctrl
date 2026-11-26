import os
import subprocess
import unittest
from unittest import mock

from contract.platform import now_ms
from hub.watcher import watch_tick
from local.daemon.model import agent_id
from local.install import install_pre_push, remove_pre_push
from tests.fake_hub import LocalDaemon
from tests.task_support import SPACE, HeldCase, git
from tests.test_flow_file_intent import PAYMENTS, SOURCE, edit


class MainlineCase(HeldCase):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, "src"))
        with open(os.path.join(self.repo, PAYMENTS), "w") as out:
            out.write(SOURCE)
        git(self.repo, "add", PAYMENTS)
        git(self.repo, "commit", "-q", "-m", "payments")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.other = os.path.join(self.folder, "other")
        git(self.folder, "clone", "-q", self.origin, self.other)
        for key, value in (("user.name", "Jan"), ("user.email", "jan@example.com")):
            git(self.other, "config", key, value)
        self.jan = LocalDaemon(self.hub.url, self.hub.owner_tokens["jan"], owner="jan",
                               home=os.path.join(self.folder, "jan-home"), space=SPACE)
        self.addCleanup(self.jan.close)

    def tool(self, daemon: LocalDaemon, session: str, cwd: str, call: dict) -> str:
        body = {**self.payload(session, "session_start"), "cwd": cwd, "hook_event_name": "PreToolUse", **call}
        reply = daemon.hook("/hook/pre-tool", body, ppid=str(os.getpid()))
        return (reply.get("hookSpecificOutput") or {}).get("permissionDecisionReason", "") if reply else ""

    def held(self) -> list:
        status, body = self.hub.get(f"/v1/intents?repo={SPACE}", self.hub.owner_tokens["jesus"])
        self.assertEqual(status, 200, body)
        return [(i["region"], i["holder"]) for i in body["intents"]]

    def duties(self, daemon: LocalDaemon) -> None:
        work = daemon.daemon.work
        work.ask(work.duties)

    def write(self, root: str, old: str, new: str) -> None:
        path = os.path.join(root, PAYMENTS)
        with open(path) as file:
            text = file.read()
        with open(path, "w") as out:
            out.write(text.replace(old, new))


class ReleaseOnMainTest(MainlineCase):
    def test_an_intent_is_released_only_once_its_commit_is_on_origin_main_and_the_next_holder_pulls_first(self):
        jesus, jan = agent_id("jesus", "claude-code", "s-a"), agent_id("jan", "claude-code", "s-j")
        task = self.hold("s-a")
        refund = ("    return amount\n", "    return -amount\n")
        self.assertEqual(self.tool(self.daemon, "s-a", self.repo, edit(*refund, os.path.join(self.repo, PAYMENTS))), "")
        self.write(self.repo, *refund)
        git(self.repo, "commit", "-q", "-am", "refund negates")
        self.duties(self.daemon)
        self.assertEqual(self.held(), [("refund", jesus)])
        self.write(self.repo, "    return -amount\n", "    return -abs(amount)\n")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.duties(self.daemon)
        self.assertEqual(self.held(), [("refund", jesus)])
        status, refused = self.daemon.local("pastor_task", {"action": "complete", "task": task, "text": "done"},
                                            self.caller("s-a"))
        self.assertEqual(status, 409, refused)
        self.assertIn(f"{PAYMENTS}#refund", refused["message"])
        git(self.repo, "stash", "-q")
        status, refused = self.daemon.local("pastor_task", {"action": "complete", "task": task, "text": "done"},
                                            self.caller("s-a"))
        self.assertEqual(status, 409, refused)
        git(self.repo, "stash", "pop", "-q")
        git(self.repo, "commit", "-q", "-am", "refund is never positive")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.duties(self.daemon)
        self.assertEqual(self.held(), [])
        self.jan.hook("/hook/session", {**self.payload("s-j", "session_start"), "cwd": self.other},
                      ppid=str(os.getpid()))
        status, task = self.jan.local("pastor_task", {"action": "create", "text": "Refund in cents"}, self.caller("s-j"))
        self.assertEqual(status, 200, task)
        self.assertEqual(self.jan.local("pastor_task", {"action": "claim", "task": task["id"]}, self.caller("s-j"))[0], 200)
        cents = edit("    return amount\n", "    return amount * 100\n", os.path.join(self.other, PAYMENTS))
        self.assertIn("pull first", self.tool(self.jan, "s-j", self.other, cents))
        self.assertEqual(self.held(), [("refund", jan)])
        git(self.other, "pull", "-q", "--rebase", "origin", "main")
        later = edit("    return -abs(amount)\n", "    return -abs(amount) * 100\n", os.path.join(self.other, PAYMENTS))
        self.assertEqual(self.tool(self.jan, "s-j", self.other, later), "")


class PrePushTest(MainlineCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"PASTOR_PARK_S": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def install(self, daemon: LocalDaemon, root: str) -> None:
        with mock.patch.dict(os.environ, {"PASTOR_HOME": daemon.home}):
            install_pre_push(root, daemon.url)

    def push(self, root: str, file_change: tuple) -> subprocess.CompletedProcess:
        git(root, "fetch", "-q", "origin")
        git(root, "reset", "-q", "--hard", "origin/main")
        self.write(root, *file_change)
        git(root, "commit", "-q", "-am", "change")
        return subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=root, capture_output=True, text=True)

    def test_a_push_to_main_is_refused_when_it_changes_another_tasks_region_or_a_former_controllers_work(self):
        hooks = os.path.join(self.other, ".git", "hooks")
        with open(os.path.join(hooks, "pre-push"), "w") as out:
            out.write(f"#!/bin/sh\ncat > /dev/null\necho ran >> {self.folder}/their-hook.log\n")
        os.chmod(os.path.join(hooks, "pre-push"), 0o755)
        self.install(self.jan, self.other)
        self.install(self.daemon, self.repo)
        task = self.hold("s-a")
        self.assertEqual(self.tool(self.daemon, "s-a", self.repo, edit("    return amount\n", "    return -amount\n",
                                                                       os.path.join(self.repo, PAYMENTS))), "")
        self.jan.hook("/hook/session", {**self.payload("s-j", "session_start"), "cwd": self.other},
                      ppid=str(os.getpid()))
        refused = self.push(self.other, ("    return amount\n", "    return amount * 100\n"))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(f"{PAYMENTS}#refund is held by task {task} \"Task for s-a\"", refused.stderr)
        self.assertEqual(self.push(self.other, ("    return rows\n", "    return list(rows)\n")).returncode, 0)
        with open(os.path.join(self.folder, "their-hook.log")) as file:
            self.assertEqual(file.read().split(), ["ran", "ran"])
        self.assertEqual(self.push(self.repo, ("    return amount\n", "    return -amount\n")).returncode, 0)
        self.write(self.other, "    return 1\n", "    return 2\n")
        git(self.other, "commit", "-q", "-am", "helper")
        forced = subprocess.run(["git", "push", "--force", "origin", "HEAD:main"], cwd=self.other, capture_output=True,
                                text=True)
        self.assertNotEqual(forced.returncode, 0)
        self.assertIn("remove commits", forced.stderr)
        self.assertEqual(self.daemon.local("pastor_task", {"action": "pause", "task": task}, self.caller("s-a"))[0], 200)
        watch_tick(self.hub.db, now_ms() + 1500)
        self.assertEqual(self.jan.local("pastor_task", {"action": "claim", "task": task}, self.caller("s-j"))[0], 200)
        moved = f"task {task} moved to {agent_id('jan', 'claude-code', 's-j')}"
        self.assertIn(moved, self.tool(self.daemon, "s-a", self.repo, edit("    return -amount\n", "    return 0\n",
                                                                          os.path.join(self.repo, PAYMENTS))))
        self.daemon.daemon.work.ask(lambda: None)
        status, fresh = self.daemon.local("pastor_task", {"action": "create", "text": "Another task"}, self.caller("s-a"))
        self.assertEqual(self.daemon.local("pastor_task", {"action": "claim", "task": fresh["id"]},
                                           self.caller("s-a"))[0], 200)
        former = self.push(self.repo, ("    return -amount\n", "    return 0 - amount\n"))
        self.assertNotEqual(former.returncode, 0)
        self.assertIn(moved, former.stderr)
        status, done = self.jan.local("pastor_task", {"action": "complete", "task": task, "text": "done"},
                                      self.caller("s-j"))
        self.assertEqual(status, 200, done)
        self.assertEqual(self.push(self.repo, ("    return -amount\n", "    return 0 - amount\n")).returncode, 0)
        remove_pre_push(self.other)
        with open(os.path.join(hooks, "pre-push")) as file:
            self.assertIn("their-hook.log", file.read())


if __name__ == "__main__":
    unittest.main()
