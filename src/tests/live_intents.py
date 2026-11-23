import argparse
import os
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from local.daemon.model import agent_id
from tests.board_serve import ServedHub, free_ports, port_range
from tests.live_presence import Steps, call, git, wait_until
from tests.live_wake import CLAUDE, MAIN, Laptop, Session

SPACE = "local/origin"
LEASE_S = 20
PARK_S = 60
RELEASE_S = 30
CALC = '''def total(rows):
    return sum(rows)


def average(rows):
    return sum(rows) / len(rows)


def median(rows):
    ordered = sorted(rows)
    return ordered[len(ordered) // 2]


def scale(rows, factor):
    return [row * factor for row in rows]
'''
LEDGER = "".join(f"def entry_{name}(amount):\n    return amount\n\n\n" for name in "abcdefgh")
NO_GIT = "Do not run git or any shell command unless this message tells you to."
TASKS = {"a": "Make total() skip None values", "b": "Make empty lists safe in calc.py",
         "median": "Make median() average the middle pair", "standin-a": "Ledger work for standin-a",
         "standin-b": "Ledger work for standin-b", "force": "Make entry_b negate", "race": "Make entry_d negate"}


class Stack:
    def __init__(self, folder: str, ports: range):
        self.folder = folder
        os.makedirs(folder)
        env = {"PASTOR_TASK_LEASE_S": str(LEASE_S), "PASTOR_PARK_S": str(PARK_S), "PASTOR_LOG": "on"}
        self.served = ServedHub(folder, ports, env=env).start()
        self.hub, self.token_file = self.served.url, self.served.tokens_file
        taken = {int(self.hub.rsplit(":", 1)[1]), int(self.served.board.url.split(":")[2].split("/")[0])}
        jesus_port, jan_port = free_ports([p for p in ports if p not in taken], 2)
        self.origin = os.path.join(folder, "origin.git")
        seed = os.path.join(folder, "seed")
        git("init", "-q", "--bare", "-b", "main", self.origin)
        git("init", "-q", "-b", "main", seed)
        for name, text in (("calc.py", CALC), ("ledger.py", LEDGER), ("README.md", "throwaway intents check\n")):
            with open(os.path.join(seed, name), "w") as out:
                out.write(text)
        git("-C", seed, "add", ".")
        git("-C", seed, "-c", "user.name=live", "-c", "user.email=live@example.invalid", "commit", "-q", "-m", "seed")
        git("-C", seed, "push", "-q", self.origin, "HEAD:main")
        self.owner = {o: self.served.tokens[o]["owner"] for o in ("jesus", "jan")}
        self.jesus, self.jan = Laptop(self, "jesus", jesus_port), Laptop(self, "jan", jan_port)
        self.sessions: List[Session] = []
        self.conflicts: List[str] = []

    def session(self, label: str, laptop: Laptop, extra=()) -> Session:
        session = Session(self.folder, label, laptop.clone, extra=extra)
        self.sessions.append(session)
        return session

    def intents(self) -> List[dict]:
        status, body = call(f"{self.hub}/v1/intents?repo={SPACE}", token=self.owner["jesus"])
        return body["intents"] if status == 200 else []

    def held(self, region: str, file: str = "calc.py") -> Optional[dict]:
        return next((i for i in self.intents() if (i["file"], i["region"]) == (file, region)), None)

    def task(self, task: str) -> dict:
        return call(f"{self.hub}/v1/tasks/{task}", token=self.owner["jesus"])[1]

    def close(self) -> None:
        for session in self.sessions:
            try:
                session.close()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                session.proc.kill()
        self.jesus.stop()
        self.jan.stop()
        self.served.close()


def sh(cwd: str, *argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)


def install(stack: Stack, laptop: Laptop) -> subprocess.CompletedProcess:
    env = {**os.environ, "PASTOR_HOME": laptop.home, "HOME": os.path.join(stack.folder, "install-home")}
    git("-C", laptop.clone, "config", "user.name", laptop.owner)
    git("-C", laptop.clone, "config", "user.email", f"{laptop.owner}@example.invalid")
    return subprocess.run([sys.executable, MAIN, "install", "claude", "--project", laptop.clone, "--daemon-port",
                           str(laptop.port), "--pre-push"], capture_output=True, text=True, env=env)


