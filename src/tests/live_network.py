import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from typing import List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from boardlink import Board, encode_mention
from hub.db import open_db, transaction
from hub.registry import profile_name, register_agent
from local.daemon.model import agent_id
from tests.board_serve import ServedHub, free_ports, port_range
from tests.live_presence import Events, call, daemon_started, git, wait_until
from tests.test_webhooks import Receiver

MAIN = os.path.join(SRC, "pastor.py")
HARNESS = "claude-code"
PAYMENTS, LEDGER = "local/payments", "local/ledger"
QUESTION = "Which test database do the refunds tests use?"
SECRET = "POST-REMOVAL-SECRET-GOAL"
LEDGER_SECRET = "LEDGER-ONLY-SECRET-GOAL"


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


class Watch(threading.Thread):
    def __init__(self, hub: str, token: str, space: Optional[str] = None):
        super().__init__(daemon=True)
        query = f"?space={space}" if space else ""
        self.response = urllib.request.urlopen(
            urllib.request.Request(f"{hub}/v1/events{query}", headers={"Authorization": f"Bearer {token}"}), timeout=60)
        self.events: List[dict] = []
        self.ended = False
        self.start()

    def run(self) -> None:
        try:
            for raw in self.response:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith("data: "):
                    self.events.append(json.loads(line[6:]))
            self.ended = True
        except (OSError, ValueError):
            pass

    def close(self) -> None:
        self.response.close()

    def text(self) -> str:
        return json.dumps(self.events)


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
        ready = self.process.stdout.readline()
        daemon_started(self.url, self.home)
        if not ready.startswith("ready"):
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
    def __init__(self, folder: str, ports: range):
        self.folder, self.ports = folder, ports
        os.makedirs(folder)
        self.served = ServedHub(folder, ports, owners="jesus", env={"PASTOR_WEBHOOK_PRIVATE": "allow"}).start()
        self.hub, self.db_path = self.served.url, self.served.db_path
        jesus_port, jan_port = free_ports(ports, 2)
        self.origins = {name: origin(folder, name) for name in ("payments", "ledger")}
        tokens = self.served.tokens["jesus"]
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

    def agent_token(self, owner_token: str, agent: str, space: str) -> str:
        status, body = self.api("/v1/agents/register", {"agent": agent, "owner": agent.split("/")[0], "space": space,
                                                        "kind": "local_harness"}, owner_token)
        if status != 200:
            raise SystemExit(f"FAIL setup: could not register {agent}: {status} {body}")
        return body["token"]

    def receipt_states(self, message: str) -> List[str]:
        return [r["state"] for r in self.events.receipts(message)]

    def close(self) -> None:
        self.events.stop.set()
        for laptop in (self.jesus, self.jan):
            laptop.stop()
        self.served.close()


class Steps:
    def __init__(self):
        self.failed = 0

    def check(self, name: str, ok: bool, detail: str) -> bool:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)
        self.failed += not ok
        return ok


def herdctrl_saw(stack: Stack, goal: str) -> bool:
    return any(e["type"] == "task.ready" and goal in json.dumps(e["data"]) for e in list(stack.events.events))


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


def ledger_setup(stack: Stack, steps: Steps, jan_owner: str) -> Optional[tuple]:
    jesus_led = stack.agent_token(stack.jesus_token, "jesus/a#led", LEDGER)
    jan_led = stack.agent_token(jan_owner, "jan/a#led", LEDGER)
    for token in (jesus_led, jan_led):
        stack.api("/v1/agents/signal", {"signal": "session_start"}, token)
    status, opened = stack.api("/v1/threads/open", {"app": "discuss", "topic": "LEDGER-DECISION-SECRET",
                                                    "with": ["jan/a#led"]}, jesus_led)
    act = {"id": f"01LEDGERACT{os.getpid():015d}", "from": "jan/a#led", "act": "share_context",
           "text": "ledger context", "thread": (opened.get("thread") or {}).get("id", ""),
           "to": [{"kind": "thread", "id": (opened.get("thread") or {}).get("id", "")}]}
    acted, _ = stack.api("/v1/decide", act, jan_led)
    _, task = stack.api("/v1/tasks", {"text": "Settle the ledger"}, jesus_led)
    _, claim = stack.api(f"/v1/tasks/{task.get('id')}/claim", {}, jesus_led)
    took, granted = stack.api("/v1/intents/request", {"task": task.get("id"), "claim": claim.get("claim"), "edits": [
        {"file": "ledger/SECRET_FILE.py", "regions": ["settle"]}]}, jesus_led)
    if not steps.check("ledger setup: a discuss thread, a share_context act and an intent in ledger",
                       (status, acted, took, granted.get("granted")) == (200, 200, 200, True),
                       f"open {status}, act {acted}, intent {took} {granted}"):
        return None
    return jan_led, opened["decision"]["id"], act


