import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from boardlink import Board
from hub.db import open_db, transaction
from hub.delivery import wakes
from hub.events import append
from local.daemon import takeover
from tests.board_serve import ServedHub, free_ports, port_range
from tests.live_presence import DAEMON_KEYS, Events, Steps, call, git, wait_until
from tests.live_wake import Laptop, Session

MAIN = os.path.join(SRC, "pastor.py")
SPACE = "local/origin"
WINDOW_S = 30
LINE, USED = "0.99", 99
FIXTURES = os.path.join(SRC, "tests", "fixtures", "claude_code.json")
HUB_ENV = {"PASTOR_TASK_LEASE_S": "120", "PASTOR_HANDOFF_OFFER_S": "120", "PASTOR_SAME_AGENT_S": "10",
           "PASTOR_WAKE_REDELIVER_S": "15"}
STORY = ("Create amounts.py with def parse_amount(text) that returns float(text), and def format_amount(value) that "
         "returns f'{value:.2f}'. Add test_amounts.py with unittest tests for both.")
HALF = ("You are a test agent in a throwaway repository. Call pastor_task(action=\"claim\", task=\"{task}\"). Then do "
        "only half of the task: create amounts.py with parse_amount only, and test_amounts.py with one unittest test "
        "for parse_amount. Do not write format_amount, do not run git, do not check in. Then end your turn.")
SHOUT = ("Create shout.py with def shout(text) that returns text.upper() + '!', and test_shout.py with one unittest "
         "test for it.")
PROACTIVE = ("You are a test agent in a throwaway repository. Call pastor_task(action=\"claim\", task=\"{task}\"). "
             "Then create shout.py with def shout(text) that returns text.upper() + '!'. Then run the Bash command "
             "sleep 20. Then write test_shout.py with one unittest test. Follow any instruction Pastor gives you "
             "between tool calls before anything else. Do not run git.")
CLAIM_ONLY = ("You are a test agent in a throwaway repository. Call pastor_task(action=\"claim\", task=\"{task}\"). "
              "Then create {name} containing one line: {line}. Do not run git and do not check in. End your turn.")
LONG = ("Add slow.py with ten functions step_1 to step_10, each returning its number, written one Edit at a time, "
        "with a test for each in test_slow.py, and run the tests after each one.")


