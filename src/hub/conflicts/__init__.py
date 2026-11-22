import json
from typing import Iterable, List, NamedTuple, Optional, Tuple

from hub import decisions, delivery
from hub.conflicts import detector
from hub.db import transaction
from hub.events import append
from contract.platform import new_id, now_ms

HOLD_CAP_MS = 60 * 60_000
TOUCH_LIVE_MS = 15 * 60_000
BREAKING = ("signature", "delete_or_rename")
SEVERITY = "breaking"
OPEN = tuple(s for s in detector.STATES if s not in detector.FINAL)
PLANNED = ("decided", "enforced")
DECISION_EVENTS = ("decision.escalated", "decision.made", "decision.step_done")
LAST_STEP_DONE = "resolved"
SIGNALS = ("HOLD_CAP", "NO_AGREEMENT", "AGREED", "OWNERS_DECIDE", "OWNERS_SILENT_FIRST_MOVER", "PLAN_STARTS",
           "STEP_DONE", "PEER_GONE")


class Conflict(NamedTuple):
    id: str
    space: str
    file: str
    symbol: str
    severity: str
    first: str
    second: str
    thread: str
    decision: str
    state: str
    hold_until_ms: int
    opened_ms: int


class Mover(NamedTuple):
    agent: str
    since_ms: int
    last_ms: int


_COLUMNS = ("id, space, file, symbol, severity, first_party, second_party, thread, decision, state, "
            "hold_until_ms, opened_ms")


def _conflicts(tx, where: str, args: Iterable) -> List[Conflict]:
    return [Conflict(*row) for row in tx.execute(f"SELECT {_COLUMNS} FROM conflicts WHERE {where}", tuple(args))]


def _open_in(tx, space: str) -> List[Conflict]:
    return _conflicts(tx, f"space = ? AND state IN ({','.join('?' * len(OPEN))}) ORDER BY opened_ms", (space, *OPEN))


def _view(c: Conflict) -> dict:
    return {"conflict": c.id, "symbol": f"{c.file}#{c.symbol}", "severity": c.severity, "first": c.first,
            "second": c.second, "state": c.state}


def _first_movers(tx, space: str, now: int) -> dict:
    ended = {(f, s): at for f, s, at in tx.execute(
        f"SELECT file, symbol, max(updated_ms) FROM conflicts WHERE space = ? "
        f"AND state IN ({','.join('?' * len(detector.FINAL))}) GROUP BY file, symbol", (space, *detector.FINAL))}
    movers: dict = {}
    rows = tx.execute("SELECT file, symbol, agent, at_ms FROM touches WHERE space = ? AND at_ms > ? AND symbol <> '' "
                      "AND kind IN (?, ?) ORDER BY at_ms, id", (space, now - TOUCH_LIVE_MS, *BREAKING))
    for file, symbol, agent, at in rows:
        if at <= ended.get((file, symbol), 0):
            continue
        first = movers.get((file, symbol))
        if first is None:
            movers[(file, symbol)] = Mover(agent, at, at)
        elif first.agent == agent:
            movers[(file, symbol)] = first._replace(last_ms=at)
    return movers


def _thread_signals(tx, c: Conflict) -> Tuple[bool, Optional[dict]]:
    escalated, record = False, None
    rows = tx.execute(f"SELECT type, data FROM events WHERE space = ? AND thread = ? "
                      f"AND type IN ({','.join('?' * len(DECISION_EVENTS))}) ORDER BY id",
                      (c.space, c.thread, *DECISION_EVENTS))
    for kind, data in rows:
        if kind == "decision.escalated":
            escalated = True
        else:
            record = json.loads(data)
    return escalated, record


def _current_step(c: Conflict, record: Optional[dict]) -> Optional[dict]:
    if record is None:
        return None
    done = set(record.get("steps_done", ()))
    return next((step for step in record.get("plan", ())
                 if step.get("agent") in (c.first, c.second) and step.get("step") not in done), None)


def _party_left(tx, c: Conflict) -> bool:
    rows = tx.execute("SELECT data FROM events WHERE space = ? AND type = 'agent.presence' AND actor IN (?, ?) "
                      "AND at_ms >= ?", (c.space, c.first, c.second, c.opened_ms))
    return any(json.loads(data).get("presence") == "offline" for (data,) in rows)


def _move(tx, c: Conflict, target: str) -> Conflict:
    now = now_ms()
    tx.execute("UPDATE conflicts SET state = ?, updated_ms = ? WHERE id = ? AND state = ?", (target, now, c.id, c.state))
    moved = c._replace(state=target)
    append(tx, space=c.space, type="coding.conflict_state", actor="hub", data=_view(moved), thread=c.thread)
    return moved


