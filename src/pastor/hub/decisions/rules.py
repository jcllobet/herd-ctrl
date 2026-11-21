from typing import Dict, FrozenSet, Mapping, NamedTuple, Optional, Tuple

from pastor.contract import ACTS_BY_MODE
from pastor.hub.decisions import engine
from pastor.platform import PastorError


def _states(*names: str) -> Tuple[str, ...]:
    unknown = [name for name in names if name not in engine.STATES]
    if unknown:
        raise ImportError(f"the decisions chart has no state {unknown}: regenerate engine.py or fix rules.py")
    return names


OPEN, CONTEXT, ESCALATED, AGREED, VETOED, CLOSED, TIMED_OUT = _states(
    "open", "context", "escalated", "agreed", "vetoed", "closed", "timed_out")
RESOLVING: Dict[str, str] = {name.split(".", 1)[1]: name for name in engine.STATES if "." in name}
BEFORE_RESOLVING = (OPEN, CONTEXT)

PARTY_LIMIT = {"peers": 5, "debate": 4, "first_come": 8, "pareto": 5}
SWITCHABLE = ("peers", "debate", "first_come")
STRICTER_FIRST = ("debate", "peers", "first_come", "pareto")
PENDING, ADOPTED, REJECTED = "pending", "adopted", "rejected"

Plan = Tuple[dict, ...]


class Offer(NamedTuple):
    by: str
    message: Optional[str]
    plan: Plan


class Outcome(NamedTuple):
    decided_by: str
    decider: Optional[str]
    provisional: bool
    plan: Plan
    source: Optional[str]


class Act(NamedTuple):
    id: str
    actor: str
    name: str
    text: str
    plan: Optional[Plan]
    mode: Optional[str]
    step: Optional[int]
    in_reply_to: Optional[str]
    has_data: bool


class Facts(NamedTuple):
    parties: Tuple[str, ...]
    present: FrozenSet[str]
    now: int
    fresh_deadline_ms: int


class DecisionState(NamedTuple):
    id: str
    thread: str
    space: str
    question: str
    mode: str
    mode_set_by: str
    controller: Optional[str]
    phase: str
    per_party_messages: int
    rounds: int
    deadline_ms: int
    quota_used: Mapping[str, int]
    standing: FrozenSet[str]
    vetoes: int
    mode_changes: int
    escalated_ms: Optional[int]
    ctx: FrozenSet[str]
    proposal: Optional[Offer]
    accepted: FrozenSet[str]
    rnd: int
    argued: FrozenSet[str]
    spoke: FrozenSet[str]
    positions: Mapping[str, Offer]
    suggestion: Optional[Offer]
    suggestion_state: Optional[str]
    plan: Optional[Offer]
    votes: Mapping[str, str]
    latest: Optional[Offer]
    outcome: Optional[Outcome]
    agreed_ms: Optional[int]
    vetoed_ms: Optional[int]
    reopens: int
    closed_as: Optional[str]


def wire_phase(phase: str) -> str:
    return phase.split(".", 1)[0]


def check_limit(mode: str, parties: Tuple[str, ...]) -> None:
    if not 2 <= len(parties) <= PARTY_LIMIT[mode]:
        raise PastorError("invalid_input",
                          f"a {mode} decision takes 2 to {PARTY_LIMIT[mode]} parties, not {len(parties)}",
                          "Debate holds up to 4 positions, peers and pareto up to 5, first come up to 8 (D19).")


