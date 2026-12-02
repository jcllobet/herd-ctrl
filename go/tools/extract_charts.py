"""Dump the Python reference's state machines to spec/charts/*.json.

Run: python3 tools/extract_charts.py ../pastor-v2/src
The task chart drops Board's own states and events: in the protocol nothing outside the hub moves a task.
"""
import importlib
import json
import sys
from pathlib import Path

ref = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ref))
out = Path(__file__).resolve().parents[1] / "spec" / "charts"

SOURCES = {
    "receipt": "hub.delivery.receipts",
    "ask": "hub.delivery.ask_chart",
    "intent": "hub.intents.chart",
    "coordination": "hub.conflicts.chart",
    "handoff": "hub.watcher.chart",
    "presence": "hub.registry.presence",
    "member": "hub.network.members",
    "decision": "hub.decisions.engine",
}


def dump(name, states, initial, final, transitions, guards=None, source=""):
    events = sorted({e for moves in transitions.values() for e in moves})
    for state, moves in transitions.items():
        assert state in states, (name, state)
        for event, to in moves.items():
            assert to in states, (name, state, event, to)
    chart = {"name": name, "source": source, "initial": initial, "final": list(final), "states": list(states),
             "events": events, "transitions": {s: dict(transitions.get(s, {})) for s in states},
             "guards": guards or {}}
    (out / f"{name}.json").write_text(json.dumps(chart, indent=2) + "\n")


for name, module in SOURCES.items():
    m = importlib.import_module(module)
    dump(name, m.STATES, m.INITIAL, m.FINAL, m.TRANSITIONS, getattr(m, "GUARDS", {}), module.replace(".", "/") + ".py")

task = importlib.import_module("hub.board.chart")
board_only = {"taken", "failed"}
states = [s for s in task.STATES if s not in board_only]
moves = {s: {e: t for e, t in task.HUB_MOVES[s].items() if not e.startswith("BOARD_")} for s in states}
moves["ready"]["CANCEL"] = "canceled"
moves["working"]["CANCEL"] = "canceled"
moves["checkin"]["CANCEL"] = "canceled"
moves["paused"]["CANCEL"] = "canceled"
dump("task", states, task.INITIAL, task.FINAL, moves, {}, "hub/board/chart.py, Board events removed, CANCEL by a reader added")
suggestion = task.SUGGESTION_MOVES
dump("suggestion", list(suggestion), "suggested", ["accepted", "withdrawn"], suggestion, {}, "hub/board/chart.py")

wake = {"queued": {"HAND_OVER": "handed", "CLAIM": "claimed", "DEADLINE": "expired"},
        "handed": {"CLAIM": "claimed", "REDELIVER": "queued", "DEADLINE": "expired"},
        "claimed": {}, "expired": {}}
dump("wake", list(wake), "queued", ["claimed", "expired"], wake, {}, "hub/delivery/wakes.py (implicit, read from its SQL)")

usage = {"ok": {"WARNING_LINE": "low", "HARD_LIMIT": "limited"},
         "low": {"HARD_LIMIT": "limited", "RESUMED": "ok"},
         "limited": {"WINDOW_RESETS": "ok", "TURN_OK": "ok"}}
dump("usage", list(usage), "ok", [], usage, {"ok": {"WARNING_LINE": "90% of a window used with more than 15 minutes to its reset"}},
     "local/daemon (low) and hub/registry (ok, limited)")
print("\n".join(sorted(p.name for p in out.glob("*.json"))))