class Stack:
    def __init__(self, folder: str, ports: range, env: Optional[dict] = None):
        self.folder = folder
        os.makedirs(folder)
        self.served = ServedHub(folder, ports, env=env or HUB_ENV).start()
        self.hub, self.token_file = self.served.url, self.served.tokens_file
        taken = {int(self.hub.rsplit(":", 1)[1]), int(self.served.board.url.split(":")[2].split("/")[0])}
        jesus_port, jan_port = free_ports([p for p in ports if p not in taken], 2)
        self.origin = os.path.join(folder, "origin.git")
        seed = os.path.join(folder, "seed")
        git("init", "-q", "--bare", "-b", "main", self.origin)
        git("init", "-q", "-b", "main", seed)
        with open(os.path.join(seed, "README.md"), "w") as out:
            out.write("throwaway repository for the Pastor handoff check\n")
        git("-C", seed, "add", "README.md")
        git("-C", seed, "-c", "user.name=live", "-c", "user.email=live@example.invalid", "commit", "-q", "-m", "seed")
        git("-C", seed, "push", "-q", self.origin, "HEAD:main")
        self.seed = seed
        self.owner = {o: self.served.tokens[o]["owner"] for o in ("jesus", "jan")}
        self.frontend = self.served.tokens["jesus"]["frontend"]
        self.jesus, self.jan = Laptop(self, "jesus", jesus_port), Laptop(self, "jan", jan_port)
        self.jan_git = os.path.join(folder, "jan-gitconfig")
        with open(self.jan_git, "w") as out:
            out.write("[user]\n\tname = jan\n\temail = jan@example.invalid\n")
        self.events = Events(self.hub, self.owner["jesus"])
        self.events.start()
        self.sessions: List[Session] = []
        self.board = Board(self.served.board.url, self.served.board.token)

    def install(self, laptop: Laptop, *flags: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PASTOR_HOME": laptop.home, "HOME": os.path.join(self.folder, f"{laptop.owner}-install-home")}
        return subprocess.run([sys.executable, MAIN, "install", "claude", "--project", laptop.clone, "--daemon-port",
                               str(laptop.port), *flags], capture_output=True, text=True, env=env)

    def put(self, path: str, body: dict, owner: str) -> tuple:
        request = urllib.request.Request(self.hub + path, data=json.dumps(body).encode(), method="PUT",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": f"Bearer {self.owner[owner]}"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"null")

    def new_task(self, text: str) -> str:
        return call(f"{self.hub}/v1/tasks", {"text": text, "space": SPACE}, self.owner["jesus"])[1]["id"]

    def task(self, task: str) -> dict:
        return call(f"{self.hub}/v1/tasks/{task}", token=self.owner["jesus"])[1]

    def records(self, task: str) -> List[dict]:
        return call(f"{self.hub}/v1/tasks/{task}/records", token=self.owner["jesus"])[1]["records"]

    def of_type(self, kind: str, task: Optional[str] = None) -> List[dict]:
        return [e for e in list(self.events.events) if e["type"] == kind and (task is None or e.get("thread") == task)]

    def notices(self, task: str, kind: str) -> List[str]:
        return [e["data"]["text"] for e in self.of_type("message.sent", task)
                if any((d.get("value") or {}).get("notice") == f"handoff_{kind}" for d in e["data"].get("data") or [])]

    def session(self, label: str) -> Session:
        session = Session(self.folder, label, self.jesus.clone)
        self.sessions.append(session)
        return session

    def log_of(self, laptop: Laptop) -> List[dict]:
        found = []
        for line in laptop.log().splitlines():
            try:
                found.append(json.loads(line))
            except ValueError:
                continue
        return found

    def takeover_sessions(self, task: str) -> List[dict]:
        return [e for e in self.log_of(self.jan) if e.get("event") == "takeover.session" and e.get("task") == task
                and e.get("turn") == 0]

    def close(self) -> None:
        started = [e["pid"] for laptop in (self.jesus, self.jan) for e in self.log_of(laptop)
                   if e.get("event") in ("takeover.session", "wake.resume") and e.get("pid")]
        for pid in started:
            try:
                os.killpg(pid, signal.SIGTERM)
            except OSError:
                pass
        for session in self.sessions:
            try:
                session.close()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                session.proc.kill()
        self.events.stop.set()
        self.jesus.stop()
        self.jan.stop()
        self.served.close()


def stop_failure(stack: Stack, session: Session, resets_in_s: int) -> None:
    with open(FIXTURES) as file:
        fixtures = json.load(file)
    entry = dict(fixtures["transcripts"]["stop_failure_usage_limit"][0])
    entry["apiErrorParams"] = {"rate_limit_info": {**entry["apiErrorParams"]["rate_limit_info"],
                                                   "resetsAt": int(time.time()) + resets_in_s}}
    transcript = os.path.join(stack.folder, f"limit-{session.label}.jsonl")
    with open(transcript, "w") as out:
        out.write(json.dumps(entry) + "\n")
    payload = {**{k: v for k, v in fixtures["payloads"]["stop_failure_usage_limit"].items() if k != "recorded"},
               "session_id": session.session_id, "cwd": stack.jesus.clone, "transcript_path": transcript}
    stack.jesus.hook("/hook/session", payload)


def status_line(stack: Stack, session: Session, used: int) -> subprocess.CompletedProcess:
    with open(os.path.join(stack.jesus.clone, ".claude", "settings.json")) as file:
        command = json.load(file)["statusLine"]["command"]
    line = {"session_id": session.session_id, "cwd": stack.jesus.clone, "hook_event_name": "Status",
            "rate_limits": {"five_hour": {"used_percentage": used, "resets_at": int(time.time()) + 3 * 3600},
                            "seven_day": {"used_percentage": 20, "resets_at": int(time.time()) + 4 * 86400}}}
    return subprocess.run(["sh", "-c", command], input=json.dumps(line), capture_output=True, text=True, timeout=10)


def on_main(stack: Stack, path: str) -> str:
    out = subprocess.run(["git", "-C", stack.origin, "show", f"main:{path}"], capture_output=True, text=True)
    return out.stdout if out.returncode == 0 else ""


def moved_main(stack: Stack) -> None:
    git("-C", stack.seed, "pull", "-q", stack.origin, "main")
    with open(os.path.join(stack.seed, "README.md"), "a") as out:
        out.write("Someone else changed main while the task was paused.\n")
    git("-C", stack.seed, "-c", "user.name=live", "-c", "user.email=live@example.invalid", "commit", "-qam", "moved")
    git("-C", stack.seed, "push", "-q", stack.origin, "HEAD:main")


def handoff_of(stack: Stack, task: str, timeout: float = 30) -> Optional[dict]:
    return wait_until(lambda: stack.task(task).get("handoff"), timeout)


def story(stack: Stack, steps: Steps) -> Optional[str]:
    task = stack.new_task(STORY)
    jesus = stack.session("jesus-story")
    if not steps.check("(i) Jesus's real Claude Code session claims the task and edits two files",
                       jesus.say(HALF.format(task=task), 240) and bool(stack.task(task).get("controller")),
                       f"task {task}, controller {stack.task(task).get('controller')}"):
        return None
    ref = wait_until(lambda: subprocess.run(["git", "-C", stack.origin, "rev-parse", "-q", "--verify",
                                             f"refs/pastor/work/{task}"], capture_output=True).returncode == 0, 60)
    steps.check("(i) the daemon saved both edits as a snapshot on the origin", bool(ref), f"refs/pastor/work/{task}")
    stop_failure(stack, jesus, 3600)
    paused = wait_until(lambda: stack.task(task).get("paused"), 20) or {}
    jesus.close()
    record = (stack.records(task) or [{}])[-1]
    files = sorted(f["path"] for f in record.get("files", []))
    steps.check("(i) a hard stop (Claude Code's recorded StopFailure for a 429) pauses it with the snapshot",
                paused.get("reason") == "usage_limit" and record.get("kind") == "paused"
                and bool(record.get("snapshot")) and files == ["amounts.py", "test_amounts.py"],
                f"reason {paused.get('reason')}, record {record.get('kind')}, files {files}")
    board_task = stack.task(task)["board_task"]
    card = wait_until(lambda: (lambda labels: labels if labels.get("pastor.reserved") else None)(
        stack.board.message(board_task)["labels"]), 30, 0.2) or {}
    offer = (wait_until(lambda: stack.of_type("handoff.offered", task), 30) or [{"data": {}}])[0]["data"]
    moved_main(stack)
    steps.check("(i) the watcher picks Jan's takeover agent and labels the card pastor.handoff and pastor.reserved",
                offer.get("agent", "").startswith("jan/claude-code#")
                and card.get("pastor.reserved") == offer.get("agent") and card.get("pastor.handoff") == offer.get("handoff"),
                f"offer {offer.get('handoff')} to {offer.get('agent')}, labels {card}")
    cards = [e for e in stack.of_type("message.sent", task) if "goes to jan/claude-code#" in e["data"]["text"]]
    steps.check("(i) the handoff card names who it goes to, why and when", len(cards) == 1,
                cards[0]["data"]["text"][:160] if cards else "no card")
    wait_until(lambda: (stack.task(task).get("controller") or "").startswith("jan/"), WINDOW_S + 60, 0.2)
    write = stack.jesus.hook("/hook/pre-tool", {"session_id": jesus.session_id, "cwd": stack.jesus.clone,
                                                "hook_event_name": "PreToolUse", "tool_name": "Write",
                                                "tool_input": {"file_path": os.path.join(stack.jesus.clone,
                                                                                         "amounts.py"),
                                                               "content": "x = 1\n"}})
    reason = json.dumps(write[1])
    for argv in (["add", "amounts.py", "test_amounts.py"], ["commit", "-qm", "late"],
                 ["pull", "-q", "--rebase", "origin", "main"]):
        subprocess.run(["git", "-C", stack.jesus.clone, *argv], capture_output=True)
    push = subprocess.run(["git", "-C", stack.jesus.clone, "push", "origin", "HEAD:main"], capture_output=True,
                          text=True)
    steps.check("(i) Jesus's old session's next edit and push are refused with the note",
                "deny" in reason and "jan/claude-code#" in reason and push.returncode != 0
                and "(jan/claude-code#" in push.stderr,
                f"edit: {(json.loads(reason).get('hookSpecificOutput') or {}).get('permissionDecisionReason', reason)[:110]}; "
                f"push: "
                f"{next((l for l in push.stderr.splitlines() if 'refused' in l), push.stderr)[:200]}")
    claimed = wait_until(lambda: stack.of_type("handoff.claimed", task), 30)
    waited = (claimed[0]["at_ms"] - stack.of_type("handoff.offered", task)[0]["at_ms"]) / 1000 if claimed else None
    steps.check(f"(i) the veto window, shortened to {WINDOW_S} s, passes before Jan's daemon claims it",
                waited is not None and waited >= WINDOW_S, f"claimed {waited} s after the card")
    duplicate(stack, steps, task)
    done = wait_until(lambda: stack.task(task)["state"] == "completed", 420, 2)
    text = on_main(stack, "amounts.py")
    steps.check("(i) Jan's takeover session finishes on top of the moved main and completes the task",
                bool(done) and "parse_amount" in text and "format_amount" in text
                and "Someone else changed main" in on_main(stack, "README.md"), f"state {stack.task(task)['state']}")
    clone = os.path.join(stack.jan.home, "takeovers", takeover._name(SPACE))
    sessions = stack.takeover_sessions(task)
    conflicts = subprocess.run(["git", "-C", clone, "grep", "-l", "^<<<<<<<"], capture_output=True, text=True).stdout
    steps.check("(i) the takeover ran in Jan's takeover clone, with zero rebase conflicts",
                len(sessions) == 1 and not os.path.exists(os.path.join(clone, ".git", "rebase-merge"))
                and not conflicts, f"{len(sessions)} session, conflicts {conflicts.strip() or 'none'}")
    author = subprocess.run(["git", "-C", stack.origin, "log", "-1", "--format=%an", "main", "--", "amounts.py"],
                            capture_output=True, text=True).stdout.strip()
    steps.check("(i) the commit on main carries Jan's git identity, not Jesus's", author == "jan", f"author {author}")
    mine = [r for r in stack.records(task) if r["agent"].startswith("jan/")]
    thread = stack.board.read_thread(stack.task(task)["board_task"])
    texts = [m.get("text", "") for m in thread["replies"]]
    steps.check("(i) Board shows Jesus's paused record, the card and Jan's records",
                any("(paused) by jesus/" in t for t in texts) and any("goes to jan/" in t for t in texts)
                and any("by jan/claude-code#" in t for t in texts) and bool(mine),
                f"{len(texts)} replies, {len(mine)} records by Jan's agent")
    return task


def duplicate(stack: Stack, steps: Steps, task: str) -> None:
    with transaction(open_db(stack.served.db_path)) as tx:
        wake = tx.execute(f"SELECT {wakes.COLUMNS} FROM wakes WHERE task = ? AND reason = 'handoff'", (task,)).fetchone()
        tx.execute("UPDATE wakes SET state = 'queued', claimed_ms = NULL, retry_ms = 0 WHERE id = ?", (wake["id"],))
        append(tx, space=wake["space"], type="wake.queued", actor="hub", thread=wake["thread"],
               data={**wakes.view(wake), "state": "queued"})
    wait_until(lambda: any(e.get("event") == "takeover.refused" for e in stack.log_of(stack.jan)), 30)
    time.sleep(2)
    claims = stack.of_type("handoff.claimed", task)
    steps.check("(v) a second delivery of the handoff wake: one claim, one takeover session",
                len(claims) == 1 and len(stack.takeover_sessions(task)) == 1,
                f"{len(claims)} claim, {len(stack.takeover_sessions(task))} session")


def proactive(stack: Stack, steps: Steps) -> None:
    task = stack.new_task(SHOUT)
    jesus = stack.session("jesus-low")
    jesus.proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "text", "text": PROACTIVE.format(task=task)}]}}) + "\n")
    jesus.proc.stdin.flush()
    held = wait_until(lambda: jesus.session_id and stack.task(task).get("controller"), 120)
    wait_until(lambda: os.path.exists(os.path.join(stack.jesus.clone, "shout.py")), 120)
    told = [status_line(stack, jesus, USED) for _ in range(2)]
    wait_until(lambda: stack.task(task).get("paused"), 240, 2)
    paused = next((e["data"]["paused"] for e in stack.of_type("task.paused", task)
                   if e["actor"].startswith("jesus/")), None) or {}
    lows = [e for e in stack.log_of(stack.jesus) if e.get("event") == "pause.usage_low" and e.get("task") == task]
    records = [r for r in stack.records(task) if r["agent"].startswith("jesus/")]
    steps.check(f"(ii) the status line passes the line ({USED}%): Jesus's agent is told once and pauses with usage_low",
                bool(held) and all(t.returncode == 0 for t in told) and len(lows) == 1
                and paused.get("reason") == "usage_low", f"told {len(lows)}, records {[r['kind'] for r in records]}")
    noted = [r["note"] for r in records if r["kind"] == "checkin" or not r["note"].startswith("Paused by the daemon")]
    steps.check("(ii) it checked in with its own note at a clean point before the pause", bool(noted),
                (noted[-1][:120] if noted else "only the daemon's note"))
    jesus.close()
    done = wait_until(lambda: stack.task(task)["state"] == "completed", 420, 2)
    steps.check("(ii) the handoff proceeds from the check-in and Jan's agent completes it",
                bool(done) and "shout" in on_main(stack, "shout.py"), f"state {stack.task(task)['state']}")


