import datetime
import json
from typing import List, NamedTuple, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from contract.platform import PastorError, log_event, now_ms
from hub.db import transaction
from hub.events import append
from hub.registry import NETWORK as SPACE

DAY_MS = 24 * 60 * 60 * 1000


class Terms(NamedTuple):
    take: str = "off"
    give: str = "window"
    window_s: int = 120
    repos: tuple = ("*",)
    at_once: int = 1
    daily: int = 3
    reserve: float = 0.5
    quiet_hours: Optional[dict] = None
    sessions: str = "off"


DEFAULT = Terms()


def terms_of(tx, login: str) -> Terms:
    row = tx.execute("SELECT take, give, window_s, repos, at_once, daily, reserve, quiet_hours, sessions FROM sharing "
                     "WHERE login = ?", (login,)).fetchone()
    if row is None:
        return DEFAULT
    return Terms(row["take"], row["give"], row["window_s"], tuple(json.loads(row["repos"])), row["at_once"],
                 row["daily"], row["reserve"], json.loads(row["quiet_hours"]) if row["quiet_hours"] else None,
                 row["sessions"])


def sharing_on(tx) -> bool:
    return tx.execute("SELECT token_sharing FROM network_settings WHERE id = 1").fetchone()[0] == "on"


def _minutes(text: str, field: str) -> int:
    try:
        hours, minutes = (int(part) for part in text.split(":"))
    except (AttributeError, ValueError):
        hours = minutes = -1
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise PastorError("invalid_input", f"$.quiet_hours.{field}: {text!r} is not a time HH:MM",
                          "Send quiet_hours as {\"from\": \"22:00\", \"to\": \"07:00\", \"tz\": \"Europe/Madrid\"}.")
    return hours * 60 + minutes


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise PastorError("invalid_input", f"$.quiet_hours.tz: {name!r} is not a time zone",
                          "Name an IANA time zone such as Europe/Madrid.") from None


def quiet(hours: Optional[dict], at_ms: int) -> bool:
    if not hours:
        return False
    start, end = _minutes(hours["from"], "from"), _minutes(hours["to"], "to")
    local = datetime.datetime.fromtimestamp(at_ms / 1000, _zone(hours["tz"]))
    now = local.hour * 60 + local.minute
    return start <= now < end if start <= end else now >= start or now < end


def taken(tx, login: str, now: int) -> tuple:
    running = tx.execute("SELECT count(*) FROM takeovers WHERE taker = ? AND ended_ms IS NULL", (login,)).fetchone()[0]
    today = tx.execute("SELECT count(*) FROM takeovers WHERE taker = ? AND claimed_ms > ?",
                       (login, now - DAY_MS)).fetchone()[0]
    return running, today


def _view(login: str, terms: Terms) -> dict:
    return {"login": login, **terms._asdict(), "repos": list(terms.repos) if terms.repos != ("*",) else "*"}


def set_terms(tx, login: str, body: dict) -> dict:
    was = terms_of(tx, login)
    repos = body.get("repos", list(was.repos))
    if isinstance(repos, str) and repos != "*":
        raise PastorError("invalid_input", f"$.repos: {repos!r} is neither * nor a list",
                          "Send \"*\" or a list of repositories such as [\"github.com/acme/payments\"].")
    terms = Terms(take=body.get("take", was.take), give=body.get("give", was.give),
                  window_s=body.get("window_s", was.window_s),
                  repos=("*",) if repos == "*" else tuple(sorted({str(r) for r in repos})),
                  at_once=body.get("at_once", was.at_once), daily=body.get("daily", was.daily),
                  reserve=float(body.get("reserve", was.reserve)),
                  quiet_hours=body.get("quiet_hours", was.quiet_hours), sessions=body.get("sessions", was.sessions))
    if terms.quiet_hours:
        quiet(terms.quiet_hours, now_ms())
    if not 0 <= terms.reserve <= 1:
        raise PastorError("invalid_input", f"$.reserve: {terms.reserve} is not between 0 and 1",
                          "Send the share of your own window your work keeps, such as 0.5.")
    tx.execute("INSERT INTO sharing(login, take, give, window_s, repos, at_once, daily, reserve, quiet_hours, sessions, "
               "updated_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(login) DO UPDATE SET "
               "take = excluded.take, give = excluded.give, window_s = excluded.window_s, repos = excluded.repos, "
               "at_once = excluded.at_once, daily = excluded.daily, reserve = excluded.reserve, "
               "quiet_hours = excluded.quiet_hours, sessions = excluded.sessions, updated_ms = excluded.updated_ms",
               (login, terms.take, terms.give, terms.window_s, json.dumps(list(terms.repos)), terms.at_once,
                terms.daily, terms.reserve, json.dumps(terms.quiet_hours) if terms.quiet_hours else None,
                terms.sessions, now_ms()))
    log_event("sharing.terms", login=login, take=terms.take, give=terms.give, sessions=terms.sessions)
    return _view(login, terms)


