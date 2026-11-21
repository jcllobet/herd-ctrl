import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from local.daemon.model import agent_id

MAIN = os.path.join(SRC, "pastor.py")
PORTS = range(8810, 8820)
HARNESS = "claude-code"
OFFLINE_WITHIN_S = 65
HEARTBEAT_PROOF_S = 70
QUESTION = "Which test database do the refunds tests use?"


def free_ports(count: int) -> List[int]:
    found = []
    for port in PORTS:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        found.append(port)
        if len(found) == count:
            return found
    raise SystemExit(f"FAIL setup: fewer than {count} free ports in 8810-8819")


def call(url: str, body: Optional[dict] = None, token: Optional[str] = None, timeout: float = 30) -> tuple:
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def wait_until(done: Callable[[], object], seconds: float, every: float = 0.5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = done()
        if found:
            return found
        time.sleep(every)
    return None


def git(*argv: str) -> None:
    subprocess.run(["git", *argv], check=True, capture_output=True)


class Events(threading.Thread):
    def __init__(self, hub: str, token: str):
        super().__init__(daemon=True)
        self.hub, self.token, self.events, self.stop = hub, token, [], threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            headers = {"Authorization": f"Bearer {self.token}"}
            if self.events:
                headers["Last-Event-ID"] = self.events[-1]["id"]
            try:
                with urllib.request.urlopen(urllib.request.Request(self.hub + "/v1/events", headers=headers),
                                            timeout=20) as response:
                    for raw in response:
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line.startswith("data: "):
                            self.events.append(json.loads(line[6:]))
                        if self.stop.is_set():
                            return
            except OSError:
                time.sleep(0.2)

    def receipts(self, message: str) -> List[dict]:
        return [e["data"] for e in list(self.events) if e["type"] == "receipt.updated" and e["data"]["message"] == message]


class Laptop:
    def __init__(self, stack: "Stack", owner: str, port: int):
        self.stack, self.owner, self.port = stack, owner, port
        self.home = os.path.join(stack.folder, owner)
        self.clone = os.path.join(stack.folder, f"{owner}-clone")
        git("clone", "-q", stack.origin, self.clone)
        self.session = f"live-presence-{owner}-{os.path.basename(stack.folder)}"
        self.agent = agent_id(owner, HARNESS, self.session)
        self.url = f"http://127.0.0.1:{port}"
        self.process: Optional[subprocess.Popen] = None

    def start(self) -> None:
        log = open(os.path.join(self.stack.folder, f"daemon-{self.owner}.log"), "a")
        env = {**os.environ, "PASTOR_HOME": self.home}
        self.process = subprocess.Popen([sys.executable, MAIN, "daemon", "--hub", self.stack.hub, "--owner", self.owner,
                                         "--token-file", self.stack.token_file, "--port", str(self.port)],
                                        stdout=subprocess.PIPE, stderr=log, text=True, env=env)
        ready = self.process.stdout.readline()
        if not ready.startswith("ready"):
            raise SystemExit(f"FAIL setup: the {self.owner} daemon did not start; see daemon-{self.owner}.log")

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.process:
            self.process.stdout.close()
        self.process = None

    def hook(self, route: str, event: str, **extra) -> tuple:
        body = {"session_id": self.session, "transcript_path": os.path.join(self.stack.folder, f"{self.owner}.jsonl"),
                "cwd": self.clone, "hook_event_name": event, **extra}
        return call(f"{self.url}{route}?harness={HARNESS}", body)

    def send(self, to: str, text: str) -> tuple:
        return call(f"{self.url}/local/pastor_send", {"caller": {"harness": HARNESS, "session": self.session},
                                               "arguments": {"to": to, "text": text, "act": "ask"}})


class Stack:
    def __init__(self, folder: str):
        self.folder = folder
        os.makedirs(folder)
        hub_port, jesus_port, jan_port = free_ports(3)
        self.origin = os.path.join(folder, "origin.git")
        seed = os.path.join(folder, "seed")
        git("init", "-q", "--bare", self.origin)
        git("init", "-q", seed)
        with open(os.path.join(seed, "README.md"), "w") as out:
            out.write("throwaway repository for the Pastor presence check\n")
        git("-C", seed, "add", "README.md")
        git("-C", seed, "-c", "user.name=live", "-c", "user.email=live@example.invalid", "commit", "-q", "-m", "seed")
        git("-C", seed, "push", "-q", self.origin, "HEAD:main")
        git("-C", self.origin, "symbolic-ref", "HEAD", "refs/heads/main")
        self.token_file = os.path.join(folder, "tokens.json")
        hub_log = open(os.path.join(folder, "hub.log"), "w")
        self.hub_process = subprocess.Popen(
            [sys.executable, MAIN, "serve", "--db", os.path.join(folder, "hub.sqlite3"), "--bind", "127.0.0.1",
             "--port", str(hub_port), "--bootstrap-owner-tokens", self.token_file],
            stdout=subprocess.PIPE, stderr=hub_log, text=True, env={**os.environ, "PASTOR_HOME": os.path.join(folder, "hub")})
        self.hub = self.hub_process.stdout.readline().strip()
        if not self.hub.startswith("http://"):
            raise SystemExit("FAIL setup: the hub did not start; see hub.log")
        with open(self.token_file) as file:
            self.frontend = json.load(file)["jan"]["frontend"]
        self.jesus = Laptop(self, "jesus", jesus_port)
        self.jan = Laptop(self, "jan", jan_port)
        self.events = Events(self.hub, self.frontend)
        self.events.start()

    def presence(self) -> dict:
        status, rows = call(f"{self.hub}/v1/presence?space=local/origin", token=self.frontend)
        return {row["handle"]: row for row in rows} if status == 200 else {}

    def state(self, agent: str) -> Optional[str]:
        return self.presence().get(agent, {}).get("state")

    def close(self) -> None:
        self.events.stop.set()
        for laptop in (self.jesus, self.jan):
            laptop.stop()
        self.hub_process.terminate()
        self.hub_process.wait(timeout=10)
        self.hub_process.stdout.close()


class Steps:
    def __init__(self):
        self.failed = 0

    def check(self, name: str, ok: bool, detail: str) -> bool:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)
        self.failed += not ok
        return ok