def paused_by_jesus(stack: Stack, label: str, name: str, resets_in_s: Optional[int] = None) -> tuple:
    task = stack.new_task(f"Create {name} with one line.")
    jesus = stack.session(label)
    jesus.say(CLAIM_ONLY.format(task=task, name=name, line=f"{label} = 1"), 180)
    if resets_in_s is None:
        stack.jesus.local("pastor_task", jesus.session_id, action="pause", task=task, text="paused for the check")
    else:
        stop_failure(stack, jesus, resets_in_s)
    wait_until(lambda: stack.task(task).get("paused"), 30)
    jesus.close()
    return task, jesus


def veto(stack: Stack, steps: Steps) -> None:
    stack.put("/v1/network/me/handoffs", {"window_s": 60}, "jesus")
    task, _ = paused_by_jesus(stack, "veto", "veto.py")
    offer = handoff_of(stack, task) or {}
    status, _ = call(f"{stack.hub}/v1/handoffs/{offer.get('id')}/veto", {"reason": "I keep it"}, stack.owner["jesus"])
    time.sleep(8)
    shown = stack.task(task)
    steps.check("(iii) with Jesus's veto the task stays his: paused, never claimed, no takeover session",
                status == 200 and shown["state"] == "paused" and shown["paused"]["by"].startswith("jesus/")
                and not stack.of_type("handoff.claimed", task) and not stack.takeover_sessions(task),
                f"veto {status}, state {shown['state']}")
    stack.put("/v1/network/me/handoffs", {"window_s": WINDOW_S}, "jesus")