def ledger_refused(stack: Stack, steps: Steps, jan_owner: str, jan_led: str, decision: str, act: dict) -> None:
    status, body = stack.api("/v1/owner", {"decision": decision, "choice": "mode", "value": "debate"}, jan_owner)
    steps.check("D1: jan, who lost ledger, cannot act on or read a ledger decision through /v1/owner",
                status == 404 and "LEDGER-DECISION-SECRET" not in json.dumps(body), f"status {status}, {body}")
    status, body = stack.api("/v1/decide", act, jan_led)
    steps.check("D2: replaying an act already seen returns no decision to jan's ledger agent",
                status == 403 and "LEDGER-DECISION-SECRET" not in json.dumps(body), f"status {status}, {body}")
    status, body = stack.api(f"/v1/intents?repo={LEDGER}", token=jan_led)
    steps.check("D3: GET /v1/intents refuses jan's ledger agent", status == 403 and "SECRET_FILE" not in json.dumps(body),
                f"status {status}, {body}")
    status, body = stack.api("/v1/intents/check", {"edits": [{"file": "ledger/SECRET_FILE.py", "regions": ["settle"]}]},
                             jan_led)
    steps.check("D3: /v1/intents/check refuses jan's ledger agent and names no holder",
                status == 403 and "jesus/a#led" not in json.dumps(body), f"status {status}, {body}")
    for name, path, token in (("owner token with ?space=", f"/v1/presence?space={LEDGER}", jan_owner),
                              ("ledger agent token", "/v1/presence", jan_led)):
        status, body = stack.api(path, token=token)
        steps.check(f"D4: /v1/presence refuses jan's {name}", status == 403 and "jesus/a#led" not in json.dumps(body),
                    f"status {status}, {body}")


def another_repository(stack: Stack, steps: Steps, jan_owner: str) -> None:
    run_id = f"{os.getpid():015d}"
    beta = {owner: stack.agent_token(token, f"{owner}/a#b", LEDGER)
            for owner, token in (("jesus", stack.jesus_token), ("jan", jan_owner))}
    alpha = {owner: stack.agent_token(token, f"{owner}/a#a", PAYMENTS)
             for owner, token in (("jesus", stack.jesus_token), ("jan", jan_owner))}
    for token in [*beta.values(), *alpha.values()]:
        stack.api("/v1/agents/signal", {"signal": "session_start"}, token)
    _, tb = stack.api("/v1/threads/open", {"app": "discuss", "topic": "BETA-SECRET-TOPIC", "with": ["jan/a#b"]},
                      beta["jesus"])
    _, ta = stack.api("/v1/threads/open", {"app": "discuss", "topic": "alpha", "with": ["jan/a#a"]}, alpha["jesus"])
    tb, ta = (tb.get("thread") or {}).get("id", ""), (ta.get("thread") or {}).get("id", "")
    act = {"id": f"01BETAACT{run_id}", "from": "jan/a#b", "act": "share_context", "text": "beta context",
           "thread": tb, "to": [{"kind": "thread", "id": tb}]}
    said = {"id": f"01BETAMSG{run_id}", "from": "jan/a#b", "act": "say", "text": "BETA-MESSAGE-SECRET",
            "to": [{"kind": "agent", "id": "jesus/a#b"}]}
    acted, _ = stack.api("/v1/decide", act, beta["jan"])
    sent, _ = stack.api("/v1/send", said, beta["jan"])
    steps.check("P1-D1 setup: a discuss thread with an act and a message in ledger, a discuss thread in payments",
                (acted, sent, bool(tb), bool(ta)) == (200, 200, True, True), f"act {acted}, send {sent}")
    status, body = stack.api("/v1/decide", {**act, "from": "jan/a#a", "thread": ta,
                                            "to": [{"kind": "thread", "id": ta}]}, alpha["jan"])
    steps.check("P1-D1: jan's payments agent replays ledger's act id in its own thread and gets no ledger decision",
                status in (403, 404, 409) and "BETA-SECRET-TOPIC" not in json.dumps(body), f"status {status}, {body}")
    status, body = stack.api("/v1/agents/register", {"agent": "jan/a#b", "owner": "jan", "space": PAYMENTS,
                                                     "kind": "local_harness"}, jan_owner)
    steps.check("P1-D2: jan cannot register his ledger agent id again in payments",
                status == 409 and "token" not in body, f"status {status}, {body}")
    moved = body.get("token")
    status, body = stack.api("/v1/send", {**said, "from": "jan/a#b" if moved else "jan/a#a",
                                          "to": [{"kind": "agent", "id": "jesus/a#a"}]}, moved or alpha["jan"])
    steps.check("P1-D2: replaying ledger's message id from payments returns no ledger message or receipt",
                status in (403, 404, 409) and "BETA-MESSAGE-SECRET" not in json.dumps(body)
                and "jesus/a#b" not in json.dumps(body), f"status {status}, {body}")


