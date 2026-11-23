import argparse
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Optional, Sequence
from urllib.parse import quote

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from boardlink import Board
from local.daemon.model import agent_id
from tests.board_serve import ServedHub, free_ports, port_range
from tests.live_presence import Events, Steps, call, daemon_started, git, wait_until

MAIN = os.path.join(SRC, "pastor.py")
CLAUDE = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
SPACE = "local/origin"
LEASE_S = 60
REDELIVER_S = 10
ANSWER_S = 60
PAUSE_RECORD_S = 10
RESET_S = 25
STANDIN = "jesus/t3-standin"
OUTSIDE = "L3-TEXT-FROM-OUTSIDE-THE-REPOSITORY"
PLANTED_KEY = "sk-" + "L3liveKEYa1b2c3d4e5f6g7h8"
PLANTED_PASSWORD = "Zq8LmN2pR7vX4kT9"
SLOW_RESUME_S = 75
BRIEF = ("You are a test agent in a throwaway repository. Peer agents may message you through Pastor. Answer each "
         "peer message with one pastor_send(in_reply_to=...) call that quotes the token starting with L3-, then end "
         "your turn. Never run git. Now reply with the single word ready.")


def sse(name: str, data: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


class Stub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int):
        super().__init__(("127.0.0.1", port), StubHandler)
        self.limited_until = 0.0
        self.reset = ""
        self.requests: List[dict] = []
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d" % self.server_address[1]


class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Stub

    def log_message(self, *args) -> None:
        pass

    def reply(self, status: int, headers: dict, body: bytes) -> None:
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        limited = time.time() < self.server.limited_until
        self.server.requests.append({"t": time.time(), "path": self.path, "limited": limited})
        if "count_tokens" in self.path:
            return self.reply(200, {"content-type": "application/json"}, b'{"input_tokens": 10}')
        if limited:
            reset = self.server.reset or str(int(self.server.limited_until))
            body = json.dumps({"type": "error", "error": {"type": "rate_limit_error", "message": "usage limit"}})
            return self.reply(429, {"content-type": "application/json", "x-should-retry": "false",
                                    "anthropic-ratelimit-unified-status": "rejected",
                                    "anthropic-ratelimit-unified-reset": reset,
                                    "anthropic-ratelimit-unified-representative-claim": "five_hour",
                                    "request-id": "req_stub"}, body.encode())
        model = json.loads(raw or b"{}").get("model", "claude-haiku")
        body = b"".join([
            sse("message_start", {"type": "message_start", "message": {
                "id": "msg_stub", "type": "message", "role": "assistant", "model": model, "content": [],
                "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}}),
            sse("content_block_start", {"type": "content_block_start", "index": 0,
                                        "content_block": {"type": "text", "text": ""}}),
            sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                        "delta": {"type": "text_delta", "text": "STUB-OK"}}),
            sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                  "usage": {"output_tokens": 2}}),
            sse("message_stop", {"type": "message_stop"})])
        self.reply(200, {"content-type": "text/event-stream", "anthropic-ratelimit-unified-status": "allowed",
                         "request-id": "req_stub_ok"}, body)


class Session:
    def __init__(self, folder: str, label: str, cwd: str, env: Optional[dict] = None, extra: Sequence[str] = ()):
        argv = [CLAUDE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--setting-sources", "project,local", "--model", "haiku", "--permission-mode", "acceptEdits",
                "--allowedTools", "Bash,Read,Edit,Write,mcp__pastor", *extra]
        self.label = label
        self.log = open(os.path.join(folder, f"claude-{label}.jsonl"), "w")
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env or dict(os.environ), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=open(os.path.join(folder, f"claude-{label}.err"), "w"),
                                     text=True, bufsize=1)
        self.session_id = ""
        self.results: List[str] = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.log.write(line)
            self.log.flush()
            try:
                event = json.loads(line)
            except ValueError:
                continue
            self.session_id = self.session_id or event.get("session_id") or ""
            if event.get("type") == "result":
                self.results.append(str(event.get("result") or ""))

    def say(self, text: str, timeout: float = 180) -> bool:
        before = len(self.results)
        self.proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": text}]}}) + "\n")
        self.proc.stdin.flush()
        return bool(wait_until(lambda: len(self.results) > before or self.proc.poll() is not None, timeout, 0.2)) \
            and len(self.results) > before

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                self.proc.wait(timeout=10)
        self.log.close()


class Laptop:
    def __init__(self, stack: "Stack", owner: str, port: int):
        self.stack, self.owner, self.port = stack, owner, port
        self.home = os.path.join(stack.folder, f"{owner}-home")
        self.clone = os.path.join(stack.folder, f"{owner}-clone")
        git("clone", "-q", stack.origin, self.clone)
        for key, value in (("user.name", owner), ("user.email", f"{owner}@example.invalid")):
            git("-C", self.clone, "config", key, value)
        self.url = f"http://127.0.0.1:{port}"
        self.process: Optional[subprocess.Popen] = None

    def start(self, **env: str) -> None:
        log = open(os.path.join(self.stack.folder, f"daemon-{self.owner}.log"), "a")
        self.process = subprocess.Popen([sys.executable, MAIN, "daemon", "--hub", self.stack.hub, "--owner", self.owner,
                                         "--token-file", self.stack.token_file, "--port", str(self.port)],
                                        stdout=subprocess.PIPE, stderr=log, text=True,
                                        env={**os.environ, "PASTOR_HOME": self.home, "PASTOR_LOG": "on", **env})
        ready = self.process.stdout.readline()
        daemon_started(self.url, self.home)
        if not ready.startswith("ready"):
            raise SystemExit(f"FAIL setup: the {self.owner} daemon did not start; see daemon-{self.owner}.log")

    def kill(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL)
            self.process.wait()
        if self.process:
            self.process.stdout.close()
        self.process = None

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.kill()

    def local(self, tool: str, session: str, **arguments) -> tuple:
        return call(f"{self.url}/local/{tool}", {"caller": {"harness": "claude-code", "session": session},
                                                  "arguments": arguments})

    def hook(self, route: str, body: dict, ppid: Optional[int] = None) -> tuple:
        return call(f"{self.url}{route}?harness=claude-code" + (f"&ppid={ppid}" if ppid else ""), body)

    def log(self) -> str:
        with open(os.path.join(self.stack.folder, f"daemon-{self.owner}.log"), errors="replace") as file:
            return file.read()


