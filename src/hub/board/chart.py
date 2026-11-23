from typing import Dict, Literal, Optional, Tuple

State = Literal["suggested", "declined", "ready", "working", "checkin", "blocked", "paused", "offered", "taken",
                "completed", "failed", "canceled"]
Event = Literal["CLAIM", "SLICE_END", "CHECKIN", "COMPLETE", "ASK_HUMAN", "ANSWERED", "PAUSE", "LEASE_LAPSED",
                "MEMBER_REMOVED", "ACCESS_LOST", "RESUME", "OFFER", "VETO", "OFFER_EXPIRED", "CLAIM_HANDOFF", "PARK_DEADLINE",
                "ACCEPT", "DECLINE", "WITHDRAW", "RESUBMIT",
                "BOARD_READY", "BOARD_TAKEN", "BOARD_BLOCKED", "BOARD_COMPLETED", "BOARD_FAILED", "BOARD_CANCELED"]
Actor = Literal["hub", "reader", "submitter", "member", "outside"]

STATES: Tuple[State, ...] = ("suggested", "declined", "ready", "working", "checkin", "blocked", "paused", "offered",
                             "taken", "completed", "failed", "canceled")
INITIAL: State = "ready"
SUGGESTED: State = "suggested"
FINAL: Tuple[State, ...] = ("completed", "canceled")
RUNNING: Tuple[State, ...] = ("working", "checkin")
STOPPED: Tuple[State, ...] = ("paused", "offered")
STOPS = {"PAUSE": "paused", "LEASE_LAPSED": "paused", "MEMBER_REMOVED": "paused", "ACCESS_LOST": "paused"}
BOARD: Dict[Event, State] = {"BOARD_READY": "ready", "BOARD_TAKEN": "taken", "BOARD_BLOCKED": "blocked",
                             "BOARD_COMPLETED": "completed", "BOARD_FAILED": "failed", "BOARD_CANCELED": "canceled"}
BOARD_STATES: Dict[str, Event] = {"ready": "BOARD_READY", "waiting": "BOARD_BLOCKED", "blocked": "BOARD_BLOCKED",
                                  "claimed": "BOARD_TAKEN", "completed": "BOARD_COMPLETED", "failed": "BOARD_FAILED",
                                  "canceled": "BOARD_CANCELED"}
SHOWN_ON_BOARD: Dict[State, Event] = {"declined": "BOARD_FAILED"}
HUB_MOVES: Dict[State, Dict[Event, State]] = {
    "suggested": {"ACCEPT": "ready", "DECLINE": "declined", "WITHDRAW": "canceled", "BOARD_FAILED": "declined"},
    "declined": {"RESUBMIT": "suggested", "WITHDRAW": "canceled"},
    "ready": {"CLAIM": "working"},
    "working": {"SLICE_END": "checkin", "CHECKIN": "working", "COMPLETE": "completed", "ASK_HUMAN": "blocked",
                **STOPS},
    "checkin": {"CHECKIN": "working", "COMPLETE": "completed", "ASK_HUMAN": "blocked", **STOPS},
    "blocked": {"ANSWERED": "ready"},
    "paused": {"RESUME": "working", "OFFER": "offered", "PARK_DEADLINE": "ready"},
    "offered": {"CLAIM_HANDOFF": "working", "RESUME": "working", "VETO": "paused", "OFFER_EXPIRED": "paused"},
    "taken": {}, "completed": {}, "failed": {}, "canceled": {},
}
TRANSITIONS: Dict[State, Dict[Event, State]] = {
    state: {**({} if state in FINAL else {event: to for event, to in BOARD.items() if to != state}), **moves}
    for state, moves in HUB_MOVES.items()
}
FOLLOWED: Tuple[Actor, ...] = ("hub", "reader")
ON_A_SUGGESTION: Dict[Tuple[State, str], Dict[Actor, Event]] = {
    ("suggested", "canceled"): {"submitter": "WITHDRAW"},
    ("declined", "canceled"): {"submitter": "WITHDRAW"},
    ("declined", "ready"): {"submitter": "RESUBMIT", "reader": "RESUBMIT", "hub": "RESUBMIT"},
}
NOT_APPLIED = "NOT_APPLIED"

SUGGESTION_MOVES: Dict[str, Dict[str, str]] = {
    "suggested": {"ACCEPT": "accepted", "DECLINE": "declined", "WITHDRAW": "withdrawn"},
    "declined": {"RESUBMIT": "suggested", "WITHDRAW": "withdrawn"},
    "accepted": {}, "withdrawn": {},
}
SUGGESTION_OF: Dict[Event, str] = {"ACCEPT": "ACCEPT", "DECLINE": "DECLINE", "WITHDRAW": "WITHDRAW", "RESUBMIT": "RESUBMIT",
                                   "BOARD_READY": "ACCEPT", "BOARD_TAKEN": "ACCEPT", "BOARD_BLOCKED": "ACCEPT",
                                   "BOARD_FAILED": "DECLINE", "BOARD_CANCELED": "DECLINE"}


def next(state: State, event: Event) -> Optional[State]:
    return TRANSITIONS.get(state, {}).get(event)


def settled(state: State, board_state: str) -> bool:
    event = BOARD_STATES[board_state]
    return state in FINAL or state == BOARD[event] or SHOWN_ON_BOARD.get(state) == event


def follow(state: State, board_state: str, held_by_the_hub: bool, by: Actor = "hub") -> Optional[str]:
    if (board_state == "claimed" and held_by_the_hub) or settled(state, board_state):
        return None
    own = ON_A_SUGGESTION.get((state, board_state), {}).get(by)
    if own is not None:
        return own
    return BOARD_STATES[board_state] if by in FOLLOWED else NOT_APPLIED


def suggestion_next(state: str, task_event: str) -> Optional[str]:
    return SUGGESTION_MOVES[state].get(SUGGESTION_OF.get(task_event, ""))
