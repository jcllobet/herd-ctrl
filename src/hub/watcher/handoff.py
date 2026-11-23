import datetime
import json
import os
from typing import Callable, List, NamedTuple, Optional, Tuple

import boardlink
from contract.platform import PastorError, log_event, new_id, now_ms
from hub import delivery, network, registry
from hub.board import chart as task_chart
from hub.board import tasks
from hub.db import transaction
from hub.delivery import wakes
from hub.events import append
from hub.network import sharing
from hub.watcher import chart

CARD_SCHEMA = "pastor.handoff@1"
MAX_HOPS = 3
INTENT_HOOK = ("claude-code", "codex")
USAGE_REASONS = ("usage_limit", "rate_limit", "usage_low")
ALL, OWN, OTHERS = "all", "own", "others"


def _ms(name: str, default_s: int) -> int:
    text = os.environ.get(name, "")
    return int(float(text) * 1000) if text else default_s * 1000


def offer_ms() -> int:
    return _ms("PASTOR_HANDOFF_OFFER_S", 300)


def same_agent_ms() -> int:
    return _ms("PASTOR_SAME_AGENT_S", 900)


class Taker(NamedTuple):
    agent: str
    owner: str
    harness: Optional[str]
    takeover: bool
    presence: str
    presence_ms: int
    usage: str
    utilization: Optional[float]
    member: bool
    reads: bool
    offered: bool
    handed_back: bool
    running: int
    today: int
    terms: sharing.Terms
    holding: int = 0


class Pause(NamedTuple):
    task: str
    space: str
    origin: str
    paused_by: str
    reason: Optional[str]
    epoch: int
    sharing_on: bool
    give: str
    now: int


Rule = Tuple[str, str, Callable[[Taker, Pause], bool]]
RULES: Tuple[Rule, ...] = (
    ("not_a_member", ALL, lambda t, p: t.member),
    ("cannot_read", ALL, lambda t, p: t.reads),
    ("offline", ALL, lambda t, p: t.presence != registry.OFFLINE),
    ("no_intent_hook", ALL, lambda t, p: t.harness in INTENT_HOOK),
    ("offered_in_this_pause", ALL, lambda t, p: not t.offered),
    ("handed_back_in_this_pause", ALL, lambda t, p: not t.handed_back),
    ("usage_not_ok", ALL, lambda t, p: t.usage == "ok"),
    ("takeover_sessions_off", ALL, lambda t, p: not t.takeover or t.terms.sessions == "on"),
    ("session_busy", OWN, lambda t, p: t.takeover or t.presence == "idle"),
    ("takeover_busy", ALL, lambda t, p: not t.takeover or t.holding == 0),
    ("token_sharing_off", OTHERS, lambda t, p: p.sharing_on),
    ("owner_never_gives", OTHERS, lambda t, p: p.give != "never"),
    ("allow_off", OTHERS, lambda t, p: t.terms.take == "on"),
    ("repository_not_listed", OTHERS, lambda t, p: "*" in t.terms.repos or p.space in t.terms.repos),
    ("quiet_hours", OTHERS, lambda t, p: not sharing.quiet(t.terms.quiet_hours, p.now)),
    ("at_once_cap", OTHERS, lambda t, p: t.running < t.terms.at_once),
    ("daily_cap", OTHERS, lambda t, p: t.today < t.terms.daily),
    ("reserve_line", OTHERS, lambda t, p: t.utilization is None or t.utilization < t.terms.reserve),
    ("not_a_takeover_session", OTHERS, lambda t, p: t.takeover),
)


def refusal(taker: Taker, pause: Pause) -> Optional[str]:
    own = taker.owner == pause.origin
    for code, scope, holds in RULES:
        if (scope == ALL or (scope == OWN) == own) and not holds(taker, pause):
            return code
    return None


def rank(taker: Taker, pause: Pause) -> tuple:
    return (taker.owner != pause.origin, taker.utilization is None, taker.utilization or 0.0, taker.presence_ms,
            taker.agent)


