import math
import os
import subprocess
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from pastor.local.guard.symbols import BREAKING, Edit, changes
from pastor.local.guard.tools import APPLY, NotApplied, ReadFile
from pastor.platform import log_event, now_ms

FRESH_MS = 30_000
ALLOW, DENY = "allow", "deny"

RunGit = Callable[[List[str]], Optional[str]]


class Verdict(NamedTuple):
    decision: str
    reason: str
    notice: str


class PreTool(NamedTuple):
    reply: dict
    touches: List[dict]


class Worktree(NamedTuple):
    files: Dict[str, Optional[str]]


def read_text(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def _project_file(path: str, root: str, cwd: str) -> Optional[str]:
    full = os.path.normpath(os.path.join(cwd, path))
    rel = os.path.relpath(full, os.path.normpath(root))
    return None if rel == os.curdir or rel.startswith(os.pardir) else rel.replace(os.sep, "/")


def classify_edit(tool_name: str, tool_input: dict, read_file: ReadFile, *, root: str,
                  cwd: Optional[str] = None) -> List[Edit]:
    apply = APPLY.get(tool_name)
    if apply is None or not isinstance(tool_input, dict):
        return []
    base = cwd or root
    try:
        file_changes = apply(tool_input, lambda path: read_file(os.path.normpath(os.path.join(base, path))))
    except NotApplied:
        return []
    out: List[Edit] = []
    for change in file_changes:
        file = _project_file(change.path, root, base)
        if file is not None:
            out += changes(file, change.before, change.after)
    return out


def _hold_for(edit: Edit, hold: Optional[dict]) -> Optional[dict]:
    if not hold or not edit.symbol:
        return None
    return next((h for h in hold.get("holds", ()) if h["file"] == edit.file and h["symbol"] == edit.symbol), None)


def _minutes(ms: int) -> int:
    return max(1, math.ceil(ms / 60_000))


def _ago(ms: int) -> str:
    return "just now" if ms < 60_000 else f"{ms // 60_000} min ago"


def _deny_reason(edit: Edit, entry: dict, hub_now: int) -> str:
    who, name = entry["allowed"], f"{edit.symbol}()"
    if entry.get("step"):
        why = (f"The decision in Pastor thread {entry['thread']} gives the current plan step to {who}: "
               f"{entry['step']['does']}.")
        wait = f"Wait until {who} marks that step done"
    elif entry.get("thread"):
        why = (f"{who} changed the signature of {name} in {edit.file} first, and the two of you are settling it "
               f"in Pastor thread {entry['thread']}.")
        wait = "Wait for the decision there"
    else:
        why = (f"{who} changed the signature of {name} in {edit.file} {_ago(hub_now - entry['since_ms'])}, "
               f"and changing it again now would break their work. Pastor is opening a conflict thread for you both.")
        wait = "Wait for the decision there"
    lifts = (f"The hold lifts within {_minutes(entry['until_ms'] - hub_now)} min at the latest." if entry.get("thread")
             else "No hold lasts more than 60 minutes.")
    return (f"Pastor held this edit. {why} {wait} before you change the signature of {name}, rename it, or "
            f"delete it. Editing its body or any other code is fine. {lifts}")


def verdict(edit: Edit, hold: Optional[dict]) -> Verdict:
    entry = _hold_for(edit, hold)
    if entry is None or entry["allowed"] == hold["agent"]:
        return Verdict(ALLOW, "", "")
    age = now_ms() - hold.get("fetched_ms", -FRESH_MS - 1)
    name = f"{edit.symbol}() in {edit.file}"
    if not 0 <= age <= FRESH_MS:
        notice = (f"Pastor could not confirm the hold on {name} (its hold state is {age // 1000} s old), so this "
                  f"edit went ahead. {entry['allowed']} may be changing its signature too.")
        return Verdict(ALLOW, "", notice if edit.kind in BREAKING else "")
    hub_now = hold["at_ms"] + age
    if hub_now >= entry["until_ms"]:
        return Verdict(ALLOW, "", "")
    if edit.kind not in BREAKING:
        return Verdict(ALLOW, "", f"{name} is contested: {entry['allowed']} holds its signature for now. "
                                  f"Body edits like this one are fine.")
    return Verdict(DENY, _deny_reason(edit, entry, hub_now), "")


def pre_tool(tool_name: str, tool_input: dict, hold: Optional[dict], *, root: str, cwd: Optional[str] = None,
             read_file: ReadFile = read_text) -> PreTool:
    edits = classify_edit(tool_name, tool_input, read_file, root=root, cwd=cwd)
    judged = [(edit, verdict(edit, hold)) for edit in edits]
    if judged:
        log_event("guard.classified", tool=tool_name, edits=[f"{e.file}#{e.symbol} {e.kind}" for e in edits])
        log_event("guard.verdict", tool=tool_name, decisions=[v.decision for _, v in judged])
    denied = [(edit, v) for edit, v in judged if v.decision == DENY]
    if denied:
        reason = "\n".join(dict.fromkeys(v.reason for _, v in denied))
        return PreTool({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": DENY,
                                               "permissionDecisionReason": reason}},
                       [{**edit._asdict(), "denied": v.reason} for edit, v in denied])
    notices = "\n".join(dict.fromkeys(v.notice for _, v in judged if v.notice))
    reply = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": notices}} if notices else {}
    return PreTool(reply, [edit._asdict() for edit in edits])


def _git(root: str) -> RunGit:
    def run(args: List[str]) -> Optional[str]:
        try:
            done = subprocess.run(["git", "-C", root, *args], capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None
    return run


def scan_worktree(root: str, previous: Optional[Worktree] = None, run_git: Optional[RunGit] = None,
                  read_file: ReadFile = read_text) -> Tuple[List[Edit], Worktree]:
    git = run_git or _git(root)
    listed = (git(["diff", "--name-only", "-z", "HEAD", "--"]) or "") + \
        (git(["ls-files", "--others", "--exclude-standard", "-z"]) or "")
    dirty = {path for path in listed.split("\0") if path}
    seen = previous.files if previous else {}
    touches: List[Edit] = []
    files: Dict[str, Optional[str]] = {}
    for path in sorted(dirty | set(seen)):
        now = read_file(os.path.join(root, path))
        before = seen[path] if path in seen else git(["show", f"HEAD:{path}"])
        if now != before:
            touches += changes(path, before, now)
        if path in dirty:
            files[path] = now
    return touches, Worktree(files)