def run(stack: Stack, steps: Steps) -> None:
    jesus, jan = stack.jesus, stack.jan
    for laptop in (jesus, jan):
        laptop.start()
        laptop.hook("/hook/session", "SessionStart")
    both = wait_until(lambda: stack.state(jesus.agent) == "idle" and stack.state(jan.agent) == "idle", 15)
    if not steps.check("both agents online", bool(both), f"presence {stack.presence()}"):
        return
    first_seen = stack.presence()[jan.agent]["last_seen_ms"]

    jesus.stop()
    stopped = time.monotonic()
    offline = wait_until(lambda: stack.state(jesus.agent) == "offline", OFFLINE_WITHIN_S, every=1)
    took = round(time.monotonic() - stopped, 1)
    steps.check("laptop A's daemon stopped: A shows offline within about 60 s", bool(offline),
                f"{jesus.agent} {stack.state(jesus.agent)} after {took} s")
    time.sleep(max(0.0, HEARTBEAT_PROOF_S - (time.monotonic() - stopped)))
    row = stack.presence().get(jan.agent, {})
    moved_s = ((row.get("last_seen_ms") or 0) - first_seen) / 1000
    steps.check("laptop B stays online on heartbeats alone", row.get("state") == "idle" and moved_s >= 20,
                f"{jan.agent} {row.get('state')} {round(time.monotonic() - stopped)} s after its last hook, "
                f"last_seen moved {moved_s} s")

    status, sent = jan.send(jesus.agent, QUESTION)
    receipts = sent.get("receipts", []) if isinstance(sent, dict) else []
    receipt = receipts[0] if receipts else {}
    steps.check("B's agent sends to A's agent: the receipt waits with reason offline",
                status == 200 and receipt.get("state") == "sent" and receipt.get("waiting_reason") == "offline",
                f"status {status}, receipt {receipt}")
    message = receipt.get("message", "")
    streamed = wait_until(lambda: [r for r in stack.events.receipts(message) if r.get("waiting_reason") == "offline"], 5)
    steps.check("the sender's stream shows the same wait", bool(streamed), f"{len(stack.events.receipts(message))} "
                "receipt.updated events for the message")
    time.sleep(3)
    steps.check("nothing is delivered while A is offline",
                [r["state"] for r in stack.events.receipts(message)] == ["sent"],
                f"states {[r['state'] for r in stack.events.receipts(message)]}")

    jesus.start()

    def next_tool_call() -> Optional[str]:
        _, answer = jesus.hook("/hook/post-tool", "PostToolUse", tool_name="Bash")
        context = (answer or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
        return context if QUESTION in context else None

    context = wait_until(next_tool_call, 15) or ""
    steps.check("A's daemon restarted: A's session gets the message at its next tool call", QUESTION in context,
                f"{len(context)} characters of context")
    delivered = wait_until(lambda: [r for r in stack.events.receipts(message) if r["state"] == "delivered"], 15)
    steps.check("the receipt moves to delivered", bool(delivered),
                f"states {[(r['state'], r.get('waiting_reason')) for r in stack.events.receipts(message)]}")
    steps.check("A shows online again", stack.state(jesus.agent) in ("idle", "busy"),
                f"{jesus.agent} {stack.state(jesus.agent)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Two simulated laptops: a stopped daemon shows offline, a message "
                                                 "to it waits with reason offline, and arrives after a restart.")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "presence-" + time.strftime("%Y%m%d-%H%M%S")))
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    steps = Steps()
    stack = Stack(args.folder)
    began = time.monotonic()
    try:
        run(stack, steps)
    finally:
        stack.close()
    print(f"{'PASS' if steps.failed == 0 else 'FAIL'} overall: {steps.failed} failed step(s) in "
          f"{round(time.monotonic() - began)} s; logs in {args.folder}", flush=True)
    if steps.failed == 0 and not args.keep:
        shutil.rmtree(args.folder, ignore_errors=True)
    return 1 if steps.failed else 0


if __name__ == "__main__":
    sys.exit(main())
