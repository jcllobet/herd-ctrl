import os
import queue
import threading
from typing import Dict, List, Optional, Tuple

from contract import parse, regions
from local import adapters, guard, negotiator
from local.daemon.hub import Hub, HubUnreachable, Refused
from local.daemon.model import Session, redact
from local.daemon.snapshot import toplevel
from local.daemon.state import OPEN_PHASES, State
from contract.platform import PastorError, log_event, new_id


def project_root(cwd: str) -> str:
    top = toplevel(cwd) if os.path.isdir(cwd) else None
    if not top:
        return cwd
    inside = os.path.relpath(os.path.realpath(cwd), top)
    depth = 0 if inside == os.curdir else len(inside.split(os.sep))
    return os.path.normpath(os.path.join(cwd, *[os.pardir] * depth))


def denied(reply: dict) -> bool:
    return reply.get("hookSpecificOutput", {}).get("permissionDecision") == adapters.DENY


HOOK_S = 0.9
PULL = ("Pastor: origin/main has a change to {files} that this checkout does not have yet (commit {commit}). The part "
        "you are editing is yours now, so nobody else will change it: pull first with git pull --rebase --autostash, "
        "then make this edit again.")
LOST = ("Pastor: {why}, so this session no longer controls it, and this part of the file is that task's work. Your "
        "edits since its last snapshot were posted to the task as late work. Edit something else, or claim or resume "
        "a task.")
PAUSED = ("Pastor: {why}. Pastor takes the task back for this session if this session paused it; otherwise claim "
          "or resume a task with pastor_task before you edit again.")
PUSH_S = 10.0
PUSH_COMMITS = 200
PUSH_FILES = 50
PUSH_HELD = ("Pastor refused this push: {wanted} is {how} task {task} \"{note}\" ({agent}) until its change is on "
             "origin/main. Take that change out of your commits, or wait for it to land and rebase, then push again.")
PUSH_MOVED = "Pastor refused this push: {moved}, and {wanted} is that task's work. Its new controller carries it on."
TOO_MANY = ("Pastor refused this push: it carries more than {limit} commits, more than Pastor checks. Push them to "
            "main in smaller pieces.")
UNCHECKED = "Pastor refused this push: the hub refused to check it ({why})."
HELD = ("Pastor: {wanted} is {how} task {task} \"{note}\" ({agent}) until its change is on origin/main. Edit another "
        "part of the file, or wait and try again later.")


def _parts(edits: List[dict]) -> List[List[dict]]:
    return [edits[at:at + PUSH_FILES] for at in range(0, len(edits), PUSH_FILES)]


def _how(blocked: dict) -> str:
    return "parked on" if blocked["holder"].get("state") == "parked" else "held by"