def account(tx, owner: str, harness: Optional[str], now: int) -> Tuple[str, Optional[float]]:
    row = tx.execute("SELECT state, utilization, resets_at_ms FROM usage_accounts WHERE owner = ? AND harness = ?",
                     (owner, harness or "none")).fetchone()
    if row is None:
        return "ok", None
    if row["state"] != "ok" and row["resets_at_ms"] is not None and row["resets_at_ms"] <= now:
        return "ok", None
    return row["state"], row["utilization"]


def _pause(tx, row, now: int) -> Pause:
    origin = row["origin"] or network.owner_of(row["paused_by"])
    return Pause(row["id"], row["space"], origin, row["paused_by"], row["paused_reason"], row["epoch"],
                 sharing.sharing_on(tx),
                 sharing.terms_of(tx, origin).give, now)


def _takers(tx, pause: Pause, handoff: Optional[str] = None, agent: Optional[str] = None) -> List[Taker]:
    rows = tx.execute("SELECT id, owner, card, presence, presence_ms, usage, usage_resets_ms FROM agents "
                      "WHERE space = ? AND role = 'agent' AND revoked_ms IS NULL AND id <> ? AND (? IS NULL OR id = ?)",
                      (pause.space, pause.paused_by, agent, agent)).fetchall()
    handed = pause.reason == "handed_back"
    found = []
    for row in rows:
        card, owner = json.loads(row["card"]), row["owner"]
        usage, utilization = account(tx, owner, card.get("harness"), pause.now)
        if row["usage"] == registry.LIMITED and (row["usage_resets_ms"] or pause.now + 1) > pause.now:
            usage = registry.LIMITED
        offered = tx.execute("SELECT 1 FROM handoffs WHERE task = ? AND pause = ? AND agent = ? AND id <> ?",
                             (pause.task, pause.epoch, row["id"], handoff or "")).fetchone() is not None
        running, today = sharing.taken(tx, owner, pause.now)
        found.append(Taker(row["id"], owner, card.get("harness"), bool(card.get("takeover")), row["presence"],
                           row["presence_ms"] or 0, usage, utilization, network.member_of(tx, owner),
                           network.can_read(tx, owner, pause.space), offered,
                           handed and network.owner_of(pause.paused_by) == owner, running, today,
                           sharing.terms_of(tx, owner),
                           tx.execute("SELECT count(*) FROM tasks WHERE controller = ?", (row["id"],)).fetchone()[0]))
    return found


def pick(tx, pause: Pause) -> Tuple[Optional[Taker], List[Tuple[Taker, str]]]:
    judged = [(t, refusal(t, pause)) for t in _takers(tx, pause)]
    fit = sorted((t for t, why in judged if why is None), key=lambda t: rank(t, pause))
    log_event("handoff.pick", task=pause.task, agent=fit[0].agent if fit else None, fit=len(fit),
              refused=len(judged) - len(fit))
    return (fit[0] if fit else None), [(t, why) for t, why in judged if why]


COLUMNS = ("id, task, space, pause, paused_by, owner, agent, taker, state, give, why, record_seq, opens_ms, deadline_ms, "
           "woken_ms, ended, created_ms, updated_ms")


def _row(tx, id: str):
    return tx.execute(f"SELECT {COLUMNS} FROM handoffs WHERE id = ?", (id,)).fetchone()


def _open(tx, task: str):
    return tx.execute(f"SELECT {COLUMNS} FROM handoffs WHERE task = ? AND state = ?", (task, chart.INITIAL)).fetchone()


def view(row) -> dict:
    return {"handoff": row["id"], "task": row["task"], "repo": row["space"], "from": row["paused_by"],
            "owner": row["owner"], "agent": row["agent"], "state": row["state"], "give": row["give"],
            "why": row["why"], "record_seq": row["record_seq"], "opens_ms": row["opens_ms"],
            "deadline_ms": row["deadline_ms"], "ended": row["ended"]}