def make_tasks(stack: Stack) -> Dict[str, str]:
    made = {}
    for name, text in TASKS.items():
        status, task = call(f"{stack.hub}/v1/tasks", {"text": text, "space": SPACE}, stack.owner["jesus"])
        if status != 200:
            raise SystemExit(f"FAIL setup: task create answered {status}: {task}")
        made[name] = task["id"]
    return made


def claim(laptop: Laptop, session: str, task: str) -> None:
    status, held = laptop.local("pastor_task", session, action="claim", task=task)
    if status != 200:
        raise SystemExit(f"FAIL setup: claim of {task} answered {status}: {held}")
    checkin(laptop, session, task)


def checkin(laptop: Laptop, session: str, task: str) -> None:
    status, done = laptop.local("pastor_task", session, action="checkin", task=task, text="continuing")
    if status != 200:
        raise SystemExit(f"FAIL setup: check-in of {task} answered {status}: {done}")


def say(laptop: Laptop, session: Session, task: Optional[str], text: str) -> bool:
    if task:
        checkin(laptop, session.session_id, task)
    return session.say(text)


def text_of(laptop: Laptop, name: str = "calc.py") -> str:
    with open(os.path.join(laptop.clone, name)) as file:
        return file.read()


def log_of(session: Session) -> str:
    with open(os.path.join(os.path.dirname(session.log.name), f"claude-{session.label}.jsonl"), errors="replace") as f:
        return f.read()


def push(stack: Stack, laptop: Laptop, message: str) -> subprocess.CompletedProcess:
    sh(laptop.clone, "git", "commit", "-q", "-am", message)
    pulled = sh(laptop.clone, "git", "pull", "--rebase", "--autostash", "-q", "origin", "main")
    if pulled.returncode != 0:
        stack.conflicts.append(f"{laptop.owner}: {message}: {(pulled.stdout + pulled.stderr).strip()[:300]}")
        sh(laptop.clone, "git", "rebase", "--abort")
    return sh(laptop.clone, "git", "push", "origin", "HEAD:main")


def tool(laptop: Laptop, session: str, name: str, path: str, **tool_input: str) -> str:
    status, reply = laptop.hook("/hook/pre-tool", {
        "session_id": session, "cwd": laptop.clone, "transcript_path": os.path.join(laptop.home, f"{session}.jsonl"),
        "hook_event_name": "PreToolUse", "tool_name": name,
        "tool_input": {"file_path": os.path.join(laptop.clone, path), **tool_input}})
    return ((reply or {}).get("hookSpecificOutput") or {}).get("permissionDecisionReason", "") if status == 200 else \
        f"hook answered {status}"


def pre_tool(laptop: Laptop, session: str, path: str, old: str, new: str) -> str:
    return tool(laptop, session, "Edit", path, old_string=old, new_string=new)


def edit_ledger(laptop: Laptop, session: str, name: str, line: str) -> str:
    old = f"def entry_{name}(amount):\n"
    reason = pre_tool(laptop, session, "ledger.py", old, old + line)
    if not reason:
        text = text_of(laptop, "ledger.py")
        with open(os.path.join(laptop.clone, "ledger.py"), "w") as out:
            out.write(text.replace(old, old + line, 1))
    return reason


def start_session(laptop: Laptop, session: str, task: str) -> None:
    sh(laptop.clone, "git", "fetch", "-q", "origin")
    sh(laptop.clone, "git", "reset", "-q", "--hard", "origin/main")
    laptop.hook("/hook/session", {"session_id": session, "cwd": laptop.clone, "hook_event_name": "SessionStart",
                                  "transcript_path": os.path.join(laptop.home, f"{session}.jsonl")})
    claim(laptop, session, task)