def opened(*, decision: str, thread: str, space: str, question: str, mode: str, mode_set_by: str,
           controller: Optional[str], parties: Tuple[str, ...], per_party_messages: int, rounds: int,
           deadline_ms: int) -> DecisionState:
    check_limit(mode, parties)
    if controller is not None and controller not in parties:
        raise PastorError("invalid_input", f"the controller {controller} is not a party",
                          "The controller is the first claimant, one of the thread's parties.")
    if mode == "first_come" and controller is None:
        controller = parties[0]
    return DecisionState(
        id=decision, thread=thread, space=space, question=question, mode=mode, mode_set_by=mode_set_by,
        controller=controller, phase=engine.INITIAL, per_party_messages=per_party_messages, rounds=rounds,
        deadline_ms=deadline_ms, quota_used={}, standing=frozenset(parties), vetoes=0, mode_changes=0,
        escalated_ms=None, ctx=frozenset(), proposal=None, accepted=frozenset(), rnd=0, argued=frozenset(),
        spoke=frozenset(), positions={}, suggestion=None, suggestion_state=None, plan=None, votes={}, latest=None,
        outcome=None, agreed_ms=None, vetoed_ms=None, reopens=0, closed_as=None)


def _move(d: DecisionState, event: str, to: Optional[str] = None) -> DecisionState:
    if engine.next(d.phase, event) is None:
        raise PastorError("invalid_state", f"a decision in {wire_phase(d.phase)} cannot take {event.lower()}",
                          "Read the decision's phase with /v1/threads/show and act on that.")
    return d._replace(phase=to or engine.next(d.phase, event))


def fresh_round(d: DecisionState, facts: Facts) -> DecisionState:
    return d._replace(proposal=None, accepted=frozenset(), quota_used={}, rnd=0, argued=frozenset(), suggestion=None,
                      suggestion_state=None, plan=None, votes={}, standing=frozenset(facts.parties),
                      deadline_ms=facts.fresh_deadline_ms)


def everyone_accepted(accepted: FrozenSet[str], parties: Tuple[str, ...]) -> bool:
    return accepted >= set(parties)


def suggestion_answered(d: DecisionState) -> bool:
    return d.suggestion_state != PENDING


def _outcome(decided_by: str, decider: Optional[str], offer: Optional[Offer], provisional: bool = False) -> Outcome:
    return Outcome(decided_by, decider, provisional, offer.plan if offer else (), offer.message if offer else None)


def _agree(d: DecisionState, event: str, outcome: Outcome, now: int) -> DecisionState:
    return _move(d, event)._replace(outcome=outcome, agreed_ms=now)


def _resolving(d: DecisionState) -> None:
    if d.phase != RESOLVING[d.mode]:
        raise PastorError("invalid_state", f"the decision is {wire_phase(d.phase)}, not resolving",
                          "Share your context first, or read the decision's phase with /v1/threads/show.")


def _needs_plan(a: Act) -> Plan:
    if not a.plan:
        raise PastorError("invalid_input", f"$.data: {a.name} carries a plan@1 or task_plan@1 value",
                          "Put the plan's steps in data, so the record holds exactly what was agreed (D12).")
    return a.plan


def _spend(d: DecisionState, actor: str) -> Dict[str, int]:
    used = d.quota_used.get(actor, 0)
    if used >= d.per_party_messages:
        raise PastorError("invalid_state", f"{actor} has used its {d.per_party_messages} counted messages",
                          "Accept, escalate, or wait for the deadline to hand the decision to the owners (D13).")
    return {**d.quota_used, actor: used + 1}


def _controller_only(d: DecisionState, a: Act) -> None:
    if a.actor != d.controller:
        raise PastorError("act_not_allowed", f"only the controller {d.controller} may {a.name} in first come",
                          "Suggest instead; the controller answers each suggestion before it decides.")


