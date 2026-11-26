import json
from typing import Any, Callable, Iterable, List, NamedTuple, Optional, Tuple

from contract import parse
from contract.platform import OWNER_NAME, PastorError, log_event, now_ms
from hub import registry
from hub.db import transaction
from hub.events import append
from hub.network import members as chart

SPACE = registry.NETWORK
EVENTS = frozenset({"network.invited", "network.joined", "network.removed", "network.access", "network.sharing"})
OWN = "own"
HUB = "hub"
EVERY = "*"
INVITE_MS = 7 * 24 * 60 * 60 * 1000
AccessLost = Callable[[object, str], None]
_on_access_lost: List[AccessLost] = []


def owner_of(agent: str) -> str:
    return agent.split("/", 1)[0]


def _login(value: str) -> str:
    login = value.strip().lower()
    if not OWNER_NAME.match(login):
        raise PastorError("invalid_input", f"$.login: {value!r} is not a login",
                          "Send a GitHub login of lowercase letters, digits, - or _, at most 32 long, other than hub.")
    return login


def _memo(tx, key: tuple, read: Callable[[], Any]) -> Any:
    if not tx.readonly:
        return read()
    memo = tx.network_memo
    if memo is None:
        version = tx.execute("SELECT version FROM network_version").fetchone()[0]
        held = tx.database.network_memo
        if held[0] != version:
            held = tx.database.network_memo = (version, {})
        memo = tx.network_memo = held[1]
    if key not in memo:
        memo[key] = read()
    return memo[key]


def _row(tx, login: str):
    return _memo(tx, ("member", login), lambda: tx.execute(
        "SELECT state, expires_ms, since_ms FROM members WHERE login = ?", (login,)).fetchone())


def state_of(tx, login: str) -> str:
    row = _row(tx, login)
    return row["state"] if row else chart.INITIAL


def _move(tx, login: str, event: str, actor: str, expires_ms: Optional[int] = None) -> str:
    state = state_of(tx, login)
    moved = chart.next(state, event)
    if moved is None:
        raise PastorError("invalid_state", f"{login} is {state}, and {event.lower()} does not apply",
                          "Read GET /v1/network for each person's state.")
    now = now_ms()
    tx.execute("INSERT INTO members(login, state, invited_by, expires_ms, since_ms, updated_ms) "
               "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(login) DO UPDATE SET state = excluded.state, "
               "invited_by = coalesce(excluded.invited_by, members.invited_by), expires_ms = excluded.expires_ms, "
               "since_ms = excluded.since_ms, updated_ms = excluded.updated_ms",
               (login, moved, actor if event == "INVITE" else None, expires_ms,
                now if moved == "member" else None, now))
    log_event("network.moved", login=login, was=state, state=moved, actor=actor)
    return moved


def member_of(tx, login: str) -> bool:
    return state_of(tx, login) == "member"


def can_read(tx, login: str, repo: str) -> bool:
    return _memo(tx, ("reads", login, repo), lambda: tx.execute(
        "SELECT 1 FROM member_repos WHERE login = ? AND repo IN (?, ?)", (login, repo, EVERY)).fetchone() is not None)


def refusal(tx, space: str, parties: Iterable[str], sent_ms: Optional[int] = None) -> Optional[str]:
    for login in dict.fromkeys(owner_of(party) for party in parties if party != HUB):
        row = _row(tx, login)
        state = row["state"] if row else chart.INITIAL
        if state == "removed" or (state == "member" and sent_ms is not None and sent_ms < row["since_ms"]):
            return f"{login} was removed from the network"
        if state != "member":
            return f"{login} is not a member of the network"
        if space != SPACE and not can_read(tx, login, space):
            return f"{login} cannot read {space}"
    return None


def gate(tx, caller, repo: str = SPACE) -> Optional[str]:
    if caller.space not in (None, repo) and repo != SPACE:
        return f"{caller.agent} works only in {caller.space}, the repository it registered in"
    for space in dict.fromkeys((SPACE, caller.space or repo)):
        reason = refusal(tx, space, [caller.owner])
        if reason:
            return reason
    return None


