import argparse
import fcntl
import glob
import json
import os
import pty
import re
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List

CLAUDE = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
FAKE = "sk-ant-oat01-stub-not-a-real-token"
HOUR = 3600
WEEK = 7 * 24 * HOUR
WORDS = re.compile(r"rate_limit|ratelimit|utilization|allowed_warning|resetsAt|resets_at|surpassed|usage limit|"
                   r"Usage limit|grace", re.I)


def sse(name: str, data: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


NOW = int(time.time())


def state(status: str, five: float, seven: float = 0.20, surpassed: float = None) -> dict:
    now = NOW
    headers = {"anthropic-ratelimit-unified-status": status,
               "anthropic-ratelimit-unified-reset": str(now + 2 * HOUR),
               "anthropic-ratelimit-unified-representative-claim": "five_hour",
               "anthropic-ratelimit-unified-5h-utilization": str(five),
               "anthropic-ratelimit-unified-5h-reset": str(now + 2 * HOUR),
               "anthropic-ratelimit-unified-5h-status": status,
               "anthropic-ratelimit-unified-7d-utilization": str(seven),
               "anthropic-ratelimit-unified-7d-reset": str(now + 3 * 24 * HOUR),
               "anthropic-ratelimit-unified-7d-status": "allowed",
               "anthropic-ratelimit-unified-fallback": "available",
               "anthropic-ratelimit-unified-overage-status": "rejected",
               "anthropic-ratelimit-unified-overage-disabled-reason": "org_level_disabled"}
    if surpassed is not None:
        headers["anthropic-ratelimit-unified-5h-surpassed-threshold"] = str(surpassed)
    return headers


TURNS = [
    ("allowed 5h 0.50", 200, lambda: state("allowed", 0.50)),
    ("allowed_warning 5h 0.85 surpassed 0.8", 200, lambda: state("allowed_warning", 0.85, surpassed=0.8)),
    ("allowed_warning 5h 0.97 surpassed 0.8", 200, lambda: state("allowed_warning", 0.97, surpassed=0.8)),
    ("allowed_warning 5h 0.97 surpassed 0.8, headers identical to turn 3", 200,
     lambda: state("allowed_warning", 0.97, surpassed=0.8)),
    ("rejected 429", 429, lambda: state("rejected", 1.0, surpassed=0.8)),
]


class Stub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int):
        super().__init__(("127.0.0.1", port), Handler)
        self.code = 200
        self.headers_now: dict = {}
        self.turn = "setup"
        self.requests: List[dict] = []
        self.tool_sent = False
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d" % self.server_address[1]


class Handler(BaseHTTPRequestHandler):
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

    def do_GET(self) -> None:
        self.server.requests.append({"turn": self.server.turn, "method": "GET", "path": self.path})
        self.reply(404, {"content-type": "application/json"}, b'{"type":"error","error":{"type":"not_found_error"}}')

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        text = raw.decode("utf-8", "replace")
        hints = sorted({m.group(0) for m in re.finditer(r"\[Usage limit[^\]]{0,300}\]|grace window[^\"]{0,120}", text)})
        entry = {"turn": self.server.turn, "method": "POST", "path": self.path, "status": self.server.code,
                 "tools": len(body.get("tools") or []), "model": body.get("model"), "usage_text_to_model": hints}
        self.server.requests.append(entry)
        if "count_tokens" in self.path:
            return self.reply(200, {"content-type": "application/json"}, b'{"input_tokens": 10}')
        headers = dict(self.server.headers_now)
        if self.server.code == 429:
            error = json.dumps({"type": "error", "error": {"type": "rate_limit_error", "message": "usage limit"}})
            return self.reply(429, {"content-type": "application/json", "x-should-retry": "false",
                                    "request-id": "req_stub", **headers}, error.encode())
        messages = body.get("messages") or []
        last = messages[-1].get("content") if messages else ""
        answered = isinstance(last, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in last)
        use_tool = bool(body.get("tools")) and not answered and self.server.turn == "turn 2" and not self.server.tool_sent
        self.server.tool_sent = self.server.tool_sent or use_tool
        model = body.get("model", "claude-haiku")
        start = sse("message_start", {"type": "message_start", "message": {
            "id": "msg_stub", "type": "message", "role": "assistant", "model": model, "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}})
        if use_tool:
            blocks = [sse("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {
                          "type": "tool_use", "id": "toolu_stub1", "name": "Bash", "input": {}}}),
                      sse("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {
                          "type": "input_json_delta",
                          "partial_json": json.dumps({"command": "echo probe", "description": "Print probe"})}}),
                      sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
                      sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use",
                                                                                "stop_sequence": None},
                                            "usage": {"output_tokens": 5}})]
        else:
            blocks = [sse("content_block_start", {"type": "content_block_start", "index": 0,
                                                  "content_block": {"type": "text", "text": ""}}),
                      sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                                  "delta": {"type": "text_delta", "text": "STUB-OK"}}),
                      sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
                      sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn",
                                                                                "stop_sequence": None},
                                            "usage": {"output_tokens": 2}})]
        payload = start + b"".join(blocks) + sse("message_stop", {"type": "message_stop"})
        self.reply(200, {"content-type": "text/event-stream", "request-id": "req_stub_ok", **headers}, payload)