def nobody(stack: Stack, steps: Steps) -> None:
    stack.put("/v1/network/me/handoffs", {"take": "off"}, "jan")
    task, jesus = paused_by_jesus(stack, "allow-off", "allow.py", resets_in_s=45)
    told = wait_until(lambda: stack.notices(task, "nobody"), 30) or []
    time.sleep(4)
    told = stack.notices(task, "nobody")
    private = [w for w in ("jan", "allow", "reserve", "quiet", "cap", "daily") if told and w in told[0].lower()]
    steps.check("(iv) Jan's allow off: nobody eligible, Jesus told once, nothing private in the reason",
                len(told) == 1 and not private and stack.task(task)["state"] == "paused",
                (told[0][:160] if told else "not told") + (f" names {private}" if private else ""))
    resumed = wait_until(lambda: stack.task(task)["state"] == "working"
                         and stack.task(task)["controller"].startswith("jesus/"), 180, 2)
    steps.check("(iv) at the reset Jesus's own agent is woken and resumes it", bool(resumed),
                f"state {stack.task(task)['state']}, controller {stack.task(task)['controller']}")
    stack.put("/v1/network/me/handoffs", {"take": "on"}, "jan")
    stack.put("/v1/network/settings", {"token_sharing": "off"}, "jesus")
    task, _ = paused_by_jesus(stack, "switch-off", "switch.py")
    told = wait_until(lambda: stack.notices(task, "nobody"), 30) or []
    steps.check("(iv) the network switch off: nobody eligible, Jesus told once that token sharing is off",
                len(told) == 1 and "token sharing is off" in told[0] and "jan" not in told[0].lower(),
                told[0][:160] if told else "not told")
    stack.put("/v1/network/settings", {"token_sharing": "on"}, "jesus")


