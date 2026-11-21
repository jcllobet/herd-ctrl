import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryFile
from time import sleep

from .store import DEFAULT_LEASE_SECONDS, BoardError, required_text


COMMANDS = {"pi": ("--print",), "codex": ("exec", "-"), "claude": ("--print", "--output-format", "text")}
OUTCOMES = {"done": "result", "ask": "question", "fail": "reason"}
MAX_REPLY_BYTES = 128 * 1024


def prompt(task):
    """Encode the instruction and board history for a fresh native agent turn."""
    return ('Carry out this taskboard task in the current checkout. Read the notes for prior work '
            'and human answers. Your launcher handles the board. End with exactly one JSON object: '
            '{"done":"result with evidence"}, {"ask":"question for the human"}, or '
            '{"fail":"what prevented completion"}. Use ask if you need a decision. '
            'Return only the object as your final response, without Markdown.\n'
            + json.dumps({k: task[k] for k in ("id", "instruction", "needs", "notes")}, ensure_ascii=False))


def outcome(raw):
    """Validate the agent's final response before mapping it to a board operation."""
    try:
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict) and len(data) == 1:
            action, text = next(iter(data.items()))
            if action in OUTCOMES and isinstance(text, str) and text.strip():
                text.encode("utf-8")
                return action, text
    except (ValueError, RecursionError):
        pass
    return "fail", "Agent returned an invalid outcome. Expected one JSON object with done, ask, or fail."


def stop_process(process):
    """Stop the native turn and its subprocess group when the worker loses the lease or exits."""
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        pass
    process.wait()


def run_one(operation, agent, command, cwd):
    """Claim one task addressed to agent, run command in cwd, and return the settled task or None if idle."""
    assignment = operation("claim", worker=agent, addressed_only=True, lease=DEFAULT_LEASE_SECONDS, via="cli")
    if assignment is None:
        return None
    task = assignment["id"]
    attempt = {"task": task, "claim": assignment["claim"]}
    message = prompt(assignment)
    env = {key: value for key, value in os.environ.items() if not key.startswith("TASKBOARD_")}
    with TemporaryFile() as input_file, TemporaryFile() as output_file:
        input_file.write(message.encode())
        input_file.seek(0)
        try:
            process = subprocess.Popen(command, stdin=input_file, stdout=output_file, cwd=cwd, env=env,
                                       start_new_session=os.name == "posix")
        except OSError as exc:
            return operation("fail", **attempt, via="cli", reason=f"Could not start the agent: {exc}")
        try:
            while True:
                try:
                    code = process.wait(timeout=DEFAULT_LEASE_SECONDS / 3)
                    break
                except subprocess.TimeoutExpired:
                    operation("renew", **attempt, lease=DEFAULT_LEASE_SECONDS)
        finally:
            stop_process(process)
        if code:
            action, text = "fail", f"Agent exited with status {code}. See the worker's local diagnostics."
        else:
            output_file.seek(0)
            raw = output_file.read(MAX_REPLY_BYTES + 1)
            if len(raw) > MAX_REPLY_BYTES:
                action, text = "fail", "Agent response exceeded 128 KiB."
            else:
                action, text = outcome(raw)
    return operation(action, **attempt, via="cli", **{OUTCOMES[action]: text})


def work(operation, agent, runtime, cwd, once):
    """Poll for this worker's ready tasks, or handle at most one with once=True."""
    required_text(agent, "agent")
    path = Path(cwd).resolve()
    if not path.is_dir():
        raise BoardError("invalid_input", f"worker checkout does not exist: {path}")
    executable = shutil.which(runtime)
    if not executable:
        raise BoardError("invalid_input", f"install {runtime} on the worker machine")
    command = [executable, *COMMANDS[runtime]]
    while True:
        try:
            result = run_one(operation, agent, command, path)
            if once:
                return result
            if result is not None:
                print(f"Task #{result['id']}: {result['state']}", file=sys.stderr, flush=True)
                continue
        except BoardError as exc:
            if once or exc.code not in ("claim_lost", "remote_error", "database_error"):
                raise
            print(f"{exc.code}: {exc}", file=sys.stderr, flush=True)
        sleep(3)