class Guard:
    def __init__(self, d):
        self.d = d
        self._roots: Dict[str, str] = {}

    def root(self, cwd: str) -> str:
        if cwd not in self._roots:
            self._roots[cwd] = project_root(cwd)
        return self._roots[cwd]

    def pre_tool(self, s: Session, tool_name: str, tool_input: dict) -> dict:
        if not s.cwd or not guard.is_edit(tool_name):
            return {}
        root = self.root(s.cwd)
        try:
            found = guard.edit_regions(tool_name, tool_input, root=root, cwd=s.cwd)
        except Exception as exc:
            log_event("intent.unchecked", agent=s.agent, tool=tool_name, error=repr(exc))
            return {}
        edits = [{"file": file, "regions": wanted} for file, wanted in found.wanted.items()]
        if not edits and not found.unmatched:
            return {}
        claims = self.d.work.held(s) or self.d.work.paused(s)
        try:
            if found.unmatched:
                reason = self._check(s, [{"file": found.unmatched, "regions": [regions.WHOLE_FILE]}], claims)
            elif claims:
                reason = self._ask(s, root, *claims[0], edits)
            else:
                reason = self._check(s, edits, [])
        except HubUnreachable:
            log_event("intent.unchecked", agent=s.agent, files=sorted(found.wanted))
            return {}
        log_event("intent.reply", agent=s.agent, files=sorted(found.wanted), denied=bool(reason))
        return adapters.verb(s.harness or "", "intent")(reason)

    def _call(self, s: Session, path: str, body: dict, timeout: float = HOOK_S) -> Tuple[int, dict]:
        try:
            status, answer = self.d.hub.call_as(s, path, body, timeout=timeout)
        except Refused as refused:
            status, answer = refused.status, refused.payload
        return status, answer if isinstance(answer, dict) else {}

    def _ask(self, s: Session, root: str, task: str, held: dict, edits: List[dict]) -> Optional[str]:
        log_event("intent.request", agent=s.agent, task=task, files=[edit["file"] for edit in edits])
        landed: Dict[str, List[str]] = {}
        for part in _parts(edits):
            status, body = self._call(s, "/v1/intents/request", {"task": task, "claim": held["claim"], "edits": part})
            if status == 409 and body.get("error") in ("task_moved", "claim_lost"):
                self.d.work.submit(self.d.work.lost, s, task, held)
                if body["error"] == "task_moved":
                    return LOST.format(why=body.get("message", f"task {task} moved"))
                return PAUSED.format(why=body.get("message", f"task {task} is paused"))
            if status >= 500:
                log_event("intent.unchecked", agent=s.agent, task=task, status=status)
                return None
            if status != 200:
                return f"Pastor refused this edit: {body.get('message', status)}"
            if not body["granted"]:
                return body["reason"]
            landed.update(body.get("landed") or {})
        head = (guard.git(root, "rev-parse", "HEAD") or "").strip()
        bases = held.setdefault("bases", {})
        for edit in edits:
            for region in edit["regions"]:
                bases.setdefault(regions.label(edit["file"], region), head)
        self.d.state.keep_claim(s, task, held)
        files = [edit["file"] for edit in edits]
        commit = guard.behind(root, files, landed)
        return PULL.format(files=", ".join(files), commit=commit[:12]) if commit else None

    def _check(self, s: Session, edits: List[dict], claims: list) -> Optional[str]:
        body = {"tasks": [{"task": task, "claim": held["claim"]} for task, held in claims],
                "former": self.d.work.former(s)}
        blocked: List[dict] = []
        for part in _parts(edits):
            status, answer = self._call(s, "/v1/intents/check", {**body, "edits": part})
            if status >= 500:
                log_event("intent.unchecked", agent=s.agent, status=status)
                return None
            if status != 200:
                return f"Pastor refused this edit: {answer.get('message', status)}"
            blocked += answer["blocked"]
        moved = [b for b in blocked if b.get("moved")]
        if moved:
            return LOST.format(why=moved[0]["moved"])
        if not blocked:
            return None
        first = blocked[0]
        return HELD.format(wanted=regions.label(first["file"], first["region"]), how=_how(first), **first["holder"])

    def pre_push(self, root: str, remote: str, updates: List[dict]) -> dict:
        root = os.path.realpath(root)
        target = (guard.git(root, "symbolic-ref", "-q", f"refs/remotes/{remote}/HEAD") or "").strip()
        target = "refs/heads/" + target.rsplit("/", 1)[1] if target else "refs/heads/main"
        wanted: Dict[str, set] = {}
        for update in updates:
            if update.get("remote_ref") != target or not update.get("local_sha", "").strip("0"):
                continue
            known = update.get("remote_sha", "").strip("0")
            span = [update["local_sha"], f"^{update['remote_sha']}"] if known else \
                [update["local_sha"], "--not", f"--remotes={remote}"]
            commits = (guard.git(root, "rev-list", f"--max-count={PUSH_COMMITS + 1}", *span) or "").split()
            if len(commits) > PUSH_COMMITS:
                return {"refused": [TOO_MANY.format(limit=PUSH_COMMITS)]}
            for commit in commits:
                listed = guard.git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "-m",
                                   "--first-parent", "-z", commit)
                for file in filter(None, (listed or "").split("\0")):
                    wanted.setdefault(file, set()).update(guard.changed_in(root, commit, file))
        sessions = [s for s in list(self.d.state.sessions.values())
                    if s.harness and s.cwd and os.path.realpath(self.root(s.cwd)) == root]
        if not wanted or not sessions:
            return {}
        edits = [{"file": file, "regions": sorted(found)} for file, found in sorted(wanted.items()) if found]
        refused = self._refusals(sessions, edits)
        log_event("main.push_checked", root=root, files=len(edits), refused=len(refused))
        return {"refused": refused}

    def _refusals(self, sessions: List[Session], edits: List[dict]) -> List[str]:
        others: Optional[Dict[Tuple[str, str, str], dict]] = None
        moved: List[dict] = []
        for s in sessions:
            claims = [{"task": task, "claim": held["claim"]} for task, held in self.d.work.held(s)]
            former = self.d.work.former(s) + [task for task, _ in self.d.work.paused(s)]
            blocked: List[dict] = []
            try:
                for part in _parts(edits):
                    status, body = self._call(s, "/v1/intents/check", {"edits": part, "tasks": claims,
                                                                       "former": former}, PUSH_S)
                    if status >= 500:
                        raise HubUnreachable(f"intent check answered {status}")
                    if status != 200:
                        return [UNCHECKED.format(why=body.get("message", status))]
                    blocked += body["blocked"]
            except HubUnreachable as exc:
                log_event("intent.push_unchecked", agent=s.agent, error=str(exc))
                continue
            moved += [b for b in blocked if b.get("moved")]
            mine = {(b["file"], b["region"], b["holder"]["task"]): b for b in blocked if not b.get("moved")}
            others = mine if others is None else {key: b for key, b in others.items() if key in mine}
        lines = [PUSH_MOVED.format(moved=b["moved"], wanted=regions.label(b["file"], b["region"])) for b in moved]
        lines += [PUSH_HELD.format(wanted=regions.label(b["file"], b["region"]), how=_how(b), **b["holder"])
                  for b in (others or {}).values()]
        return list(dict.fromkeys(lines))