def cap_and_hand_back(stack: Stack, steps: Steps) -> None:
    task = stack.new_task(LONG)
    jesus = stack.session("long")
    jesus.say(CLAIM_ONLY.format(task=task, name="slow.py", line="step_0 = 0"), 180)
    jesus.close()
    stack.jesus.local("pastor_task", jesus.session_id, action="pause", task=task, text="ten steps left")
    running = wait_until(lambda: stack.takeover_sessions(task), 90)
    second, _ = paused_by_jesus(stack, "second", "second.py")
    time.sleep(6)
    steps.check("(vi) Jan's cap of one at a time: a second paused task is not offered to Jan while one runs",
                bool(running) and stack.task(second)["state"] == "paused" and not stack.of_type("handoff.offered", second),
                f"running {bool(running)}, second {stack.task(second)['state']}")
    stack.put("/v1/network/me/handoffs", {"give": "ask"}, "jesus")
    stopped_ms = int(time.time() * 1000)
    out = subprocess.run([sys.executable, MAIN, "takeover", "stop", task, "--daemon", stack.jan.url],
                         capture_output=True, text=True, env={**os.environ, "PASTOR_HOME": stack.jan.home})
    paused = wait_until(lambda: stack.task(task).get("paused"), 30) or {}
    time.sleep(5)
    again = [e["data"]["agent"] for e in stack.of_type("handoff.offered", task)
             if e["at_ms"] >= stopped_ms and e["data"]["agent"].startswith("jan/")]
    steps.check("(vii) Jan stops the takeover: paused with handed_back, records kept, not offered to Jan again",
                out.returncode == 0 and paused.get("reason") == "handed_back" and len(stack.records(task)) >= 2
                and paused.get("by", "").startswith("jan/") and not again,
                f"reason {paused.get('reason')} by {paused.get('by')}, offered to Jan again {again}")


