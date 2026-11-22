import os
import queue
import subprocess
import threading
from typing import Any, Callable, Optional, Tuple

from local.daemon import snapshot
from local.daemon.hub import HubUnreachable, Refused
from local.daemon.model import Session
from contract.platform import PastorError, log_event, now_ms

TICK_S = 2.0
SNAPSHOT_MS = 30 * 1000
TROUBLE_MS = 10 * 60 * 1000
RETRY_MS = 60 * 1000
EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
STOPPED = ("paused", "offered")
KINDS = {"checkin": "checkin", "complete": "completed", "pause": "paused"}
CHECK_IN = ("You ended your turn while you hold task {task}, without checking in. Check in now with "
            "pastor_task(action=\"checkin\", task=\"{task}\", text=\"<what you did and what is next>\"), or complete "
            "it. If you stop again without checking in, Pastor pauses the task with your saved work.")
RETRY = ("Your last turn on task {task} ended on a passing API error ({error}). Carry on where you stopped; "
         "Pastor pauses the task if this lasts 10 minutes.")
RESUMED = ("Your usage is back, and task {task} is yours again with a new claim. Read its records with "
           "pastor_task(action=\"records\", task=\"{task}\") and carry on where you stopped.")


def head(root: str) -> Optional[str]:
    done = subprocess.run(["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=root, capture_output=True, text=True)
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


class Work:
    def __init__(self, d):
        self.d = d
        self.jobs: "queue.Queue[Tuple[Callable[..., Any], tuple]]" = queue.Queue()

    def submit(self, job: Callable[..., Any], *args) -> None:
        self.jobs.put((job, args))

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                job, args = self.jobs.get(timeout=TICK_S)
            except queue.Empty:
                job, args = self.duties, ()
            try:
                job(*args)
            except Exception as exc:
                log_event("daemon.work_failed", job=getattr(job, "__name__", "job"), error=repr(exc))

    def _call(self, s: Session, path: str, body: Optional[dict]) -> Tuple[int, Any]:
        try:
            return self.d.hub.call_as(s, path, body) if body is not None else self.d.hub.get_as(s, path)
        except Refused as refused:
            return refused.status, refused.payload

    def held(self, s: Session):
        return [(task, held) for task, held in list(s.claims.items()) if not held.get("paused")]

    def claimed(self, s: Session, task: str, body: dict) -> None:
        now = now_ms()
        root = self.d.guard.root(s.cwd) if s.cwd else ""
        held = dict(s.claims.get(task) or {})
        held.update({"claim": body["claim"], "epoch": body.get("epoch", 0), "root": root, "paused": None,
                     "claimed_ms": now, "renew_ms": now + max(1, (body.get("lease_until_ms") or now) - now) // 3,
                     "slice_ms": max(1000, (body.get("slice_ends_ms") or now + 900_000) - now),
                     "checked": False, "asked": False})
        held.setdefault("since", head(root) if root else None)
        held.setdefault("files", [])
        held.setdefault("edited_ms", 0)
        held.setdefault("snap", None)
        self.d.state.keep_claim(s, task, held)
        log_event("daemon.task_held", agent=s.agent, task=task)

    def edited(self, s: Session, tool: str, tool_input: dict) -> None:
        name = tool_input.get(EDIT_TOOLS.get(tool, ""))
        if not isinstance(name, str) or not name:
            return
        for task, held in self.held(s):
            path = os.path.relpath(os.path.realpath(os.path.join(s.cwd, name)), os.path.realpath(held["root"]))
            if path.startswith(os.pardir):
                continue
            if path not in held["files"]:
                held["files"].append(path)
            held["edited_ms"] = now_ms()
            self.d.state.keep_claim(s, task, held)

    def snapshot(self, s: Session, task: str, held: dict, push: bool = True) -> Tuple[snapshot.Saved, Optional[str]]:
        saved = snapshot.save(held["root"], task, held["files"], since=held.get("since"), keep=push)
        landed = snapshot.push(held["root"], saved) if push and saved.commit else None
        if push:
            held["snap"] = {"taken_at_ms": saved.taken_at_ms, "commit": saved.commit, "landed": landed}
            self.d.state.keep_claim(s, task, held)
            log_event("record.snapshot", agent=s.agent, task=task, commit=saved.commit, landed=landed,
                      files=len(saved.files), withheld=len(saved.withheld))
        return saved, landed

    def record(self, s: Session, task: str, held: dict, kind: str, note: str, reason: Optional[str] = None,
               resets_at_ms: Optional[int] = None) -> dict:
        status, view = self._call(s, f"/v1/tasks/{task}", None)
        if status != 200:
            raise PastorError("not_found", f"task {task} cannot be read now ({status})", "Try again shortly.")
        saved, landed = self.snapshot(s, task, held, push=kind != "late_work")
        return snapshot.work_record(saved, task=task, repo=view["space"], seq=view["record_seq"] + 1, kind=kind,
                                    agent=s.agent, harness=s.harness, note=note, landed=landed, reason=reason,
                                    resets_at_ms=resets_at_ms)

    def pause(self, s: Session, task: str, reason: str, resets_at_ms: Optional[int] = None) -> None:
        held = s.claims.get(task)
        if not held or held.get("paused"):
            return
        note = f"Paused by the daemon: {reason}."
        log_event("pause.snapshot", agent=s.agent, task=task, files=len(held["files"]))
        try:
            record = self.record(s, task, held, "paused", note, reason, resets_at_ms)
            status, body = self._call(s, f"/v1/tasks/{task}/records", {"claim": held["claim"], "record": record})
        except HubUnreachable:
            log_event("daemon.pause_unsent", agent=s.agent, task=task, reason=reason)
            return
        if status == 200:
            held["paused"] = reason
            self.d.state.keep_claim(s, task, held)
            log_event("pause.record", agent=s.agent, task=task, reason=reason, resets_at_ms=resets_at_ms)
        elif isinstance(body, dict) and body.get("error") == "claim_lost":
            self.lost(s, task, held)
        else:
            log_event("daemon.pause_refused", agent=s.agent, task=task, status=status,
                      error=body.get("error") if isinstance(body, dict) else None)

    def resumed(self, s: Session, task: str) -> bool:
        log_event("resume.check", agent=s.agent, task=task)
        status, body = self._call(s, f"/v1/tasks/{task}/resume", {})
        if status == 200 and isinstance(body, dict) and body.get("claim"):
            self.claimed(s, task, body)
            return True
        log_event("daemon.resume_refused", agent=s.agent, task=task, status=status)
        return False

    def lost(self, s: Session, task: str, held: dict) -> None:
        status, view = self._call(s, f"/v1/tasks/{task}", None)
        if status == 200 and view["state"] in STOPPED and (view.get("paused") or {}).get("by") == s.agent \
                and self.d.state.alive(s) and self.resumed(s, task):
            return
        taken = (held.get("snap") or {}).get("taken_at_ms") or held.get("claimed_ms", 0)
        late = snapshot.edited_after(held["root"], held["files"], taken) if held.get("root") else []
        if late and status == 200:
            try:
                record = self.record(s, task, {**held, "files": late}, "late_work",
                                     f"Late work: {len(late)} files edited after the last snapshot, never pushed.")
                answer = self._call(s, f"/v1/tasks/{task}/records", {"claim": held["claim"], "record": record})
                log_event("record.late_work", agent=s.agent, task=task, status=answer[0], files=late)
            except (HubUnreachable, PastorError) as exc:
                log_event("daemon.late_work_failed", agent=s.agent, task=task, error=repr(exc))
        self.d.state.keep_claim(s, task, None)
        log_event("daemon.claim_lost", agent=s.agent, task=task, state=view.get("state") if status == 200 else None)

    def renew(self, s: Session, task: str, held: dict) -> None:
        status, body = self._call(s, f"/v1/tasks/{task}/renew", {"claim": held["claim"]})
        now = now_ms()
        if status == 200 and isinstance(body, dict):
            held["renew_ms"] = now + max(1000, ((body.get("lease_until_ms") or now) - now) // 3)
            self.d.state.keep_claim(s, task, held)
            log_event("task.renewed", agent=s.agent, task=task)
        elif isinstance(body, dict) and body.get("error") == "claim_lost":
            self.lost(s, task, held)

    def duties(self) -> None:
        now = now_ms()
        for s in self.d.state.with_claims():
            alive = self.d.state.alive(s)
            for task, held in self.held(s):
                try:
                    if alive and now >= held.get("renew_ms", 0):
                        self.renew(s, task, held)
                    taken = (held.get("snap") or {}).get("taken_at_ms") or 0
                    if held.get("edited_ms", 0) > taken and now - taken >= SNAPSHOT_MS and task in s.claims:
                        self.snapshot(s, task, held)
                    if alive and s.activity == "busy" and \
                            now - max(s.tool_ms, held["claimed_ms"]) >= 2 * held["slice_ms"]:
                        self.pause(s, task, "stalled")
                except HubUnreachable as exc:
                    log_event("daemon.duty_failed", agent=s.agent, task=task, error=str(exc))
                    return

    def checked_in(self, s: Session, task: str) -> None:
        held = s.claims.get(task)
        if held:
            held["checked"], held["asked"] = True, False
            self.d.state.keep_claim(s, task, held)

    def at_stop(self, s: Session) -> None:
        for task, held in self.held(s):
            if held.get("checked"):
                held["checked"], held["asked"] = False, False
                self.d.state.keep_claim(s, task, held)
            elif not held.get("asked"):
                held["asked"] = True
                self.d.state.keep_claim(s, task, held)
                self.d.state.tell(s, f"ck_{task}_{now_ms()}", task, CHECK_IN.format(task=task))
                log_event("pause.checkin_asked", agent=s.agent, task=task)
            else:
                self.submit(self.pause, s, task, "stopped")

    def at_end(self, s: Session) -> None:
        for task, _ in self.held(s):
            self.submit(self.pause, s, task, "session_closed")

    def limited(self, s: Session, reason: str, resets_at_ms: Optional[int]) -> None:
        for task, _ in self.held(s):
            self.submit(self.pause, s, task, reason, resets_at_ms)

    def trouble(self, s: Session, error: str) -> None:
        now = now_ms()
        if not s.trouble_ms:
            s.trouble_ms = now
        for task, _ in self.held(s):
            if now - s.trouble_ms >= TROUBLE_MS:
                self.submit(self.pause, s, task, "rate_limit", None)
            else:
                self.d.state.tell(s, f"rt_{task}_{now}", task, RETRY.format(task=task, error=error),
                                  not_before_ms=now + RETRY_MS)
