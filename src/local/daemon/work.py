import datetime
import os
import queue
import threading
import time
from concurrent.futures import Future, TimeoutError as Late
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from contract import regions
from local import guard
from local.daemon import snapshot
from local.daemon.hub import HubUnreachable, Refused
from local.adapters import Signal
from local.daemon.model import Session
from contract.platform import PastorError, log_event, now_ms

TICK_S = 2.0
ASK_S = 3 * snapshot.PUSH_SECONDS
SNAPSHOT_MS = 30 * 1000
RESCAN_MS = 5 * 1000
FIRST_RETRY_MS = 5 * 1000
TROUBLE_MS = 10 * 60 * 1000
RETRY_MS = 60 * 1000
STOPPED = ("paused", "offered")
WINDOWS = {"five_hour": "5-hour", "seven_day": "7-day"}
KINDS = {"checkin": "checkin", "complete": "completed", "pause": "paused"}
WRITES = {"renew": "renew", "checkin": "records", "complete": "records", "pause": "records"}
CHECK_IN = ("You ended your turn while you hold task {task}, without checking in. Check in now with "
            "pastor_task(action=\"checkin\", task=\"{task}\", text=\"<what you did and what is next>\"), or complete "
            "it. If you stop again without checking in, Pastor pauses the task with your saved work.")
USAGE_LOW = ("Your usage is at {used}% of the {window} window and resets at {resets}. Finish the step you are on, "
             "check in on task {task} with pastor_task(action=\"checkin\", task=\"{task}\", text=\"<what is done and "
             "what is next>\"), then pause it with pastor_task(action=\"pause\", task=\"{task}\"). Start no new edits: "
             "another agent with usage left carries it on from your note.")
DENIED = ("Usage low: check in and pause task {task} with pastor_task(action=\"pause\", task=\"{task}\"). Pastor "
          "denies new edits until then.")
RETRY = ("Your last turn on task {task} ended on a passing API error ({error}). Carry on where you stopped; "
         "Pastor pauses the task if this lasts 10 minutes.")
BEFORE = ("Pastor keeps {paths} on this laptop for task {task}: they held your owner's changes from before the claim, "
          "so none of their changes are shared. Say in your check-in note what you changed in them.")
RESUMED = ("Your usage is back, and task {task} is yours again with a new claim. Read its records with "
           "pastor_task(action=\"records\", task=\"{task}\") and carry on where you stopped.")
TAKE = ("Task {task} is yours now: another of your owner's agents paused it, and Pastor moved it to you with a new "
        "claim. Read its records with pastor_task(action=\"records\", task=\"{task}\"). Pull main, fetch the "
        "snapshot ref of the latest record, check that git diff <base> <commit> hashes to its diff_sha256, apply it "
        "with git apply -3, then carry on from its note.")


def _moved(task: str, agent: str, view: dict) -> Optional[str]:
    who = view.get("controller") or (view.get("paused") or {}).get("by")
    if who and who != agent:
        return f"task {task} moved to {who}"
    if view.get("state") == "ready":
        return f"task {task} went back on the board"
    return None


def _env(name: str, default: float) -> float:
    text = os.environ.get(name, "")
    return float(text) if text else default


def _clock(ms: Optional[int]) -> str:
    if not ms:
        return "an unknown time"
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime("%H:%M UTC")


