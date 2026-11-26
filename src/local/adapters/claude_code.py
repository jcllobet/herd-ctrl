import json
import math
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from typing import Iterator, List, Optional

from contract.platform import log_event, read_regular, reset_at
from local.adapters import (BUILT, END, LIMITED, PROMPT, START, STOP, TROUBLE, USAGE, Boundary, ForkFailed, Identity,
                            Signal, Turn, identify, inject, intent, wake)

HARNESS = "claude-code"
VERBS = {"identify": BUILT, "presence": BUILT, "intent": BUILT, "inject": BUILT, "wake": BUILT, "resume": BUILT,
         "fork_ask": BUILT, "board_verbs": BUILT, "takeover": BUILT}
EVENTS = {"SessionStart": START, "UserPromptSubmit": PROMPT, "Stop": STOP, "SessionEnd": END}
LIMITS = ("rate_limit", "billing_error")
PASSING = ("overloaded", "server_error")
USAGE_ERRORS = ("usage_limit_reached", "model_requires_usage_credits")
TRANSCRIPT_TAIL = 256 * 1024
RESUME_S = 2 * 60 * 60
FORK_TOOLS = "Read,Grep,Glob"
FORK_TURNS = 8
FORK_GRACE_S = 5
UNSAFE = re.compile(r"[^A-Za-z0-9/._-]+")
FORK_ENV = ("HOME", "USER", "LOGNAME", "PATH", "SHELL", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
            "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
            "NODE_EXTRA_CA_CERTS")
FORK_ENV_PREFIX = "ANTHROPIC_"
ALARM = "import os, signal, sys; signal.alarm(int(sys.argv[1])); os.execv(sys.argv[2], sys.argv[2:])"
BOARD_VERBS = {"spawn": "Agent -> board tasks create", "send": "SendMessage -> board reply",
               "wait": "Monitor -> board tail", "stop": "TaskStop -> board tasks cancel",
               "idle": "Stop hook -> the pastor.phase label"}


def _rejected(info: dict) -> Optional[int]:
    if info.get("status") != "rejected":
        return None
    return reset_at(info.get("resetsAt"), 1000) or 0


def _last_error(transcript: str) -> dict:
    lines = read_regular(transcript, TRANSCRIPT_TAIL, tail=True).decode("utf-8", "replace").splitlines()
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("isApiErrorMessage"):
            return entry
    return {}


def _used(windows: dict, fraction: str, reset: str, scale: float, source: str) -> Optional[Signal]:
    read = [(name, float(w[fraction]) / scale, reset_at(w.get(reset), 1000)) for name, w in windows.items()
            if isinstance(w, dict) and isinstance(w.get(fraction), (int, float)) and not isinstance(w[fraction], bool)]
    if not read:
        return None
    window, used, resets = max(read, key=lambda item: item[1])
    return Signal(USAGE, "usage_low", resets, source, utilization=min(1.0, max(0.0, used)), window=window)


def presence(payload: dict) -> Optional[Signal]:
    if payload.get("type") == "rate_limit_event":
        info = payload.get("rate_limit_info") or {}
        resets = _rejected(info)
        if resets is not None:
            return Signal(LIMITED, "usage_limit", resets or None, "rate_limit_event")
        windows = dict(info.get("unifiedWindows") or {})
        if info.get("rateLimitType"):
            windows.setdefault(info["rateLimitType"], {"utilization": info.get("utilization"),
                                                       "resetsAt": info.get("resetsAt")})
        return _used(windows, "utilization", "resetsAt", 1.0, "rate_limit_event")
    if isinstance(payload.get("rate_limits"), dict):
        return _used(payload["rate_limits"], "used_percentage", "resets_at", 100.0, "status_line")
    event = payload.get("hook_event_name")
    if event in EVENTS:
        return Signal(EVENTS[event])
    if event != "StopFailure":
        return None
    error = payload.get("error")
    if error in PASSING:
        return Signal(TROUBLE, detail=error)
    if error not in LIMITS:
        return None
    entry = _last_error(str(payload.get("transcript_path") or ""))
    resets = _rejected((entry.get("apiErrorParams") or {}).get("rate_limit_info") or {})
    usage = error == "billing_error" or entry.get("apiError") in USAGE_ERRORS or resets is not None
    log_event("pause.signal", error=error, usage=usage, resets_at_ms=resets or None)
    return Signal(LIMITED, "usage_limit" if usage else "rate_limit", resets or None, "stop_failure", error)


def binary() -> str:
    return os.environ.get("PASTOR_CLAUDE_BIN") or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")


def resume_argv(session_id: str) -> List[str]:
    return [binary(), "-p", "--resume", session_id, "--output-format", "stream-json", "--verbose",
            "--allowedTools", "mcp__pastor"]


