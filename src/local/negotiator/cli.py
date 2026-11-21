import glob
import json
import os
import shutil
import subprocess
import tempfile
import threading
from functools import lru_cache
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from contract.platform import log_event, now_ms

CALLS_PER_HOUR = 60
HOUR_MS = 3_600_000
TIMEOUT_S = 60.0
CODEX_MODEL = "gpt-5.6-luna"
CLAUDE_OPTIONAL = ("--safe-mode", "--no-session-persistence", "--json-schema")
INSTALLED = {
    "claude": ("~/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude",
               "~/Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude"),
    "codex": ("/opt/homebrew/bin/codex", "/usr/local/bin/codex"),
}
_budget_lock = threading.Lock()


class Runner(NamedTuple):
    argv: Callable[[str, dict], List[str]]
    answer: Callable[[str, str], Optional[str]]


def _find(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    for pattern in INSTALLED[name]:
        matches = [path for path in glob.glob(os.path.expanduser(pattern)) if os.access(path, os.X_OK)]
        if matches:
            return max(matches, key=os.path.getmtime)
    return None


@lru_cache(maxsize=8)
def _claude_supports(executable: str) -> Tuple[str, ...]:
    try:
        text = subprocess.run([executable, "--help"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(flag for flag in CLAUDE_OPTIONAL if flag in text)


def _claude_argv(cwd: str, schema: dict) -> List[str]:
    executable = _find("claude") or "claude"
    known = _claude_supports(executable)
    shaped = ["--json-schema", json.dumps(schema)] if "--json-schema" in known else []
    return [executable, "-p", "--model", "haiku", "--output-format", "json", "--tools", "",
            "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}',
            *[flag for flag in known if flag != "--json-schema"], *shaped]


def _claude_answer(stdout: str, cwd: str) -> Optional[str]:
    try:
        result = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(result, dict) or result.get("is_error") or not isinstance(result.get("result"), str):
        return None
    return result["result"]


def _codex_argv(cwd: str, schema: dict) -> List[str]:
    with open(os.path.join(cwd, "schema.json"), "w", encoding="utf-8") as file:
        json.dump(schema, file)
    return [_find("codex") or "codex", "exec", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--disable", "hooks",
            "-s", "read-only", "-m", CODEX_MODEL, "-c", "model_reasoning_effort=low", "-C", cwd,
            "--output-schema", os.path.join(cwd, "schema.json"), "-o", os.path.join(cwd, "answer.txt"), "-"]


def _codex_answer(stdout: str, cwd: str) -> Optional[str]:
    try:
        with open(os.path.join(cwd, "answer.txt"), encoding="utf-8") as file:
            return file.read()
    except OSError:
        return None


RUNNERS: Dict[str, Runner] = {"claude": Runner(_claude_argv, _claude_answer),
                              "codex": Runner(_codex_argv, _codex_answer)}


def _choice() -> str:
    named = os.environ.get("PASTOR_NEGOTIATOR", "").strip().lower()
    if named:
        return named
    return next((name for name in RUNNERS if _find(name)), "off")


def _spend(home: str, owner: str) -> bool:
    path = os.path.join(home, "negotiator", f"calls-{owner}.json")
    with _budget_lock:
        try:
            with open(path, encoding="utf-8") as file:
                calls = [int(at) for at in json.load(file)]
        except (OSError, ValueError, TypeError):
            calls = []
        now = now_ms()
        calls = [at for at in calls if now - at < HOUR_MS]
        if len(calls) >= CALLS_PER_HOUR:
            return False
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        temporary = f"{path}.{os.getpid()}.tmp"
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(calls + [now], file)
        os.replace(temporary, path)
        return True


def ask(prompt: str, *, schema: dict, owner: str, home: str) -> Optional[str]:
    name = _choice()
    runner = RUNNERS.get(name)
    if runner is None:
        return None
    if not _spend(home, owner):
        log_event("negotiator.budget_spent", owner=owner, per_hour=CALLS_PER_HOUR)
        return None
    env = {key: value for key, value in os.environ.items() if not key.startswith("PASTOR_")}
    timeout = float(os.environ.get("PASTOR_NEGOTIATOR_TIMEOUT_S") or TIMEOUT_S)
    with tempfile.TemporaryDirectory(prefix="pastor-negotiator-") as cwd:
        try:
            done = subprocess.run(runner.argv(cwd, schema), input=prompt, capture_output=True, text=True, cwd=cwd, env=env,
                                  timeout=timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            log_event("negotiator.cli_failed", cli=name, error=type(exc).__name__)
            return None
        if done.returncode != 0:
            log_event("negotiator.cli_failed", cli=name, exit=done.returncode)
            return None
        return runner.answer(done.stdout, cwd)
