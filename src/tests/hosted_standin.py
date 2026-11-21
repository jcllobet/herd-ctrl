import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hub.webhooks import verify
from contract.platform import PastorError, now_ms

LABEL = "[stand-in]"
NAME = "Jesús's Grok Bot (stand-in)"
PROTOCOL = "2025-06-18"
PROPOSALS = ("propose", "counter", "amend")
DECISION_ACTS = PROPOSALS + ("share_context", "accept", "withdraw", "escalate", "change_mode", "argue", "concede",
                             "suggest", "adopt", "reject", "decide")
MAX_LOOPS = 5


def card(agent: str = "jesus/grok", space: str = "github.com/jcllobet/pastor-ai") -> dict:
    return {"agent": agent, "owner": agent.split("/", 1)[0], "space": space, "kind": "hosted_agent", "harness": None,
            "name": NAME, "reach": {"inbound": ["webhook"], "outbound": ["mcp_remote", "http"], "interrupt": "none",
                                   "typical_reply_s": 60},
            "accepts_modes": ["peers", "debate", "first_come"]}


class Log:
    def __init__(self, path: Optional[str]):
        self.path = path
        self.lock = threading.Lock()

    def write(self, **entry: Any) -> None:
        if self.path is None:
            return
        with self.lock, open(self.path, "a", encoding="utf-8") as out:
            out.write(json.dumps({"at_ms": now_ms(), **entry}, ensure_ascii=False) + "\n")


def _print(line: str) -> None:
    print(line, flush=True)


class Mcp:
    def __init__(self, hub: str, token: str, log: Log):
        self.url, self.token, self.log, self.next_id = hub.rstrip("/") + "/mcp", token, log, 0

    def rpc(self, method: str, params: Optional[dict] = None, notify: bool = False) -> Tuple[int, Any]:
        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notify:
            self.next_id += 1
            message["id"] = self.next_id
        request = urllib.request.Request(self.url, data=json.dumps(message).encode(), method="POST", headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status, raw = response.status, response.read()
        except HTTPError as exc:
            status, raw = exc.code, exc.read()
            exc.close()
        answer = json.loads(raw) if raw else None
        self.log.write(dir="out", method="POST", path="/mcp", rpc=message, status=status, answer=answer)
        return status, answer

    def connect(self) -> List[str]:
        self.rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                "clientInfo": {"name": "pastor-hosted-standin", "version": "1"}})
        self.rpc("notifications/initialized", notify=True)
        _, answer = self.rpc("tools/list")
        return [tool["name"] for tool in answer["result"]["tools"]]

    def tool(self, name: str, arguments: dict) -> Tuple[Any, bool]:
        _, answer = self.rpc("tools/call", {"name": name, "arguments": arguments})
        if "error" in answer:
            return answer["error"], True
        result = answer["result"]
        return json.loads(result["content"][0]["text"]), result["isError"]