def _event(tx, row, type: str, actor: str) -> None:
    append(tx, space=row["space"], type=type, actor=actor, data=view(row), thread=row["task"])
    log_event(type, handoff=row["id"], task=row["task"], agent=row["agent"], state=row["state"], ended=row["ended"])


def _move(tx, row, event: str, actor: str, why: Optional[str] = None, **changes):
    to = chart.next(row["state"], event)
    if to is None:
        raise PastorError("invalid_state", f"handoff {row['id']} is {row['state']}",
                          "Read the task with GET /v1/tasks/{id}; this offer is over.")
    sets = {"state": to, "updated_ms": now_ms(), "ended": why or event.lower(), **changes}
    tx.execute(f"UPDATE handoffs SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ? AND state = ?",
               (*sets.values(), row["id"], row["state"]))
    after = _row(tx, row["id"])
    _event(tx, after, f"handoff.{to}", actor)
    if to != "claimed":
        wakes.end_handoff(tx, row["id"], False)
    return after


def _when(ms: Optional[int]) -> str:
    if not ms:
        return "an unknown time"
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime("%H:%M UTC")


WINDOWS = {"five_hour": "5-hour", "seven_day": "7-day"}


def _usage_text(tx, row) -> str:
    if network.owner_of(row["paused_by"]) != row["owner"]:
        return ""
    card = registry.card_of(tx, row["paused_by"]) if "/" in row["paused_by"] else {}
    used = tx.execute("SELECT utilization, window, resets_at_ms FROM usage_accounts WHERE owner = ? AND harness = ?",
                      (network.owner_of(row["paused_by"]), card.get("harness") or "none")).fetchone()
    if used is None or used["utilization"] is None:
        return ""
    window = WINDOWS.get(used["window"] or "", used["window"] or "usage")
    return f" at {round(used['utilization'] * 100)}% of its {window} window, resets {_when(used['resets_at_ms'])}"


def _card(tx, task_row, offer, usage: str) -> str:
    seconds = round(((offer["opens_ms"] or 0) - offer["created_ms"]) / 1000)
    wait = ("once its owner says yes" if offer["opens_ms"] is None else "at once" if seconds <= 0
            else f"in {seconds} s" if seconds < 120 else f"in {round(seconds / 60)} minutes")
    veto = "" if offer["give"] == "auto" else (" Allow it to hand it over." if offer["give"] == "ask"
                                                else " Veto to keep it.")
    line = (f"{offer['paused_by']} paused ({task_row['paused_reason']}{usage}). Task {offer['task']} goes to "
            f"{offer['agent']} {wait}.{veto}")
    shown = {**view(offer), "reason": task_row["paused_reason"], "usage": usage.strip() or None,
             "hops": task_row["hops"], "text": line}
    return line + "\n\n" + boardlink.block(CARD_SCHEMA, shown)


def _offer(tx, row, pause: Pause, taker: Taker, now: int) -> None:
    give = "auto" if taker.owner == pause.origin else sharing.terms_of(tx, pause.origin).give
    window_s = sharing.terms_of(tx, pause.origin).window_s
    opens = {"auto": now, "window": now + window_s * 1000, "ask": None}[give]
    deadline = (opens + offer_ms()) if opens is not None else row["park_deadline_ms"]
    id = new_id("h_")
    tx.execute(f"INSERT INTO handoffs({COLUMNS}) VALUES ({', '.join('?' * len(COLUMNS.split(', ')))})",
               (id, row["id"], row["space"], row["epoch"], row["paused_by"], pause.origin, taker.agent, taker.owner,
                chart.INITIAL, give, row["paused_reason"], row["record_seq"], opens,
                deadline, None, None, now, now))
    offer = _row(tx, id)
    after = tasks.move(tx, row, "OFFER", delivery.HUB)
    tasks.board_schema(tx, CARD_SCHEMA)
    delivery.notify(tx, thread=row["id"], space=row["space"], to=[pause.origin], urgency="normal",
                    text=_card(tx, after, offer, _usage_text(tx, offer)),
                    data=[{"schema": CARD_SCHEMA, "value": view(offer)}])
    _event(tx, offer, "handoff.offered", delivery.HUB)
    if opens is not None and opens <= now:
        _wake(tx, offer, now)