def set_network(tx, by: str, value: str) -> dict:
    now = now_ms()
    tx.execute("UPDATE network_settings SET token_sharing = ?, changed_by = ?, changed_ms = ? WHERE id = 1",
               (value, by, now))
    shown = {"token_sharing": value, "changed_by": by, "changed_ms": now}
    append(tx, space=SPACE, type="network.sharing", actor=by, data=shown)
    log_event("network.sharing", token_sharing=value, by=by)
    return shown


def network_view(tx) -> dict:
    row = tx.execute("SELECT token_sharing, changed_by, changed_ms FROM network_settings WHERE id = 1").fetchone()
    return {"token_sharing": row["token_sharing"], "changed_by": row["changed_by"], "changed_ms": row["changed_ms"]}


def takeovers_of(tx, login: str, now: int) -> List[dict]:
    rows = tx.execute("SELECT k.task, t.space, k.origin, k.agent, k.claimed_ms, k.ended_ms, k.ended FROM takeovers k "
                      "JOIN tasks t ON t.id = k.task WHERE k.taker = ? AND (k.ended_ms IS NULL OR k.claimed_ms > ?) "
                      "ORDER BY k.claimed_ms", (login, now - DAY_MS)).fetchall()
    return [{"task": row["task"], "repo": row["space"], "from": row["origin"], "agent": row["agent"],
             "state": "running" if row["ended_ms"] is None else row["ended"], "started_ms": row["claimed_ms"]}
            for row in rows]


def _person(ctx, body: Optional[dict]) -> str:
    named = (body or {}).get("by") or ctx.query.get("by")
    if named and named != ctx.caller.owner:
        raise PastorError("forbidden", f"{ctx.caller.agent} acts only for {ctx.caller.owner}",
                          "Leave out by, or name the person this token belongs to.")
    return ctx.caller.owner


def _get_terms(ctx, _body) -> dict:
    with transaction(ctx.db, write=False) as tx:
        return _view(ctx.caller.owner, terms_of(tx, ctx.caller.owner))


def _put_terms(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return set_terms(tx, _person(ctx, body), body)


def _get_network(ctx, _body) -> dict:
    with transaction(ctx.db, write=False) as tx:
        return network_view(tx)


def _put_network(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return set_network(tx, _person(ctx, body), body["token_sharing"])


def _takeovers(ctx, _body) -> dict:
    with transaction(ctx.db, write=False) as tx:
        return {"takeovers": takeovers_of(tx, ctx.caller.owner, now_ms())}


PEOPLE = ("owner", "frontend")
ROUTES = [
    {"method": "GET", "path": "/v1/network/settings", "scope": SPACE, "roles": ("owner", "frontend", "agent", "hosted"),
     "handler": _get_network},
    {"method": "PUT", "path": "/v1/network/settings", "scope": SPACE, "roles": PEOPLE,
     "schema": "network_settings@1", "handler": _put_network},
    {"method": "GET", "path": "/v1/network/me/handoffs", "scope": SPACE, "roles": PEOPLE, "handler": _get_terms},
    {"method": "PUT", "path": "/v1/network/me/handoffs", "scope": SPACE, "roles": PEOPLE,
     "schema": "sharing@1", "handler": _put_terms},
    {"method": "GET", "path": "/v1/network/me/takeovers", "scope": SPACE, "roles": PEOPLE, "handler": _takeovers},
]
