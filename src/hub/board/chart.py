from typing import Dict, Literal, Optional, Tuple

State = Literal["ready", "working", "checkin", "blocked", "paused", "offered", "completed"]
Event = Literal["CLAIM", "SLICE_END", "CHECKIN", "COMPLETE", "ASK_HUMAN", "ANSWERED", "PAUSE", "LEASE_LAPSED",
                "MEMBER_REMOVED", "ACCESS_LOST", "RESUME", "OFFER", "VETO", "OFFER_EXPIRED", "CLAIM_HANDOFF", "PARK_DEADLINE"]

STATES: Tuple[State, ...] = ("ready", "working", "checkin", "blocked", "paused", "offered", "completed")
INITIAL: State = "ready"
FINAL: Tuple[State, ...] = ("completed",)
RUNNING: Tuple[State, ...] = ("working", "checkin")
STOPPED: Tuple[State, ...] = ("paused", "offered")
STOPS = {"PAUSE": "paused", "LEASE_LAPSED": "paused", "MEMBER_REMOVED": "paused", "ACCESS_LOST": "paused"}
TRANSITIONS: Dict[State, Dict[Event, State]] = {
    "ready": {"CLAIM": "working"},
    "working": {"SLICE_END": "checkin", "CHECKIN": "working", "COMPLETE": "completed", "ASK_HUMAN": "blocked",
                **STOPS},
    "checkin": {"CHECKIN": "working", "COMPLETE": "completed", "ASK_HUMAN": "blocked", **STOPS},
    "blocked": {"ANSWERED": "ready"},
    "paused": {"RESUME": "working", "OFFER": "offered", "PARK_DEADLINE": "ready"},
    "offered": {"CLAIM_HANDOFF": "working", "RESUME": "working", "VETO": "paused", "OFFER_EXPIRED": "paused"},
    "completed": {},
}


def next(state: State, event: Event) -> Optional[State]:
    return TRANSITIONS.get(state, {}).get(event)
