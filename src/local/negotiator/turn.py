from typing import Callable, Dict, NamedTuple, Optional, Sequence, Tuple

from contract import ACTS_BY_MODE

PLAN_ACTS = frozenset({"propose", "counter", "amend", "argue", "suggest", "decide"})
PROPOSALS = ("propose", "counter", "amend")
BEFORE_RESOLVING = ("open", "context")
DECISION_ACTS = frozenset(act for acts in ACTS_BY_MODE.values() for act in acts)


class Said(NamedTuple):
    id: str
    by: str
    act: str
    text: str
    data: Tuple[dict, ...] = ()

    def as_json(self) -> dict:
        return {"id": self.id, "by": self.by, "act": self.act, "text": self.text, "data": list(self.data)}


class Turn(NamedTuple):
    acts: Tuple[str, ...]
    answers: Optional[Said] = None


WAIT = Turn(())


def first_mover(standing: Sequence[str]) -> str:
    return next((agent for agent in standing if "#" in agent), standing[0])


def _left(decision: dict, me: str) -> bool:
    return decision.get("quota_used", {}).get(me, 0) < decision["budget"]["per_party_messages"]


def _peers(decision: dict, said: Sequence[Said], me: str) -> Turn:
    table: Optional[Said] = None
    accepted = set()
    for s in said:
        if s.act in PROPOSALS:
            table, accepted = s, set()
        elif s.act == "withdraw" and table is not None and s.by == table.by:
            table = None
        elif s.act == "accept":
            accepted.add(s.by)
    if table is None:
        if me != first_mover(decision["standing"]):
            return WAIT
        return Turn(("propose", "escalate") if _left(decision, me) else ("escalate",))
    if table.by == me or me in accepted:
        return WAIT
    return Turn(("accept", "counter", "escalate") if _left(decision, me) else ("accept", "escalate"), table)


def _first_come(decision: dict, said: Sequence[Said], me: str) -> Turn:
    if me != decision.get("controller") or any(s.by == me and s.act == "decide" for s in said):
        return WAIT
    waiting: Optional[Said] = None
    for s in said:
        if s.act == "suggest":
            waiting = s
        elif s.act in ("adopt", "reject"):
            waiting = None
    return Turn(("adopt", "reject"), waiting) if waiting else Turn(("decide",))


def _debate(decision: dict, said: Sequence[Said], me: str) -> Turn:
    standing = decision["standing"]
    if me not in standing:
        return WAIT
    argued = {p: sum(1 for s in said if s.by == p and s.act == "argue") for p in standing}
    if argued[me] > min(argued.values()) or argued[me] >= decision["budget"]["rounds"]:
        return WAIT
    heard_everyone = all(argued[p] for p in standing if p != me)
    return Turn(("argue", "concede") if heard_everyone else ("argue",))


MOVES: Dict[str, Callable[[dict, Sequence[Said], str], Turn]] = {
    "peers": _peers,
    "first_come": _first_come,
    "debate": _debate,
    "pareto": lambda decision, said, me: WAIT,
}


def turn(decision: dict, said: Sequence[Said], me: str) -> Turn:
    phase = decision["phase"]
    if phase in BEFORE_RESOLVING:
        shared = {s.by for s in said if s.act == "share_context"}
        if me not in shared:
            return Turn(("share_context",))
        if not shared >= set(decision["standing"]):
            return WAIT
    elif phase != "resolving":
        return WAIT
    move = MOVES[decision["mode"]](decision, said, me)
    return move._replace(acts=tuple(act for act in move.acts if act in ACTS_BY_MODE[decision["mode"]]))