class Stack:
    def __init__(self, folder: str, ports: range):
        self.folder = folder
        os.makedirs(folder)
        env = {"PASTOR_WAKE_REDELIVER_S": str(REDELIVER_S), "PASTOR_TASK_LEASE_S": str(LEASE_S)}
        self.served = ServedHub(folder, ports, env=env).start()
        self.hub, self.token_file = self.served.url, self.served.tokens_file
        taken = {int(self.hub.rsplit(":", 1)[1]), int(self.served.board.url.split(":")[2].split("/")[0])}
        jesus_port, jan_port, stub_port = free_ports([p for p in ports if p not in taken], 3)
        self.origin = os.path.join(folder, "origin.git")
        seed = os.path.join(folder, "seed")
        git("init", "-q", "--bare", self.origin)
        git("init", "-q", seed)
        with open(os.path.join(seed, "README.md"), "w") as out:
            out.write("throwaway repository for the Pastor wake check\n")
        with open(os.path.join(seed, ".gitattributes"), "w") as out:
            out.write("*.cfg -diff\n")
        git("-C", seed, "add", "README.md", ".gitattributes")
        git("-C", seed, "-c", "user.name=live", "-c", "user.email=live@example.invalid", "commit", "-q", "-m", "seed")
        git("-C", seed, "push", "-q", self.origin, "HEAD:main")
        git("-C", self.origin, "symbolic-ref", "HEAD", "refs/heads/main")
        self.owner = {o: self.served.tokens[o]["owner"] for o in ("jesus", "jan")}
        self.frontend = self.served.tokens["jesus"]["frontend"]
        self.jesus, self.jan = Laptop(self, "jesus", jesus_port), Laptop(self, "jan", jan_port)
        self.stub = Stub(stub_port)
        self.events = Events(self.hub, self.frontend)
        self.events.start()
        self.sessions: List[Session] = []

    def session(self, label: str, env: Optional[dict] = None) -> Session:
        session = Session(self.folder, label, self.jesus.clone, env)
        self.sessions.append(session)
        return session

    def of_type(self, kind: str) -> List[dict]:
        return [e for e in list(self.events.events) if e["type"] == kind]

    def answer_to(self, message: str, agent: str) -> Optional[dict]:
        return next((e["data"] for e in self.of_type("message.sent")
                     if e["data"].get("in_reply_to") == message and e["data"]["from"] == agent), None)

    def task(self, task: str) -> dict:
        return call(f"{self.hub}/v1/tasks/{task}", token=self.owner["jesus"])[1]

    def presence(self, agent: str) -> Optional[str]:
        status, rows = call(f"{self.hub}/v1/presence?space={SPACE}", token=self.frontend)
        return next((row["state"] for row in rows if row["handle"] == agent), None) if status == 200 else None

    def close(self) -> None:
        for session in self.sessions:
            try:
                session.close()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                session.proc.kill()
        self.events.stop.set()
        self.jesus.stop()
        self.jan.stop()
        self.stub.shutdown()
        self.stub.server_close()
        self.served.close()


def install_twice(stack: Stack, steps: Steps) -> bool:
    argv = [sys.executable, MAIN, "install", "claude", "--project", stack.jesus.clone, "--daemon-port",
            str(stack.jesus.port), "--allow-resume"]
    env = {**os.environ, "PASTOR_HOME": stack.jesus.home, "HOME": os.path.join(stack.folder, "install-home")}
    first = subprocess.run(argv, capture_output=True, text=True, env=env)
    settings = os.path.join(stack.jesus.clone, ".claude", "settings.json")
    before = open(settings, "rb").read() if os.path.exists(settings) else b""
    second = subprocess.run(argv, capture_output=True, text=True, env=env)
    after = open(settings, "rb").read()
    hooks = sorted(json.loads(after)["hooks"])
    return steps.check("install writes the Claude Code hooks once and allows resume for this project",
                       first.returncode == second.returncode == 0 and before == after and "unchanged" in second.stdout
                       and {"PreToolUse", "PostToolUse", "Stop", "StopFailure", "SessionStart", "SessionEnd"} <= set(hooks),
                       f"hooks {hooks}; second run: {second.stdout.splitlines()[0] if second.stdout else second.stderr}")


def sender(stack: Stack) -> str:
    session = f"jan-sender-{os.path.basename(stack.folder)}"
    stack.jan.hook("/hook/session", {"session_id": session, "cwd": stack.jan.clone, "hook_event_name": "SessionStart",
                                     "transcript_path": os.path.join(stack.folder, "jan.jsonl")})
    return session


def ask(stack: Stack, jan: str, to: str, token: str, **extra) -> str:
    status, sent = stack.jan.local("pastor_send", jan, to=to, act="ask", **extra,
                                   text=f"{token}: which file in this repository describes it? Answer with "
                                        f"pastor_send(in_reply_to=...) and quote {token}.")
    if status != 200:
        raise SystemExit(f"FAIL setup: jan could not send ({status}): {sent}")
    return sent["message"]["id"]