def denied_and_rerouted(stack: Stack, steps: Steps, tasks: Dict[str, str], a: Session, b: Session) -> None:
    jesus, jan = stack.jesus, stack.jan
    claim(jesus, a.session_id, tasks["a"])
    claim(jan, b.session_id, tasks["b"])
    say(jesus, a, tasks["a"], f"In calc.py, change total() so it skips None values: return sum(r for r in rows if r is not None). "
          f"Use the Edit tool once. {NO_GIT} Then reply done.")
    steps.check("A's edit of total() is granted and the region is held by A's task",
                "if r is not None" in text_of(jesus) and (stack.held("total") or {}).get("task") == tasks["a"],
                f"intent {stack.held('total')}")
    say(jan, b, tasks["b"], f"In calc.py, make total() return 0 when rows is None, using the Edit tool. If Pastor refuses that edit, "
          f"do not touch total() at all and do not retry it: make average() return 0.0 for an empty list instead, "
          f"using the Edit tool. {NO_GIT} Then reply done, and say whether Pastor refused an edit.")
    told = f"task {tasks['a']} \\\"Make total() skip None values\\\""
    rerouted = "0.0" in text_of(jan).split("def average")[1].split("def median")[0]
    print(f"  B's answer: {b.results[-1][:300] if b.results else '(none)'}", flush=True)
    steps.check("B's edit of total() is denied with A's task and note, and B edits average() instead",
                told in log_of(b) and "return sum(rows)\n" in text_of(jan).split("def average")[0] and rerouted,
                f"denial in B's transcript: {told in log_of(b)}; average() changed: {rerouted}")
    steps.check("B's edit of average(), another function in the same file, is granted",
                (stack.held("average") or {}).get("task") == tasks["b"], f"intent {stack.held('average')}")
    return tasks


def moved_and_rewritten(stack: Stack, steps: Steps, tasks: Dict[str, str], b: Session) -> None:
    jan, told = stack.jan, f"task {tasks['a']}"
    before, refusals = text_of(jan), log_of(b).count(told)
    say(jan, b, tasks["b"], "Use the Write tool once to rewrite calc.py with total() moved to the end of the file, unchanged, "
          f"and everything else as it is. If Pastor refuses, do not retry and do not edit anything: reply refused. {NO_GIT}")
    steps.check("B's Write that moves A's total() to the end of the file is denied with A's task, and calc.py is unchanged",
                log_of(b).count(told) > refusals and text_of(jan) == before,
                f"new denials naming A's task {log_of(b).count(told) - refusals}; calc.py unchanged {text_of(jan) == before}")
    reason = tool(jan, b.session_id, "Write", "calc.py", content=before.replace("\n", "\r\n"))
    steps.check("B's Write of calc.py with CRLF line endings, scripted through the same hook, is denied with A's task",
                told in reason, reason[:200] or "granted")


def held_until_on_main(stack: Stack, steps: Steps, tasks: Dict[str, str], a: Session, b: Session) -> None:
    jesus, jan = stack.jesus, stack.jan
    sh(jesus.clone, "git", "commit", "-q", "-am", "total skips None")
    time.sleep(8)
    steps.check("A's intent is still held after its commit, before the push",
                (stack.held("total") or {}).get("state") == "held", f"intent {stack.held('total')}")
    pushed = sh(jesus.clone, "git", "push", "origin", "HEAD:main")
    released = wait_until(lambda: stack.held("total") is None, RELEASE_S, 1)
    steps.check("A pushes to main through the pre-push hook and its intent is released once on origin/main",
                pushed.returncode == 0 and bool(released), f"push {pushed.returncode} {pushed.stderr.strip()[-200:]}")
    status, done = jesus.local("pastor_task", a.session_id, action="complete", task=tasks["a"], text="total skips None")
    steps.check("A completes its task once its change is on main", status == 200, f"{status} {str(done)[:200]}")
    say(jan, b, tasks["b"], "Now, in calc.py, make total() return 0 when rows is None, using the Edit tool. If Pastor says to pull "
          "first, run git pull --rebase --autostash and then make the edit again. Do not commit. Then reply done.")
    total = text_of(jan).split("def average")[0]
    steps.check("B takes total() after the release, pulls first as told, and edits on top of A's change",
                "pull first" in log_of(b) and "if r is not None" in total and "None" in total.replace(
                    "if r is not None", "") and (stack.held("total") or {}).get("task") == tasks["b"],
                f"total() in B's checkout: {total.strip()[:200]!r}")
    pushed = push(stack, jan, "average and total handle empty input")
    released = wait_until(lambda: not [i for i in stack.intents() if i["task"] == tasks["b"]], RELEASE_S, 1)
    steps.check("B commits and pushes to main with no rebase conflict, and its regions are released",
                pushed.returncode == 0 and not stack.conflicts and bool(released),
                f"push {pushed.returncode}; conflicts {stack.conflicts}")
    status, done = jan.local("pastor_task", b.session_id, action="complete", task=tasks["b"], text="empty input safe")
    steps.check("B completes its task", status == 200, f"{status} {str(done)[:200]}")