def board_ingress(stack: Stack, steps: Steps) -> None:
    receiver = Receiver(free_ports(stack.ports)[0])
    try:
        hosted = stack.api("/v1/agents/register", {"agent": "jesus/h", "owner": "jesus", "space": LEDGER,
                                                   "kind": "hosted_agent"}, stack.jesus_token)[1]
        stack.api("/v1/webhook", {"agent": "jesus/h", "url": receiver.url, "secret": "s" * 20}, stack.jesus_token)
        jesus_pay, jan_pay = stack.jesus.sessions["payments"], stack.jan.sessions["payments"]
        status, sent = jesus_pay.send(jan_pay.agent, "a payments thread")
        thread = (sent.get("message") or {}).get("thread", "")
        root = stack.api("/v1/threads/show", {"thread": thread}, stack.jesus_token)[1]["thread"]["board_root"]
        board = Board.from_token_file(stack.served.board.url, stack.served.board.token_file)
        actor = board.message(root)["by"]["principal"] + "+" + profile_name("jesus/h")
        board.post(re=root, text=f"{encode_mention(actor)} PAYMENTS-ONLY please look", profile=profile_name(jan_pay.agent))
        time.sleep(4)
        woken = [wake for wake in receiver.wakes() if wake["messages"]]
        steps.check("N1: a Board mention in a payments thread never wakes a hosted agent registered in ledger",
                    status == 200 and "token" in hosted and not woken, f"send {status}, wakes with messages {woken}")
    finally:
        receiver.close()
    channels = []
    for name in ("foo-bar", "foo.bar"):
        token = stack.agent_token(stack.jesus_token, f"jesus/live#{name}", f"github.com/acme/{name}")
        status, task = stack.api("/v1/tasks", {"text": f"a task in {name}"}, token)
        channels.append(board.message(task["board_task"])["channel"] if status == 200 else None)
    steps.check("N2: a repository whose Board channel name another repository holds gets its own channel with a suffix",
                channels[0] == "repo/acme/foo-bar"
                and re.fullmatch(r"repo/acme/foo-bar-[0-9a-f]{8}", channels[1] or "") is not None,
                f"channels {channels}")


