import hmac
import json
import math
import os
from typing import FrozenSet, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from contract import TaskPart, parse
from hub.tasks import parts
from contract.platform import PastorError

OPEN = parts.INITIAL
CLAIMED = parts.next(OPEN, "CLAIM")
WORKING = parts.next(CLAIMED, "START")
BLOCKED = parts.next(WORKING, "BLOCK")
DONE = parts.next(WORKING, "FINISH")
ESCALATED = parts.next(OPEN, "ESCALATE")
DROPPED = parts.next(ESCALATED, "DROP")
HELD = (CLAIMED, WORKING, BLOCKED)
SETTLED = tuple(parts.FINAL)
SHOWN_AS = {BLOCKED: (WORKING, "blocked"), ESCALATED: (OPEN, "escalated")}

EVENT_OF = {
    "CLAIM": "task.part_claimed", "START": "task.part_started", "BLOCK": "task.part_blocked",
    "CLEAR": "task.part_cleared", "FINISH": "task.part_done", "RELEASE": "task.part_released",
    "LEASE_EXPIRES": "task.part_lease_lapsed", "VETO": "task.part_released", "ESCALATE": "task.part_escalated",
    "UNBLOCK": "task.part_unblocked", "DROP": "task.part_dropped", "OWNERS_SILENT_POLICY": "task.part_dropped",
}

PLANNING, WORKING_STAGE, CLOSED = "planning", "working", "closed"
AMENDMENT_ATTEMPTS = 2
MAX_LEASE_S = 3600


class Policy(NamedTuple):
    lease_ms: int
    reservation_ms: int
    stuck_ms: int
    owner_silence_ms: int


SETTINGS = (
    ("lease_ms", "PASTOR_LEASE_S", 900, MAX_LEASE_S),
    ("reservation_ms", "PASTOR_RESERVATION_S", 300, None),
    ("stuck_ms", "PASTOR_PART_STUCK_S", 1800, None),
    ("owner_silence_ms", "PASTOR_OWNER_SILENCE_S", 1800, None),
)


def policy(env: Optional[Mapping[str, str]] = None) -> Policy:
    env = os.environ if env is None else env
    values = {}
    for field, name, default, largest in SETTINGS:
        text = env.get(name, "")
        try:
            seconds = float(text) if text else float(default)
        except ValueError:
            seconds = -1.0
        if not math.isfinite(seconds) or seconds <= 0 or (largest is not None and seconds > largest):
            bound = f"1 to {largest}" if largest else "more than 0"
            raise PastorError("invalid_input", f"{name} must be {bound} seconds, got {text!r}",
                              f"Unset {name} for the default of {default}.")
        values[field] = int(seconds * 1000)
    return Policy(**values)


def lease_ms(pol: Policy, typical_reply_s: float) -> int:
    return max(pol.lease_ms, int(3 * typical_reply_s * 1000))


def reservation_ms(pol: Policy, typical_reply_s: float) -> int:
    return max(pol.reservation_ms, int(3 * typical_reply_s * 1000))


def reserved(row: Mapping, now: int) -> bool:
    return row["assignee"] is not None and (row["reserved_until_ms"] is None or now < row["reserved_until_ms"])


def holds(row: Mapping, agent: str, claim_hash: str, epoch: int, now: int) -> bool:
    return (row["status"] in HELD and row["holder"] == agent and row["epoch"] == epoch and row["deadline_ms"] > now
            and hmac.compare_digest(row["claim_hash"], claim_hash))


def wire(row: Mapping, needs: Sequence[str]) -> TaskPart:
    shown, flag = SHOWN_AS.get(row["status"], (row["status"], "none"))
    holder = row["holder"] if row["status"] in HELD else row["finished_by"]
    return {"id": row["id"], "task": row["task"], "goal": row["goal"], "done_means": row["done_means"],
            "areas": json.loads(row["areas"]), "assignee": row["assignee"], "reserved_until_ms": row["reserved_until_ms"],
            "needs": list(needs), "status": shown, "flag": flag, "holder": holder, "epoch": row["epoch"],
            "deadline_ms": row["deadline_ms"], "result": row["result"]}


class Planned(NamedTuple):
    goal: str
    done_means: str
    areas: Tuple[str, ...]
    assignee: Optional[str]
    needs: Tuple[int, ...]

    def as_json(self) -> dict:
        return {"goal": self.goal, "done_means": self.done_means, "areas": list(self.areas),
                "assignee": self.assignee, "needs": list(self.needs)}


