import os
import threading
from typing import Optional

from contract.platform import log_event
from local import adapters
from local.daemon.hub import HubUnreachable, Refused
from local.daemon.model import Session
from local.daemon.snapshot import NEVER_SHARE, holds_secret

ANSWERS_OFF = "answers-off.json"
NEVER_READ = NEVER_SHARE + (".netrc", ".npmrc", ".pypirc", ".git/config")
FORKS_AT_ONCE = 2
MAX_ANSWER = 3800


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
        if self.d.listed(ANSWERS_OFF, s.cwd):
            return f"{self.d.owner} turned off answers from forks for this project"
        if not s.session_id or not os.path.isfile(s.transcript):
            return "the asked session has no transcript to fork"
        return None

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
        never = adapters.NeverRead(NEVER_READ, (os.path.realpath(self.d.home),))
        log_event("ask.fork", agent=s.agent, ask=ask, session=s.session_id)
        text = adapters.load(s.harness).fork_ask(adapters.Identity(s.session_id, s.cwd, s.transcript), prompt,
                                                 fork_timeout_s(), never)
        if holds_secret(text):
            return "the answer held text shaped like a secret, so it was withheld"
        status, _ = hub.call_as(s, f"/v1/asks/{ask}/answer", {"text": text[:MAX_ANSWER]})
        log_event("ask.answered", agent=s.agent, ask=ask, status=status)
        return None