def run(stack: Stack, steps: Steps) -> None:
    jesus, jan = stack.jesus, stack.jan
    jesus.start()
    if not bring_in_jan(stack, steps, "join"):
        return
    delivered(stack, jesus.sessions["payments"], jan.sessions["payments"], "member to member", steps)

    jesus_pay, jan_pay = jesus.sessions["payments"], jan.sessions["payments"]
    jan_owner = json.load(open(jan.token_file))["jan"]["owner"]
    jesus_poster = stack.agent_token(stack.jesus_token, "jesus/live#poster", PAYMENTS)
    jan_watches = {"owner token": Watch(stack.hub, jan_owner),
                   "agent token": Watch(stack.hub, stack.agent_token(jan_owner, "jan/live#watch", PAYMENTS))}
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
                status == 200 and sorted(removed.get("agents", [])) == sorted(
                    [s.agent for s in jan.sessions.values()] + ["jan/live#watch"]),
                f"status {status}, {removed}")
    dropped = wait_until(lambda: "dropped" in stack.receipt_states(to_jan), 5)
    steps.check("the in-flight message to jan's agent is dropped", bool(dropped),
                f"states {stack.receipt_states(to_jan)}")
    status, body = stack.api("/v1/tasks", {"text": SECRET}, jesus_poster)
    steps.check("after the removal Jesus's agent adds a task in payments", status == 200, f"status {status} {body}")
    for name, watch in jan_watches.items():
        ended = wait_until(lambda: watch.ended, 5, 0.1)
        time.sleep(0.5)
        steps.check(f"jan's open stream with his {name} ends at his removal and never carries the new task",
                    bool(ended) and SECRET not in watch.text() and herdctrl_saw(stack, SECRET),
                    f"ended {watch.ended}, secret seen by jan {SECRET in watch.text()}, "
                    f"seen by herdctrl {herdctrl_saw(stack, SECRET)}, last type jan saw "
                    f"{watch.events[-1]['type'] if watch.events else None}")
        watch.close()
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

    jan_owner = json.load(open(jan.token_file))["jan"]["owner"]
    another_repository(stack, steps, jan_owner)
    ledger_work = ledger_setup(stack, steps, jan_owner)
    status, _ = stack.api("/v1/network/access", {"login": "jan", "repos": [PAYMENTS]}, stack.herdctrl)
    if ledger_work:
        ledger_refused(stack, steps, jan_owner, *ledger_work)
    status, body = jesus.sessions["ledger"].send(jan.sessions["ledger"].agent)
    steps.check("jan lost read access to ledger: a message about it is refused with a reason the sender sees",
                status == 403 and f"jan cannot read {LEDGER}" in str(body.get("message")),
                f"status {status}, {body.get('message')}")

    everything = Watch(stack.hub, jan_owner)
    refused, _ = stack.api(f"/v1/events?space={LEDGER}", token=jan_owner)
    poster = stack.agent_token(stack.jesus_token, "jesus/live#ledger", LEDGER)
    status, _ = stack.api("/v1/tasks", {"text": LEDGER_SECRET}, poster)
    stack.agent_token(stack.jesus_token, "jesus/live#payments", PAYMENTS)
    seen = wait_until(lambda: any(e["data"].get("agent") == "jesus/live#payments" for e in everything.events), 5)
    time.sleep(0.5)
    spaces = sorted({e["space"] for e in everything.events})
    steps.check("jan, who reads only payments, sees none of ledger's events, and a ?space=ledger stream is refused",
                status == 200 and refused == 403 and bool(seen) and LEDGER not in spaces
                and LEDGER_SECRET not in everything.text() and herdctrl_saw(stack, LEDGER_SECRET),
                f"task status {status}, ledger stream status {refused}, spaces jan saw {spaces}, "
                f"secret seen by jan {LEDGER_SECRET in everything.text()}")
    everything.close()
    board_ingress(stack, steps)


def main() -> int:
    parser = argparse.ArgumentParser(description="Two simulated laptops: jan joins by invite, is removed with a "
                                                 "message in flight, is invited again; eve is refused; repository "
                                                 "access is checked.")
    parser.add_argument("--folder",
                        default=os.path.join("/tmp/pastor-v2-live", "network-" + time.strftime("%Y%m%d-%H%M%S")))
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--ports", default="8810-8814",
                        help="the range for the Board's, the hub's and the two daemons' ports, such as 8815-8819")
    args = parser.parse_args()
    steps = Steps()
    stack = Stack(args.folder, port_range(args.ports))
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
