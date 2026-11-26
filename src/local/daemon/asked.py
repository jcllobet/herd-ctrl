import os
import stat
import threading
from typing import Iterable, Optional, Set, Tuple

from contract.platform import log_event
from local import adapters
from local.daemon import snapshot
from local.daemon.hub import HubUnreachable, Refused
from local.daemon.model import NEVER_SHARE, Session, holds_secret

ANSWERS_OFF = "answers-off.json"
FORKS_AT_ONCE = 2
MAX_ANSWER = 3800
MAX_ENTRIES = 100_000
MAX_UNREADABLE = 1000


class Unanswerable(Exception):
    pass


def _repository(folder: str) -> bool:
    return os.path.lexists(os.path.join(folder, ".git")) or (
        os.path.isfile(os.path.join(folder, "HEAD")) and os.path.isdir(os.path.join(folder, "objects")))


def _unreadable(root: str, ignored: Iterable[str], home: str) -> Tuple[str, ...]:
    found: Set[str] = {os.path.join(root, path.rstrip("/")) for path in ignored}
    if home.startswith(root + "/"):
        found.add(home)
    folders, entries = [root], 0
    while folders:
        folder = folders.pop()
        try:
            listed = list(os.scandir(folder))
        except OSError:
            found.add(folder)
            continue
        entries += len(listed)
        if entries > MAX_ENTRIES:
            raise Unanswerable(f"the work tree has more than {MAX_ENTRIES:,} files and folders to check")
        for entry in listed:
            if entry.path in found:
                continue
            if entry.is_dir(follow_symlinks=False):
                (found.add if _repository(entry.path) else folders.append)(entry.path)
                continue
            try:
                seen = entry.stat(follow_symlinks=False)
            except OSError:
                found.add(entry.path)
                continue
            if not stat.S_ISREG(seen.st_mode) or seen.st_nlink > 1:
                found.add(entry.path)
    if len(found) > MAX_UNREADABLE:
        raise Unanswerable(f"the work tree holds more than {MAX_UNREADABLE:,} paths a fork may not read")
    return tuple(sorted(found))


def boundary(root: str, home: str) -> adapters.Boundary:
    try:
        ignored = snapshot.Store(home, snapshot.Checkout(root)).ignored()
    except snapshot.Failed as exc:
        raise Unanswerable(f"the work tree's ignored files are unknown: {exc}")
    return adapters.Boundary(root, NEVER_SHARE, _unreadable(root, ignored, home))


def fork_timeout_s() -> float:
    return float(os.environ.get("PASTOR_FORK_TIMEOUT_S") or 90)


class Asked:
    def __init__(self, d):
        self.d = d
        self._taking: set = set()
        self._lock = threading.Lock()
        self._slots = threading.Semaphore(FORKS_AT_ONCE)

    def take(self, s: Session, wake: dict) -> None:
        with self._lock:
            if wake["ask"] in self._taking:
                return
            self._taking.add(wake["ask"])
        threading.Thread(target=self._answer, args=(s, wake), name=f"pastor-ask-{wake['ask']}", daemon=True).start()

    def _answer(self, s: Session, wake: dict) -> None:
        ask, reason = wake["ask"], None
        try:
            with self._slots:
                reason = self._run(s, wake)
        except (HubUnreachable, Refused) as exc:
            log_event("ask.unanswered", agent=s.agent, ask=ask, error=repr(exc))
        except Exception as exc:
            log_event("ask.broke", agent=s.agent, ask=ask, error=repr(exc))
            reason = (str(exc) if isinstance(exc, adapters.ForkFailed)
                      else f"the asked daemon failed while answering ({type(exc).__name__})")
        finally:
            with self._lock:
                self._taking.discard(ask)
        if reason:
            self._fail(s, ask, reason)

    def _refusal(self, s: Session) -> Optional[str]:
        adapter = adapters.load(s.harness or "")
        if adapter is None or adapter.VERBS.get("fork_ask") != adapters.BUILT:
            return f"{s.harness or 'this harness'} cannot fork a session yet"
        if self.d.listed(ANSWERS_OFF, s.root or ""):
            return f"{self.d.owner} turned off answers from forks for this project"
        if not s.session_id or not os.path.isfile(s.transcript):
            return "the asked session has no transcript to fork"
        return None

    def _boundary(self, s: Session) -> adapters.Boundary:
        if not s.root:
            raise Unanswerable(f"{s.agent} registered outside a git work tree")
        top = snapshot.toplevel(s.root)
        if top is None or os.path.realpath(top) != s.root:
            raise Unanswerable(f"the work tree {s.agent} registered in is gone")
        if self.d.hub.space_at(s.root) != s.space:
            raise Unanswerable(f"the work tree {s.agent} registered in no longer has {s.space} as its origin")
        return boundary(s.root, os.path.realpath(self.d.home))

    def _fail(self, s: Session, ask: str, reason: str) -> None:
        try:
            status, _ = self.d.hub.call_as(s, f"/v1/asks/{ask}/fail", {"reason": reason})
        except (HubUnreachable, Refused) as exc:
            status = repr(exc)
        log_event("ask.failed", agent=s.agent, ask=ask, reason=reason, status=status)

    def _run(self, s: Session, wake: dict) -> Optional[str]:
        ask, hub = wake["ask"], self.d.hub
        status, _ = hub.call_as(s, f"/v1/wakes/{wake['wake']}/ack", {})
        if status != 200:
            log_event("ask.dropped", agent=s.agent, ask=ask, step="ack", status=status)
            return None
        status, shown = hub.call_as(s, f"/v1/asks/{ask}")
        if status != 200:
            log_event("ask.dropped", agent=s.agent, ask=ask, step="read", status=status)
            return None
        refused = self._refusal(s)
        if refused:
            return refused
        status, claimed = hub.call_as(s, f"/v1/wakes/{wake['wake']}/claim", {})
        if status != 200 or not claimed:
            log_event("ask.dropped", agent=s.agent, ask=ask, step="claim", status=status)
            return None
        prompt = adapters.fork_prompt(self.d.owner, shown["asker"], shown["repo"], shown["text"] or "")
        try:
            fence = self._boundary(s)
            log_event("ask.fork", agent=s.agent, ask=ask, session=s.session_id, unreadable=len(fence.paths))
            text = adapters.verb(s.harness, "fork_ask")(adapters.Identity(s.session_id, fence.root, s.transcript),
                                                        prompt, fork_timeout_s(), fence)
            if not set(self._boundary(s).paths) <= set(fence.paths):
                return "the work tree changed while the fork ran, so the answer was withheld"
        except Unanswerable as exc:
            return str(exc)
        if holds_secret(text):
            return "the answer held text shaped like a secret, so it was withheld"
        status, _ = hub.call_as(s, f"/v1/asks/{ask}/answer", {"text": text[:MAX_ANSWER]})
        log_event("ask.answered", agent=s.agent, ask=ask, status=status)
        return None