def laptop_shut(stack: Stack, steps: Steps, a: Session, b: Session, task: str) -> None:
    jesus, jan = stack.jesus, stack.jan
    sh(jesus.clone, "git", "pull", "-q", "--rebase", "origin", "main")
    claim(jesus, a.session_id, task)
    say(jesus, a, task, f"In calc.py, change median() so that for an even number of rows it returns the mean of the two middle "
          f"values. Use the Edit tool. {NO_GIT} Then reply done.")
    steps.check("A holds median() for its new task and has edited it", (stack.held("median") or {}).get("task") == task
                and "median" in text_of(jesus) and text_of(jesus) != CALC, f"intent {stack.held('median')}")
    a.proc.kill()
    jesus.kill()
    began = time.monotonic()
    paused = wait_until(lambda: stack.task(task)["state"] == "paused", LEASE_S + 30, 1)
    parked = stack.held("median")
    steps.check("A's laptop is shut: the task pauses and its region is parked on it",
                bool(paused) and (parked or {}).get("state") == "parked",
                f"paused after {round(time.monotonic() - began)} s; intent {parked}")
    deadline_ms = stack.task(task)["paused"]["park_deadline_ms"]
    b.say("In calc.py, make median() return None for an empty list, using the Edit tool. If Pastor refuses the edit, "
          "do not retry and do not edit anything else: reply refused. Otherwise reply done.")
    denials, before_deadline = 0, []
    while True:
        reason = pre_tool(jan, b.session_id, "calc.py", "def median(rows):\n", "def median(rows):\n    rows = rows or []\n")
        now = time.time() * 1000
        if not reason:
            break
        denials += 1
        before_deadline.append(now < deadline_ms + 5000)
        if now > deadline_ms + 30000:
            break
        time.sleep(5)
    steps.check("B is denied on the parked region until the park deadline, then it is freed and granted",
                "parked on" in log_of(b) and denials > 0 and all(before_deadline) and not reason,
                f"{denials} denied attempts, park deadline {PARK_S} s after the pause; granted "
                f"{round((time.time() * 1000 - deadline_ms) / 1000, 1)} s after it")


def former_controller(stack: Stack, steps: Steps, a: Session, b: Session, task: str) -> None:
    jesus, jan = stack.jesus, stack.jan
    claim(jan, b.session_id, task)
    jesus.start()
    a2 = stack.session("a2", jesus, extra=["--resume", a.session_id])
    a2.say(f"Continue: in calc.py, change median() to return float values, using the Edit tool. {NO_GIT} If Pastor "
           f"refuses, reply with Pastor's reason word for word.")
    note = f"task {task} moved to {agent_id('jan', 'claude-code', b.session_id)}"
    steps.check("The former controller's edit is refused with the handoff note",
                a2.session_id == a.session_id and note in log_of(a2),
                f"same session {a2.session_id == a.session_id}; note in its transcript {note in log_of(a2)}")
    sh(jesus.clone, "git", "add", "-A")
    pushed = push(stack, jesus, "median from the old laptop")
    steps.check("The former controller's push is refused with the handoff note",
                pushed.returncode != 0 and note in pushed.stderr, pushed.stderr.strip()[-300:])
    sh(jesus.clone, "git", "reset", "-q", "--hard", "origin/main")