def inspect(stack: Stack, steps: Steps) -> None:
    jesus_sessions = [s.session_id for s in stack.sessions if s.session_id]
    secrets_of_jesus = [DAEMON_KEYS[stack.jesus.url], stack.jesus.home, stack.jesus.clone, *jesus_sessions]
    places = {"Jan's PASTOR_HOME": stack.jan.home, "the takeover clone": os.path.join(stack.jan.home, "takeovers")}
    found = {}
    for name, root in places.items():
        for folder, _, files in os.walk(root):
            for file in files:
                try:
                    text = open(os.path.join(folder, file), "rb").read().decode("utf-8", "replace")
                except OSError:
                    continue
                for secret in secrets_of_jesus:
                    if secret and secret in text:
                        found.setdefault(name, set()).add(os.path.relpath(os.path.join(folder, file), root))
    hub = open(stack.served.db_path, "rb").read().decode("utf-8", "replace")
    in_hub = [s for s in secrets_of_jesus if s and s in hub]
    steps.check("nothing of Jesus's moved: no daemon key, home, checkout path or session id in Jan's PASTOR_HOME, "
                "the takeover clone or the hub", not found and not in_hub,
                f"found {found or 'none'}, in the hub {len(in_hub)}")
    started = [e for e in stack.log_of(stack.jan) if e.get("event") == "takeover.session"]
    steps.check("what separates the two people in this local stand-in",
                bool(started), "one real Claude Code login on this Mac for both, so the same config folder; apart: "
                f"PASTOR_HOME {stack.jesus.home} vs {stack.jan.home}, checkout {stack.jesus.clone} vs the takeover "
                f"clone {os.path.join(stack.jan.home, 'takeovers', takeover._name(SPACE))}, git identity jesus vs jan "
                f"(GIT_CONFIG_GLOBAL), and separate daemons on ports {stack.jesus.port} and {stack.jan.port}")


