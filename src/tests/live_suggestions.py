import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from boardlink import Board, encode_mention
from tests.board_serve import REPO, SKIP_MESSAGE, RealBoard, _stop, board_cli, free_ports, port_range
from tests.live_network import Steps, Watch, origin
from tests.live_presence import call, wait_until
from tests.live_threads import Laptop, work_record

LEDGER = "github.com/acme/ledger"


class Flaky(ThreadingHTTPServer):
    def __init__(self, port: int, board: str):
        self.board, self.fail_next = board, []
        super().__init__(("127.0.0.1", port), Relay)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _relay(self, method: str) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if method == "POST" else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length", "connection")}
        request = urllib.request.Request(self.server.board + self.path[len("/api/board"):], data=body, method=method,
                                         headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=90) as answer:
                status, content, kind = answer.status, answer.read(), answer.headers.get("Content-Type")
        except urllib.error.HTTPError as exc:
            status, content, kind = exc.code, exc.read(), exc.headers.get("Content-Type")
        failing = [p for p in self.server.fail_next if method == "POST" and re.fullmatch(p, self.path)]
        if failing and status < 300:
            self.server.fail_next.remove(failing[0])
            status, content, kind = 502, b'{"error": {"code": "bad_gateway", "message": "wrote it, then failed"}}', \
                "application/json"
        self.send_response(status)
        self.send_header("Content-Type", kind or "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self._relay("GET")

    def do_POST(self):
        self._relay("POST")


def hub_process(folder: str, port: int, board_url: str, token_file: str) -> subprocess.Popen:
    log = open(os.path.join(folder, "hub.log"), "w")
    process = subprocess.Popen(
        [sys.executable, str(REPO / "src" / "pastor.py"), "serve", "--db", os.path.join(folder, "hub.sqlite3"),
         "--bind", "127.0.0.1", "--port", str(port), "--bootstrap-owner-tokens", os.path.join(folder, "tokens.json")],
        stdout=subprocess.PIPE, stderr=log, text=True,
        env={**os.environ, "PASTOR_OWNERS": "jesus,jan", "PASTOR_HOME": os.path.join(folder, "hub"),
             "PASTOR_BOARD_URL": board_url, "PASTOR_BOARD_TOKEN_FILE": token_file})
    log.close()
    return process


def run(folder: str, ports: range, keep: bool) -> int:
    steps = Steps()
    board_port, relay_port, hub_port, jan_port = free_ports(ports, 4)
    process, laptop, watches = None, None, []
    with RealBoard(port=board_port) as board:
        relay = Flaky(relay_port, board.url)
        try:
            process = hub_process(folder, hub_port, f"http://127.0.0.1:{relay_port}/api/board", board.token_file)
            hub = process.stdout.readline().strip()
            if not hub.startswith("http://"):
                raise SystemExit(f"FAIL setup: the hub did not start; see {folder}/hub.log")
            with open(os.path.join(folder, "tokens.json")) as file:
                tokens = json.load(file)
            jesus, frontend = tokens["jesus"]["owner"], tokens["jesus"]["frontend"]
            herdctrl = Board.from_token_file(board.url, board.token_file)
            laptop = Laptop(folder, hub, "jan", tokens["jan"]["owner"], jan_port, origin(folder, "payments"))
            status, first = laptop.tool("pastor_task", action="create", text="Seed task so the channel is bound")
            space = first["space"]
            channel = herdctrl.message(first["board_task"])["channel"]
            call(hub + "/v1/network/invite", {"login": "ana"}, jesus)
            ana = call(hub + "/v1/network/join", {"login": "ana"}, frontend)[1]["token"]
            call(hub + "/v1/network/access", {"login": "ana", "repos": [LEDGER]}, frontend)
            bot = call(hub + "/v1/agents/register", {"agent": "jesus/bot", "owner": "jesus", "space": space,
                                                      "kind": "local_harness"}, jesus)[1]["token"]
            hosted = call(hub + "/v1/agents/register", {"agent": "jan/hosted", "owner": "jan", "space": space,
                                                         "kind": "hosted_agent"}, tokens["jan"]["owner"])[1]["token"]
            call(hub + "/v1/agents/signal", {"signal": "session_start"}, bot)
            readers = Watch(hub, jesus, space)
            agent_stream = Watch(hub, bot, space)
            submitter = Watch(hub, ana, "network")
            watches = [readers, agent_stream, submitter]
            bot_actor = herdctrl.message(first["board_task"])["by"]["principal"] + "+jesus-bot"

            made = {name: herdctrl.create_task(channel=channel, text=f"{name}: export refunds as CSV", profile="ana")["id"]
                    for name in ("S1", "S2")}
            made["S3"] = herdctrl.post(channel=channel, text=f"S3: {encode_mention(bot_actor)} should refunds retry?",
                                       profile="ana")["id"]

            def labels(card: str) -> dict:
                return herdctrl.message(card)["labels"]

            landed = wait_until(lambda: all(labels(c).get("pastor.phase") == "suggested" for c in made.values()), 15)
            listed = call(f"{hub}/v1/suggestions?repo={space}", None, jesus)[1]["suggestions"]
            ids = {s["title"].split(":")[0]: s["id"] for s in listed}
            steps.check("a member who cannot read B adds two tasks and a thread on Board: each is a suggestion by her",
                        bool(landed) and sorted(ids) == ["S1", "S2", "S3"]
                        and {s["by"] for s in listed} == {"ana"} and {labels(c).get("pastor.by") for c in made.values()}
                        == {"ana"}, f"labels {[labels(c) for c in made.values()]}, listed {listed}")

            def heard() -> List[str]:
                seen = [m["framed"] for m in call(hub + "/v1/inbox", {"after_seq": 0}, bot)[1]["messages"]]
                seen += [m["framed"] for m in call(hub + "/v1/inbox", {"after_seq": 0}, hosted)[1]["messages"]]
                seen += [m.get("framed", "") for m in (laptop.tool("pastor_inbox")[1] or {}).get("messages", [])]
                return [name for name in ("S1:", "S2:", "S3:") if any(name in text for text in seen)]

            time.sleep(2)
            claim = call(f"{hub}/v1/tasks/{ids['S1']}/claim", {}, bot)
            steps.check("B's agents and hosted agent hear of none of them, none is woken, and none can claim one",
                        heard() == [] and claim[0] == 409 and call(hub + "/v1/wakes/next", None, bot)[1] is None,
                        f"heard {heard()}, claim {claim}")
            kinds = lambda watch: [e["type"] for e in watch.events if e["type"].startswith("suggestion.")]
            steps.check("B's event stream shows them as suggestions to a reader and not at all to an agent",
                        kinds(readers).count("suggestion.created") == 3 and kinds(agent_stream) == []
                        and "S1:" not in agent_stream.text(), f"reader {kinds(readers)}, agent {kinds(agent_stream)}")

            accepted = call(f"{hub}/v1/suggestions/{ids['S1']}/accept", {"note": "yes"}, frontend)[1]
            held = wait_until(lambda: (lambda r: r if r[0] == 200 else None)(
                laptop.tool("pastor_task", action="claim", task=ids["S1"])), 10) or (0, {})
            checked = laptop.tool("pastor_task", action="checkin", task=ids["S1"],
                                  record=dict(work_record(laptop, ids["S1"], 1), repo=space))
            steps.check("Jesus accepts S1 (local stand-in for herdctrl's button): it is ready, Jan's agent claims it "
                        "and checks in", accepted.get("state") == "accepted" and held[0] == 200 and checked[0] == 200,
                        f"accepted {accepted.get('state')}, claim {held[0]}, check-in {checked[0]}")
            declined = call(f"{hub}/v1/suggestions/{ids['S2']}/decline", {"reason": "we keep retries in the client"},
                            jesus)[1]
            card = wait_until(lambda: (lambda m: m if m["task"]["state"] == "failed" else None)(
                herdctrl.message(made["S2"])), 8) or {"task": {}}
            mine = {s["id"]: s for s in call(hub + "/v1/suggestions?mine=1", None, ana)[1]["suggestions"]}
            wait_until(lambda: [e for e in submitter.events if e["data"].get("state") == "declined"], 5)
            told = [e for e in submitter.events if e["type"] == "suggestion.updated" and e["data"]["id"] == ids["S2"]
                    and e["data"]["state"] == "declined"]
            steps.check("Jesus declines S2: the card fails with the reason and Ana sees it declined, told once",
                        card["task"].get("reason") == "declined by jesus: we keep retries in the client"
                        and mine[ids["S2"]]["state"] == "declined" and len(told) == 1
                        and all(e["space"] == "network" for e in submitter.events),
                        f"card {card['task'].get('state')} {card['task'].get('reason')}, mine {mine[ids['S2']]}, "
                        f"told {len(told)}")
            call(f"{hub}/v1/suggestions/{ids['S3']}/accept", {}, jesus)
            relayed = wait_until(lambda: [m for m in call(hub + "/v1/inbox", {"after_seq": 0}, bot)[1]["messages"]
                                          if "accepted by jesus" in m["framed"]], 8) or []
            steps.check("Jesus accepts the thread S3: its root's mention reaches B's agent once",
                        len(relayed) == 1, f"{len(relayed)} deliveries")

            outside = herdctrl.create_task(channel=channel, text="O1: from someone outside", profile="mallory")["id"]
            phase = wait_until(lambda: labels(outside).get("pastor.phase"), 8)
            listed = call(f"{hub}/v1/suggestions?repo={space}", None, jesus)[1]["suggestions"]
            steps.check("an outsider's card is labeled outside and makes nothing in the hub",
                        phase == "outside" and len(listed) == 3 and "pastor.task" not in labels(outside),
                        f"labels {labels(outside)}, {len(listed)} suggestions")

            old = herdctrl.message(made["S1"])
            herdctrl.cancel(made["S1"], "ANA-SECRET cancel it", profile="ana")
            moved = wait_until(lambda: labels(made["S1"]).get("pastor.moved_to"), 8)
            again = laptop.tool("pastor_task", action="checkin", task=ids["S1"],
                                record=dict(work_record(laptop, ids["S1"], 2), repo=space))
            notices = [m["framed"] for m in (laptop.tool("pastor_inbox")[1] or {}).get("messages", [])
                       if "Pastor did not follow it" in m["framed"]]
            steps.check("Ana cancels S1, held by Jan's agent, on Board: not applied, the task is on a new card and the "
                        "controller keeps working, told once without her text",
                        bool(moved) and again[0] == 200 and len(notices) == 1 and "ANA-SECRET" not in json.dumps(
                            call(hub + "/v1/threads/show", {"thread": ids["S1"]}, jesus)[1])
                        and labels(moved).get("pastor.task") == ids["S1"] and old["task"]["state"] == "claimed",
                        f"moved to {moved}, check-in {again[0]}, notices {len(notices)}")
            ready = call(hub + "/v1/tasks", {"text": "R1: a ready task"}, bot)[1]
            taken = herdctrl.claim(ready["board_task"], 60, profile="ana")["claim"]
            herdctrl.complete(ready["board_task"], taken["epoch"], taken["token"], result="ANA-SECRET done", profile="ana")
            shown = wait_until(lambda: (lambda t: t if t["board_task"] != ready["board_task"] else None)(
                call(f"{hub}/v1/tasks/{ready['id']}", None, jesus)[1]), 8) or {}
            steps.check("Ana claims and completes a ready task of B on Board: not applied, still ready on a new card",
                        shown.get("state") == "ready", f"state {shown.get('state')}, card {shown.get('board_task')}")

            twins = {name: call(hub + "/v1/agents/register", {"agent": f"jesus/{i}", "owner": "jesus", "space": name,
                                                              "kind": "local_harness"}, jesus)[1]["token"]
                     for i, name in enumerate(("github.com/acme/foo-bar", "github.com/acme/foo.bar"))}
            channels = {name: herdctrl.message(call(hub + "/v1/tasks", {"text": f"in {name}"}, token)[1]["board_task"])
                        ["channel"] for name, token in twins.items()}
            steps.check("two repositories whose channel names collide both work, in two channels",
                        len(set(channels.values())) == 2, f"{channels}")

            asked = call(hub + "/v1/tasks", {"text": "A1: which CSV quote?"}, bot)[1]
            bot_claim = call(f"{hub}/v1/tasks/{asked['id']}/claim", {}, bot)[1]["claim"]
            call(f"{hub}/v1/tasks/{asked['id']}/ask", {"claim": bot_claim, "question": "Which quote style?"}, bot)
            call(hub + "/v1/agents/signal", {"signal": "session_end"}, bot)
            laptop.hook("/hook/session", "SessionEnd")
            relay.fail_next.append(r"/api/board/tasks/[^/]+/unblock")
            first_try = call(f"{hub}/v1/tasks/{asked['id']}/answer", {"text": "Excel's double quotes"}, jesus)
            second = call(f"{hub}/v1/tasks/{asked['id']}/answer", {"text": "Excel's double quotes"}, jesus)
            call(hub + "/v1/agents/signal", {"signal": "session_start"}, bot)
            answers = [m for m in call(hub + "/v1/inbox", {}, bot)[1]["messages"] if "Excel's double" in m["framed"]]
            steps.check("an answer while no agent is live, its first try failing after Board unblocked, is stored once "
                        "and reaches the agent when it is back", first_try[0] >= 500 and second[0] == 200
                        and second[1]["task"]["state"] == "ready" and len(answers) == 1,
                        f"first {first_try[0]}, retry {second[0]} {second[1].get('task', {}).get('state')}, "
                        f"{len(answers)} answers")
            laptop.hook("/hook/session", "SessionStart")

            done = call(hub + "/v1/tasks", {"text": "C1: complete me"}, bot)[1]
            done_claim = call(f"{hub}/v1/tasks/{done['id']}/claim", {}, bot)[1]["claim"]
            body = {"claim": done_claim, "record": dict(work_record(laptop, done["id"], 1), repo=space, kind="completed",
                                                        agent="jesus/bot")}
            relay.fail_next.append(r"/api/board/tasks/[^/]+/complete")
            failed = call(f"{hub}/v1/tasks/{done['id']}/records", body, bot)
            retried = call(f"{hub}/v1/tasks/{done['id']}/records", body, bot)
            steps.check("a completion Board took and then answered 502 is retried and answers what landed",
                        failed[0] == 503 and retried[0] == 200 and retried[1]["task"]["state"] == "completed"
                        and herdctrl.message(done["board_task"])["task"]["state"] == "completed",
                        f"first {failed[0]}, retry {retried[0]} {retried[1]}")
        finally:
            for watch in watches:
                watch.close()
            if laptop is not None:
                laptop.stop()
            if process is not None:
                _stop(process)
            relay.shutdown()
            relay.server_close()
    print(f"{'PASS' if not steps.failed else 'FAIL'} live_suggestions: {steps.failed} failed step(s); logs in {folder}")
    if not keep and not steps.failed:
        shutil.rmtree(folder, ignore_errors=True)
    return 1 if steps.failed else 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Suggestions live: a member who cannot read a repository suggests, a "
                                                 "reader decides, Board moves by others are not applied.")
    parser.add_argument("--ports", default="8810-8814", help="the range for the Board, a relay, the hub and a daemon")
    parser.add_argument("--folder", default=None, help="work folder (default: a new one under /tmp/pastor-v2-live)")
    parser.add_argument("--keep", action="store_true", help="keep the work folder after a pass")
    args = parser.parse_args(argv)
    if board_cli() is None:
        print(f"FAIL setup: {SKIP_MESSAGE}")
        return 1
    os.makedirs("/tmp/pastor-v2-live", exist_ok=True)
    folder = args.folder or tempfile.mkdtemp(prefix="suggestions-", dir="/tmp/pastor-v2-live")
    return run(folder, port_range(args.ports), args.keep)


if __name__ == "__main__":
    sys.exit(main())
