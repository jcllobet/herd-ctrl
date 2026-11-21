import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from typing import List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from hub.db import open_db, transaction
from hub.registry import register_agent
from local.daemon.model import agent_id
from tests.live_presence import Events, call, git, wait_until

MAIN = os.path.join(SRC, "pastor.py")
PORTS = range(8810, 8815)
HARNESS = "claude-code"
PAYMENTS, LEDGER = "local/payments", "local/ledger"
QUESTION = "Which test database do the refunds tests use?"


def free_ports(count: int) -> List[int]:
    found = []
    for port in PORTS:
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        found.append(port)
        if len(found) == count:
            return found
    raise SystemExit(f"FAIL setup: fewer than {count} free ports in 8810-8814")


def origin(folder: str, name: str) -> str:
    bare, seed = os.path.join(folder, f"{name}.git"), os.path.join(folder, f"seed-{name}")
    git("init", "-q", "--bare", bare)
    git("init", "-q", seed)
    with open(os.path.join(seed, "README.md"), "w") as out:
        out.write(f"throwaway {name} repository for the Pastor network check\n")
    git("-C", seed, "add", "README.md")
    git("-C", seed, "-c", "user.name=live", "-c", "user.email=live@example.invalid", "commit", "-q", "-m", "seed")
    git("-C", seed, "push", "-q", bare, "HEAD:main")
    git("-C", bare, "symbolic-ref", "HEAD", "refs/heads/main")
    return bare


class Session:
    def __init__(self, laptop: "Laptop", repo: str):
        self.laptop, self.repo = laptop, repo
        self.clone = os.path.join(laptop.home, f"{repo}-clone")
        git("clone", "-q", laptop.stack.origins[repo], self.clone)
        self.id = f"live-network-{laptop.owner}-{repo}-{os.path.basename(laptop.stack.folder)}"
        self.agent = agent_id(laptop.owner, HARNESS, self.id)

    def hook(self, route: str, event: str, **extra) -> tuple:
        body = {"session_id": self.id, "transcript_path": os.path.join(self.laptop.home, f"{self.id}.jsonl"),
                "cwd": self.clone, "hook_event_name": event, **extra}
        return call(f"{self.laptop.url}{route}?harness={HARNESS}", body)

    def send(self, to: str, text: str = QUESTION) -> tuple:
        return call(f"{self.laptop.url}/local/pastor_send", {"caller": {"harness": HARNESS, "session": self.id},
                                                             "arguments": {"to": to, "text": text, "act": "ask"}})

    def inbox(self) -> tuple:
        return call(f"{self.laptop.url}/local/pastor_inbox", {"caller": {"harness": HARNESS, "session": self.id},
                                                              "arguments": {}})

    def context(self) -> str:
        _, answer = self.hook("/hook/post-tool", "PostToolUse", tool_name="Bash")
        return (answer or {}).get("hookSpecificOutput", {}).get("additionalContext", "")