def reach(tx, space: str, sender: str, name: str, sent_ms: Optional[int] = None) -> Optional[PastorError]:
    if not registry.registered_in(tx, name, space):
        missing = f"no agent {name} in {space}" if "/" in name else f"{name} has no agents in {space}"
        return PastorError("not_found", missing,
                           "Send to an agent registered in your space, or an owner whose agents joined it.")
    reason = refusal(tx, space, [sender, name], sent_ms)
    if reason:
        return PastorError("forbidden", f"not sent to {name}: {reason}",
                           "Send it to someone who can read this repository, or ask an owner to fix access.")
    return None


def reachable(tx, space: str, sender: str, names: Iterable[str], sent_ms: Optional[int] = None) -> List[str]:
    found = []
    for name in dict.fromkeys(names):
        refused = reach(tx, space, sender, name, sent_ms)
        if refused is None:
            found.append(name)
        else:
            log_event("network.not_reached", space=space, sender=sender, recipient=name, error=refused.message)
    return found


class BoardActor(NamedTuple):
    kind: str
    identity: Optional[str]


THE_HUB = BoardActor("hub", HUB)
OUTSIDE = BoardActor("outside", None)


def board_by(actor: Optional[str]) -> Optional[dict]:
    if not actor:
        return None
    principal, _, profile = actor.partition("+")
    return {"actor": actor, "principal": principal, "profile": profile or None}


def board_actor(tx, space: str, by: Optional[dict], principal: str) -> BoardActor:
    if not by:
        return THE_HUB
    if by.get("principal") != principal:
        return OUTSIDE
    if not by.get("profile"):
        return THE_HUB
    return actor_of(tx, space, registry.identity_of_profile(tx, by["profile"]))


def actor_of(tx, space: str, identity: Optional[str]) -> BoardActor:
    if identity is None or not member_of(tx, owner_of(identity)):
        return OUTSIDE
    reads = (can_read(tx, owner_of(identity), space)
             and ("/" not in identity or registry.registered_in(tx, identity, space)))
    log_event("suggestion.author", space=space, identity=identity, reads=reads)
    return BoardActor("reader" if reads else "member", identity)


class Located(NamedTuple):
    repo: str
    missing: PastorError


def located(repo: Optional[str], missing: PastorError) -> Located:
    if repo is None:
        raise missing
    return Located(repo, missing)


def admit(ctx, scope, body: Any) -> str:
    with transaction(ctx.db, write=False) as tx:
        reason = gate(tx, ctx.caller)
        if reason is None:
            named = SPACE if scope == SPACE else ctx.caller.space if scope == OWN else scope(tx, ctx, body)
            repo = named.repo if isinstance(named, Located) else named
            reason = gate(tx, ctx.caller, repo)
            if reason and isinstance(named, Located):
                raise named.missing
    if reason:
        raise PastorError("forbidden", f"{ctx.caller.agent} is refused: {reason}",
                          "Members call the hub only about repositories they can read on GitHub.")
    return repo


def enter(ctx, route, read_body: Callable[[], Any]) -> Tuple[Any, Any]:
    if ctx.caller.role not in route.roles:
        raise PastorError("forbidden", f"a {ctx.caller.role} token cannot call {route.method} {route.path}",
                          f"This route takes a token with role {', '.join(sorted(route.roles))}.")
    body = parse(route.schema, read_body()) if route.schema and not route.raw else None
    return ctx._replace(repo=admit(ctx, route.scope, body)), body


def found(tx, login: str) -> None:
    if state_of(tx, login) == chart.INITIAL:
        _move(tx, login, "FOUND", HUB)
        tx.execute("INSERT INTO member_repos(login, repo) VALUES (?, ?)", (login, EVERY))


def invite(tx, by: str, login: str) -> dict:
    login = _login(login)
    expires_ms = now_ms() + INVITE_MS
    state = _move(tx, login, "INVITE", by, expires_ms)
    append(tx, space=SPACE, type="network.invited", actor=by,
           data={"login": login, "state": state, "by": by, "expires_ms": expires_ms})
    return {"login": login, "state": state, "expires_ms": expires_ms}