def _open(tx, space: str, file: str, symbol: str, first: str, second: str) -> Conflict:
    now = now_ms()
    thread = delivery.open_thread(tx, space=space, app="coding.conflict", topic=f"{symbol}() in {file}",
                                 opened_by=second, parties=[first, second])
    decision = decisions.open_decision(tx, thread=thread["id"], space=space,
                                       question=f"How do the signature changes to {symbol}() "
                                       f"in {file} land?", mode="first_come", mode_set_by="policy", controller=first)
    c = Conflict(new_id("c_"), space, file, symbol, SEVERITY, first, second, thread["id"], decision["id"],
                 detector.INITIAL, now + HOLD_CAP_MS, now)
    tx.execute(f"INSERT INTO conflicts({_COLUMNS}, updated_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (*c, now))
    append(tx, space=space, type="coding.conflict_opened", actor="hub", data=_view(c), thread=c.thread)
    return _move(tx, c, detector.next(c.state, "NOTIFIED"))


def _detect(tx, space: str, file: str, symbol: str, agent: str) -> None:
    current = next((c for c in _open_in(tx, space) if (c.file, c.symbol) == (file, symbol)), None)
    if current is not None:
        if agent not in (current.first, current.second):
            delivery.join(tx, thread=current.thread, space=space, agent=agent, role="observer")
        return
    first = _first_movers(tx, space, now_ms()).get((file, symbol))
    if first is not None and first.agent != agent:
        _open(tx, space, file, symbol, first.agent, agent)


def record_touch(tx, caller, touch: dict) -> dict:
    space, agent, file, symbol, kind = caller.space, caller.agent, touch["file"], touch["symbol"], touch["kind"]
    if "denied" in touch:
        append(tx, space=space, type="coding.edit_denied", actor=agent,
               data={"agent": agent, "file": file, "symbol": symbol, "reason": touch["denied"]})
    elif tx.execute("SELECT 1 FROM touches WHERE space = ? AND agent = ? AND file = ? AND symbol = ? AND kind = ? "
                    "AND base_hash = ? AND at_ms > ?", (space, agent, file, symbol, kind, touch["base_hash"],
                                                        now_ms() - TOUCH_LIVE_MS)).fetchone() is None:
        tx.execute("INSERT INTO touches(space, agent, file, symbol, kind, base_hash, at_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (space, agent, file, symbol, kind, touch["base_hash"], now_ms()))
        append(tx, space=space, type="coding.touch", actor=agent,
               data={"agent": agent, "file": file, "symbol": symbol, "kind": kind})
    if symbol and kind in BREAKING:
        _detect(tx, space, file, symbol, agent)
    return hold_state(tx, caller, [file])


def _holds(tx, space: str, now: int) -> List[dict]:
    holds, contested = [], set()
    for c in _open_in(tx, space):
        contested.add((c.file, c.symbol))
        if c.state in PLANNED:
            step = _current_step(c, _thread_signals(tx, c)[1])
            allowed = step["agent"] if step else None
        else:
            step, allowed = None, c.first
        if allowed is not None and now < c.hold_until_ms:
            holds.append({"file": c.file, "symbol": c.symbol, "allowed": allowed, "since_ms": c.opened_ms,
                          "until_ms": c.hold_until_ms, "conflict": c.id, "thread": c.thread, "state": c.state,
                          "step": {"step": step["step"], "does": step.get("does", "")} if step else None})
    for (file, symbol), mover in _first_movers(tx, space, now).items():
        if (file, symbol) not in contested:
            holds.append({"file": file, "symbol": symbol, "allowed": mover.agent, "since_ms": mover.since_ms,
                          "until_ms": mover.last_ms + TOUCH_LIVE_MS, "conflict": None, "thread": None,
                          "state": None, "step": None})
    return holds


def hold_state(tx, caller, files=None) -> dict:
    now = now_ms()
    holds = _holds(tx, caller.space, now)
    if files is not None:
        holds = [h for h in holds if h["file"] in files]
    return {"agent": caller.agent, "space": caller.space, "at_ms": now, "holds": holds}


def _signals(tx, c: Conflict, now: int) -> dict:
    escalated, record = _thread_signals(tx, c)
    rule = record is not None and record.get("decided_by") == "rule"
    return {"HOLD_CAP": now >= c.hold_until_ms, "NO_AGREEMENT": escalated,
            "AGREED": record is not None, "OWNERS_DECIDE": record is not None and not rule,
            "OWNERS_SILENT_FIRST_MOVER": rule, "PLAN_STARTS": record is not None,
            "STEP_DONE": record is not None and _current_step(c, record) is None,
            "PEER_GONE": _party_left(tx, c)}


def _advance(tx, c: Conflict, now: int) -> None:
    while c.state in OPEN:
        signals = _signals(tx, c, now)
        event = next((e for e in SIGNALS if signals[e] and detector.next(c.state, e)), None)
        if event is None:
            return
        target = LAST_STEP_DONE if event == "STEP_DONE" else detector.next(c.state, event)
        c = _move(tx, c, target)


def tick(db) -> None:
    with transaction(db) as tx:
        now = now_ms()
        for c in _conflicts(tx, f"state IN ({','.join('?' * len(OPEN))}) ORDER BY opened_ms", OPEN):
            _advance(tx, c, now)


def _touch_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return record_touch(tx, ctx.caller, body)


def _hold_route(ctx, body: dict) -> dict:
    with transaction(ctx.db, write=False) as tx:
        return hold_state(tx, ctx.caller, body.get("files"))


ROUTES = [
    {"method": "POST", "path": "/v1/touches", "scope": "own",
     "roles": ("agent",), "schema": "touch@1", "handler": _touch_route},
    {"method": "POST", "path": "/v1/hold", "scope": "own",
     "roles": ("agent",), "schema": "hold_request@1", "handler": _hold_route},
]