def git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True)


def project(folder: str, name: str, out: str) -> str:
    root = os.path.join(folder, name)
    os.makedirs(os.path.join(root, ".claude"), exist_ok=True)
    git("init", "-q", root)
    hooks = {event: [{"hooks": [{"type": "command",
                                 "command": f"cat >> {out}/hook-{event}.jsonl; echo >> {out}/hook-{event}.jsonl"}]}]
             for event in ("UserPromptSubmit", "PostToolUse", "Stop", "StopFailure")}
    settings = {"hooks": hooks, "statusLine": {"type": "command",
                                                "command": f"cat >> {out}/statusline.jsonl; echo >> {out}/statusline.jsonl;"
                                                           " echo probe-status"}}
    with open(os.path.join(root, ".claude", "settings.json"), "w") as f:
        json.dump(settings, f, indent=1)
    with open(os.path.join(root, "README.md"), "w") as f:
        f.write("probe\n")
    git("-C", root, "add", "-A")
    git("-C", root, "-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "commit", "-qm", "init")
    return root


def environment(folder: str, stub: Stub, root: str) -> dict:
    home = os.path.join(folder, "home")
    config = os.path.join(home, "config")
    os.makedirs(config, exist_ok=True)
    with open(os.path.join(config, ".claude.json"), "w") as f:
        json.dump({"hasCompletedOnboarding": True, "theme": "dark", "numStartups": 3,
                   "projects": {root: {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}}}, f)
    return {"HOME": home, "PATH": "/usr/bin:/bin:/usr/sbin", "CLAUDE_CONFIG_DIR": config,
            "ANTHROPIC_BASE_URL": stub.url, "CLAUDE_CODE_OAUTH_TOKEN": FAKE, "TERM": "xterm-256color",
            "DISABLE_AUTOUPDATER": "1"}


def lines(path: str) -> List[str]:
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [l for l in f.read().splitlines() if l.strip()]


def transcript(config: str) -> List[str]:
    found = []
    for path in sorted(glob.glob(os.path.join(config, "projects", "**", "*.jsonl"), recursive=True)):
        found.extend(lines(path))
    return found


def scrub(value):
    return json.loads(json.dumps(value).replace(FAKE, "[fake-token]"))


def picked(line: str) -> dict:
    try:
        event = json.loads(line)
    except ValueError:
        return {"raw": line[:2000]}
    return event


def hits(event, path: str = "$") -> List[str]:
    out = []
    if re.search(r"tools\[|input_schema|\.description|\.prompt", path):
        return out
    if isinstance(event, dict):
        for key, value in event.items():
            here = f"{path}.{key}"
            if WORDS.search(key):
                out.append(f"{here} = {json.dumps(value)[:600]}")
            else:
                out.extend(hits(value, here))
    elif isinstance(event, list):
        for i, value in enumerate(event):
            out.extend(hits(value, f"{path}[{i}]"))
    elif isinstance(event, str) and WORDS.search(event):
        out.append(f"{path} = {json.dumps(event)[:600]}")
    return out


def headless(folder: str, stub: Stub, out: str, record: list) -> None:
    root = project(folder, "headless", out)
    env = environment(os.path.join(folder, "headless-env"), stub, root)
    argv = [CLAUDE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--setting-sources", "project,local", "--model", "haiku", "--allowedTools", "Bash"]
    stream: List[str] = []
    proc = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=open(os.path.join(out, "headless.err"), "w"), text=True, bufsize=1)
    threading.Thread(target=lambda: [stream.append(l.rstrip("\n")) for l in proc.stdout], daemon=True).start()
    seen = {"stream": 0, "transcript": 0, "requests": 0}
    hook_seen = {e: 0 for e in ("UserPromptSubmit", "PostToolUse", "Stop", "StopFailure")}
    try:
        for number, (label, code, headers) in enumerate(TURNS, 1):
            stub.turn, stub.code, stub.headers_now = f"turn {number}", code, headers()
            began = time.time()
            results = sum(1 for l in stream if '"type":"result"' in l.replace(" ", ""))
            proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
                {"type": "text", "text": f"turn {number}: reply with one word"}]}}) + "\n")
            proc.stdin.flush()
            while time.time() - began < 90 and proc.poll() is None:
                if sum(1 for l in stream if '"type":"result"' in l.replace(" ", "")) > results:
                    break
                time.sleep(0.2)
            time.sleep(2.5)
            turn = {"surface": "headless", "turn": number, "stub_state": label, "stub_http": code,
                    "stub_headers": headers(), "took_s": round(time.time() - began, 1)}
            new_stream = stream[seen["stream"]:]
            seen["stream"] = len(stream)
            turn["stream_events"] = [scrub(picked(l)) for l in new_stream]
            turn["stream_types"] = [(picked(l).get("type"), picked(l).get("subtype")) for l in new_stream]
            turn["stream_hits"] = [h for l in new_stream for h in hits(picked(l))]
            turn["hooks"] = {}
            for event in hook_seen:
                got = lines(os.path.join(out, f"hook-{event}.jsonl"))
                turn["hooks"][event] = [scrub(picked(l)) for l in got[hook_seen[event]:]]
                hook_seen[event] = len(got)
            turn["hook_hits"] = [f"{e}: {h}" for e, payloads in turn["hooks"].items() for p in payloads for h in hits(p)]
            entries = transcript(env["CLAUDE_CONFIG_DIR"])
            fresh = entries[seen["transcript"]:]
            seen["transcript"] = len(entries)
            turn["transcript_hits"] = [h for l in fresh for h in hits(picked(l))]
            turn["transcript_entries"] = [scrub(picked(l)) for l in fresh if WORDS.search(l)]
            turn["requests"] = stub.requests[seen["requests"]:]
            seen["requests"] = len(stub.requests)
            turn["statusline_lines"] = len(lines(os.path.join(out, "statusline.jsonl")))
            record.append(turn)
            print(f"headless turn {number} ({label}): {len(new_stream)} stream lines, "
                  f"stream hits {len(turn['stream_hits'])}, transcript hits {len(turn['transcript_hits'])}, "
                  f"hook hits {len(turn['hook_hits'])}", flush=True)
    finally:
        if proc.poll() is None:
            proc.stdin.close()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\x1b[=>]")