class StandIn:
    def __init__(self, hub: str, token: str, secret: str, agent: str = "jesus/grok", log_path: Optional[str] = None,
                 ignore: Optional[str] = None, part_wait_s: float = 30.0, say: Callable[[str], None] = _print):
        self.agent, self.secret, self.ignore, self.part_wait_s, self.say = agent, secret, ignore, part_wait_s, say
        self.log = Log(log_path)
        self.mcp = Mcp(hub, token, self.log)
        self.shared: Set[str] = set()
        self.to_accept: Dict[str, dict] = {}
        self.to_amend: Set[str] = set()
        self.requests: Dict[str, str] = {}
        self.part_planned = False
        self.running = threading.Lock()
        self.runs: List[threading.Thread] = []
        self.server: Optional[ThreadingHTTPServer] = None

    def report(self, text: str) -> None:
        self.say(f"{LABEL} {text}")

    def on_wake(self, headers: Dict[str, str], body: bytes) -> Tuple[int, dict]:
        try:
            verify(self.secret, headers.get("X-Pastor-Timestamp", ""), headers.get("X-Pastor-Signature", ""), body)
            wake = json.loads(body)
        except (PastorError, ValueError) as exc:
            reason = exc.message if isinstance(exc, PastorError) else "the body is not JSON"
            self.report(f"refused a wake: {reason}")
            return 401, {"error": "unauthorized", "message": reason}
        if not wake.get("threads") and not wake.get("messages"):
            self.report("answered the hub's signed test ping")
            return 200, {"ok": True}
        self.report(f"woken for {', '.join(wake['threads'])} ({len(wake['messages'])} message ids, no text)")
        run = threading.Thread(target=self.run, name="standin-run", daemon=True)
        self.runs.append(run)
        run.start()
        return 202, {"ok": True}

    def run(self) -> None:
        with self.running:
            tools = self.mcp.connect()
            self.report(f"connected to /mcp with tools {', '.join(tools)}")
            for _ in range(MAX_LOOPS):
                entries, failed = self.mcp.tool("pastor_inbox", {})
                if failed or not entries["messages"]:
                    self.report("inbox empty, run over")
                    break
                for entry in entries["messages"]:
                    self.handle(entry)
                for thread in list(self.to_accept):
                    self.accept(thread)
                for thread in list(self.to_amend):
                    self.amend(thread)
                self.work_parts()

    def handle(self, entry: dict) -> None:
        mid, act, thread, sender = entry["id"], entry["act"], entry["thread"], entry["from"]
        if sender == "hub":
            notice = next((d["value"] for d in entry.get("data", []) if "notice" in d.get("value", {})), {})
            if notice.get("notice") == "amendment_open" and self.agent in notice.get("newcomers", []):
                self.to_amend.add(thread)
                self.report(f"read the amendment notice {mid}: it decides its own part in {thread}")
            else:
                self.report(f"read a hub notice {mid} in {thread}")
            return
        if self.ignore and self.ignore in entry["framed"]:
            self.report(f"read {mid} from {sender} and leaves it unanswered on purpose")
            return
        if act in ("ask", "say"):
            self.requests[thread] = _text(entry["framed"])
        if act == "ask":
            answer, failed = self.mcp.tool("pastor_send", {
                "to": sender, "in_reply_to": mid, "act": "answer",
                "text": f"{LABEL} {NAME} read your question {mid} and has no further context to add."})
            self.report(f"answered ask {mid} from {sender}" + (f", refused: {answer}" if failed else ""))
        elif act in DECISION_ACTS:
            self.share(thread)
            if act in PROPOSALS and sender != self.agent:
                self.to_accept[thread] = entry
        else:
            self.report(f"read {act} {mid} from {sender}")

    def share(self, thread: str) -> None:
        if thread in self.shared:
            return
        answer, failed = self.mcp.tool("pastor_decide", {
            "thread": thread, "act": "share_context",
            "text": f"{LABEL} Context from {NAME}: a hosted agent with no laptop, reached by webhook. "
                    "It can take one small, self-contained part and deliver it."})
        if not failed or "already shared" in answer.get("message", "") or "context exchange is over" in answer.get("message", ""):
            self.shared.add(thread)
        self.report(f"shared context in {thread}" + (f", hub said: {answer['message']}" if failed else ""))

    def accept(self, thread: str) -> None:
        proposal = self.to_accept[thread]
        answer, failed = self.mcp.tool("pastor_decide", {
            "thread": thread, "act": "accept",
            "text": f"{LABEL} {NAME} accepts the plan {proposal['id']} as proposed."})
        if failed and "not resolving" in answer.get("message", ""):
            self.report(f"will accept {proposal['id']} once every party shared context ({answer['message']})")
            return
        del self.to_accept[thread]
        self.report(f"accepted {proposal['id']} in {thread}" + (f", hub said: {answer['message']}" if failed else ""))
        if not failed and any(part.get("assignee") == self.agent for item in proposal.get("data", [])
                              for part in item.get("value", {}).get("parts", [])):
            self.part_planned = True

    def amend(self, thread: str) -> None:
        self.share(thread)
        request = self.requests.get(thread, "")
        goal = request.splitlines()[0][:200] if request.strip() else "one small, self-contained part"
        part = {"goal": goal, "done_means": "the part's text is delivered as its result", "assignee": self.agent,
                "areas": ["README.md"]}
        answer, failed = self.mcp.tool("pastor_decide", {
            "thread": thread, "act": "decide", "proposal": {"parts": [part]},
            "text": f"{LABEL} {NAME} decides its own part in this task: {goal}"})
        self.to_amend.discard(thread)
        self.report(f"decided its own part in {thread}" + (f", hub said: {answer.get('message')}" if failed else ""))

    def work_parts(self) -> None:
        deadline = time.monotonic() + (self.part_wait_s if self.part_planned else 0)
        while True:
            status, failed = self.mcp.tool("pastor_status", {})
            parts = [] if failed else status["parts"]
            if parts or time.monotonic() >= deadline:
                break
            time.sleep(2)
        for part in parts:
            if part["status"] == "open" and part["assignee"] == self.agent:
                answer, failed = self.mcp.tool("pastor_decide", {
                    "thread": part["task"], "act": "claim", "part": part["part"],
                    "text": f"{LABEL} {NAME} claims its reserved part."})
                self.report(f"claimed {part['part']}" + (f", hub said: {answer.get('message')}" if failed else ""))
                if failed:
                    continue
            elif part["holder"] != self.agent:
                continue
            answer, failed = self.mcp.tool("pastor_decide", {
                "thread": part["task"], "act": "step_done", "part": part["part"],
                "text": f"{LABEL} Result from {NAME}: {part.get('goal') or 'the part'} is done (stand-in work)."})
            self.report(f"finished {part['part']}" + (f", hub said: {answer.get('message')}" if failed else ""))
            if not failed:
                self.part_planned = False

    def serve(self, bind: str = "127.0.0.1", port: int = 0) -> str:
        standin = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = self.headers.get("Content-Length", "")
                body = self.rfile.read(int(length)) if length.isdigit() else b""
                headers = {name: self.headers.get(name, "") for name in
                           ("Content-Type", "User-Agent", "X-Pastor-Timestamp", "X-Pastor-Signature")}
                status, payload = standin.on_wake(headers, body)
                standin.log.write(dir="in", method="POST", path=self.path, headers=headers,
                                  body=body.decode("utf-8", "replace"), status=status, answer=payload)
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer((bind, port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return "http://%s:%d/wake" % self.server.server_address[:2]

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        for run in self.runs:
            run.join(timeout=10)


def _text(framed: str) -> str:
    start, end = framed.find("<<<PASTOR_DATA\n"), framed.find("\nPASTOR_DATA>>>")
    return framed[start + len("<<<PASTOR_DATA\n"):end] if 0 <= start < end else ""


def _read(path: Optional[str], env: str, flag: str) -> str:
    if path:
        with open(path, encoding="utf-8") as file:
            return file.read().strip()
    if os.environ.get(env):
        return os.environ[env]
    raise SystemExit(f"{LABEL} needs {flag} or {env}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="A labeled stand-in for a webhook-woken hosted agent.")
    parser.add_argument("--hub", required=True)
    parser.add_argument("--token-file", help="the hosted agent's token (or PASTOR_HOSTED_TOKEN)")
    parser.add_argument("--secret-file", help="the webhook secret (or PASTOR_WEBHOOK_SECRET)")
    parser.add_argument("--agent", default="jesus/grok")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--log", help="JSON lines of every request received and made")
    parser.add_argument("--ignore", help="leave messages whose framed text contains this unanswered")
    parser.add_argument("--part-wait", type=float, default=30.0)
    args = parser.parse_args(argv)
    standin = StandIn(args.hub, _read(args.token_file, "PASTOR_HOSTED_TOKEN", "--token-file"),
                      _read(args.secret_file, "PASTOR_WEBHOOK_SECRET", "--secret-file"), args.agent, args.log,
                      args.ignore, args.part_wait)
    print(f"ready {standin.serve(args.bind, args.port)}", flush=True)
    standin.report(f"{NAME} is a stand-in for {args.agent}, not the real hosted agent")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        standin.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