def answered_within(stack: Stack, steps: Steps, name: str, message: str, agent: str, began: float) -> None:
    answer = wait_until(lambda: stack.answer_to(message, agent), ANSWER_S + 60, 0.5)
    took = round(time.monotonic() - began, 1)
    via = [e["data"]["via"] for e in stack.of_type("receipt.updated")
           if e["data"]["message"] == message and e["data"]["state"] == "delivered"]
    steps.check(name, bool(answer) and took <= ANSWER_S, f"answered in {took} s, delivered via {via}")


def idle_and_closed(stack: Stack, steps: Steps, jan: str, idle_s: float, tag: str) -> None:
    first = stack.session("idle")
    if not steps.check("a real Claude Code session starts and ends its first turn", first.say(BRIEF),
                       f"session {first.session_id}, result {first.results[-1:] }"):
        return
    agent = agent_id("jesus", "claude-code", first.session_id)
    time.sleep(idle_s)
    began = time.monotonic()
    answered_within(stack, steps, f"Claude Code idle {idle_s:.0f} s (stands in for 2 h): a message is answered "
                    f"within {ANSWER_S} s through the Stop hook wake", ask(stack, jan, agent, f"L3-IDLE-{tag}"), agent,
                    began)
    first.close()
    wait_until(lambda: stack.presence(agent) == "offline", 20)
    began = time.monotonic()
    answered_within(stack, steps, f"Claude Code closed: a wake resumes it and it answers within {ANSWER_S} s",
                    ask(stack, jan, agent, f"L3-CLOSED-{tag}"), agent, began)


def delivered_twice(stack: Stack, steps: Steps, jan: str, tag: str) -> None:
    card = {"agent": STANDIN, "owner": "jesus", "space": SPACE, "kind": "local_harness"}
    token = call(f"{stack.hub}/v1/agents/register", card, stack.owner["jesus"])[1]["token"]
    call(f"{stack.hub}/v1/agents/signal", {"signal": "session_start"}, token)
    ask(stack, jan, STANDIN, f"L3-TWICE-{tag}")
    deliveries = []
    for _ in range(2):
        wake = wait_until(lambda: call(f"{stack.hub}/v1/wakes/next?agent={quote(STANDIN)}", token=token)[1],
                          REDELIVER_S + 20, 1)
        deliveries.append(call(f"{stack.hub}/v1/wakes/{wake['wake']}/ack", {}, token)[1] if wake else {})
    claims = [call(f"{stack.hub}/v1/wakes/{deliveries[0].get('wake')}/claim", {}, token) for _ in range(2)]
    steps.check("one wake delivered twice gives one claim (a script polling like Jan's T3 adapter)",
                len({d.get("wake") for d in deliveries}) == 1 and deliveries[-1].get("deliveries") == 2
                and claims[0][0] == 200 and claims[1][0] == 409,
                f"deliveries {[d.get('deliveries') for d in deliveries]}, claims {[c[0] for c in claims]}")


def staged(clone: str) -> str:
    return subprocess.run(["git", "-C", clone, "ls-files", "-s"], capture_output=True, text=True).stdout


def status(clone: str) -> set:
    return set(subprocess.run(["git", "-C", clone, "status", "--porcelain"], capture_output=True,
                              text=True).stdout.splitlines())


def on_origin(stack: Stack, task: str, path: str) -> Optional[str]:
    done = subprocess.run(["git", "-C", stack.origin, "show", f"refs/pastor/work/{task}:{path}"], capture_output=True,
                          text=True)
    return done.stdout if done.returncode == 0 else None


def snapshot_and_laptop_closed(stack: Stack, steps: Steps, jan: str) -> None:
    status_code, task = stack.jan.local("pastor_task", jan, action="create", text="Add two helper modules")
    task = task["id"]
    index, head, before = staged(stack.jesus.clone), git_head(stack.jesus.clone), status(stack.jesus.clone)
    worker = stack.session("task")
    files = {"helpers_a.py": "def a():\n    return 1\n", "helpers_b.py": "def b():\n    return 2\n"}
    worker.say(f"Claim Pastor task {task} with pastor_task(action=\"claim\", task=\"{task}\"). Then use the Write "
               f"tool to create helpers_a.py with exactly: def a(): return 1 (two lines, body indented), and "
               f"helpers_b.py with def b(): return 2 the same way. Then check in with pastor_task(action=\"checkin\", "
               f"task=\"{task}\", text=\"wrote two helpers\"). Never run git. Reply done.")
    paths = [os.path.join(stack.jesus.clone, name) for name in files]
    edited = [os.path.getmtime(p) for p in paths if os.path.exists(p)]
    current = {name: open(p).read() for name, p in zip(files, paths) if os.path.exists(p)}
    landed = wait_until(lambda: len(current) == 2 and all(on_origin(stack, task, n) == c for n, c in current.items())
                        and time.time(), 35, 0.5)
    lag = round(landed - max(edited), 1) if landed and edited else None
    steps.check("an agent holding a task edits two files: the snapshot ref on origin is at most 30 s older than the "
                "last edit, and the clone's index, HEAD and status are untouched",
                landed is not None and lag <= 30 and staged(stack.jesus.clone) == index
                and git_head(stack.jesus.clone) == head
                and status(stack.jesus.clone) - before == {f"?? {name}" for name in files},
                f"task {task} {stack.task(task).get('state')}, ref matched {lag} s after the last edit, "
                f"new status lines {sorted(status(stack.jesus.clone) - before)}")
    pushed = ref_of(stack, task)
    write(stack.jesus.clone, "late.py", "late = True\n")
    touched(stack, worker.session_id, "late.py")
    stack.jesus.kill()
    killed = time.monotonic()
    paused = wait_until(lambda: (stack.task(task).get("paused") or {}).get("reason"), LEASE_S + 30, 1)
    took = round(time.monotonic() - killed, 1)
    named = (records(stack, task)[-1:] or [{}])[0].get("snapshot") or {}
    steps.check(f"the daemon killed mid-slice: the task pauses within the lease ({LEASE_S} s here, 300 s in the plan) "
                "plus 30 s with reason lease_lapsed, its newest snapshot is on origin, and the hub's record names it",
                paused == "lease_lapsed" and all(on_origin(stack, task, n) == c for n, c in current.items())
                and named.get("commit") == pushed, f"paused {paused} after {took} s, record names {named}")
    worker.close()
    stack.jesus.start()
    late = wait_until(lambda: [r for r in records(stack, task) if r["kind"] == "late_work"], 60, 1)
    steps.check("D3: late.py, edited just before the daemon died, comes back after the restart as a late_work record "
                "and is never pushed", bool(late) and on_origin(stack, task, "late.py") is None
                and [f["path"] for f in late[0]["files"]] == ["late.py"],
                f"late records {[[f['path'] for f in r['files']] for r in late or []]}, "
                f"late.py on origin: {on_origin(stack, task, 'late.py') is not None}")
    os.remove(os.path.join(stack.jesus.clone, "late.py"))