class Laptop:
    def __init__(self, stack: "Stack", owner: str, port: int):
        self.stack, self.owner, self.port = stack, owner, port
        self.home = os.path.join(stack.folder, owner)
        os.makedirs(self.home)
        self.token_file = os.path.join(self.home, "tokens.json")
        self.url = f"http://127.0.0.1:{port}"
        self.process: Optional[subprocess.Popen] = None
        self.sessions = {repo: Session(self, repo) for repo in ("payments", "ledger")}

    def save_token(self, token: str) -> None:
        with os.fdopen(os.open(self.token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            json.dump({self.owner: {"owner": token}}, out)

    def start(self) -> None:
        log = open(os.path.join(self.stack.folder, f"daemon-{self.owner}.log"), "a")
        self.process = subprocess.Popen([sys.executable, MAIN, "daemon", "--hub", self.stack.hub, "--owner", self.owner,
                                         "--token-file", self.token_file, "--port", str(self.port)],
                                        stdout=subprocess.PIPE, stderr=log, text=True,
                                        env={**os.environ, "PASTOR_HOME": self.home})
        if not self.process.stdout.readline().startswith("ready"):
            raise SystemExit(f"FAIL setup: the {self.owner} daemon did not start; see daemon-{self.owner}.log")
        for session in self.sessions.values():
            session.hook("/hook/session", "SessionStart")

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


class Stack:
    def __init__(self, folder: str):
        self.folder = folder
        os.makedirs(folder)
        hub_port, jesus_port, jan_port = free_ports(3)
        self.origins = {name: origin(folder, name) for name in ("payments", "ledger")}
        self.db_path = os.path.join(folder, "hub.sqlite3")
        bootstrap = os.path.join(folder, "hub-tokens.json")
        self.hub_process = subprocess.Popen(
            [sys.executable, MAIN, "serve", "--db", self.db_path, "--bind", "127.0.0.1", "--port", str(hub_port),
             "--bootstrap-owner-tokens", bootstrap], stdout=subprocess.PIPE,
            stderr=open(os.path.join(folder, "hub.log"), "w"), text=True,
            env={**os.environ, "PASTOR_OWNERS": "jesus", "PASTOR_HOME": os.path.join(folder, "hub")})
        self.hub = self.hub_process.stdout.readline().strip()
        if not self.hub.startswith("http://"):
            raise SystemExit("FAIL setup: the hub did not start; see hub.log")
        with open(bootstrap) as file:
            tokens = json.load(file)["jesus"]
        self.jesus_token, self.herdctrl = tokens["owner"], tokens["frontend"]
        self.jesus = Laptop(self, "jesus", jesus_port)
        self.jesus.save_token(self.jesus_token)
        self.jan = Laptop(self, "jan", jan_port)
        self.events = Events(self.hub, self.herdctrl)
        self.events.start()

    def api(self, path: str, body: Optional[dict] = None, token: Optional[str] = None) -> tuple:
        return call(self.hub + path, body, token)

    def network(self) -> dict:
        status, rows = self.api("/v1/network", token=self.jesus_token)
        return {row["login"]: row for row in rows} if status == 200 else {}

    def receipt_states(self, message: str) -> List[str]:
        return [r["state"] for r in self.events.receipts(message)]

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


def bring_in_jan(stack: Stack, steps: Steps, label: str) -> bool:
    status, invited = stack.api("/v1/network/invite", {"login": "jan"}, stack.jesus_token)
    steps.check(f"{label}: Jesus invites jan", status == 200 and invited.get("state") == "invited",
                f"status {status}, {invited}")
    status, joined = stack.api("/v1/network/join", {"login": "jan"}, stack.herdctrl)
    if not steps.check(f"{label}: jan joins through herdctrl's server (local stand-in for GitHub sign-in)",
                       status == 200 and joined.get("state") == "member" and bool(joined.get("token")),
                       f"status {status}, state {joined.get('state')}, token returned {bool(joined.get('token'))}"):
        return False
    stack.jan.save_token(joined["token"])
    status, access = stack.api("/v1/network/access", {"login": "jan", "repos": [PAYMENTS, LEDGER]}, stack.herdctrl)
    steps.check(f"{label}: herdctrl posts the repositories jan can read", status == 200, f"status {status}, {access}")
    stack.jan.start()
    jan_agents = {s.agent for s in stack.jan.sessions.values()}
    listed = wait_until(
        lambda: {a["handle"] for a in stack.network().get("jan", {}).get("agents", [])} == jan_agents, 15)
    return steps.check(f"{label}: jan's daemon registers two agents", bool(listed),
                       f"GET /v1/network jan: {stack.network().get('jan')}")


def delivered(stack: Stack, sender: Session, recipient: Session, label: str, steps: Steps) -> None:
    status, sent = sender.send(recipient.agent)
    message = (sent.get("message") or {}).get("id", "") if isinstance(sent, dict) else ""
    context = wait_until(lambda: (lambda text: text if message and message in text else None)(recipient.context()), 15)
    steps.check(f"{label}: {sender.agent} reaches {recipient.agent} at its next tool call",
                status == 200 and bool(context), f"send status {status}, message {message}")
    ok = wait_until(lambda: "delivered" in stack.receipt_states(message), 15)
    steps.check(f"{label}: the receipt moves to delivered", bool(ok), f"states {stack.receipt_states(message)}")


def run(stack: Stack, steps: Steps) -> None:
    jesus, jan = stack.jesus, stack.jan
    jesus.start()
    if not bring_in_jan(stack, steps, "join"):
        return
    delivered(stack, jesus.sessions["payments"], jan.sessions["payments"], "member to member", steps)

    jesus_pay, jan_pay = jesus.sessions["payments"], jan.sessions["payments"]
    jan.stop()
    status, sent = jesus_pay.send(jan_pay.agent)
    to_jan = (sent.get("message") or {}).get("id", "")
    waiting = wait_until(lambda: stack.receipt_states(to_jan) == ["sent"], 5)
    steps.check("jan's laptop is asleep: a message to jan's agent is in flight",
                status == 200 and bool(waiting), f"states {stack.receipt_states(to_jan)}")
    jan.start()
    jesus.stop()
    status, sent = jan_pay.send(jesus_pay.agent, "Ship it before jesus looks.")
    from_jan = (sent.get("message") or {}).get("id", "")
    waiting = wait_until(lambda: stack.receipt_states(from_jan) == ["sent"], 5)
    steps.check("jesus's laptop is asleep: a message from jan's agent is in flight", status == 200 and bool(waiting),
                f"send status {status}, states {stack.receipt_states(from_jan)}")
    jan.stop()

    status, removed = stack.api("/v1/network/remove", {"login": "jan"}, stack.jesus_token)
    steps.check("Jesus removes jan; jan's agents are revoked with him",
                status == 200 and sorted(removed.get("agents", [])) == sorted(s.agent for s in jan.sessions.values()),
                f"status {status}, {removed}")
    dropped = wait_until(lambda: "dropped" in stack.receipt_states(to_jan), 5)
    steps.check("the in-flight message to jan's agent is dropped", bool(dropped),
                f"states {stack.receipt_states(to_jan)}")
    jesus.start()
    time.sleep(2)
    context = jesus_pay.context()
    steps.check("the in-flight message from removed jan never reaches Jesus's agent",
                from_jan not in context and "Ship it before jesus looks." not in context,
                f"context mentions {from_jan}: {from_jan in context}")
    status, read = jesus_pay.inbox()
    listed = [m.get("id") for m in (read.get("messages", []) if isinstance(read, dict) else [])]
    dropped = wait_until(lambda: "dropped" in stack.receipt_states(from_jan), 5)
    steps.check("Jesus's agent reads its inbox: jan's message is dropped at delivery, not handed over",
                status == 200 and from_jan not in listed and bool(dropped),
                f"inbox status {status}, states {stack.receipt_states(from_jan)}")
    steps.check("Jesus's agent is told why its message to jan was not delivered",
                to_jan in context and "jan was removed from the network" in context, f"{len(context)} characters")
    status, _ = stack.api("/v1/network", token=json.load(open(jan.token_file))["jan"]["owner"])
    steps.check("jan's owner token is refused", status == 401, f"status {status}")
    jan.start()
    status, body = jan_pay.send(jesus_pay.agent)
    steps.check("jan's agents are refused", status in (401, 403), f"status {status}, {body.get('error')}")
    jan.stop()

    if not bring_in_jan(stack, steps, "re-invite"):
        return
    delivered(stack, jesus_pay, jan_pay, "after re-invite", steps)

    status, body = stack.api("/v1/network/join", {"login": "eve"}, stack.herdctrl)
    steps.check("eve, never invited, cannot join", status == 403, f"status {status}, {body.get('message')}")
    with transaction(open_db(stack.db_path)) as tx:
        eve = register_agent(tx, {"agent": "eve", "owner": "eve", "kind": "human"}, "owner")
    status, body = stack.api("/v1/network", token=eve)
    steps.check("eve's token (minted outside the network) is refused", status == 403,
                f"status {status}, {body.get('message')}")

    status, _ = stack.api("/v1/network/access", {"login": "jan", "repos": [PAYMENTS]}, stack.herdctrl)
    status, body = jesus.sessions["ledger"].send(jan.sessions["ledger"].agent)
    steps.check("jan lost read access to ledger: a message about it is refused with a reason the sender sees",
                status == 403 and f"jan cannot read {LEDGER}" in str(body.get("message")),
                f"status {status}, {body.get('message')}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Two simulated laptops: jan joins by invite, is removed with a "
                                                 "message in flight, is invited again; eve is refused; repository "
                                                 "access is checked.")
    parser.add_argument("--folder",
                        default=os.path.join("/tmp/pastor-v2-live", "network-" + time.strftime("%Y%m%d-%H%M%S")))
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