def _assignee(name: Optional[str], parties: Sequence[str], owner_of: Mapping[str, str], where: str) -> Optional[str]:
    if name in (None, "", "unassigned", "anyone"):
        return None
    if name in parties:
        return name
    theirs = [p for p in parties if owner_of.get(p) == name]
    if len(theirs) == 1:
        return theirs[0]
    raise PastorError("invalid_input", f"{where}.assignee: {name} is not one party of this task",
                      f"Assign each part to one of {', '.join(parties)}, or leave assignee out for anyone.")


def planned_from(value: dict, parties: Sequence[str], owner_of: Mapping[str, str], where: str = "$") -> List[Planned]:
    if "steps" in value:
        steps = parse("plan@1", value)["steps"]
        raw = [{"goal": s["does"], "done_means": s["does"], "areas": s.get("refs", []), "assignee": s["agent"]}
               for s in steps]
    else:
        raw = parse("task_plan@1", value)["parts"]
    planned = []
    for i, part in enumerate(raw):
        at = f"{where}.parts[{i}]"
        needs = tuple(sorted(set(part.get("needs", []))))
        if any(n >= i for n in needs):
            raise PastorError("invalid_input", f"{at}.needs: a part needs only earlier parts of the same plan",
                              "List the needed parts first and point at their indexes, starting from 0.")
        planned.append(Planned(part["goal"], part["done_means"], tuple(part.get("areas", [])),
                               _assignee(part.get("assignee"), parties, owner_of, at), needs))
    return planned


def only_for(planned: Sequence[Planned], newcomers: Sequence[str], where: str) -> None:
    for i, part in enumerate(planned):
        if part.assignee not in newcomers:
            raise PastorError("invalid_input", f"{where}.parts[{i}].assignee: an amendment adds parts only for "
                              f"the newcomers {', '.join(newcomers)}",
                              "Assign each new part to a newcomer; the parts already planned stay as they are.")


def planned_from_record(plan: Sequence[dict], parties: Sequence[str]) -> List[Planned]:
    return [Planned(s["does"], s["does"], tuple(s.get("refs", [])), s["agent"] if s["agent"] in parties else None, ())
            for s in plan]


class Task(NamedTuple):
    id: str
    space: str
    goal: str
    poster: Optional[str]
    stage: str
    vetoed: bool
    decision: Optional[str]
    amending: bool
    attempts: int
    record: Optional[str]
    known: FrozenSet[str]
    parties: Tuple[str, ...]


TASK_EVENTS = ("task.posted", "task.plan_reported", "task.plan_vetoed", "task.amended", "task.closed",
               "decision.opened", "decision.timed_out", "decision.closed")


def fold(thread: Mapping, parties: Sequence[str], events: Iterable[Tuple[str, dict]]) -> Task:
    t = Task(thread["id"], thread["space"], thread["topic"], None, PLANNING, False, None, False, 0, None,
             frozenset(), tuple(parties))
    for kind, data in events:
        if kind == "task.posted":
            t = t._replace(goal=data["goal"], poster=data["posted_by"])
        elif kind == "decision.opened":
            amending = t.stage == WORKING_STAGE
            t = t._replace(decision=data["id"], amending=amending, attempts=t.attempts + amending)
        elif kind in ("decision.timed_out", "decision.closed") and data["id"] == t.decision:
            t = t._replace(decision=None)
        elif kind == "task.plan_reported":
            t = t._replace(stage=WORKING_STAGE, record=data["record"], known=frozenset(data["parties"]), attempts=0)
        elif kind == "task.plan_vetoed":
            t = t._replace(stage=PLANNING, vetoed=True, record=None, known=frozenset())
        elif kind == "task.amended" and data["outcome"] != "retrying":
            t = t._replace(known=t.known | frozenset(data["newcomers"]), attempts=0,
                           record=data.get("record") or t.record)
        elif kind == "task.closed":
            t = t._replace(stage=CLOSED)
    return t


def newcomers(task: Task) -> List[str]:
    return [p for p in task.parties if p not in task.known] if task.stage == WORKING_STAGE else []


def outcome(views: Sequence[TaskPart]) -> str:
    lines = []
    for i, v in enumerate(views, 1):
        if v["status"] == DONE:
            lines.append(f"{i}. {v['goal']}: done by {v['holder']}" + (f": {v['result']}" if v["result"] else ""))
        else:
            lines.append(f"{i}. {v['goal']}: dropped")
    return "\n".join(lines)