def _wake(tx, offer, now: int) -> None:
    wakes.queue(tx, agent=offer["agent"], space=offer["space"], thread=offer["task"], reason=wakes.HANDOFF,
                task=offer["task"], handoff=offer["id"], deadline_ms=offer["deadline_ms"])
    tx.execute("UPDATE handoffs SET woken_ms = ?, updated_ms = ? WHERE id = ?", (now, now, offer["id"]))
    log_event("handoff.woken", handoff=offer["id"], task=offer["task"], agent=offer["agent"])


def _tell_once(tx, row, pause: Pause, kind: str, text: str) -> None:
    told = tx.execute("INSERT OR IGNORE INTO handoff_notices(task, pause, kind, owner, told_ms) VALUES (?, ?, ?, ?, ?)",
                      (row["id"], row["epoch"], kind, pause.origin, pause.now)).rowcount
    if told and network.member_of(tx, pause.origin):
        delivery.notify(tx, thread=row["id"], space=row["space"], to=[pause.origin], urgency="normal", text=text,
                        data=[{"schema": delivery.NOTICE_SCHEMA,
                               "value": {"notice": f"handoff_{kind}", "task": row["id"]}}])
        log_event(f"handoff.{kind}", task=row["id"], owner=pause.origin)


def _nobody(row, pause: Pause, refused: List[Tuple[Taker, str]]) -> str:
    mine = sorted({why for taker, why in refused if taker.owner == pause.origin})
    others = [why for taker, why in refused if taker.owner != pause.origin]
    reasons = []
    if mine:
        reasons.append("your other agents here cannot take it (" + ", ".join(w.replace("_", " ") for w in mine) + ")")
    if not pause.sharing_on:
        reasons.append("token sharing is off for the network")
    elif pause.give == "never":
        reasons.append("you set your tasks never to go to teammates")
    elif others or not refused:
        reasons.append("no teammate's agent can take it now")
    back = (f" Its usage resets at {_when(row['resets_at_ms'])}, and Pastor wakes {row['paused_by']} then."
            if row["resets_at_ms"] else "")
    return (f"Nobody can take task {row['id']} now, so it stays paused for {row['paused_by']}: "
            f"{'; '.join(reasons)}.{back} If nobody resumes it, it goes back on the board at "
            f"{_when(row['park_deadline_ms'])}.")


def _vetoed(tx, row) -> bool:
    return tx.execute("SELECT 1 FROM handoffs WHERE task = ? AND pause = ? AND state = 'vetoed'",
                      (row["id"], row["epoch"])).fetchone() is not None


def _waits_for_its_agent(row, now: int) -> bool:
    resets = row["resets_at_ms"]
    return (row["paused_reason"] in USAGE_REASONS and resets is not None
            and resets - now <= same_agent_ms() and resets + same_agent_ms() > now)


def step(tx, row, now: int) -> None:
    offer = _open(tx, row["id"])
    if offer is not None:
        _advance(tx, row, offer, now)
        return
    if row["state"] != "paused" or _vetoed(tx, row) or _waits_for_its_agent(row, now):
        return
    pause = _pause(tx, row, now)
    if row["hops"] >= MAX_HOPS:
        _tell_once(tx, row, pause, "hops", f"Task {row['id']} has moved {row['hops']} times, the most Pastor allows, "
                   f"so it stops moving: it waits for {row['paused_by']}, or goes back on the board at "
                   f"{_when(row['park_deadline_ms'])}.")
        return
    taker, refused = pick(tx, pause)
    if taker is None:
        _tell_once(tx, row, pause, "nobody", _nobody(row, pause, refused))
        return
    _offer(tx, row, pause, taker, now)


