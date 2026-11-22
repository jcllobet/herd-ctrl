from typing import Dict, Literal, Optional, Tuple

State = Literal["ready", "working", "checkin", "blocked", "paused", "offered", "taken", "completed", "failed", "canceled"]
Event = Literal["CLAIM", "SLICE_END", "CHECKIN", "COMPLETE", "ASK_HUMAN", "ANSWERED", "PAUSE", "LEASE_LAPSED",
                "MEMBER_REMOVED", "ACCESS_LOST", "RESUME", "OFFER", "VETO", "OFFER_EXPIRED", "CLAIM_HANDOFF", "PARK_DEADLINE",
                "BOARD_READY", "BOARD_TAKEN", "BOARD_BLOCKED", "BOARD_COMPLETED", "BOARD_FAILED", "BOARD_CANCELED"]

STATES: Tuple[State, ...] = ("ready", "working", "checkin", "blocked", "paused", "offered", "taken", "completed", "failed",
                             "canceled")
INITIAL: State = "ready"
FINAL: Tuple[State, ...] = ("completed", "canceled")
RUNNING: Tuple[State, ...] = ("working", "checkin")
STOPPED: Tuple[State, ...] = ("paused", "offered")
HELD_ON_BOARD: Tuple[State, ...] = RUNNING + STOPPED
STOPS = {"PAUSE": "paused", "LEASE_LAPSED": "paused", "MEMBER_REMOVED": "paused", "ACCESS_LOST": "paused"}
BOARD: Dict[Event, State] = {"BOARD_READY": "ready", "BOARD_TAKEN": "taken", "BOARD_BLOCKED": "blocked",
                             "BOARD_COMPLETED": "completed", "BOARD_FAILED": "failed", "BOARD_CANCELED": "canceled"}
BOARD_STATES: Dict[str, Event] = {"ready": "BOARD_READY", "waiting": "BOARD_BLOCKED", "blocked": "BOARD_BLOCKED",
                                  "claimed": "BOARD_TAKEN", "completed": "BOARD_COMPLETED", "failed": "BOARD_FAILED",
                                  "canceled": "BOARD_CANCELED"}
HUB_MOVES: Dict[State, Dict[Event, State]] = {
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
    state: {**moves, **({} if state in FINAL else {event: to for event, to in BOARD.items() if to != state})}
    for state, moves in HUB_MOVES.items()
}


def next(state: State, event: Event) -> Optional[State]:
    return TRANSITIONS.get(state, {}).get(event)


def follow(state: State, board_state: str, held_by_the_hub: bool) -> Optional[Event]:
    if board_state == "claimed" and held_by_the_hub:
        return None
    event = BOARD_STATES[board_state]
    return None if state == BOARD[event] or state in FINAL else event