def _share_context(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    if d.phase not in BEFORE_RESOLVING:
        raise PastorError("invalid_state", f"context exchange is over: the decision is {wire_phase(d.phase)}",
                          "Act in the decision's mode, or send more context with pastor_send.")
    if a.actor in d.ctx:
        raise PastorError("invalid_state", f"{a.actor} already shared its context",
                          "Send more context with pastor_send; the decision waits for the other parties.")
    d = d._replace(ctx=d.ctx | {a.actor})
    if d.phase == OPEN:
        d = _move(d, "SHARE_CONTEXT")
    if d.ctx >= set(facts.parties):
        d = _move(d, "ALL_SHARED", RESOLVING[d.mode])._replace(standing=frozenset(facts.parties))
    return d


def _stated(d: DecisionState, a: Act) -> Tuple[DecisionState, Offer]:
    offer = Offer(a.actor, a.id, _needs_plan(a))
    return d._replace(spoke=d.spoke | {a.actor}, positions={**d.positions, a.actor: offer}, latest=offer), offer


def _put_forward(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    _needs_plan(a)
    if d.proposal is not None and d.proposal.by == a.actor:
        raise PastorError("invalid_state", f"{a.actor}'s proposal is already on the table",
                          "Wait for the others to accept or counter, or withdraw it.")
    quota_used = _spend(d, a.actor)
    d, offer = _stated(d, a)
    return d._replace(proposal=offer, accepted=frozenset({a.actor}), quota_used=quota_used)


def _accept(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    if a.has_data:
        raise PastorError("invalid_input", "$.data: an accept carries no conditions (D12)",
                          "Send a counter with the changed plan instead.")
    if d.proposal is None:
        raise PastorError("invalid_state", "no proposal is on the table", "Propose a plan first.")
    if a.in_reply_to not in (None, d.proposal.message):
        raise PastorError("invalid_state", f"{a.in_reply_to} is no longer the proposal on the table",
                          f"Read the thread and accept {d.proposal.message}, or counter it.")
    if a.actor in d.accepted:
        raise PastorError("invalid_state", f"{a.actor} already accepted this proposal", "Wait for the other parties.")
    d = d._replace(accepted=d.accepted | {a.actor})
    if everyone_accepted(d.accepted, facts.parties):
        return _agree(d, "AGREE", _outcome("parties", None, d.proposal), facts.now)
    return d


def _withdraw(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    if d.proposal is None or d.proposal.by != a.actor:
        raise PastorError("invalid_state", f"{a.actor} has no proposal on the table",
                          "Only a proposal's author withdraws it.")
    return d._replace(proposal=None, accepted=frozenset())


def _escalate(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    return _move(d, "ESCALATE")._replace(escalated_ms=facts.now)


def _argue(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    _needs_plan(a)
    if a.actor not in d.standing:
        raise PastorError("invalid_state", f"{a.actor} conceded and no longer argues", "Wait for the debate to end.")
    if a.actor in d.argued:
        raise PastorError("invalid_state", f"{a.actor} already argued this round",
                          "Each standing party argues once per round; wait for the others.")
    if d.rnd >= d.rounds:
        raise PastorError("invalid_state", f"all {d.rounds} rounds are over",
                          "Concede, or wait: the hub escalates the debate to the owners.")
    d, _ = _stated(d, a)
    argued = d.argued | {a.actor}
    d = d._replace(argued=argued)
    if argued >= d.standing:
        d = d._replace(argued=frozenset(), rnd=d.rnd + 1)
    return d


def _concede(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    if a.actor not in d.standing:
        raise PastorError("invalid_state", f"{a.actor} already conceded", "Wait for the debate to end.")
    unheard = sorted(d.standing - {a.actor} - d.spoke)
    if unheard:
        raise PastorError("invalid_state", f"{', '.join(unheard)} has not stated a position yet",
                          "A party concedes only after hearing every other standing position (D14).")
    standing, argued = d.standing - {a.actor}, d.argued - {a.actor}
    d = d._replace(standing=standing, argued=argued)
    if len(standing) == 1:
        winner = next(iter(standing))
        return _agree(d, "AGREE", _outcome("parties", winner, d.positions[winner]), facts.now)
    if standing and argued >= standing:
        d = d._replace(argued=frozenset(), rnd=d.rnd + 1)
    return d


def _suggest(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    if a.actor == d.controller:
        raise PastorError("act_not_allowed", "the controller decides and does not suggest",
                          "Decide, or adopt or reject the waiting suggestion.")
    _needs_plan(a)
    if d.suggestion_state == PENDING:
        raise PastorError("invalid_state", "a suggestion is already waiting for the controller",
                          "Wait until the controller adopts or rejects it.")
    quota_used = _spend(d, a.actor)
    d, offer = _stated(d, a)
    return d._replace(suggestion=offer, suggestion_state=PENDING, quota_used=quota_used)


def _answer_suggestion(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    _controller_only(d, a)
    if d.suggestion_state != PENDING:
        raise PastorError("invalid_state", "no suggestion is waiting", "Decide, or wait for a suggestion.")
    if a.name == "adopt":
        return d._replace(suggestion_state=ADOPTED, plan=d.suggestion, latest=d.suggestion)
    return d._replace(suggestion_state=REJECTED)


def _decide(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    _controller_only(d, a)
    if not suggestion_answered(d):
        raise PastorError("invalid_state", "a suggestion is waiting for an answer",
                          "Adopt or reject it before deciding.")
    plan = Offer(a.actor, a.id, a.plan) if a.plan else d.plan
    return _agree(d._replace(plan=plan), "AGREE", _outcome("controller", d.controller, plan), facts.now)


def _switchable(d: DecisionState, facts: Facts, mode: str) -> None:
    if d.mode_changes:
        raise PastorError("invalid_state", "the mode already changed once", "A decision changes its mode once (D11).")
    if mode not in SWITCHABLE or mode == d.mode:
        raise PastorError("invalid_input", f"$.data: cannot switch a {d.mode} decision to {mode}",
                          f"Name another of {', '.join(SWITCHABLE)}.")
    check_limit(mode, facts.parties)


def switch_mode(d: DecisionState, facts: Facts, mode: str, by: str) -> DecisionState:
    _switchable(d, facts, mode)
    d = _move(d, "CHANGE_MODE", RESOLVING[mode])
    return fresh_round(d, facts)._replace(mode=mode, mode_set_by=by, mode_changes=1,
                                          controller=d.controller or facts.parties[0])


def _change_mode(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    if a.mode is None:
        raise PastorError("invalid_input", "$.data: change_mode names a mode, as {\"mode\": \"debate\"}",
                          f"Name one of {', '.join(SWITCHABLE)}.")
    _switchable(d, facts, a.mode)
    votes = {**d.votes, a.actor: a.mode}
    if all(votes.get(party) == a.mode for party in facts.parties):
        return switch_mode(d, facts, a.mode, "parties")
    return d._replace(votes=votes)


RESOLVING_ACTS = {
    "propose": _put_forward, "counter": _put_forward, "amend": _put_forward, "accept": _accept,
    "withdraw": _withdraw, "escalate": _escalate, "argue": _argue, "concede": _concede, "suggest": _suggest,
    "adopt": _answer_suggestion, "reject": _answer_suggestion, "decide": _decide, "change_mode": _change_mode,
}


def act(d: DecisionState, facts: Facts, a: Act) -> DecisionState:
    if a.name not in ACTS_BY_MODE[d.mode]:
        raise PastorError("act_not_allowed", f"{a.name} is not an act of {d.mode} mode",
                          f"In {d.mode} mode the acts are {', '.join(ACTS_BY_MODE[d.mode])}.")
    if a.name == "share_context":
        return _share_context(d, facts, a)
    _resolving(d)
    return RESOLVING_ACTS[a.name](d, facts, a)


def sync(d: DecisionState, facts: Facts) -> DecisionState:
    if d.phase in BEFORE_RESOLVING and d.standing != set(facts.parties):
        return d._replace(standing=frozenset(facts.parties))
    if d.phase == RESOLVING[d.mode] and not d.ctx >= set(facts.parties):
        return fresh_round(_move(d, "PARTY_JOINS_WITH_CONSENT"), facts)
    return d


def reopen(d: DecisionState, facts: Facts) -> DecisionState:
    if d.vetoes != 1:
        raise PastorError("invalid_state", "an owner reopens a decision once, after its first veto",
                          "This decision closes as vetoed.")
    d = _move(d, "REOPEN")
    return fresh_round(d, facts)._replace(ctx=frozenset(), outcome=None, agreed_ms=None, vetoed_ms=None,
                                          reopens=d.reopens + 1)


def _owner_mode(d: DecisionState, facts: Facts, mode: Optional[str]) -> DecisionState:
    if d.phase in BEFORE_RESOLVING:
        if d.mode_set_by == "policy":
            raise PastorError("forbidden", "the space's policy set this decision's mode",
                              "Policy outranks owners (D11).")
        if mode not in RESOLVING:
            raise PastorError("invalid_input", f"$.value: {mode} is not a mode", f"Name one of {', '.join(RESOLVING)}.")
        if d.mode_set_by == "owners" and STRICTER_FIRST.index(d.mode) < STRICTER_FIRST.index(mode):
            mode = d.mode
        check_limit(mode, facts.parties)
        controller = d.controller or (facts.parties[0] if mode == "first_come" else None)
        return d._replace(mode=mode, mode_set_by="owners", controller=controller)
    if d.phase == RESOLVING[d.mode]:
        return switch_mode(d, facts, mode, "owners")
    raise PastorError("invalid_state", f"the mode of a {wire_phase(d.phase)} decision cannot change",
                      "Owners set the mode before or while the parties resolve.")


def owner_choice(d: DecisionState, facts: Facts, owner: str, choice: str, plan: Optional[Plan],
                 mode: Optional[str]) -> DecisionState:
    if choice == "decide":
        named = Offer(owner, None, plan) if plan is not None else d.latest
        return _agree(d, "OWNERS_DECIDE", _outcome("owners", owner, named), facts.now)
    if choice == "veto":
        return _move(d, "VETO")._replace(vetoes=d.vetoes + 1, vetoed_ms=facts.now)
    if choice == "reopen":
        return reopen(d, facts)
    return _owner_mode(d, facts, mode)


def hub_step(d: DecisionState, facts: Facts, *, veto_window_ms: int, owner_silence_ms: int) -> Optional[DecisionState]:
    if d.phase in BEFORE_RESOLVING or d.phase == RESOLVING[d.mode]:
        if facts.now >= d.deadline_ms:
            if not facts.present >= set(facts.parties):
                return _move(d, "DEADLINE", TIMED_OUT)
            if d.mode == "first_come" and d.phase == RESOLVING[d.mode] and suggestion_answered(d):
                outcome = _outcome("controller", d.controller, d.plan)
                return _move(d, "DEADLINE", AGREED)._replace(outcome=outcome, agreed_ms=facts.now)
            return _move(d, "DEADLINE", ESCALATED)._replace(escalated_ms=facts.now)
        if d.phase == RESOLVING["debate"] and d.rnd >= d.rounds:
            return _move(d, "ESCALATE")._replace(escalated_ms=facts.now)
        if d.phase == RESOLVING["pareto"]:
            return _move(d, "NO_LEADER", RESOLVING["peers"])._replace(mode="peers")
        return None
    if d.phase == ESCALATED and facts.now >= (d.escalated_ms or 0) + owner_silence_ms:
        return _agree(d, "OWNERS_SILENT_RULE", _outcome("rule", None, d.latest, provisional=True), facts.now)
    if d.phase == AGREED and facts.now >= (d.agreed_ms or 0) + veto_window_ms:
        return _move(d, "RECORD_WRITTEN")._replace(closed_as="record")
    if d.phase == VETOED and (d.vetoes > 1 or facts.now >= (d.vetoed_ms or 0) + owner_silence_ms):
        return _move(d, "CLOSE")._replace(closed_as="vetoed")
    return None


def next_step(plan: Plan, steps_done: Tuple[int, ...], actor: str, step: Optional[int]) -> int:
    mine = [s["step"] for s in plan if s["agent"] == actor and s["step"] not in steps_done]
    if step is None:
        if not mine:
            raise PastorError("invalid_state", f"{actor} has no open step in this plan", "Read the record's plan.")
        step = min(mine)
    owner = next((s["agent"] for s in plan if s["step"] == step), None)
    if owner is None:
        raise PastorError("invalid_input", f"$.data: the plan has no step {step}", "Name a step of the record's plan.")
    if owner != actor:
        raise PastorError("forbidden", f"step {step} is {owner}'s", "Mark only your own steps done.")
    if step in steps_done:
        raise PastorError("invalid_state", f"step {step} is already done", "Mark your next step done.")
    waiting = sorted(s["step"] for s in plan if s["step"] < step and s["step"] not in steps_done)
    if waiting:
        raise PastorError("invalid_state", f"step {waiting[0]} is not done yet", "Plan steps finish in order.")
    return step


def _offer(raw: Optional[dict]) -> Optional[Offer]:
    return Offer(raw["by"], raw["message"], tuple(raw["plan"])) if raw else None


def _offer_json(offer: Optional[Offer]) -> Optional[dict]:
    return {"by": offer.by, "message": offer.message, "plan": list(offer.plan)} if offer else None


def to_state(d: DecisionState) -> dict:
    outcome = d.outcome._replace(plan=list(d.outcome.plan))._asdict() if d.outcome else None
    return {"space": d.space, "ctx": sorted(d.ctx), "proposal": _offer_json(d.proposal), "accepted": sorted(d.accepted),
            "rnd": d.rnd, "argued": sorted(d.argued), "spoke": sorted(d.spoke),
            "positions": {who: _offer_json(o) for who, o in sorted(d.positions.items())},
            "suggestion": _offer_json(d.suggestion), "suggestion_state": d.suggestion_state,
            "plan": _offer_json(d.plan), "votes": dict(sorted(d.votes.items())), "latest": _offer_json(d.latest),
            "outcome": outcome, "agreed_ms": d.agreed_ms, "vetoed_ms": d.vetoed_ms, "reopens": d.reopens,
            "closed_as": d.closed_as}


def from_row(row: Mapping, quota_used: Mapping[str, int], standing: Tuple[str, ...], state: Mapping) -> DecisionState:
    outcome = state.get("outcome")
    return DecisionState(
        id=row["id"], thread=row["thread"], space=state["space"], question=row["question"], mode=row["mode"],
        mode_set_by=row["mode_set_by"], controller=row["controller"], phase=row["phase"],
        per_party_messages=row["per_party_messages"], rounds=row["rounds"], deadline_ms=row["deadline_ms"],
        quota_used=dict(quota_used), standing=frozenset(standing), vetoes=row["vetoes"],
        mode_changes=row["mode_changes"], escalated_ms=row["escalated_ms"], ctx=frozenset(state["ctx"]),
        proposal=_offer(state["proposal"]), accepted=frozenset(state["accepted"]), rnd=state["rnd"],
        argued=frozenset(state["argued"]), spoke=frozenset(state["spoke"]),
        positions={who: _offer(o) for who, o in state["positions"].items()}, suggestion=_offer(state["suggestion"]),
        suggestion_state=state["suggestion_state"], plan=_offer(state["plan"]), votes=dict(state["votes"]),
        latest=_offer(state["latest"]), outcome=Outcome(**{**outcome, "plan": tuple(outcome["plan"])}) if outcome else None,
        agreed_ms=state["agreed_ms"], vetoed_ms=state["vetoed_ms"], reopens=state["reopens"],
        closed_as=state["closed_as"])