def run(stack: Stack, steps: Steps) -> None:
    jesus = stack.install(stack.jesus, "--allow-resume", "--pre-push")
    jan = stack.install(stack.jan, "--allow-takeovers")
    steps.check("both people install Pastor; Jan allows takeovers for this project",
                jesus.returncode == 0 and jan.returncode == 0
                and os.path.exists(os.path.join(stack.jan.home, "takeovers", "claude-settings.json")),
                (jesus.stderr + jan.stderr).strip()[:200] or "installed")
    stack.jesus.start(PASTOR_SAME_AGENT_S="10", PASTOR_USAGE_LINE=LINE)
    stack.jan.start(GIT_CONFIG_GLOBAL=stack.jan_git, PASTOR_TAKEOVER_MODEL="haiku", PASTOR_USAGE_LINE=LINE,
                    PASTOR_TAKEOVER_SETTING_SOURCES="project,local")
    settings = [stack.put("/v1/network/settings", {"token_sharing": "on"}, "jesus")[0],
                stack.put("/v1/network/me/handoffs", {"give": "window", "window_s": WINDOW_S}, "jesus")[0],
                stack.put("/v1/network/me/handoffs", {"take": "on", "sessions": "on", "daily": 10, "reserve": 1.0},
                          "jan")[0]]
    told = wait_until(lambda: stack.of_type("network.sharing"), 10)
    steps.check("token sharing on for the network (every member told) and Jan's allow on",
                settings == [200, 200, 200] and bool(told), f"answers {settings}")
    if story(stack, steps):
        proactive(stack, steps)
        veto(stack, steps)
        cap_and_hand_back(stack, steps)
        nobody(stack, steps)
    inspect(stack, steps)


def main() -> int:
    parser = argparse.ArgumentParser(description="The handoff story with real Claude Code sessions on two local "
                                                 "PASTOR_HOMEs: a hard stop, a check-in at usage low, a veto, nobody "
                                                 "eligible, duplicate delivery, the at-once cap and a hand-back.")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "handoff-" + time.strftime("%Y%m%d-%H%M%S")))
    parser.add_argument("--ports", default="8810-8814")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    steps = Steps()
    stack = Stack(args.folder, port_range(args.ports))
    try:
        run(stack, steps)
    finally:
        stack.close()
        if not args.keep:
            shutil.rmtree(args.folder, ignore_errors=True)
    print(f"{'FAIL' if steps.failed else 'PASS'}: {steps.failed} step(s) failed", flush=True)
    return 1 if steps.failed else 0


if __name__ == "__main__":
    sys.exit(main())