class Negotiator:
    TRIGGERS = ("decision.opened", "decision.act")

    def __init__(self, hub: Hub, state: State):
        self.hub, self.state = hub, state
        self.built = True
        self._events: "queue.Queue[dict]" = queue.Queue()

    def consider(self, event: dict) -> None:
        if self.built and event.get("type") in self.TRIGGERS:
            self._events.put(event)

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                event = self._events.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                for s in self._parties(event):
                    if self.built:
                        self._act(s, event)
            except Exception as exc:
                log_event("daemon.negotiator", error=repr(exc))

    def _parties(self, event: dict) -> List[Session]:
        decision = event.get("data") or {}
        if str(decision.get("phase", "")).split(".")[0] not in OPEN_PHASES:
            return []
        thread = decision.get("thread") or event.get("thread")
        with self.state.lock:
            parties = set(decision.get("standing") or [])
            parties |= {a for a, role in self.state.threads.get(thread, {}).items() if role == "party"}
        own_turn = event.get("type") == "decision.act"
        return [s for s in self.state.live() if s.agent in parties and (own_turn or s.agent != event.get("actor"))]

    def _show(self, s: Session, thread: Optional[str]) -> Optional[dict]:
        if not thread:
            return None
        try:
            status, body = self.hub.call_as(s, "/v1/threads/show", {"thread": thread})
        except (HubUnreachable, Refused) as exc:
            log_event("daemon.negotiator", thread=thread, error=repr(exc))
            return None
        if status != 200 or not isinstance(body, dict):
            log_event("daemon.negotiator", thread=thread, status=status)
            return None
        return body

    def _act(self, s: Session, event: dict) -> None:
        decision = event.get("data") or {}
        context = {"agent": s.agent, "owner": s.owner, "space": s.space, "cwd": s.cwd,
                   "transcript_path": s.transcript, "event": event}
        shown = self._show(s, decision.get("thread") or event.get("thread"))
        if shown is not None:
            context["thread"] = shown
        try:
            envelope = negotiator.next_act(decision, context)
        except NotImplementedError:
            self.built = False
            log_event("daemon.negotiator", state="not built")
            return
        except Exception as exc:
            log_event("daemon.negotiator", error=repr(exc))
            return
        if not envelope:
            return
        envelope = {**envelope, "id": envelope.get("id") or new_id(), "from": s.agent,
                    "text": redact(envelope.get("text", ""))}
        if "data" in envelope:
            envelope["data"] = redact(envelope["data"])
        try:
            parse("envelope@1", envelope)
        except PastorError as exc:
            log_event("daemon.negotiator", error=exc.message)
            return
        try:
            status, body = self.hub.call_as(s, "/v1/decide", envelope)
        except HubUnreachable:
            self.hub.later(s, "/v1/decide", envelope, keep=True)
            return
        except Refused as refused:
            status, body = refused.status, refused.payload
        if status >= 300:
            log_event("daemon.negotiator", status=status, error=body.get("error") if isinstance(body, dict) else None)