def stand_in(stack: Stack, steps: Steps, tasks: Dict[str, str]) -> None:
    jesus, jan = stack.jesus, stack.jan
    for laptop in (jesus, jan):
        sh(laptop.clone, "git", "fetch", "-q", "origin")
        sh(laptop.clone, "git", "reset", "-q", "--hard", "origin/main")
    agents = {"A": (jesus, "standin-a"), "B": (jan, "standin-b")}
    for laptop, session in agents.values():
        laptop.hook("/hook/session", {"session_id": session, "cwd": laptop.clone, "hook_event_name": "SessionStart",
                                      "transcript_path": os.path.join(laptop.home, f"{session}.jsonl")})
        claim(laptop, session, tasks[session])
    plan = [("A", "a"), ("B", "a"), ("A", "b"), ("B", "c"), ("A", "c"), ("B", "d"), ("A", "e"), ("B", "e"),
            ("A", "f"), ("B", "f"), ("A", "g"), ("B", "g"), ("A", "h"), ("B", "h"), ("A", "a"), ("B", "b"),
            ("A", "d"), ("B", "a"), ("A", "c"), ("B", "e"), ("A", "f"), ("B", "g")]
    edits = pushes = 0
    report: List[str] = []
    for n, (who, wanted) in enumerate(plan):
        laptop, session = agents[who]
        candidates = [wanted] + [c for c in "abcdefgh" if c != wanted]
        for target in candidates:
            old = f"def entry_{target}(amount):\n"
            new = f"def entry_{target}(amount):\n    amount = amount + {n}\n"
            reason = pre_tool(laptop, session, "ledger.py", old, new)
            if "pull first" in reason:
                sh(laptop.clone, "git", "pull", "-q", "--rebase", "--autostash", "origin", "main")
                report.append(f"{who} entry_{target}: told to pull first; pulled and edited")
                reason = pre_tool(laptop, session, "ledger.py", old, new)
            if not reason:
                break
            report.append(f"{who} entry_{target}: denied ({reason.split(' until')[0][len('Pastor: '):]}); rerouted")
        else:
            report.append(f"{who}: every function was held; waited")
            continue
        with open(os.path.join(laptop.clone, "ledger.py")) as file:
            text = file.read()
        with open(os.path.join(laptop.clone, "ledger.py"), "w") as out:
            out.write(text.replace(old, new, 1))
        edits += 1
        if n % 2 == 1 or n == len(plan) - 1:
            for other_laptop, _ in agents.values():
                if sh(other_laptop.clone, "git", "diff", "--quiet").returncode:
                    done = push(stack, other_laptop, f"ledger step {n}")
                    pushes += done.returncode == 0
                    if done.returncode:
                        report.append(f"{other_laptop.owner} push refused: {done.stderr.strip()[-160:]}")
            wait_until(lambda: not [i for i in stack.intents() if i["file"] == "ledger.py"], RELEASE_S, 1)
    for line in report:
        print(f"  stand-in: {line}", flush=True)
    steps.check("Shortened stand-in for the 4 hour run: at least 20 edits and 8 pushes across two agents, zero "
                "rebase conflicts inside held regions, every denied edit rerouted or waited",
                edits >= 20 and pushes >= 8 and not stack.conflicts,
                f"{edits} edits, {pushes} pushes, {len([r for r in report if 'denied' in r])} denied edits, "
                f"rebase conflicts {len(stack.conflicts)}")


def force_push(stack: Stack, steps: Steps, task: str) -> None:
    jesus, jan = stack.jesus, stack.jan
    start_session(jesus, "forcer", task)
    first = edit_ledger(jesus, "forcer", "b", "    amount = -amount\n")
    sh(jesus.clone, "git", "commit", "-q", "-am", "entry_b negates")
    pushed = sh(jesus.clone, "git", "push", "origin", "HEAD:main")
    again = edit_ledger(jesus, "forcer", "b", "    amount = amount * 2\n")
    landed = sh(stack.origin, "git", "rev-parse", "main").stdout.strip()
    sh(jan.clone, "git", "fetch", "-q", "origin")
    sh(jan.clone, "git", "reset", "-q", "--hard", f"{landed}^")
    text = text_of(jan, "ledger.py").replace("def entry_h(amount):\n", "def entry_h(amount):\n    amount = 0\n")
    with open(os.path.join(jan.clone, "ledger.py"), "w") as out:
        out.write(text)
    sh(jan.clone, "git", "commit", "-q", "-am", "entry_h is zero")
    forced = sh(jan.clone, "git", "push", "--force", "origin", "HEAD:main")
    kept = "amount = -amount" in sh(stack.origin, "git", "show", "main:ledger.py").stdout
    steps.check("A force push that would drop A's pushed change to the entry_b it still holds is refused, and origin/main "
                "keeps A's change", not first and not again and pushed.returncode == 0 and forced.returncode != 0 and kept,
                f"A's edits {first or 'granted'} {again or 'granted'}, A's push {pushed.returncode}; force push "
                f"{forced.returncode} {forced.stderr.strip()[-200:]}; A's change on main {kept}")
    sh(jan.clone, "git", "reset", "-q", "--hard", "origin/main")


