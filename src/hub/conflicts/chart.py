from typing import Literal, Optional

State = Literal["plans", "owner_decides", "debate", "pareto", "owners_asked", "settled"]
Event = Literal[
    "APART",
    "SHAPE",
    "CLASH",
    "SAME_TASK",
    "ACCEPT",
    "CONTEST",
    "AGREE",
    "DEADLINE_OWNERS",
    "DEADLINE_PARETO",
    "JUDGE_PICK",
    "NO_SCORES",
    "OWNERS_DECIDE",
    "SILENT_24H",
    "OVERRIDE",
]

STATES: tuple[State, ...] = ("plans", "owner_decides", "debate", "pareto", "owners_asked", "settled")
INITIAL: State = "plans"
FINAL: tuple[State, ...] = ("settled",)
LADDER: tuple[State, ...] = ("owner_decides", "debate", "pareto", "owners_asked")

TRANSITIONS: dict[State, dict[Event, State]] = {
    "plans": {
        "APART": "settled",
        "SHAPE": "settled",
        "CLASH": "owner_decides",
        "SAME_TASK": "settled",
        "OVERRIDE": "settled",
    },
    "owner_decides": {
        "ACCEPT": "settled",
        "CONTEST": "debate",
        "OVERRIDE": "settled",
    },
    "debate": {
        "AGREE": "settled",
        "DEADLINE_OWNERS": "owners_asked",
        "DEADLINE_PARETO": "pareto",
        "OVERRIDE": "settled",
    },
    "pareto": {
        "JUDGE_PICK": "settled",
        "NO_SCORES": "owners_asked",
        "OVERRIDE": "settled",
    },
    "owners_asked": {
        "OWNERS_DECIDE": "settled",
        "SILENT_24H": "settled",
        "OVERRIDE": "settled",
    },
    "settled": {},
}


def next(state: State, event: Event) -> Optional[State]:
    return TRANSITIONS.get(state, {}).get(event)