class Work:
    def __init__(self, d):
        self.d = d
        self.jobs: "queue.Queue[Tuple[Callable[..., Any], tuple, Optional[Future]]]" = queue.Queue()
        self.thread: Optional[threading.Thread] = None
        self.snaps = snapshot.Snapshots(d.home)

    def submit(self, job: Callable[..., Any], *args) -> None:
        self.jobs.put((job, args, None))

    def ask(self, job: Callable[..., Any], *args) -> Any:
        if threading.current_thread() is self.thread:
            return job(*args)
        done: Future = Future()
        self.jobs.put((job, args, done))
        try:
            return done.result(timeout=ASK_S)
        except Late:
            started = not done.cancel()
            log_event("daemon.work_late", job=getattr(job, "__name__", "job"), started=started)
            raise PastorError("daemon_busy", f"the daemon's work thread did not answer within {ASK_S} s",
                              "It finishes that call on its own; read the task before trying again."
                              if started else "The call was dropped without running; try again shortly.")

    def run(self, stop: threading.Event) -> None:
        self.thread = threading.current_thread()
        next_duty = time.monotonic()
        while not stop.is_set():
            if time.monotonic() >= next_duty:
                next_duty = time.monotonic() + TICK_S
                self._run(self.duties, (), None)
                continue
            try:
                job, args, done = self.jobs.get(timeout=max(0.0, next_duty - time.monotonic()))
            except queue.Empty:
                continue
            self._run(job, args, done)

    def _run(self, job: Callable[..., Any], args: tuple, done: Optional[Future]) -> None:
        if done is not None and not done.set_running_or_notify_cancel():
            return
        try:
            result = job(*args)
        except Exception as exc:
            if done is None:
                log_event("daemon.work_failed", job=getattr(job, "__name__", "job"), error=repr(exc))
            else:
                done.set_exception(exc)
        else:
            if done is not None:
                done.set_result(result)

    def _call(self, s: Session, path: str, body: Optional[dict]) -> Tuple[int, Any]:
        try:
            return self.d.hub.call_as(s, path, body)
        except Refused as refused:
            return refused.status, refused.payload

    def held(self, s: Session):
        live = [(task, held) for task, held in list(s.claims.items())
                if not held.get("paused") and not held.get("moved")]
        return sorted(live, key=lambda item: -item[1].get("claimed_ms", 0))

    def paused(self, s: Session):
        stopped = [(task, held) for task, held in list(s.claims.items())
                   if held.get("paused") and not held.get("moved")]
        return sorted(stopped, key=lambda item: -item[1].get("claimed_ms", 0))

    def former(self, s: Session) -> List[str]:
        return [task for task, held in list(s.claims.items()) if held.get("moved")]

    def claimed(self, s: Session, task: str, body: dict) -> None:
        self.ask(self._claimed, s, task, body)

    def _claimed(self, s: Session, task: str, body: dict) -> None:
        now = now_ms()
        root = self.d.guard.root(s.cwd) if s.cwd else ""
        held = {k: v for k, v in (s.claims.get(task) or {}).items() if k != "moved"}
        if root and "baseline" not in held:
            try:
                held["since"], held["baseline"] = self.snaps.baseline(root)
            except (snapshot.Failed, OSError) as exc:
                log_event("record.baseline_failed", agent=s.agent, task=task, error=str(exc))
                root = "" if not snapshot.toplevel(root) else root
        held.update({"claim": body["claim"], "epoch": body.get("epoch", 0), "root": root,
                     "paused": None, "late": False, "claimed_ms": now,
                     "renew_ms": now + max(1, (body.get("lease_until_ms") or now) - now) // 3,
                     "slice_ms": max(1000, (body.get("slice_ends_ms") or now + 900_000) - now),
                     "checked": False, "asked": False, "scan_ms": 0, "retry_ms": 0, "backoff_ms": 0})
        held.setdefault("since", None)
        held.setdefault("baseline", None)
        held.setdefault("snap", None)
        self.d.state.keep_claim(s, task, held)
        log_event("daemon.task_held", agent=s.agent, task=task)

    def _due(self, s: Session, held: dict, now: int) -> bool:
        if held["retry_ms"]:
            return now >= held["retry_ms"]
        pushed = (held.get("snap") or {}).get("taken_at_ms", 0)
        quiet = now - held["scan_ms"]
        return quiet >= SNAPSHOT_MS or (s.tool_ms > held["scan_ms"] and quiet >= RESCAN_MS and now - pushed >= SNAPSHOT_MS)

    def _later(self, s: Session, task: str, held: dict, why: str) -> None:
        held["backoff_ms"] = min(max(2 * held["backoff_ms"], FIRST_RETRY_MS), SNAPSHOT_MS)
        held["retry_ms"] = now_ms() + held["backoff_ms"]
        self.d.state.keep_claim(s, task, held)
        log_event("record.push_later", agent=s.agent, task=task, why=why, retry_in_ms=held["backoff_ms"])

    def save(self, s: Session, task: str, held: dict, shared: Optional[dict] = None) -> snapshot.Saved:
        try:
            if held.get("baseline") is None:
                raise snapshot.Failed("the checkout was not read when the task was claimed")
            return self.snaps.save(held["root"], task, held["baseline"], since=held.get("since"), shared=shared)
        except (snapshot.Failed, OSError) as exc:
            log_event("record.snapshot_failed", agent=s.agent, task=task, error=str(exc))
            return self.snaps.last(held["root"], held.get("snap"), str(exc))

    def share(self, s: Session, task: str, held: dict) -> Optional[snapshot.Saved]:
        held["scan_ms"] = now_ms()
        saved = self.save(s, task, held)
        self.tell_before(s, task, held, saved)
        if saved.failed:
            self._later(s, task, held, saved.failed)
            return saved
        if not saved.commit or saved.tree == (held.get("snap") or {}).get("tree"):
            held["retry_ms"] = 0
            self.d.state.keep_claim(s, task, held)
            return saved
        try:
            status, body = self._call(s, f"/v1/tasks/{task}/snapshot", {"claim": held["claim"]})
        except HubUnreachable:
            self._later(s, task, held, "the hub cannot confirm the claim")
            return saved
        if status != 200:
            if isinstance(body, dict) and body.get("error") == "claim_lost":
                self.lost(s, task, held)
                return None
            self._later(s, task, held, f"the claim check answered {status}")
            return saved
        landed = self.snaps.push(held["root"], task, saved.commit)
        if not landed:
            self._later(s, task, held, "the origin refused or cannot be reached")
            return saved
        snap = {"ref": landed, "commit": saved.commit, "taken_at_ms": saved.taken_at_ms}
        held.update({"snap": {**snap, "tree": saved.tree}, "shared": saved.prints, "retry_ms": 0, "backoff_ms": 0})
        self.d.state.keep_claim(s, task, held)
        log_event("record.snapshot", agent=s.agent, task=task, commit=saved.commit, landed=landed,
                  files=len(saved.files), withheld=len(saved.withheld))
        status, _ = self._call(s, f"/v1/tasks/{task}/snapshot", {"claim": held["claim"], "snapshot": snap})
        if status != 200:
            log_event("record.snapshot_unreported", agent=s.agent, task=task, status=status)
        return saved

    def tell_before(self, s: Session, task: str, held: dict, saved: snapshot.Saved) -> None:
        told = held.setdefault("told", [])
        fresh = [w["path"] for w in saved.withheld if w["why"] == "before_claim" and w["path"] not in told]
        if fresh:
            told.extend(fresh)
            self.d.state.tell(s, f"bc_{task}_{now_ms()}", task, BEFORE.format(task=task, paths=", ".join(fresh[:5])))
            log_event("record.before_claim", agent=s.agent, task=task, files=fresh)

    def record(self, s: Session, task: str, held: dict, kind: str, note: str, reason: Optional[str] = None,
               resets_at_ms: Optional[int] = None) -> dict:
        if not held["root"]:
            raise PastorError("invalid_state", f"{s.cwd or 'this session'} is not a git repository with a commit",
                              "Pastor builds records only from a git repository. Pass your own record instead.")
        status, view = self._call(s, f"/v1/tasks/{task}", None)
        if status != 200:
            raise PastorError("not_found", f"task {task} cannot be read now ({status})", "Try again shortly.")
        if kind == "late_work":
            saved = self.save(s, task, held, shared=held.get("shared") or {})
            if saved.failed:
                saved = saved._replace(files=[], diff="", withheld=[])
        else:
            saved = self.share(s, task, held)
            if saved is None:
                raise PastorError("claim_lost", f"{s.agent} holds no live claim on task {task}",
                                  "Read the task with pastor_task(action=\"show\") before writing to it again.")
        return snapshot.work_record(saved, task=task, repo=view["space"], seq=view["record_seq"] + 1, kind=kind,
                                    agent=s.agent, harness=s.harness, note=note,
                                    snap=None if kind == "late_work" else held.get("snap"), reason=reason,
                                    resets_at_ms=resets_at_ms)

    def write(self, s: Session, task: str, action: str, args: dict, shareable: Callable[[Any], Any]) -> Tuple[int, Any]:
        return self.ask(self._write, s, task, action, args, shareable)

    def _write(self, s: Session, task: str, action: str, args: dict,
               shareable: Callable[[Any], Any]) -> Tuple[int, Any]:
        held = s.claims.get(task)
        if held is None or held.get("moved"):
            why = held["moved"] if held else f"{s.agent} holds no claim on task {task}"
            raise PastorError("claim_lost", why, "Claim it first with pastor_task(action=\"claim\", task=...).")
        if action == "complete":
            self.on_main_first(s, task, held)
        body = {"claim": held["claim"]}
        if action != "renew" and "record" in args:
            body["record"] = shareable(args["record"])
        elif action in KINDS:
            low = action == "pause" and held.get("low_ms")
            body["record"] = self.record(s, task, held, KINDS[action], args.get("text") or "",
                                         ("usage_low" if low else "stopped") if action == "pause" else None,
                                         held.get("low_resets") if low else None)
        if action == "complete" and args.get("text"):
            body["result"] = args["text"]
        status, answer = self._call(s, f"/v1/tasks/{task}/{WRITES[action]}", body)
        state = (answer.get("task") or {}).get("state") if status == 200 and isinstance(answer, dict) else None
        if state == "completed" or (isinstance(answer, dict) and answer.get("error") == "claim_lost"):
            self.d.state.keep_claim(s, task, None)
        elif state == "paused":
            held["paused"] = "stopped"
            self.d.state.keep_claim(s, task, held)
        elif state == "working" and action == "checkin":
            held["checked"], held["asked"] = True, False
            self.d.state.keep_claim(s, task, held)
        return status, answer

    def pause(self, s: Session, task: str, reason: str, resets_at_ms: Optional[int] = None) -> None:
        held = s.claims.get(task)
        if not held or held.get("paused") or held.get("moved"):
            return
        log_event("pause.snapshot", agent=s.agent, task=task)
        try:
            record = self.record(s, task, held, "paused", f"Paused by the daemon: {reason}.", reason, resets_at_ms)
            status, body = self._call(s, f"/v1/tasks/{task}/records", {"claim": held["claim"], "record": record})
        except HubUnreachable:
            log_event("daemon.pause_unsent", agent=s.agent, task=task, reason=reason)
            return
        except PastorError as exc:
            log_event("daemon.pause_unsent", agent=s.agent, task=task, reason=reason, error=exc.code)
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
        return self.ask(self._resumed, s, task)

    def _resumed(self, s: Session, task: str) -> bool:
        log_event("resume.check", agent=s.agent, task=task)
        status, body = self._call(s, f"/v1/tasks/{task}/resume", {})
        if status == 200 and isinstance(body, dict) and body.get("claim"):
            self._claimed(s, task, body)
            if s.limited:
                s.limited = False
                self.d.hub.later(s, f"/v1/agents/{quote(s.agent, safe='')}/usage", {"state": "ok", "source": "resumed"})
            return True
        log_event("daemon.resume_refused", agent=s.agent, task=task, status=status)
        return False

    def took(self, s: Session, handoff: str, task: str) -> bool:
        status, body = self._call(s, f"/v1/handoffs/{handoff}/claim", {})
        if status == 200 and isinstance(body, dict) and body.get("claim"):
            self.claimed(s, task, body)
            log_event("handoff.taken", agent=s.agent, task=task, handoff=handoff)
            return True
        log_event("handoff.refused", agent=s.agent, task=task, handoff=handoff, status=status)
        return False

    def lost(self, s: Session, task: str, held: dict) -> None:
        status, view = self._call(s, f"/v1/tasks/{task}", None)
        if status == 200 and view["state"] in STOPPED and (view.get("paused") or {}).get("by") == s.agent \
                and self.d.state.alive(s) and self._resumed(s, task):
            return
        if status == 200 and held.get("root") and not held.get("late"):
            try:
                record = self.record(s, task, held, "late_work", "Late work: edited after the last snapshot, "
                                                                 "never pushed.")
                if record["files"] or record["withheld"]:
                    answer = self._call(s, f"/v1/tasks/{task}/records", {"claim": held["claim"], "record": record})
                    log_event("record.late_work", agent=s.agent, task=task, status=answer[0],
                              files=[f["path"] for f in record["files"]])
            except (HubUnreachable, PastorError) as exc:
                log_event("daemon.late_work_failed", agent=s.agent, task=task, error=repr(exc))
        why = _moved(task, s.agent, view) if status == 200 else None
        mine = status == 200 and view["state"] in STOPPED and (view.get("paused") or {}).get("by") == s.agent
        if why:
            self.d.state.keep_claim(s, task, {"moved": why, "claim": held["claim"]})
        elif mine:
            self.d.state.keep_claim(s, task, {**held, "late": True,
                                              "paused": view["paused"].get("reason") or "paused"})
        else:
            self.d.state.keep_claim(s, task, None)
        log_event("daemon.claim_lost", agent=s.agent, task=task, state=view.get("state") if status == 200 else None,
                  moved=why)

    def renew(self, s: Session, task: str, held: dict, alive: bool) -> None:
        if alive:
            status, body = self._call(s, f"/v1/tasks/{task}/renew", {"claim": held["claim"]})
        else:
            status, body = self._call(s, f"/v1/tasks/{task}/snapshot", {"claim": held["claim"]})
        now = now_ms()
        if status == 200 and isinstance(body, dict):
            held["renew_ms"] = now + max(1000, ((body.get("lease_until_ms") or now) - now) // 3)
            self.d.state.keep_claim(s, task, held)
            log_event("task.renewed" if alive else "task.checked", agent=s.agent, task=task)
        elif isinstance(body, dict) and body.get("error") == "claim_lost":
            self.lost(s, task, held)

    def duties(self) -> None:
        now = now_ms()
        for s in self.d.state.with_claims():
            alive = self.d.state.alive(s)
            for task, held in self.held(s):
                try:
                    self._duty(s, task, held, alive, now)
                except Exception as exc:
                    log_event("daemon.duty_failed", agent=s.agent, task=task, error=repr(exc))

    def _duty(self, s: Session, task: str, held: dict, alive: bool, now: int) -> None:
        if now >= held.get("renew_ms", 0):
            self.renew(s, task, held, alive)
        if s.claims.get(task) is not held:
            return
        if held["root"] and self._due(s, held, now):
            self.share(s, task, held)
        if s.claims.get(task) is held and held["root"]:
            self.land(s, task, held)
        if s.claims.get(task) is held and alive and s.activity == "busy" and \
                now - max(s.tool_ms, held["claimed_ms"]) >= 2 * held["slice_ms"]:
            self.pause(s, task, "stalled")

    def _intents(self, s: Session, task: str) -> List[dict]:
        status, body = self._call(s, f"/v1/intents?task={quote(task, safe='')}", None)
        if status != 200 or not isinstance(body, dict):
            raise PastorError("invalid_state", f"the hub did not list the intents of task {task} ({status})",
                              "Try again shortly.")
        return [i for i in body["intents"] if i["state"] == "held" and i["task"] == task]

    def _unlanded(self, root: str, ref: str, held: List[dict]) -> List[dict]:
        found: Dict[str, List[str]] = {}
        out = []
        for i in held:
            if i["file"] not in found:
                found[i["file"]] = guard.pending(root, ref, i["file"])
            if any(regions.overlaps(p, i["region"]) for p in found[i["file"]]):
                out.append(i)
        return out

    def on_main_first(self, s: Session, task: str, held: dict) -> None:
        ref = guard.main_ref(held["root"]) if held.get("root") else None
        if not ref:
            return
        waiting = self._unlanded(held["root"], ref, self._intents(s, task))
        if waiting:
            names = ", ".join(regions.label(i["file"], i["region"]) for i in waiting[:5])
            raise PastorError("invalid_state", f"{names} of task {task} has changes that are not on origin/main",
                              "Commit and push them to main first; Pastor releases each region once its change is "
                              "on origin/main. Then complete the task.")

    def land(self, s: Session, task: str, held: dict) -> None:
        root = held["root"]
        ref = guard.main_ref(root)
        tip = guard.git(root, "rev-parse", ref) if ref else None
        mark = [tip.strip() if tip else None, s.tool_ms]
        if not tip or held.get("landed_at") == mark:
            return
        try:
            mine = self._intents(s, task)
        except (PastorError, HubUnreachable):
            return
        waiting = {id(i) for i in self._unlanded(root, ref, mine)}
        bases = held.setdefault("bases", {})
        head = (guard.git(root, "rev-parse", "HEAD") or "").strip()
        seen: Dict[Tuple[str, str], List[str]] = {}
        landed: Dict[str, List[dict]] = {}
        for i in mine:
            base = bases.setdefault(regions.label(i["file"], i["region"]), head)
            if id(i) in waiting or base == head:
                continue
            listed = guard.git(root, "rev-list", "--max-count=50", f"{base}..{ref}", "--", i["file"]) or ""
            for commit in listed.split():
                if (commit, i["file"]) not in seen:
                    seen[(commit, i["file"])] = guard.changed_in(root, commit, i["file"])
                if any(regions.overlaps(r, i["region"]) for r in seen[(commit, i["file"])]):
                    landed.setdefault(commit, []).append({"file": i["file"], "region": i["region"]})
                    break
        for commit, items in landed.items():
            status, _ = self._call(s, "/v1/intents/release", {"task": task, "claim": held["claim"], "commit": commit,
                                                              "intents": items})
            log_event("intent.released" if status == 200 else "intent.release_refused", agent=s.agent, task=task,
                      commit=commit, intents=[regions.label(i["file"], i["region"]) for i in items], status=status)
        held["landed_at"] = mark
        self.d.state.keep_claim(s, task, held)

    def at_stop(self, s: Session) -> None:
        self.submit(self._at_stop, s)

    def _at_stop(self, s: Session) -> None:
        for task, held in self.held(s):
            held["scan_ms"] = 0
            if held.get("low_ms"):
                self.pause(s, task, "usage_low", held.get("low_resets"))
            elif held.get("checked"):
                held["checked"], held["asked"] = False, False
                self.d.state.keep_claim(s, task, held)
            elif not held.get("asked"):
                held["asked"] = True
                self.d.state.keep_claim(s, task, held)
                self.d.state.tell(s, f"ck_{task}_{now_ms()}", task, CHECK_IN.format(task=task))
                log_event("pause.checkin_asked", agent=s.agent, task=task)
            else:
                self.pause(s, task, "stopped")

    def at_end(self, s: Session) -> None:
        for task, _ in self.held(s):
            self.submit(self.pause, s, task, "session_closed")

    def limited(self, s: Session, reason: str, resets_at_ms: Optional[int]) -> None:
        for task, _ in self.held(s):
            self.submit(self.pause, s, task, reason, resets_at_ms)

    def usage(self, s: Session, used: Signal) -> None:
        now = now_ms()
        low = (used.utilization is not None and used.utilization >= _env("PASTOR_USAGE_LINE", 0.9)
               and used.resets_at_ms is not None and used.resets_at_ms - now > _env("PASTOR_SAME_AGENT_S", 900) * 1000)
        seen = ("low" if low else "ok", round(used.utilization or 0, 2), used.window)
        if s.usage_seen != seen:
            s.usage_seen = seen
            self.d.hub.later(s, f"/v1/agents/{quote(s.agent, safe='')}/usage",
                             {"state": seen[0], "utilization": used.utilization, "window": used.window,
                              "resets_at_ms": used.resets_at_ms if low else None, "source": used.source})
        if not low:
            return
        for task, held in self.held(s):
            if held.get("low_ms"):
                continue
            held.update(low_ms=now, low_calls=s.calls, low_resets=used.resets_at_ms)
            self.d.state.keep_claim(s, task, held)
            self.d.state.tell(s, f"ul_{task}_{now}", task, USAGE_LOW.format(
                used=round(used.utilization * 100), window=WINDOWS.get(used.window or "", used.window or "usage"),
                resets=_clock(used.resets_at_ms), task=task))
            log_event("pause.usage_low", agent=s.agent, task=task, utilization=used.utilization, source=used.source)

    def past_grace(self, s: Session) -> Optional[str]:
        for task, held in self.held(s):
            low = held.get("low_ms")
            if low and (now_ms() - low >= _env("PASTOR_USAGE_GRACE_S", 300) * 1000
                        or s.calls - held.get("low_calls", 0) > _env("PASTOR_USAGE_GRACE_TOOLS", 10)):
                return DENIED.format(task=task)
        return None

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