def resume(identity: Identity, text: str) -> Turn:
    proc = subprocess.Popen(resume_argv(identity.session_id), cwd=identity.cwd, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    proc.stdin.write(text.encode())
    proc.stdin.close()
    return Turn(proc.pid, _events(proc, time.monotonic() + RESUME_S))


TAKEOVER_TOOLS = "Bash,Read,Edit,Write,Glob,Grep,mcp__pastor"
TAKEOVER_TURNS = 60


def takeover_argv(session_id: str, settings: str, mcp: str, again: bool) -> List[str]:
    model = os.environ.get("PASTOR_TAKEOVER_MODEL")
    sources = os.environ.get("PASTOR_TAKEOVER_SETTING_SOURCES")
    return [binary(), "-p", *(["--resume", session_id] if again else ["--session-id", session_id]),
            "--settings", settings, "--mcp-config", mcp, "--permission-mode", "acceptEdits",
            "--allowedTools", TAKEOVER_TOOLS, "--max-turns", str(TAKEOVER_TURNS), "--output-format", "stream-json",
            "--verbose", *(["--model", model] if model else []), *(["--setting-sources", sources] if sources else [])]


def takeover(identity: Identity, text: str, settings: str, mcp: str, again: bool = False) -> Turn:
    proc = subprocess.Popen(takeover_argv(identity.session_id, settings, mcp, again), cwd=identity.cwd,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    proc.stdin.write(text.encode())
    proc.stdin.close()
    return Turn(proc.pid, _events(proc, time.monotonic() + RESUME_S))


def _events(proc: subprocess.Popen, deadline: float) -> Iterator[dict]:
    try:
        for line in _lines(proc, deadline):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event
    finally:
        _end(proc)


def _end(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    proc.wait()
    for pipe in (proc.stdin, proc.stdout):
        if pipe:
            pipe.close()


def _lines(proc: subprocess.Popen, deadline: float) -> Iterator[bytes]:
    fd, pending = proc.stdout.fileno(), b""
    while time.monotonic() < deadline:
        if select.select([fd], [], [], 1.0)[0]:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            *lines, pending = (pending + chunk).split(b"\n")
            yield from lines
        elif proc.poll() is not None:
            break


def _config_dir() -> str:
    return os.path.realpath(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"))


def fork_settings(boundary: Boundary) -> str:
    deny = [f"Read(**/{name})" for name in boundary.names]
    for path in (*boundary.paths, _config_dir()):
        pattern = UNSAFE.sub("*", path)
        deny += [f"Read(/{pattern})", f"Read(/{pattern}/**)"]
    return json.dumps({"disableAllHooks": True, "permissions": {"deny": deny}})


def fork_argv(session_id: str, boundary: Boundary) -> List[str]:
    model = os.environ.get("PASTOR_FORK_MODEL")
    return [binary(), "-p", "--resume", session_id, "--fork-session", "--no-session-persistence",
            "--tools", FORK_TOOLS, "--permission-mode", "dontAsk", "--strict-mcp-config", "--setting-sources", "",
            "--settings", fork_settings(boundary), "--max-turns", str(FORK_TURNS), "--output-format", "json",
            *(["--model", model] if model else [])]


def fork_env() -> dict:
    return {name: value for name, value in os.environ.items() if name in FORK_ENV or name.startswith(FORK_ENV_PREFIX)}


def fork_ask(identity: Identity, prompt: str, timeout_s: float, boundary: Boundary) -> str:
    limit = math.ceil(timeout_s)
    argv = [sys.executable, "-I", "-S", "-c", ALARM, str(limit), *fork_argv(identity.session_id, boundary)]
    proc = subprocess.Popen(argv, cwd=boundary.root, env=fork_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, start_new_session=True)
    try:
        out, _ = proc.communicate(prompt, timeout=limit + FORK_GRACE_S)
    except subprocess.TimeoutExpired:
        out = None
    finally:
        _end(proc)
    if out is None or proc.returncode == -signal.SIGALRM:
        raise ForkFailed(f"the fork ran past its {limit} s limit")
    try:
        result = json.loads(out)
    except ValueError:
        result = None
    if not isinstance(result, dict):
        raise ForkFailed(f"the fork exited {proc.returncode} without an answer")
    answer = result.get("result") if isinstance(result.get("result"), str) else ""
    if proc.returncode != 0 or result.get("is_error") or not answer.strip():
        raise ForkFailed(f"the fork ended without an answer: {answer.strip()[:200] or result.get('subtype')}")
    return answer.strip()


def board_verbs() -> dict:
    return dict(BOARD_VERBS)