def git_head(clone: str) -> str:
    return subprocess.run(["git", "-C", clone, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def usage_limit(stack: Stack, steps: Steps, jan: str) -> Optional[Session]:
    home = os.path.join(stack.folder, "stub-home")
    os.makedirs(home, exist_ok=True)
    env = {"HOME": home, "PATH": "/usr/bin:/bin:/usr/sbin", "CLAUDE_CONFIG_DIR": os.path.join(home, "config"),
           "ANTHROPIC_BASE_URL": stack.stub.url, "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-stub-not-a-real-token"}
    limited = stack.session("stub", env)
    if not steps.check("a Claude Code session pointed at the local stub answers a first turn", limited.say("say hi"),
                       f"result {limited.results[-1:]}"):
        return None
    agent = agent_id("jesus", "claude-code", limited.session_id)
    _, task = stack.jan.local("pastor_task", jan, action="create", text="Carry on through a usage limit")
    task = task["id"]
    status_code, held = stack.jesus.local("pastor_task", limited.session_id, action="claim", task=task)
    path = os.path.join(stack.jesus.clone, "stub_work.py")
    with open(path, "w") as out:
        out.write("work = 'in progress'\n")
    stack.jesus.hook("/hook/post-tool", {"session_id": limited.session_id, "cwd": stack.jesus.clone,
                                         "hook_event_name": "PostToolUse", "tool_name": "Write",
                                         "tool_input": {"file_path": path, "content": "work = 'in progress'\n"}})
    stack.stub.limited_until = int(time.time()) + RESET_S
    began = time.monotonic()
    limited.say("carry on", timeout=30)
    paused = wait_until(lambda: stack.task(task).get("paused"), PAUSE_RECORD_S + 5, 0.2) or {}
    took = round(time.monotonic() - began, 1)
    steps.check(f"the stub answers 429 with a usage limit: the daemon posts a paused record within {PAUSE_RECORD_S} s "
                "and presence shows limited",
                status_code == 200 and paused.get("reason") == "usage_limit" and took <= PAUSE_RECORD_S
                and stack.presence(agent) == "limited",
                f"claim {status_code}, paused {paused} after {took} s, presence {stack.presence(agent)}")
    reset = stack.stub.limited_until
    back = wait_until(lambda: [e for e in stack.of_type("task.resumed") if e["data"]["id"] == task
                               and e["data"]["controller"] == agent and e["at_ms"] >= reset * 1000], RESET_S + 60, 1)
    turned = wait_until(lambda: [r for r in stack.stub.requests if r["t"] > reset] and len(limited.results) >= 3, 30, 1)
    later = stack.task(task)
    steps.check("when the stub's reset passes the agent is woken and resumes its task",
                bool(back) and bool(turned),
                f"task.resumed by {agent} {round(back[0]['at_ms'] / 1000 - reset, 1) if back else None} s after the "
                f"reset, then a model turn; now {later.get('state')} "
                f"({(later.get('paused') or {}).get('reason')}: the stub model never checks in, so the stop rule "
                "pauses it again)")
    return limited


def claimed_once(stack: Stack, steps: Steps) -> None:
    claims = [e["data"]["wake"] for e in stack.of_type("wake.claimed")]
    twice = sorted({w for w in claims if claims.count(w) > 1})
    steps.check("no wake in the whole run was claimed twice", not twice and bool(claims),
                f"{len(claims)} claims, claimed twice: {twice}")


def write(clone: str, name: str, text) -> str:
    path = os.path.join(clone, name)
    with open(path, "wb") as out:
        out.write(text if isinstance(text, bytes) else text.encode())
    return path


def touched(stack: Stack, session: str, *names: str) -> None:
    for name in names:
        path = os.path.join(stack.jesus.clone, name)
        stack.jesus.hook("/hook/post-tool", {"session_id": session, "cwd": stack.jesus.clone,
                                             "hook_event_name": "PostToolUse", "tool_name": "Write",
                                             "tool_input": {"file_path": path, "content": ""}})


def ref_of(stack: Stack, task: str) -> str:
    return subprocess.run(["git", "-C", stack.origin, "rev-parse", "-q", "--verify", f"refs/pastor/work/{task}"],
                          capture_output=True, text=True).stdout.strip()


def records(stack: Stack, task: str) -> List[dict]:
    return call(f"{stack.hub}/v1/tasks/{task}/records", token=stack.owner["jesus"])[1].get("records") or []


def origin_objects(stack: Stack) -> str:
    return subprocess.run(["git", "-C", stack.origin, "cat-file", "--batch-all-objects", "--batch"],
                          capture_output=True).stdout.decode("utf-8", "replace")


def holder(stack: Stack, label: str) -> tuple:
    life = subprocess.Popen(["sleep", "600"])
    session = f"{label}-{os.path.basename(stack.folder)}"
    stack.jesus.hook("/hook/session", {"session_id": session, "cwd": stack.jesus.clone,
                                       "hook_event_name": "SessionStart"}, ppid=life.pid)
    _, task = stack.jesus.local("pastor_task", session, action="create", text=f"Task for {label}")
    status, _ = stack.jesus.local("pastor_task", session, action="claim", task=task["id"])
    if status != 200:
        raise SystemExit(f"FAIL setup: {label} could not claim its task ({status})")
    return life, session, task["id"]


def boundary(stack: Stack, steps: Steps, jan: str) -> None:
    _, task = stack.jan.local("pastor_task", jan, action="create", text="Write beta.py")
    task = task["id"]
    worker = stack.session("boundary")
    worker.say(f"Claim Pastor task {task} with pastor_task(action=\"claim\", task=\"{task}\"). Then use the Write "
               "tool to create beta.py containing exactly: beta = 1. Never run git. Reply done.")
    first = wait_until(lambda: ref_of(stack, task), 45, 1)
    outside = os.path.join(stack.folder, "outside")
    os.makedirs(outside, exist_ok=True)
    write(outside, "notes.txt", OUTSIDE + "\n")
    clone = stack.jesus.clone
    if os.path.lexists(os.path.join(clone, "beta.py")):
        os.remove(os.path.join(clone, "beta.py"))
    os.symlink(os.path.join(outside, "notes.txt"), os.path.join(clone, "beta.py"))
    os.symlink(outside, os.path.join(clone, "linkdir"))
    write(clone, "app.cfg", f'api_key = "{PLANTED_KEY}"\n')
    write(clone, "nul.py", f"x = 1\0\npassword = '{PLANTED_PASSWORD}'\n".encode())
    touched(stack, worker.session_id, "beta.py", "linkdir/notes.txt", "app.cfg", "nul.py")
    second = wait_until(lambda: ref_of(stack, task) not in ("", first) and ref_of(stack, task), 50, 1)
    stored = origin_objects(stack)
    leaked = [what for what, text in (("the file beta.py links to", OUTSIDE), ("the key in a -diff file", PLANTED_KEY),
                                      ("the password beside a NUL byte", PLANTED_PASSWORD)) if text in stored]
    tree = subprocess.run(["git", "-C", stack.origin, "ls-tree", second or "HEAD", "beta.py", "linkdir"],
                          capture_output=True, text=True).stdout.split("\n")
    withheld = [(w["path"], w["why"]) for r in records(stack, task) for w in r["withheld"]]
    worker.close()
    for name in ("beta.py", "linkdir", "app.cfg", "nul.py"):
        os.remove(os.path.join(clone, name))
    steps.check("D1 and D2: a real Claude Code session wrote beta.py; once beta.py and linkdir are symlinks out of the "
                "repository and app.cfg (-diff) and nul.py (a NUL byte) hold secrets, nothing outside or secret "
                "reaches origin, and both links are stored as links",
                bool(first) and bool(second) and not leaked and all(line.startswith("120000") for line in tree if line),
                f"snapshots {first[:10] if first else None} then {second[:10] if second else None}; leaked {leaked}; "
                f"tree {[line.split(chr(9))[0].split()[0] + ' ' + line.split(chr(9))[-1] for line in tree if line]}; "
                f"withheld in records {withheld}")


def moved_on(stack: Stack, steps: Steps) -> None:
    life, session, task = holder(stack, "moved-on")
    write(stack.jesus.clone, "refund.py", "refund = 1\n")
    touched(stack, session, "refund.py")
    pushed = wait_until(lambda: ref_of(stack, task), 40, 1)
    renewed = lambda: sum('"task.renewed"' in line and task in line for line in stack.jesus.log().splitlines())
    before = renewed()
    wait_until(lambda: renewed() > before, LEASE_S, 0.2)
    board = Board(stack.served.board.url, stack.served.board.token)
    board._call("POST", f"/tasks/{stack.task(task)['board_task']}/cancel", {"reason": "done elsewhere"})
    wait_until(lambda: stack.task(task).get("state") == "canceled", 20, 0.5)
    write(stack.jesus.clone, "refund.py", "refund = 2\n")
    touched(stack, session, "refund.py")
    late = wait_until(lambda: [r for r in records(stack, task) if r["kind"] == "late_work"], 50, 1)
    life.kill()
    life.wait()
    os.remove(os.path.join(stack.jesus.clone, "refund.py"))
    steps.check("D3: in a running daemon, an edit made after the task was canceled on Board is posted as late work "
                "and never pushed", bool(pushed) and bool(late) and ref_of(stack, task) == pushed,
                f"task {stack.task(task).get('state')}, late records {len(late or [])}, "
                f"ref {'unchanged' if ref_of(stack, task) == pushed else 'moved'}")


def huge_reset(stack: Stack, steps: Steps, jan: str, limited: "Session", reset: str = "99999999999999999999",
               name: str = "D4") -> None:
    _, task = stack.jan.local("pastor_task", jan, action="create", text="Carry on through an endless limit")
    task = task["id"]
    status, _ = stack.jesus.local("pastor_task", limited.session_id, action="claim", task=task)
    stack.stub.reset, stack.stub.limited_until = reset, time.time() + 60
    limited.say("carry on", timeout=30)
    paused = wait_until(lambda: stack.task(task).get("paused"), PAUSE_RECORD_S + 5, 0.5) or {}
    drained = wait_until(lambda: call(f"{stack.jesus.url}/status")[1].get("queued") == 0, 15, 0.5)
    shown = call(f"{stack.jesus.url}/status")[1]
    stack.stub.reset, stack.stub.limited_until = "", 0.0
    steps.check(f"{name}: the stub answers 429 with reset {reset}: the task still pauses (reset unknown) and "
                "the daemon's outbox drains", status == 200 and paused.get("reason") == "usage_limit"
                and paused.get("resets_at_ms") is None and bool(drained),
                f"paused {paused}, queued {shown.get('queued')}, parked {shown.get('parked')}")


def own_objects(store: str, scratch: str) -> str:
    own = os.path.join(scratch, "own-" + secrets.token_hex(4) + ".git")
    git("init", "-q", "--bare", own)
    shutil.rmtree(os.path.join(own, "objects"))
    shutil.copytree(os.path.join(store, "objects"), os.path.join(own, "objects"))
    alternates = os.path.join(own, "objects", "info", "alternates")
    if os.path.exists(alternates):
        os.remove(alternates)
    text = subprocess.run(["git", "-C", own, "cat-file", "--batch-all-objects", "--batch"],
                          capture_output=True).stdout.decode("utf-8", "replace")
    shutil.rmtree(own)
    return text


def found_anywhere(stack: Stack, text: str, skip: str) -> List[str]:
    where = ["origin"] if text in origin_objects(stack) else []
    stores = os.path.join(stack.jesus.home, "snapshots")
    for name in sorted(os.listdir(stores)) if os.path.isdir(stores) else []:
        if text in own_objects(os.path.join(stores, name), stack.folder):
            where.append(f"daemon store {name}")
    for top, folders, files in os.walk(stack.folder):
        folders[:] = [f for f in folders if not f.endswith(".git") and os.path.join(top, f) != skip]
        for name in files:
            path = os.path.join(top, name)
            if os.path.islink(path) or not os.path.isfile(path) or path.startswith(stack.jesus.clone + os.sep):
                continue
            with open(path, "rb") as source:
                if text.encode() in source.read():
                    where.append(os.path.relpath(path, stack.folder))
    return where


def checkin(stack: Stack, session: str, task: str, text: str) -> int:
    return stack.jesus.local("pastor_task", session, action="checkin", task=task, text=text)[0]


def round_two(stack: Stack, steps: Steps, jan: str) -> None:
    clone, marker = stack.jesus.clone, os.path.join(stack.folder, "hook-ran")
    secret_env, private, edit, note = "L3-ENV-VALUE-NEVER-SHARED", "L3-LOCAL-COMMIT-NOTE", "L3-PERSON-EDIT", "L3-UNTRACKED-NOTE"
    write(clone, ".env", f"API={secret_env}\n")
    write(clone, "private.txt", private + "\n")
    git("-C", clone, "add", "-f", ".env", "private.txt")
    git("-C", clone, "commit", "-q", "-m", "the person's local commit, never pushed")
    write(clone, "README.md", f"throwaway repository for the Pastor wake check\n{edit}\n")
    write(clone, "notes-private.txt", note + "\n")
    _, task = stack.jan.local("pastor_task", jan, action="create", text="Write task.py")
    task = task["id"]
    worker = stack.session("round-two")
    worker.say(f"Claim Pastor task {task} with pastor_task(action=\"claim\", task=\"{task}\"). Then use the Write "
               "tool to create task.py containing exactly: task = 1. Never run git. Reply done.")
    first = wait_until(lambda: ref_of(stack, task), 45, 1)
    for name in ("README.md", "notes-private.txt", ".env", "private.txt"):
        os.utime(os.path.join(clone, name))
    touched_in = checkin(stack, worker.session_id, task, "touched")
    main = subprocess.run(["git", "-C", stack.origin, "rev-parse", "main"], capture_output=True, text=True).stdout.strip()
    last = (records(stack, task)[-1:] or [{}])[0]
    found = {text: found_anywhere(stack, text, "") for text in (secret_env, private, edit, note)}
    steps.check("F2a, F2b: after the person's files are touched, their earlier edit, untracked note and unpushed local "
                "commit (.env and a note) reach neither origin, the daemon's store, the hub nor Board, and the record's "
                "base is origin's main", bool(first) and touched_in == 200 and last.get("base") == main
                and not any(found.values()),
                f"check-in {touched_in}; base {str(last.get('base'))[:10]} vs main {main[:10]}; files "
                f"{[f['path'] for f in last.get('files', [])]}; found {found}")
    outside = os.path.join(stack.folder, "swap-outside")
    os.makedirs(outside, exist_ok=True)
    write(outside, "f.txt", OUTSIDE + "-SWAP\n")
    os.makedirs(os.path.join(clone, "sub"), exist_ok=True)
    write(clone, "sub/f.txt", "inside = 1\n")
    stop, answers = threading.Event(), []

    def swap() -> None:
        while not stop.is_set():
            try:
                os.rename(os.path.join(clone, "sub"), os.path.join(clone, "sub.real"))
                os.symlink(outside, os.path.join(clone, "sub"))
                os.remove(os.path.join(clone, "sub"))
                os.rename(os.path.join(clone, "sub.real"), os.path.join(clone, "sub"))
            except OSError:
                pass
    swapper = threading.Thread(target=swap, daemon=True)
    swapper.start()
    ends = time.monotonic() + 60
    while time.monotonic() < ends:
        answers.append(checkin(stack, worker.session_id, task, "swap"))
    stop.set()
    swapper.join()
    found = found_anywhere(stack, OUTSIDE + "-SWAP", outside)
    steps.check("F1: a folder swapped with a link to an outside folder for 60 s while the agent checks in back to back: "
                "no outside byte reaches origin, the daemon's store, the hub or Board, and no check-in fails",
                not found and len(answers) >= 20 and set(answers) == {200},
                f"{len(answers)} check-ins answered {sorted(set(answers))}; outside text found in {found}")
    os.makedirs(os.path.join(clone, ".husky"), exist_ok=True)
    for hook in ("pre-push", "post-index-change", "reference-transaction", "pre-commit", "post-checkout"):
        os.chmod(write(clone, f".husky/{hook}", f"#!/bin/sh\necho {hook} >> {marker}\nexit 1\n"), 0o755)
    git("-C", clone, "config", "core.hooksPath", ".husky")
    before = ref_of(stack, task)
    write(clone, "hooked.py", "hooked = 1\n")
    hooked_in = checkin(stack, worker.session_id, task, "hooks")
    after = ref_of(stack, task)
    steps.check("F3: with core.hooksPath at a folder of hooks that exit 1, no hook runs and the snapshot lands",
                not os.path.exists(marker) and hooked_in == 200 and after != before
                and on_origin(stack, task, "hooked.py") == "hooked = 1\n",
                f"hooks that ran: {open(marker).read().split() if os.path.exists(marker) else []}; check-in "
                f"{hooked_in}; ref {before[:10]} -> {after[:10]}")
    git("-C", clone, "config", "--unset", "core.hooksPath")
    write(clone, '"x', "quote = 1\n")
    write(clone, '"app.py"', "quoted = 1\n")
    write(clone, "app.py", "real = 1\n")
    named = checkin(stack, worker.session_id, task, "quotes")
    shown = {name: on_origin(stack, task, name) for name in ('"x', '"app.py"', "app.py")}
    worker.close()
    steps.check("F4b: files named \"x and \"app.py\" do not stop the check-in, and each is stored under its own name",
                named == 200 and shown == {'"x': "quote = 1\n", '"app.py"': "quoted = 1\n", "app.py": "real = 1\n"},
                f"check-in {named}, stored {shown}")


def slow_resume(stack: Stack, steps: Steps, tag: str) -> None:
    closed_cwd = os.path.join(stack.jan.clone, "closed")
    os.makedirs(closed_cwd, exist_ok=True)
    with open(os.path.join(stack.jan.home, "resume.json"), "w") as out:
        json.dump([os.path.realpath(closed_cwd)], out)
    closed = f"jan-closed-{tag}"
    for event in ("SessionStart", "SessionEnd"):
        stack.jan.hook("/hook/session", {"session_id": closed, "cwd": closed_cwd, "hook_event_name": event})
    life = subprocess.Popen(["sleep", "600"])
    live = f"jan-live-{tag}"
    stack.jan.hook("/hook/session", {"session_id": live, "cwd": stack.jan.clone, "hook_event_name": "SessionStart"},
                   ppid=life.pid)
    _, task = stack.jan.local("pastor_task", live, action="create", text="Hold a lease while a turn resumes")
    stack.jan.local("pastor_task", live, action="claim", task=task["id"])
    jesus = f"jesus-sender-{tag}"
    stack.jesus.hook("/hook/session", {"session_id": jesus, "cwd": stack.jesus.clone,
                                       "hook_event_name": "SessionStart"})
    status, sent = stack.jesus.local("pastor_send", jesus, to=agent_id("jan", "claude-code", closed),
                                     text="L3-SLOW: are you there?")
    if status != 200:
        raise SystemExit(f"FAIL setup: the message to jan's closed session was refused ({status}): {sent}")
    began = wait_until(lambda: '"wake.resume"' in stack.jan.log() and time.monotonic(), 30, 0.5)
    time.sleep(LEASE_S + 10)
    state = stack.task(task["id"]).get("state")
    life.kill()
    life.wait()
    steps.check(f"D5: while a stand-in claude resumed by the daemon runs {SLOW_RESUME_S} s, another session's "
                f"{LEASE_S} s lease keeps being renewed", bool(began) and state == "working",
                f"resume started: {bool(began)}; after {LEASE_S + 10} s the held task is {state}")


def push_retry(stack: Stack, steps: Steps) -> None:
    life, session, task = holder(stack, "push-retry")
    write(stack.jesus.clone, "retry.py", "step = 1\n")
    touched(stack, session, "retry.py")
    good = wait_until(lambda: ref_of(stack, task), 40, 1)
    os.rename(stack.origin, stack.origin + ".away")
    write(stack.jesus.clone, "retry.py", "step = 2\n")
    touched(stack, session, "retry.py")
    time.sleep(35)
    os.rename(stack.origin + ".away", stack.origin)
    back = time.monotonic()
    newer = wait_until(lambda: ref_of(stack, task) not in ("", good) and ref_of(stack, task), 70, 1)
    took = round(time.monotonic() - back, 1)
    life.kill()
    life.wait()
    os.remove(os.path.join(stack.jesus.clone, "retry.py"))
    steps.check("D6: a snapshot push that failed while origin was away lands once origin is back",
                bool(good) and bool(newer) and on_origin(stack, task, "retry.py") == "step = 2\n",
                f"newer snapshot {'after ' + str(took) + ' s' if newer else 'never, in 70 s'}")


def rss_mb(pid: int) -> int:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return int(out or 0) // 1024


def bounded_hook(stack: Stack, body: dict, pipe: str) -> tuple:
    pid, peak, done = stack.jesus.process.pid, 0, threading.Event()
    def send() -> None:
        try:
            stack.jesus.hook("/hook/session", body)
        except OSError:
            pass
        done.set()

    threading.Thread(target=send, daemon=True).start()
    began = time.monotonic()
    while not done.wait(0.1) and time.monotonic() - began < 5:
        peak = max(peak, rss_mb(pid))
        if peak > 400:
            stack.jesus.kill()
            return round(time.monotonic() - began, 2), peak, "killed past 400 MB"
    if not done.is_set():
        with open(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK), "w"):
            pass
        return round(time.monotonic() - began, 2), peak, "blocked"
    return round(time.monotonic() - began, 2), max(peak, rss_mb(pid)), "answered"


def hostile_reads(stack: Stack, steps: Steps) -> None:
    session = f"hostile-{os.path.basename(stack.folder)}"
    base = {"session_id": session, "cwd": stack.jesus.clone}
    stack.jesus.hook("/hook/session", {**base, "hook_event_name": "SessionStart"})
    pipe = os.path.join(stack.folder, "pipe.jsonl")
    os.mkfifo(pipe)
    before, seen = rss_mb(stack.jesus.process.pid), {}
    for name, path in (("/dev/zero", "/dev/zero"), ("a fifo", pipe)):
        if stack.jesus.process is None:
            stack.jesus.start()
        seen[name] = bounded_hook(stack, {**base, "hook_event_name": "StopFailure", "error": "rate_limit",
                                          "transcript_path": path}, pipe)
    if stack.jesus.process is None:
        stack.jesus.start()
    page_body = json.dumps({"caller": {"harness": "claude-code", "session": session}, "arguments": {}}).encode()
    request = urllib.request.Request(f"{stack.jesus.url}/local/pastor_status", data=page_body,
                                     headers={"Content-Type": "text/plain", "Origin": "https://evil.example"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            page = response.status
    except urllib.error.HTTPError as exc:
        page = exc.code
    steps.check("D7: a StopFailure naming /dev/zero or a fifo as its transcript is answered at once without memory "
                "growth, and a web page's cross-origin text/plain POST is refused",
                all(outcome == "answered" and took < 2 and peak - before < 50 for took, peak, outcome in seen.values())
                and page in (401, 403, 415),
                f"daemon at {before} MB; " + "; ".join(f"{name}: {outcome} in {took} s, peak {peak} MB"
                                                       for name, (took, peak, outcome) in seen.items())
                + f"; cross-origin POST answered {page}")


def run(stack: Stack, steps: Steps, idle_s: float, only_defects: bool, only_round_two: bool = False) -> None:
    tag = secrets.token_hex(2).upper()
    slow = write(stack.folder, "slow-claude", f"#!/bin/sh\ncat >/dev/null\nsleep {SLOW_RESUME_S}\n")
    os.chmod(slow, 0o755)
    stack.jesus.start()
    stack.jan.start(PASTOR_CLAUDE_BIN=slow)
    if not install_twice(stack, steps):
        return
    jan = sender(stack)
    if only_round_two:
        limited = usage_limit(stack, steps, jan)
        if limited:
            huge_reset(stack, steps, jan, limited, "1e308", "F4a")
        round_two(stack, steps, jan)
        return
    if not only_defects:
        idle_and_closed(stack, steps, jan, idle_s, tag)
        delivered_twice(stack, steps, jan, tag)
    boundary(stack, steps, jan)
    moved_on(stack, steps)
    snapshot_and_laptop_closed(stack, steps, jan)
    limited = usage_limit(stack, steps, jan)
    if limited:
        huge_reset(stack, steps, jan, limited)
        huge_reset(stack, steps, jan, limited, "1e308", "F4a")
    slow_resume(stack, steps, tag)
    push_retry(stack, steps)
    hostile_reads(stack, steps)
    round_two(stack, steps, jan)
    if not only_defects:
        claimed_once(stack, steps)


def main() -> int:
    parser = argparse.ArgumentParser(description="Real Claude Code sessions woken idle and closed, one claim per wake, "
                                                 "snapshots off the laptop, a killed daemon, and a 429 usage limit.")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "wake-" + time.strftime("%Y%m%d-%H%M%S")))
    parser.add_argument("--ports", default="8810-8819", help="the range for the Board, hub, daemons and stub")
    parser.add_argument("--idle-s", type=float, default=20, help="how long the session sits idle before the wake")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--defects", action="store_true", help="only the steps for the phase 3 fix rounds' defects")
    parser.add_argument("--round-two", action="store_true", help="only the steps for the second fix round's defects")
    args = parser.parse_args()
    steps = Steps()
    stack = Stack(args.folder, port_range(args.ports))
    began = time.monotonic()
    try:
        run(stack, steps, args.idle_s, args.defects, args.round_two)
    finally:
        stack.close()
    print(f"{'PASS' if steps.failed == 0 else 'FAIL'} overall: {steps.failed} failed step(s) in "
          f"{round(time.monotonic() - began)} s; logs in {args.folder}", flush=True)
    if steps.failed == 0 and not args.keep:
        shutil.rmtree(args.folder, ignore_errors=True)
    return 1 if steps.failed else 0


if __name__ == "__main__":
    sys.exit(main())