def tui(folder: str, stub: Stub, out: str, record: list) -> None:
    status_file = os.path.join(out, "statusline.jsonl")
    tui_out = os.path.join(out, "tui")
    os.makedirs(tui_out, exist_ok=True)
    root = project(folder, "tui", tui_out)
    env = environment(os.path.join(folder, "tui-env"), stub, root)
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
    proc = subprocess.Popen([CLAUDE, "--setting-sources", "project,local", "--model", "haiku"], cwd=root, env=env,
                            stdin=slave, stdout=slave, stderr=slave, start_new_session=True, close_fds=True)
    os.close(slave)
    screen = bytearray()

    def pump() -> None:
        while True:
            try:
                data = os.read(master, 65536)
            except OSError:
                return
            if not data:
                return
            screen.extend(data)

    threading.Thread(target=pump, daemon=True).start()
    status_file = os.path.join(tui_out, "statusline.jsonl")
    try:
        time.sleep(8)
        for number, (label, code, headers) in enumerate(TURNS[:2] + TURNS[4:], 1):
            stub.turn, stub.code, stub.headers_now = f"tui turn {number}", code, headers()
            before_status = len(lines(status_file))
            before_req = len(stub.requests)
            before_screen = len(screen)
            os.write(master, f"tui turn {number} reply with one word".encode())
            time.sleep(1)
            os.write(master, b"\r")
            began = time.time()
            while time.time() - began < 40:
                if len(stub.requests) > before_req and len(lines(status_file)) > before_status:
                    break
                time.sleep(0.5)
            time.sleep(6)
            got = lines(status_file)
            shown = ANSI.sub("", screen[before_screen:].decode("utf-8", "replace"))
            turn = {"surface": "tui", "turn": number, "stub_state": label, "stub_http": code,
                    "stub_headers": headers(), "statusline_payloads": [scrub(picked(l)) for l in got[before_status:]],
                    "statusline_hits": sorted({h for l in got[before_status:] for h in hits(picked(l))}),
                    "screen_lines_with_limit_words": sorted({s.strip()[:300] for s in re.split(r"[\r\n]", shown)
                                                             if re.search(r"limit|usage|resets|%", s, re.I)})[:30],
                    "requests": stub.requests[before_req:]}
            record.append(turn)
            print(f"tui turn {number} ({label}): {len(got) - before_status} statusline payloads, "
                  f"hits {len(turn['statusline_hits'])}", flush=True)
        with open(os.path.join(out, "tui-screen.txt"), "w") as f:
            f.write(ANSI.sub("", screen.decode("utf-8", "replace")).replace(FAKE, "[fake-token]"))
    finally:
        try:
            os.write(master, b"\x03")
            time.sleep(0.5)
            os.write(master, b"\x03")
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, 9)
            proc.wait()
        os.close(master)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8810)
    parser.add_argument("--scratch", default=os.path.expanduser("~/Documents/pastor-v2-scratch/token-sharing/usage"))
    parser.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                      "results-usage-signal.jsonl"))
    parser.add_argument("--skip-tui", action="store_true")
    args = parser.parse_args()
    if not 8810 <= args.port <= 8814:
        raise SystemExit("use a port in 8810-8814")
    shutil.rmtree(args.scratch, ignore_errors=True)
    os.makedirs(args.scratch)
    out = os.path.join(args.scratch, "out")
    os.makedirs(out)
    stub = Stub(args.port)
    record: list = []
    try:
        headless(args.scratch, stub, out, record)
        if not args.skip_tui:
            tui(args.scratch, stub, out, record)
    finally:
        stub.shutdown()
        stub.server_close()
    record.append({"surface": "all-requests", "requests": stub.requests})
    text = "\n".join(json.dumps(scrub(r)) for r in record) + "\n"
    if FAKE in text:
        raise SystemExit("the fake token reached the results")
    with open(args.out, "w") as f:
        f.write(text)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