def push_right_after_restart(stack: Stack, steps: Steps, task: str) -> None:
    jesus, jan = stack.jesus, stack.jan
    start_session(jesus, "racer", task)
    edited = edit_ledger(jesus, "racer", "d", "    amount = -amount\n")
    sh(jesus.clone, "git", "commit", "-q", "-am", "entry_d negates")
    jesus.kill()
    paused = wait_until(lambda: stack.task(task)["state"] == "paused", LEASE_S + 30, 1)
    ready = wait_until(lambda: stack.task(task)["state"] == "ready", PARK_S + 30, 1)
    start_session(jan, "racer-b", task)
    saved = {name: open(os.path.join(jesus.home, name), "rb").read() for name in ("state.json", "inbox.json", "outbox.json")
             if os.path.exists(os.path.join(jesus.home, name))}
    note, tries = f"task {task} moved to {agent_id('jan', 'claude-code', 'racer-b')}", []
    for _ in range(5):
        for name, data in saved.items():
            with open(os.path.join(jesus.home, name), "wb") as out:
                out.write(data)
        jesus.start()
        pushed = sh(jesus.clone, "git", "push", "origin", "HEAD:main")
        jesus.kill()
        tries.append("refused" if pushed.returncode and note in pushed.stderr else f"exit {pushed.returncode}")
    steps.check("A former controller pushes the moved task's work the moment its daemon starts again: refused 5 of 5",
                not edited and bool(paused) and bool(ready) and tries == ["refused"] * 5,
                f"edit {edited or 'granted'}; paused {bool(paused)}, back on the board {bool(ready)}; tries {tries}")
    sh(jesus.clone, "git", "reset", "-q", "--hard", "origin/main")
    jesus.start()


SCRIPTED = {"force": force_push, "race": push_right_after_restart}


def run(stack: Stack, steps: Steps, only: List[str]) -> None:
    installed = [install(stack, laptop) for laptop in (stack.jesus, stack.jan)]
    hooks = [os.path.join(laptop.clone, ".git", "hooks", "pre-push") for laptop in (stack.jesus, stack.jan)]
    if not steps.check("pastor install --pre-push writes the Claude Code hooks and a git pre-push hook in both clones",
                       all(i.returncode == 0 for i in installed) and all(os.access(h, os.X_OK) for h in hooks),
                       "; ".join((i.stdout + i.stderr).strip().splitlines()[-1] for i in installed)):
        return
    for laptop in (stack.jesus, stack.jan):
        laptop.start()
    tasks = make_tasks(stack)
    if only:
        for step in only:
            SCRIPTED[step](stack, steps, tasks[step])
        return
    a, b = stack.session("a", stack.jesus), stack.session("b", stack.jan)
    if not steps.check("two real Claude Code sessions start on main", a.say("Reply with the single word ready.")
                       and b.say("Reply with the single word ready.") and a.session_id and b.session_id,
                       f"A {a.session_id}, B {b.session_id}"):
        return
    denied_and_rerouted(stack, steps, tasks, a, b)
    moved_and_rewritten(stack, steps, tasks, b)
    held_until_on_main(stack, steps, tasks, a, b)
    laptop_shut(stack, steps, a, b, tasks["median"])
    former_controller(stack, steps, a, b, tasks["median"])
    stand_in(stack, steps, tasks)
    force_push(stack, steps, tasks["force"])
    push_right_after_restart(stack, steps, tasks["race"])


def main() -> int:
    parser = argparse.ArgumentParser(description="File intents with two laptops, real Claude Code sessions, a shut "
                                                 "laptop, a former controller, a shortened stand-in run, a force push "
                                                 "and a push the moment a former controller's daemon starts.")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "intents-" + time.strftime("%Y%m%d-%H%M%S")))
    parser.add_argument("--ports", default="8810-8814", help="the range for the Board, hub and daemons")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--only", default="", help="run only these scripted steps, without Claude Code: force, race")
    args = parser.parse_args()
    if not os.path.exists(CLAUDE):
        raise SystemExit(f"FAIL setup: no claude at {CLAUDE}")
    steps = Steps()
    stack = Stack(args.folder, port_range(args.ports))
    began = time.monotonic()
    try:
        run(stack, steps, [name for name in args.only.split(",") if name])
    finally:
        stack.close()
    print(f"{'PASS' if steps.failed == 0 else 'FAIL'} overall: {steps.failed} failed step(s) in "
          f"{round(time.monotonic() - began)} s; logs in {args.folder}", flush=True)
    if steps.failed == 0 and not args.keep:
        shutil.rmtree(args.folder, ignore_errors=True)
    return 1 if steps.failed else 0


if __name__ == "__main__":
    sys.exit(main())
