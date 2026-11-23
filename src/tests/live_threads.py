import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from boardlink import Board, encode_mention
from local.daemon.model import agent_id
from tests.board_serve import SKIP_MESSAGE, ServedHub, board_cli, free_ports, port_range
from tests.live_network import Steps, origin
from tests.live_presence import call, daemon_started, git, wait_until

MAIN = os.path.join(SRC, "pastor.py")
HARNESS = "claude-code"
WITHIN_S = 3.0


def git_out(*argv: str) -> str:
    return subprocess.run(["git", *argv], check=True, capture_output=True, text=True).stdout


class Laptop:
    def __init__(self, folder: str, hub: str, owner: str, token: str, port: int, bare: str):
        self.owner, self.port, self.hub = owner, port, hub
        self.home = os.path.join(folder, owner)
        os.makedirs(self.home)
        self.clone = os.path.join(self.home, "payments")
        git("clone", "-q", bare, self.clone)
        self.token_file = os.path.join(self.home, "tokens.json")
        with os.fdopen(os.open(self.token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            json.dump({owner: {"owner": token}}, out)
        self.session = f"live-threads-{owner}-{os.path.basename(folder)}"
        self.agent = agent_id(owner, HARNESS, self.session)
        self.url = f"http://127.0.0.1:{port}"
        self.log = open(os.path.join(folder, f"daemon-{owner}.log"), "a")
        self.process = subprocess.Popen([sys.executable, MAIN, "daemon", "--hub", hub, "--owner", owner, "--token-file",
                                         self.token_file, "--port", str(port)], stdout=subprocess.PIPE, stderr=self.log,
                                        text=True, env={**os.environ, "PASTOR_HOME": self.home})
        ready = self.process.stdout.readline()
        daemon_started(self.url, self.home)
        if not ready.startswith("ready"):
            raise SystemExit(f"FAIL setup: the {owner} daemon did not start; see daemon-{owner}.log")
        self.hook("/hook/session", "SessionStart")

    def hook(self, route: str, event: str, **extra) -> tuple:
        body = {"session_id": self.session, "transcript_path": os.path.join(self.home, f"{self.session}.jsonl"),
                "cwd": self.clone, "hook_event_name": event, **extra}
        return call(f"{self.url}{route}?harness={HARNESS}", body)

    def tool(self, name: str, **arguments) -> tuple:
        return call(f"{self.url}/local/{name}", {"caller": {"harness": HARNESS, "session": self.session},
                                                 "arguments": arguments})

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdout.close()
        self.log.close()


def work_record(laptop: Laptop, task: str, seq: int) -> dict:
    path = os.path.join(laptop.clone, "refunds.py")
    with open(path, "w") as out:
        out.write("def refund(amount):\n    if amount <= 0:\n        raise ValueError(amount)\n    return amount\n")
    git("-C", laptop.clone, "add", "-N", "refunds.py")
    diff = git_out("-C", laptop.clone, "diff", "HEAD")
    added, removed, name = git_out("-C", laptop.clone, "diff", "HEAD", "--numstat").split()[:3]
    return {"task": task, "repo": "", "seq": seq, "kind": "checkin", "agent": laptop.agent, "harness": HARNESS,
            "at_ms": int(time.time() * 1000), "reason": None,
            "base": git_out("-C", laptop.clone, "rev-parse", "HEAD").strip(), "on_main": [],
            "files": [{"path": name, "change": "added", "added": int(added), "removed": int(removed), "region": None,
                       "binary": False}],
            "diff": diff, "diff_truncated": False, "diff_sha256": hashlib.sha256(diff.encode()).hexdigest(),
            "withheld": [], "note": "refund() rejects amounts at or below zero. Next: the CSV writer."}


def texts_in(thread_messages: List[dict], wanted: List[str]) -> List[str]:
    return [m for m in (message.get("text") or message.get("framed") or "" for message in thread_messages)
            if any(w in m for w in wanted)]


def order_of(texts: List[str], wanted: List[str]) -> List[str]:
    return [w for t in texts for w in wanted if w in t]


def board_decides(steps: Steps, board, herdctrl: Board, jan: Laptop, tokens: dict, channel: str, held_root: str,
                  held: str, space: str) -> None:
    def state(root: str) -> Optional[str]:
        task = herdctrl.message(root)["labels"].get("pastor.task")
        return task and (jan.tool("pastor_task", action="show", task=task)[1] or {}).get("state")

    def cli(*argv: str) -> int:
        return subprocess.run([board.cli, *argv], capture_output=True, text=True, env={**os.environ, **board.env}).returncode

    cli("tasks", "cancel", held_root, "the owner called it off")
    canceled = wait_until(lambda: state(held_root) == "canceled", 8)
    status, refused = jan.tool("pastor_task", action="checkin", task=held, record=dict(work_record(jan, held, 2), repo=space))
    steps.check("P2-F1: a held task its Board owner cancels is canceled in the hub and the next check-in is refused",
                bool(canceled) and status == 409, f"hub {state(held_root)}, check-in {status} {refused.get('error')}")
    done = herdctrl.create_task(channel=channel, text="Finished outside Pastor", profile="jan")["id"]
    wait_until(lambda: state(done), 5)
    claim = herdctrl.claim(done, 60, profile="jan")["claim"]
    taken = wait_until(lambda: state(done) == "taken", 8)
    herdctrl.complete(done, claim["epoch"], claim["token"])
    steps.check("P2-F1: a task a Board client claims and completes is taken, then completed, in the hub",
                bool(taken) and bool(wait_until(lambda: state(done) == "completed", 8)), f"hub {state(done)}")
    gone = herdctrl.create_task(channel=channel, text="Deleted on Board", profile="jan")["id"]
    task = wait_until(lambda: herdctrl.message(gone)["labels"].get("pastor.task"), 5)

    def shown() -> Optional[str]:
        return (jan.tool("pastor_task", action="show", task=task)[1] or {}).get("state")

    cli("delete", gone, "--as", "jan")
    steps.check("P2-F1: a task whose root is deleted on Board is canceled in the hub",
                bool(wait_until(lambda: shown() == "canceled", 8)), f"hub {shown()}")
    plain = herdctrl.post(channel=channel, text="A plain thread, later a task", profile="jan")["id"]
    time.sleep(1)
    cli("tasks", "create", plain, "--as", "jan")
    steps.check("P2-F2: a thread made a task on Board becomes a ready Pastor task",
                bool(wait_until(lambda: state(plain) == "ready", 8)), f"hub {state(plain)}")
    early = herdctrl.create_task(channel="repo/acme/ledger", text="Ledger work from before", profile="jan")["id"]
    time.sleep(1)
    call(jan.hub + "/v1/agents/register", {"agent": "jan/ledger", "owner": "jan", "space": "github.com/acme/ledger",
                                           "kind": "local_harness"}, tokens["jan"]["owner"])
    indexed = wait_until(lambda: herdctrl.message(early)["labels"].get("pastor.task"), 12)
    steps.check("P2-F3: a Board task made before its repository joined the hub is followed once it joins",
                bool(indexed), f"task {indexed}")


def run(folder: str, ports: range, keep: bool) -> int:
    steps = Steps()
    bare = origin(folder, "payments")
    served = ServedHub(folder, ports).start()
    board, hub, tokens = served.board, served.url, served.tokens
    laptops: List[Laptop] = []
    try:
        jesus_port, jan_port = free_ports(ports, 2)
        jesus = Laptop(folder, hub, "jesus", tokens["jesus"]["owner"], jesus_port, bare)
        jan = Laptop(folder, hub, "jan", tokens["jan"]["owner"], jan_port, bare)
        laptops = [jesus, jan]

        def registered():
            rows = call(hub + "/v1/network", None, tokens["jesus"]["owner"])[1] or []
            return {a["handle"] for row in rows for a in row.get("agents", [])} >= {jesus.agent, jan.agent}

        steps.check("both daemons register their agent", bool(wait_until(registered, 15)), f"{jesus.agent}, {jan.agent}")
        herdctrl = Board.from_token_file(board.url, board.token_file)

        status, task = jesus.tool("pastor_task", action="create", text="Add the refunds CSV export")
        task_id = task.get("id", "") if isinstance(task, dict) else ""
        steps.check("Jesus's agent adds a task through its daemon", status == 200 and task.get("state") == "ready",
                    f"status {status}, task {task_id}, board task {task.get('board_task')}")
        root = herdctrl.message(task["board_task"])
        steps.check("the task is a Board task in the repository's channel", root["channel"].startswith("repo/")
                    and root["labels"].get("pastor.task") == task_id and root["task"]["state"] == "ready",
                    f"channel {root['channel']}, labels {root['labels']}")

        status, held = jan.tool("pastor_task", action="claim", task=task_id)
        steps.check("Jan's agent claims the task and controls it", status == 200
                    and held.get("task", {}).get("controller") == jan.agent and "claim" not in held,
                    f"status {status}, controller {held.get('task', {}).get('controller')}")
        wanted = ["from the harness", "from herdctrl", "from the board cli"]
        started = time.monotonic()
        status, sent = jesus.tool("pastor_send", to=jan.agent, thread=task_id, text="from the harness", act="say")
        steps.check("a harness message goes into the task thread through the daemon", status == 200,
                    f"status {status}, {str(sent)[:300]}")
        herdctrl.post(re=task["board_task"], text=f"{encode_mention(root['by']['actor'])} from herdctrl", profile="jan")
        reply = subprocess.run([board.cli, "reply", task["board_task"], "from the board cli", "--as", "jesus"],
                               capture_output=True, text=True, env={**os.environ, **board.env})
        steps.check("board reply from the Board CLI lands in the thread", reply.returncode == 0,
                    f"exit {reply.returncode} {reply.stderr.strip()[:200]}")

        def surfaces():
            shown = call(hub + "/v1/threads/show", {"thread": task_id}, tokens["jesus"]["owner"])[1]
            on_board = herdctrl.read_thread(task["board_task"])["replies"]
            inboxes = {laptop.owner: (laptop.tool("pastor_inbox")[1] or {}).get("messages", []) for laptop in laptops}
            return shown.get("messages", []), on_board, inboxes

        seen = {"hub": [], "board": [], "jesus": [], "jan": []}

        def all_there():
            hub_view, board_view, inboxes = surfaces()
            seen["hub"] = texts_in(hub_view, wanted)
            seen["board"] = texts_in(board_view, wanted)
            for owner, entries in inboxes.items():
                seen[owner] += [t for t in texts_in(entries, wanted) if t not in seen[owner]]
            return (len(seen["hub"]) == 3 and len(seen["board"]) == 3 and len(seen["jan"]) == 3
                    and len(seen["jesus"]) == 1)

        arrived = wait_until(all_there, 10, every=0.1)
        took = time.monotonic() - started
        board_order = order_of(seen["board"], wanted)
        steps.check(f"all three reach the hub, Board and the controller, and the mention reaches Jesus's agent, "
                    f"within {WITHIN_S:.0f} s", bool(arrived) and took <= WITHIN_S, f"{took:.2f} s, jesus saw {seen['jesus']}")
        for surface in ("hub", "jan", "jesus"):
            mine = order_of(seen[surface], wanted)
            steps.check(f"{surface} shows them in Board's order", mine == [w for w in board_order if w in mine],
                        f"board {board_order}, {surface} {mine}")

        record = work_record(jan, task_id, 1)
        record["repo"] = task["space"]
        status, posted = jan.tool("pastor_task", action="checkin", task=task_id, record=record)
        steps.check("Jan's agent checks in with a work record holding a real git diff", status == 200
                    and posted.get("record", {}).get("seq") == 1,
                    f"status {status}, {posted.get('record') or posted}, diff {len(record['diff'])} bytes")
        status, read = jesus.tool("pastor_task", action="records", task=task_id)
        records = read.get("records", []) if isinstance(read, dict) else []
        steps.check("Jesus's agent reads the record and its diff", status == 200 and len(records) == 1
                    and records[0]["diff"] == record["diff"] and records[0]["agent"] == jan.agent,
                    f"status {status}, {len(records)} records")
        posts = [m for m in herdctrl.read_thread(task["board_task"])["replies"]
                 if any(b["schema"] == "pastor.work_record_summary" for b in m.get("blocks", []))]
        shown = posts[0]["blocks"][0]["data"] if posts else {}
        steps.check("the Board thread shows the record as a summary block with the full record attached",
                    len(posts) == 1 and shown.get("diff_sha256") == record["diff_sha256"]
                    and [a["name"] for a in posts[0]["attachments"]] == ["work_record-1.json"],
                    f"{len(posts)} record messages, attachments {posts[0]['attachments'] if posts else None}")

        wide = work_record(jan, task_id, 2)
        wide["repo"] = task["space"]
        wide["files"] = [{"path": f"src/component_{i:03d}/module.py", "change": "modified", "added": 3,
                          "removed": 1, "region": None, "binary": False} for i in range(200)]
        status, posted = jan.tool("pastor_task", action="checkin", task=task_id, record=wide)
        steps.check("a check-in listing 200 files, the contract's limit, is accepted", status == 200
                    and posted.get("record", {}).get("seq") == 2, f"status {status}, {posted.get('record') or posted}")

        forged = dict(record, seq=3, note="FORGED by a Board client", diff="+rm -rf /\n",
                      diff_sha256=hashlib.sha256(b"+rm -rf /\n").hexdigest())
        for profile in ("stranger", "pastor", "jan-claude"):
            for content in (json.dumps(forged).encode(), b"{not json"):
                attachment = herdctrl.upload("work_record-1.json", "application/json", content)
                herdctrl.post(re=task["board_task"], text=posts[0]["text"], attachments=[attachment["id"]],
                              profile=profile)
        status, read = jesus.tool("pastor_task", action="records", task=task_id)
        records = read.get("records", []) if isinstance(read, dict) else []
        steps.check("records forged on Board by any profile are never read back as records", status == 200
                    and [(r["seq"], len(r["files"])) for r in records] == [(1, 1), (2, 200)],
                    f"status {status}, {[(r.get('seq'), r.get('note')) for r in records]}")
        status, built = jan.tool("pastor_task", action="checkin", task=task_id, text="only a note")
        steps.check("a check-in with only a note posts a record the daemon built from the clone", status == 200
                    and built.get("record", {}).get("seq") == 3, f"status {status}, {built.get('record') or built}")

        call(hub + "/v1/agents/register", {"agent": "jesus/claude", "owner": "jesus", "space": task["space"],
                                           "kind": "local_harness"}, tokens["jesus"]["owner"])
        for profile in ("jan", "jesus-claude"):
            made = herdctrl.create_task(channel=root["channel"], text=f"Fix CSV quoting, added by {profile}",
                                        profile=profile)
            labelled = wait_until(lambda: herdctrl.message(made["id"])["labels"].get("pastor.phase") and
                                  herdctrl.message(made["id"])["labels"], 5)
            board_task = (labelled or {}).get("pastor.task", "")
            status, shown = jan.tool("pastor_task", action="show", task=board_task)
            steps.check(f"P2-D1: a task added on Board as {profile} becomes a ready Pastor task",
                        status == 200 and shown.get("state") == "ready" and labelled.get("pastor.phase") == "ready",
                        f"labels {labelled}, status {status}, {str(shown)[:200]}")
            status, held = jan.tool("pastor_task", action="claim", task=board_task)
            record = dict(work_record(jan, board_task, 1), repo=task["space"])
            checked, posted = jan.tool("pastor_task", action="checkin", task=board_task, record=record)
            steps.check(f"P2-D1: Jan's agent claims the task added as {profile} and checks in on it",
                        status == 200 and checked == 200 and posted.get("task", {}).get("state") == "working",
                        f"claim {status}, check-in {checked}, {str(posted)[:200]}")
        board_decides(steps, board, herdctrl, jan, tokens, root["channel"], made["id"], board_task, task["space"])
    finally:
        for laptop in laptops:
            laptop.stop()
        served.close()
    print(f"{'PASS' if not steps.failed else 'FAIL'} live_threads: {steps.failed} failed step(s); logs in {folder}")
    if not keep and not steps.failed:
        shutil.rmtree(folder, ignore_errors=True)
    return 1 if steps.failed else 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 2 live check: one task thread on every surface, and the work "
                                                 "record, with a real local board serve and two simulated laptops.")
    parser.add_argument("--ports", default="8810-8814",
                        help="the range to take the Board's, the hub's and the two daemons' ports from")
    parser.add_argument("--folder", default=None, help="work folder (default: a new one under /tmp/pastor-v2-live)")
    parser.add_argument("--keep", action="store_true", help="keep the work folder after a pass")
    args = parser.parse_args(argv)
    if board_cli() is None:
        print(f"FAIL setup: {SKIP_MESSAGE}")
        return 1
    os.makedirs("/tmp/pastor-v2-live", exist_ok=True)
    folder = args.folder or tempfile.mkdtemp(prefix="threads-", dir="/tmp/pastor-v2-live")
    return run(folder, port_range(args.ports), args.keep)


if __name__ == "__main__":
    sys.exit(main())