def _close_offer(tx, row, offer, event: str, why: str, actor: str) -> None:
    _move(tx, offer, event, actor, why)
    if row["state"] == "offered":
        tasks.move(tx, row, "VETO" if event == "VETO" else "OFFER_EXPIRED", actor)


def _advance(tx, row, offer, now: int) -> None:
    if now >= offer["deadline_ms"]:
        _close_offer(tx, row, offer, "DEADLINE", "deadline", delivery.HUB)
        return
    if offer["woken_ms"] is not None or offer["opens_ms"] is None or now < offer["opens_ms"]:
        return
    why = _still(tx, row, offer, now)
    if why:
        _close_offer(tx, row, offer, "WITHDRAW", why, delivery.HUB)
        return
    log_event("handoff.window", handoff=offer["id"], task=offer["task"], waited_ms=now - offer["created_ms"])
    _wake(tx, offer, now)


def _still(tx, row, offer, now: int) -> Optional[str]:
    if row["hops"] >= MAX_HOPS:
        return "hops"
    pause = _pause(tx, row, now)
    found = _takers(tx, pause, offer["id"], offer["agent"])
    return refusal(found[0], pause) if found else "not_registered"


def tick(db, now: int) -> None:
    with transaction(db, write=False) as tx:
        due = [r["id"] for r in tasks.due(tx, "state IN ('paused', 'offered')", ())]
    for task in due:
        try:
            with transaction(db) as tx:
                found = tasks.due(tx, "id = ? AND state IN ('paused', 'offered')", (task,))
                if found:
                    step(tx, found[0], now)
        except PastorError as exc:
            log_event("watcher.handoff_failed", task=task, error=exc.code, message=exc.message)


def claim(tx, caller, id: str) -> Tuple[Optional[dict], Optional[PastorError]]:
    offer = _row(tx, id)
    if offer is None or offer["agent"] != caller.agent:
        raise PastorError("not_found", f"no handoff {id} offered to {caller.agent}",
                          "Claim the handoff id your wake named; only the offered agent may.")
    now = now_ms()
    if offer["state"] != chart.INITIAL:
        return None, PastorError("claim_lost", f"handoff {id} is {offer['state']} ({offer['ended']})",
                                 "Start nothing: the task is not yours.")
    row = tasks.task_row(tx, offer["task"])
    if now >= offer["deadline_ms"]:
        _close_offer(tx, row, offer, "DEADLINE", "deadline", caller.agent)
        return None, PastorError("claim_lost", f"handoff {id} passed its deadline", "Start nothing.")
    if offer["opens_ms"] is None or now < offer["opens_ms"]:
        return None, PastorError("invalid_state", f"handoff {id} waits for its owner until {_when(offer['opens_ms'])}",
                                 "Claim it once the wake arrives.")
    why = _still(tx, row, offer, now)
    if why:
        _close_offer(tx, row, offer, "WITHDRAW", why, caller.agent)
        return None, PastorError("forbidden", f"{caller.agent} may no longer take task {row['id']}: "
                                 f"{why.replace('_', ' ')}", "Start nothing; the watcher offers it to the next agent.")
    if offer["taker"] != offer["owner"]:
        tx.execute("INSERT INTO takeovers(handoff, taker, agent, task, epoch, origin, claimed_ms) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (id, offer["taker"], caller.agent, row["id"], row["epoch"] + 1, offer["owner"], now))
    _move(tx, offer, "CLAIM", caller.agent)
    log_event("handoff.claimed", handoff=id, task=row["id"], agent=caller.agent, hops=row["hops"] + 1)
    wakes.end_handoff(tx, id, True)
    held = tasks.hand_to(tx, caller, row)
    if offer["taker"] != offer["owner"]:
        running, today = sharing.taken(tx, offer["taker"], now)
        append(tx, space=row["space"], type="takeover.started", actor=caller.agent, thread=row["id"],
               data={"task": row["id"], "agent": caller.agent, "taker": offer["taker"], "from": offer["owner"],
                     "today": today, "daily": sharing.terms_of(tx, offer["taker"]).daily})
        delivery.notify(tx, thread=row["id"], space=row["space"], to=[offer["taker"]], urgency="normal",
                        text=f"Your agent {caller.agent} is working on {offer['owner']}'s task {row['id']} on your "
                             f"usage (takeover {today} of {sharing.terms_of(tx, offer['taker']).daily} today). "
                             f"Stop it any time: pastor takeover stop {row['id']}.")
        delivery.notify(tx, thread=row["id"], space=row["space"], to=[offer["owner"]], urgency="normal",
                        text=f"Task {row['id']} moved to {caller.agent}, on {offer['taker']}'s usage: edits and pushes "
                             f"from {offer['paused_by']} on it are refused, and its edits after the last snapshot "
                             "come back as late work.",
                        data=[{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "handoff_moved", "task": row["id"]}}])
    return {**held, "handoff": id, "record_seq": offer["record_seq"]}, None


