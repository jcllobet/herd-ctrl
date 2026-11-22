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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Optional
from urllib.parse import quote

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from local.daemon.model import agent_id
from tests.board_serve import ServedHub, free_ports, port_range
from tests.live_presence import Events, Steps, call, git, wait_until

MAIN = os.path.join(SRC, "pastor.py")
CLAUDE = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
SPACE = "local/origin"
LEASE_S = 60
REDELIVER_S = 10
ANSWER_S = 60
PAUSE_RECORD_S = 10
RESET_S = 25
STANDIN = "jesus/t3-standin"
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
            body = json.dumps({"type": "error", "error": {"type": "rate_limit_error", "message": "usage limit"}})
            return self.reply(429, {"content-type": "application/json", "x-should-retry": "false",
                                    "anthropic-ratelimit-unified-status": "rejected",
                                    "anthropic-ratelimit-unified-reset": str(int(self.server.limited_until)),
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
    def __init__(self, folder: str, label: str, cwd: str, env: Optional[dict] = None):
        argv = [CLAUDE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--setting-sources", "project,local", "--model", "haiku", "--permission-mode", "acceptEdits",
                "--allowedTools", "Bash,Read,Edit,Write,mcp__pastor"]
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

    def start(self) -> None:
        log = open(os.path.join(self.stack.folder, f"daemon-{self.owner}.log"), "a")
        self.process = subprocess.Popen([sys.executable, MAIN, "daemon", "--hub", self.stack.hub, "--owner", self.owner,
                                         "--token-file", self.stack.token_file, "--port", str(self.port)],
                                        stdout=subprocess.PIPE, stderr=log, text=True,
                                        env={**os.environ, "PASTOR_HOME": self.home, "PASTOR_LOG": "on"})
        if not self.process.stdout.readline().startswith("ready"):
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

    def hook(self, route: str, body: dict) -> tuple:
        return call(f"{self.url}{route}?harness=claude-code", body)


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
        git("-C", seed, "add", "README.md")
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
    stack.jesus.kill()
    killed = time.monotonic()
    paused = wait_until(lambda: (stack.task(task).get("paused") or {}).get("reason"), LEASE_S + 30, 1)
    took = round(time.monotonic() - killed, 1)
    steps.check(f"the daemon killed mid-slice: the task pauses within the lease ({LEASE_S} s here, 300 s in the plan) "
                "plus 30 s with reason lease_lapsed, and its newest snapshot is on origin",
                paused == "lease_lapsed" and all(on_origin(stack, task, n) == c for n, c in current.items()),
                f"paused {paused} after {took} s")
    worker.close()
    stack.jesus.start()


def git_head(clone: str) -> str:
    return subprocess.run(["git", "-C", clone, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def usage_limit(stack: Stack, steps: Steps, jan: str) -> None:
    home = os.path.join(stack.folder, "stub-home")
    os.makedirs(home, exist_ok=True)
    env = {"HOME": home, "PATH": "/usr/bin:/bin:/usr/sbin", "CLAUDE_CONFIG_DIR": os.path.join(home, "config"),
           "ANTHROPIC_BASE_URL": stack.stub.url, "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-stub-not-a-real-token"}
    limited = stack.session("stub", env)
    if not steps.check("a Claude Code session pointed at the local stub answers a first turn", limited.say("say hi"),
                       f"result {limited.results[-1:]}"):
        return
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


def claimed_once(stack: Stack, steps: Steps) -> None:
    claims = [e["data"]["wake"] for e in stack.of_type("wake.claimed")]
    twice = sorted({w for w in claims if claims.count(w) > 1})
    steps.check("no wake in the whole run was claimed twice", not twice and bool(claims),
                f"{len(claims)} claims, claimed twice: {twice}")


def run(stack: Stack, steps: Steps, idle_s: float) -> None:
    tag = secrets.token_hex(2).upper()
    for laptop in (stack.jesus, stack.jan):
        laptop.start()
    if not install_twice(stack, steps):
        return
    jan = sender(stack)
    idle_and_closed(stack, steps, jan, idle_s, tag)
    delivered_twice(stack, steps, jan, tag)
    snapshot_and_laptop_closed(stack, steps, jan)
    usage_limit(stack, steps, jan)
    claimed_once(stack, steps)


def main() -> int:
    parser = argparse.ArgumentParser(description="Real Claude Code sessions woken idle and closed, one claim per wake, "
                                                 "snapshots off the laptop, a killed daemon, and a 429 usage limit.")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "wake-" + time.strftime("%Y%m%d-%H%M%S")))
    parser.add_argument("--ports", default="8810-8819", help="the range for the Board, hub, daemons and stub")
    parser.add_argument("--idle-s", type=float, default=20, help="how long the session sits idle before the wake")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    steps = Steps()
    stack = Stack(args.folder, port_range(args.ports))
    began = time.monotonic()
    try:
        run(stack, steps, args.idle_s)
    finally:
        stack.close()
    print(f"{'PASS' if steps.failed == 0 else 'FAIL'} overall: {steps.failed} failed step(s) in "
          f"{round(time.monotonic() - began)} s; logs in {args.folder}", flush=True)
    if steps.failed == 0 and not args.keep:
        shutil.rmtree(args.folder, ignore_errors=True)
    return 1 if steps.failed else 0


if __name__ == "__main__":
    sys.exit(main())
