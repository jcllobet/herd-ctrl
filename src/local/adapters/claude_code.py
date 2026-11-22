import json
import os
import shutil
import signal
import subprocess
from typing import Iterator, List, Optional

from contract.platform import log_event
from local.adapters import BUILT, END, LIMITED, PROMPT, START, STOP, TROUBLE, ForkFailed, Identity, Signal

HARNESS = "claude-code"
VERBS = {"identify": BUILT, "presence": BUILT, "intent": "phase 5", "inject": BUILT, "wake": BUILT, "resume": BUILT,
         "fork_ask": BUILT, "board_verbs": BUILT}
EVENTS = {"SessionStart": START, "UserPromptSubmit": PROMPT, "Stop": STOP, "SessionEnd": END}
LIMITS = ("rate_limit", "billing_error")
PASSING = ("overloaded", "server_error")
USAGE_ERRORS = ("usage_limit_reached", "model_requires_usage_credits")
TRANSCRIPT_TAIL = 256 * 1024
FORK_TOOLS = "Read,Grep,Glob"
NEVER_READ = (".env*", "*.pem", "*.key", "id_*", "credentials*")
FORK_TURNS = 8
FORK_SETTINGS = json.dumps({"disableAllHooks": True})
BOARD_VERBS = {"spawn": "Agent -> board tasks create", "send": "SendMessage -> board reply",
               "wait": "Monitor -> board tail", "stop": "TaskStop -> board tasks cancel",
               "idle": "Stop hook -> the pastor.phase label"}


def identify(payload: dict) -> Identity:
    return Identity(str(payload.get("session_id") or ""), str(payload.get("cwd") or ""),
                    str(payload.get("transcript_path") or ""))


def _rejected(info: dict) -> Optional[int]:
    if info.get("status") != "rejected":
        return None
    resets = info.get("resetsAt")
    return int(resets * 1000) if isinstance(resets, (int, float)) else 0


def _last_error(transcript: str) -> dict:
    try:
        with open(transcript, "rb") as file:
            file.seek(max(0, os.path.getsize(transcript) - TRANSCRIPT_TAIL))
            lines = file.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return {}
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("isApiErrorMessage"):
            return entry
    return {}


def presence(payload: dict) -> Optional[Signal]:
    if payload.get("type") == "rate_limit_event":
        resets = _rejected(payload.get("rate_limit_info") or {})
        return None if resets is None else Signal(LIMITED, "usage_limit", resets or None, "rate_limit_event")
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


def inject(text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}


def wake(text: str) -> str:
    return text


def binary() -> str:
    return os.environ.get("PASTOR_CLAUDE_BIN") or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")


def resume_argv(session_id: str) -> List[str]:
    return [binary(), "-p", "--resume", session_id, "--output-format", "stream-json", "--verbose",
            "--allowedTools", "mcp__pastor"]


def resume(identity: Identity, text: str) -> subprocess.Popen:
    proc = subprocess.Popen(resume_argv(identity.session_id), cwd=identity.cwd, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
    proc.stdin.write(text)
    proc.stdin.close()
    return proc


def stream(proc: subprocess.Popen) -> Iterator[dict]:
    for line in proc.stdout:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def intent(*_args, **_kwargs):
    raise NotImplementedError("intent lands in phase 5; the edit guard in local/guard answers PreToolUse until then")


def fork_argv(session_id: str) -> List[str]:
    model = os.environ.get("PASTOR_FORK_MODEL")
    return [binary(), "-p", "--resume", session_id, "--fork-session", "--no-session-persistence",
            "--tools", FORK_TOOLS, "--disallowedTools", *[f"Read(**/{name})" for name in NEVER_READ],
            "--permission-mode", "dontAsk", "--strict-mcp-config", "--setting-sources", "",
            "--settings", FORK_SETTINGS, "--max-turns", str(FORK_TURNS), "--output-format", "json",
            *(["--model", model] if model else [])]


def fork_ask(identity: Identity, prompt: str, timeout_s: float) -> str:
    proc = subprocess.Popen(fork_argv(identity.session_id), cwd=identity.cwd, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
    try:
        out, _ = proc.communicate(prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise ForkFailed(f"the fork ran past its {timeout_s:g} s limit") from None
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