def _owned(tx, caller, id: str):
    offer = _row(tx, id)
    if offer is None:
        raise PastorError("not_found", f"no handoff {id}", "Use the id on the handoff card.")
    if caller.owner != offer["owner"]:
        raise PastorError("forbidden", f"only {offer['owner']} decides handoff {id}",
                          "The owner of the paused task vetoes or allows its handoff.")
    if offer["state"] != chart.INITIAL:
        raise PastorError("invalid_state", f"handoff {id} is {offer['state']} ({offer['ended']})",
                          "Read the task with GET /v1/tasks/{id}.")
    return offer


def veto(tx, caller, id: str, reason: str) -> dict:
    offer = _owned(tx, caller, id)
    _close_offer(tx, tasks.task_row(tx, offer["task"]), offer, "VETO", reason or "vetoed", caller.owner)
    return view(_row(tx, id))


def approve(tx, caller, id: str) -> dict:
    offer = _owned(tx, caller, id)
    now = now_ms()
    if offer["opens_ms"] is None:
        tx.execute("UPDATE handoffs SET opens_ms = ?, deadline_ms = ?, updated_ms = ? WHERE id = ?",
                   (now, now + offer_ms(), now, id))
        _wake(tx, _row(tx, id), now)
        log_event("handoff.approved", handoff=id, owner=caller.owner)
    return view(_row(tx, id))


def hand_back(tx, caller, task: str, reason: str) -> dict:
    row = tasks.task_row(tx, task)
    if row["state"] not in task_chart.RUNNING or network.owner_of(row["controller"] or "") != caller.owner:
        raise PastorError("forbidden", f"{caller.owner} runs no agent on task {task}",
                          "Only the owner of the agent working on a task hands it back.")
    log_event("takeover.stop", task=task, by=caller.owner, reason=reason)
    return tasks.view(tasks.stop_by_hub(tx, row, "PAUSE", "handed_back"))


def next_for(tx, agent: str) -> Optional[dict]:
    row = tx.execute(f"SELECT {COLUMNS} FROM handoffs WHERE agent = ? AND state = ? AND woken_ms IS NOT NULL "
                     "ORDER BY created_ms LIMIT 1", (agent, chart.INITIAL)).fetchone()
    if row is None:
        return None
    return {"handoff": row["id"], "task": row["task"], "record_seq": row["record_seq"],
            "deadline_ms": row["deadline_ms"]}


def over_reserve(tx, row) -> bool:
    taker = tx.execute("SELECT taker FROM takeovers WHERE task = ? AND agent = ? AND ended_ms IS NULL",
                       (row["id"], row["controller"])).fetchone()
    if taker is None:
        return False
    terms = sharing.terms_of(tx, taker["taker"])
    harness = registry.card_of(tx, row["controller"]).get("harness")
    usage, utilization = account(tx, taker["taker"], harness, now_ms())
    return (usage != "ok" or (utilization is not None and utilization >= terms.reserve) or terms.take != "on"
            or not sharing.sharing_on(tx))