def join(tx, login: str, actor: str) -> dict:
    login = _login(login)
    row = _row(tx, login)
    if row is None or row["state"] != "invited" or row["expires_ms"] <= now_ms():
        raise PastorError("forbidden", f"{login} has no open invite to this network",
                          "Ask a member to invite this GitHub login; an invite lasts 7 days.")
    state = _move(tx, login, "ACCEPT", actor)
    token = registry.register_agent(tx, {"agent": login, "owner": login, "kind": "human", "name": login}, "owner")
    append(tx, space=SPACE, type="network.joined", actor=actor, data={"login": login, "state": state})
    return {"login": login, "state": state, "token": token}


def remove(tx, by: str, login: str) -> dict:
    login = _login(login)
    others = tx.execute("SELECT count(*) FROM members WHERE state = 'member' AND login <> ?", (login,)).fetchone()[0]
    if member_of(tx, login) and not others:
        raise PastorError("invalid_state", f"{login} is the last member of the network",
                          "Invite someone else first; a network keeps at least one member.")
    state = _move(tx, login, "REMOVE", by)
    agents = registry.revoke(tx, login)
    tx.execute("DELETE FROM member_repos WHERE login = ?", (login,))
    for watcher in _on_access_lost:
        watcher(tx, login)
    append(tx, space=SPACE, type="network.removed", actor=by,
           data={"login": login, "state": state, "by": by, "agents": agents})
    return {"login": login, "state": state, "agents": agents}


def set_repos(tx, login: str, repos: Iterable[str], actor: str) -> dict:
    login = _login(login)
    state = state_of(tx, login)
    if state not in ("invited", "member"):
        raise PastorError("invalid_state", f"{login} is {state}, so it has no repository access to set",
                          "Post access for a person who is invited or a member.")
    wanted = sorted({repo if repo == EVERY else registry.normalize_space(repo) for repo in repos} - {""})
    tx.execute("DELETE FROM member_repos WHERE login = ?", (login,))
    tx.executemany("INSERT INTO member_repos(login, repo) VALUES (?, ?)", [(login, repo) for repo in wanted])
    for watcher in _on_access_lost:
        watcher(tx, login)
    append(tx, space=SPACE, type="network.access", actor=actor, data={"login": login, "repos": wanted})
    return {"login": login, "repos": wanted}


def on_access_lost(watcher: AccessLost) -> None:
    _on_access_lost.append(watcher)


def listing(tx) -> List[dict]:
    repos: dict = {}
    for row in tx.execute("SELECT login, repo FROM member_repos ORDER BY login, repo"):
        repos.setdefault(row["login"], []).append(row["repo"])
    agents: dict = {}
    for row in tx.execute("SELECT id, owner, card FROM agents WHERE role IN ('agent', 'hosted') AND revoked_ms IS NULL "
                          "ORDER BY id"):
        agents.setdefault(row["owner"], []).append({"handle": row["id"],
                                                    "harness": json.loads(row["card"]).get("harness")})
    return [{"login": row["login"], "state": row["state"], "agents": agents.get(row["login"], []),
             "repos": repos.get(row["login"], [])}
            for row in tx.execute("SELECT login, state FROM members ORDER BY login")]


def _invite_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return invite(tx, ctx.caller.owner, body["login"])


def _remove_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return remove(tx, ctx.caller.owner, body["login"])


def _join_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return join(tx, body["login"], ctx.caller.agent)


def _access_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return set_repos(tx, body["login"], body["repos"], ctx.caller.agent)


def _network_route(ctx, _body) -> List[dict]:
    with transaction(ctx.db, write=False) as tx:
        return listing(tx)


ROUTES = [
    {"method": "POST", "path": "/v1/network/invite", "scope": SPACE, "roles": ("owner",), "schema": "network_login@1",
     "handler": _invite_route},
    {"method": "POST", "path": "/v1/network/remove", "scope": SPACE, "roles": ("owner",), "schema": "network_login@1",
     "handler": _remove_route},
    {"method": "POST", "path": "/v1/network/join", "scope": SPACE, "roles": ("frontend",), "schema": "network_login@1",
     "handler": _join_route},
    {"method": "POST", "path": "/v1/network/access", "scope": SPACE,
     "roles": ("frontend",), "schema": "network_access@1", "handler": _access_route},
    {"method": "GET", "path": "/v1/network", "scope": SPACE, "roles": ("owner", "frontend", "agent", "hosted"),
     "handler": _network_route},
]