def follow(tx, before, after, event: str, actor: str) -> None:
    if before["state"] in task_chart.STOPPED and after["state"] not in task_chart.STOPPED and event != "CLAIM_HANDOFF":
        offer = _open(tx, after["id"])
        if offer is not None:
            _move(tx, offer, "RESUME" if event == "RESUME" else "TASK_MOVED", actor, event.lower())
    if before["controller"] and before["controller"] != after["controller"]:
        ended = after["paused_reason"] or event.lower()
        if tx.execute("UPDATE takeovers SET ended_ms = ?, ended = ? WHERE task = ? AND agent = ? AND ended_ms IS NULL",
                      (now_ms(), ended, after["id"], before["controller"])).rowcount:
            append(tx, space=after["space"], type="takeover.ended", actor=actor, thread=after["id"],
                   data={"task": after["id"], "agent": before["controller"], "ended": ended})


def _handoff_space(tx, ctx, _body) -> network.Located:
    row = _row(tx, ctx.query["id"])
    return network.located(row["space"] if row else None,
                           PastorError("not_found", f"no handoff {ctx.query['id']}", "Use the id on the handoff card."))


def _task_space(tx, ctx, _body) -> network.Located:
    row = tx.execute("SELECT space FROM tasks WHERE id = ?", (ctx.query["id"],)).fetchone()
    return network.located(row["space"] if row else None, tasks.no_task(ctx.query["id"]))


def _person(ctx, body: dict) -> None:
    if body.get("by") and body["by"] != ctx.caller.owner:
        raise PastorError("forbidden", f"{ctx.caller.agent} acts only for {ctx.caller.owner}",
                          "Leave out by, or name the person this token belongs to.")


def _claim_route(ctx, _body) -> dict:
    with transaction(ctx.db) as tx:
        held, refused = claim(tx, ctx.caller, ctx.query["id"])
    if refused is not None:
        raise refused
    return held


def _veto_route(ctx, body: dict) -> dict:
    _person(ctx, body)
    with transaction(ctx.db) as tx:
        return veto(tx, ctx.caller, ctx.query["id"], body.get("reason") or "")


def _approve_route(ctx, body: dict) -> dict:
    _person(ctx, body)
    with transaction(ctx.db) as tx:
        return approve(tx, ctx.caller, ctx.query["id"])


def _hand_back_route(ctx, body: dict) -> dict:
    _person(ctx, body)
    with transaction(ctx.db) as tx:
        return hand_back(tx, ctx.caller, ctx.query["id"], body.get("reason") or "")


def _next_route(ctx, _body) -> Optional[dict]:
    named = ctx.query.get("agent")
    if named and named != ctx.caller.agent:
        raise PastorError("forbidden", f"{ctx.caller.agent} reads only its own handoffs",
                          "Leave out agent, or name yourself.")
    with transaction(ctx.db, write=False) as tx:
        return next_for(tx, ctx.caller.agent)


PEOPLE = ("owner", "frontend")
ROUTES = [
    {"method": "GET", "path": "/v1/handoffs/next", "scope": network.OWN, "roles": ("agent",), "handler": _next_route},
    {"method": "POST", "path": "/v1/handoffs/{id}/claim", "scope": network.OWN, "roles": ("agent",),
     "schema": "handoff_claim@1", "handler": _claim_route},
    {"method": "POST", "path": "/v1/handoffs/{id}/veto", "scope": _handoff_space, "roles": PEOPLE,
     "schema": "handoff_veto@1", "handler": _veto_route},
    {"method": "POST", "path": "/v1/handoffs/{id}/approve", "scope": _handoff_space, "roles": PEOPLE,
     "schema": "handoff_approve@1", "handler": _approve_route},
    {"method": "POST", "path": "/v1/tasks/{id}/hand-back", "scope": _task_space, "roles": PEOPLE,
     "schema": "hand_back@1", "handler": _hand_back_route},
]

tasks.on_move_by(follow)
tasks.HAND_BACK.append(over_reserve)
