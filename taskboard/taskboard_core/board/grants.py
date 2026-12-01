from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from . import rules
from .access import FULL, ORDER, PERMISSIONS, Access, expand, key_of, parse_can, parse_pattern, under
from .errors import BoardError, forbidden, invalid
from .log import now_iso
from .oidc import check_issuer, sub_prefix

LEVELS = ("principal", "group", "everyone")
RANK = {level: index for index, level in enumerate(LEVELS)}
TEAM_ENVIRONMENTS = ("production", "preview", "development")
PROJECT_ID = re.compile(r"^prj_[A-Za-z0-9]+$")
USER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PRINCIPAL_KEYS = {
    "user": {"kind", "email", "userId"}, "project": {"kind", "project", "environments"},
    "github": {"kind", "repository", "workflow", "branch", "event"}, "oidc": {"kind", "issuer", "claims"},
    "all-users": {"kind"}, "all-projects": {"kind", "environments"}, "app": {"kind", "app"}, "all-apps": {"kind"},
    "everyone": {"kind"},
}
STARTING = [
    (1, [{"kind": "all-users"}], {"*": "all"}),
    (2, [{"kind": "all-projects", "environments": ["production", "preview", "development"]}],
     {"*": ["read", "post", "react", "label", "sync"]}),
    (3, [{"kind": "all-apps"}], {"*": ["read", "post", "react", "label"]}),
]
SCHEMA = """
CREATE TABLE IF NOT EXISTS grants (id INTEGER PRIMARY KEY, principals TEXT NOT NULL, can TEXT NOT NULL, by TEXT, at TEXT);
"""


def invalid_grant(message: str) -> BoardError:
    return BoardError(400, "invalid_grant", message)


def written_can(can: Any) -> Dict[str, Any]:
    """A grant's `can` as written: each pattern with `all` or its permissions, `[]` for none."""
    if not isinstance(can, dict) or not can:
        raise invalid_grant("can maps channel patterns to permissions")
    if len(can) > 64:
        raise invalid_grant("a grant's can names at most 64 patterns")
    out: Dict[str, Any] = {}
    for pattern, grant in can.items():
        try:
            parse_pattern(pattern)
            if grant != "all":
                if not isinstance(grant, list) or len(grant) > 8:
                    raise invalid_grant(f"{pattern} takes 'all' or a list of permissions")
                expand(grant)
        except BoardError as error:
            raise invalid_grant(error.message) from None
        out[pattern] = "all" if grant == "all" else list(grant)
    return out


def environments_of(given: List[str]) -> List[str]:
    rank = lambda e: TEAM_ENVIRONMENTS.index(e) if e in TEAM_ENVIRONMENTS else len(TEAM_ENVIRONMENTS)
    return sorted(set(given), key=lambda e: (rank(e), e))


def check_principal(raw: Any, removal: bool = False) -> dict:
    """A principal as this board keeps it, by ID, or a 400 `invalid_grant` that says what to write."""
    if not isinstance(raw, dict) or raw.get("kind") not in PRINCIPAL_KEYS:
        raise invalid("a principal is user, project, github, oidc, all-users, all-projects, app, all-apps, or everyone")
    kind = raw["kind"]
    unknown = set(raw) - PRINCIPAL_KEYS[kind]
    if unknown:
        raise invalid(f"a {kind} principal takes no {sorted(unknown)[0]}")
    if kind == "user":
        if raw.get("email") is not None:
            raise invalid_grant(f"this board can't look up {raw['email']}: it verifies tokens itself, so name the user by ID, "
                                "{ kind: 'user', userId }")
        if not isinstance(raw.get("userId"), str) or not USER_ID.match(raw["userId"]):
            raise invalid_grant("a user is its userId, letters, numbers, and ._-")
        return {"kind": "user", "userId": raw["userId"]}
    if kind == "project":
        if not isinstance(raw.get("project"), str) or not PROJECT_ID.match(raw["project"]):
            raise invalid_grant(f"this board can't look up the project {raw.get('project')}: it verifies tokens itself, "
                                "so name it by ID, prj_…")
        if removal:
            return {"kind": "project", "projectId": raw["project"], "environments": []}
        if not isinstance(raw.get("environments"), list) or not raw["environments"]:
            raise invalid_grant("a project names the environments its deployments get in from, like ['production']")
        return {"kind": "project", "projectId": raw["project"], "environments": environments_of(raw["environments"])}
    if kind == "all-projects":
        if removal:
            return {"kind": "all-projects", "environments": []}
        envs = raw.get("environments")
        if not isinstance(envs, list) or not envs:
            raise invalid_grant("all-projects names the environments its deployments get in from, like ['production']")
        custom = [e for e in envs if e not in TEAM_ENVIRONMENTS]
        if custom:
            raise invalid_grant(f"all-projects names production, preview, or development: {custom[0]} is one project's")
        return {"kind": "all-projects", "environments": environments_of(envs)}
    if kind == "github":
        if not isinstance(raw.get("repository"), str) or not REPOSITORY.match(raw["repository"]):
            raise invalid_grant(f"a github principal's repository is owner/name, got {raw.get('repository')}")
        out = {"kind": "github", "repository": raw["repository"]}
        if raw.get("workflow") is not None:
            out["workflow"] = raw["workflow"] if "/" in raw["workflow"] else f".github/workflows/{raw['workflow']}"
        if raw.get("branch") is not None:
            out["branch"] = re.sub(r"^refs/heads/", "", raw["branch"])
        if raw.get("event") is not None:
            out["event"] = raw["event"]
        return out
    if kind == "oidc":
        check_issuer(raw.get("issuer"))
        given = raw.get("claims")
        if not isinstance(given, dict):
            raise invalid_grant("an oidc principal's claims is an object")
        if not removal and "sub" not in given:
            raise invalid_grant(f"name a sub for {raw['issuer']}, like project_path:acme/api:*")
        if len(given) > 32:
            raise invalid_grant("an oidc principal names at most 32 claims")
        claims: Dict[str, Any] = {}
        for name, val in sorted(given.items()):
            vals = [val] if isinstance(val, str) else list(dict.fromkeys(val)) if isinstance(val, list) else []
            if not vals or any(not isinstance(v, str) or not v or len(v) > 1000 for v in vals) or len(vals) > 32:
                raise invalid_grant(f"claim {name} takes a non-empty string or list of up to 32 strings")
            if name == "sub" and not removal:
                for v in vals:
                    if "*" in v and sub_prefix(v) is None:
                        raise invalid_grant(f"a sub's * goes last, right after : or /, got {v}")
            vals.sort()
            claims[name] = vals[0] if len(vals) == 1 else vals
        return {"kind": "oidc", "issuer": raw["issuer"], "claims": claims}
    if kind == "app":
        if not isinstance(raw.get("app"), str) or not USER_ID.match(raw["app"]):
            raise invalid_grant(f"an app is its client ID, letters, numbers, and ._-, got {raw.get('app')}")
        return {"kind": "app", "clientId": raw["app"]}
    return {"kind": kind}


def principal_key(principal: dict) -> str:
    return json.dumps(principal, sort_keys=True)


def removes(removal: dict, principal: dict) -> bool:
    if removal["kind"] != principal["kind"]:
        return False
    kind = removal["kind"]
    if kind == "user":
        return removal["userId"] == principal["userId"]
    if kind == "project":
        return removal["projectId"] == principal["projectId"]
    if kind == "github":
        return removal["repository"] == principal["repository"] and all(
            removal.get(k) is None or removal.get(k) == principal.get(k) for k in ("workflow", "branch", "event"))
    if kind == "oidc":
        return removal["issuer"] == principal["issuer"] and json.dumps(removal["claims"], sort_keys=True) == json.dumps(principal["claims"], sort_keys=True)
    if kind == "app":
        return removal["clientId"] == principal["clientId"]
    return True


def joined(added: dict, principal: dict) -> Optional[dict]:
    if added["kind"] != principal["kind"]:
        return None
    if added["kind"] in ("project", "all-projects"):
        if added["kind"] == "project" and added["projectId"] != principal["projectId"]:
            return None
        return dict(principal, environments=environments_of(principal["environments"] + added["environments"]))
    return principal if principal_key(added) == principal_key(principal) else None


def level_of(principal: dict, who: dict) -> Optional[str]:
    """How close a grant's principal is to the caller: itself, a group it's in, or everyone; None when it isn't named."""
    kind = principal["kind"]
    if kind == "everyone":
        return "everyone"
    if kind == "all-users":
        return "group" if who.get("kind") == "user" and who.get("member") else None
    if kind == "user":
        return "principal" if who.get("kind") == "user" and who.get("userId") == principal["userId"] else None
    if kind == "project":
        return ("principal" if who.get("kind") == "project" and who.get("projectId") == principal["projectId"]
                and who.get("environment") in principal["environments"] else None)
    if kind == "all-projects":
        return "group" if who.get("kind") == "project" and who.get("team") and who.get("environment") in principal["environments"] else None
    if kind == "github":
        if who.get("kind") != "github":
            return None
        same = (who.get("repository") or "").lower() == principal["repository"].lower()
        workflow = principal.get("workflow") is None or (
            who.get("ref") is not None and who.get("workflowRef") == f"{who['repository']}/{principal['workflow']}@{who['ref']}")
        branch = principal.get("branch") is None or who.get("ref") == f"refs/heads/{principal['branch']}"
        event = principal.get("event") is None or who.get("event") == principal["event"]
        return "principal" if same and workflow and branch and event else None
    if kind == "app":
        return "principal" if who.get("kind") == "app" and who.get("clientId") == principal["clientId"] else None
    if kind == "all-apps":
        return "group" if who.get("kind") == "app" and who.get("teamApp") else None
    if kind == "oidc":
        if who.get("kind") != "oidc" or who.get("issuer") != principal["issuer"]:
            return None
        caller_claims = who.get("claims") or {}
        for name, allowed in principal["claims"].items():
            if name not in caller_claims:
                return None
            given = str(caller_claims[name])
            options = [allowed] if isinstance(allowed, str) else allowed
            if not any((given.startswith(sub_prefix(o)) if name == "sub" and sub_prefix(o) is not None else given == o) for o in options):
                return None
        return "principal"
    return None


def matched_for(grants: List[dict], who: dict, own: bool = False) -> List[tuple]:
    out = []
    for grant in grants:
        best = None
        for principal in grant["principals"]:
            if own and principal["kind"] == "everyone":
                continue
            level = level_of(principal, who)
            if level is not None and (best is None or RANK[level] < RANK[best]):
                best = level
        if best is not None:
            out.append((best, grant))
    return out


def closest(matched: List[tuple]) -> Dict[str, dict]:
    """Per pattern any matched grant names: the closest level there, and what the grants at it give, added up."""
    by_pattern: Dict[str, dict] = {}
    for level, grant in matched:
        for pattern, given in grant["can"].items():
            permissions = set(expand(given))
            found = by_pattern.get(pattern)
            if found is None or RANK[level] < RANK[found["level"]]:
                by_pattern[pattern] = {"pattern": parse_pattern(pattern), "level": level, "permissions": permissions,
                                       "grants": [grant]}
            elif found["level"] == level:
                found["permissions"] |= permissions
                if grant not in found["grants"]:
                    found["grants"].append(grant)
    return by_pattern


def combine(matched: List[tuple]) -> Access:
    return Access([(v["pattern"], frozenset(v["permissions"])) for v in closest(matched).values()]).canonical()


def decide(matched: List[tuple], channel: str) -> dict:
    covering = []
    for name, found in closest(matched).items():
        kind, path = found["pattern"]
        if kind == "all" or kind == "exact" and path == channel or kind == "subtree" and under(channel, path):
            covering.append((name, found))
    rank = lambda item: float("inf") if item[1]["pattern"][0] == "exact" else len(item[1]["pattern"][1]) if item[1]["pattern"][0] == "subtree" else -1
    covering.sort(key=rank, reverse=True)
    if not covering:
        return {"pattern": None, "over": [], "level": None, "grants": [], "permissions": []}
    (name, winner), beaten = covering[0], covering[1:]
    return {"pattern": name, "over": [b[0] for b in beaten], "level": winner["level"], "grants": winner["grants"],
            "permissions": sorted(winner["permissions"], key=ORDER.get)}


def admits(who: dict, matched: List[tuple]) -> bool:
    if who.get("kind") == "user" and who.get("member"):
        return True
    return any(level != "everyone" for level, _ in matched)


def is_under(other: str, pattern: str) -> bool:
    return other != pattern and (pattern == "*" or pattern.endswith("/") and (other == pattern[:-1] or other.startswith(pattern)))


def check_change(caller: Access, own: Access, after: List[dict], changed: Optional[dict] = None,
                 revoked: Optional[dict] = None, then: Optional[Tuple[Access, Access]] = None) -> Optional[tuple]:
    """Why a grant change is refused, as (reason, pattern, permission), or None: reach, admission, then lockout."""
    everyone = [g for g in after if any(p["kind"] == "everyone" for p in g["principals"])]
    lifted = list((revoked or {}).get("can", {}))
    made = list((changed or {}).get("can", {}))
    touched = list(dict.fromkeys(lifted + made))
    spots = list(dict.fromkeys(touched + [p for g in everyone for p in g["can"]] + list(caller.summary()) + list(own.summary())))
    for pattern in touched:
        if not caller.at("manage", pattern) or not own.at("manage", pattern):
            return ("reach", pattern, "manage")
        for spot in spots:
            if is_under(spot, pattern) and not own.at("manage", spot):
                return ("reach", spot, "manage")
    if made:
        gives = combine([("everyone", g) for g in everyone])
        for spot in spots:
            for permission in PERMISSIONS:
                if gives.at(permission, spot) and not caller.at(permission, spot):
                    return ("admission", spot, permission)
    if then is not None:
        for pattern in touched:
            if not then[0].at("manage", pattern) or not then[1].at("manage", pattern):
                return ("lockout", pattern, "manage")
    return None


class Grants:
    """The board's grants: who may do what in each channel, changed while the board runs."""

    def __init__(self, log, starting=STARTING):
        """Keep the grants in `log`; a board's first start writes `starting`, Board's three grants by default."""
        self.log = log
        log.db.executescript(SCHEMA)
        with log.lock:
            if log.db.execute("SELECT COUNT(*) FROM grants").fetchone()[0] == 0 and not self.started():
                for gid, principals, can in starting:
                    log.db.execute("INSERT INTO grants VALUES (?,?,?,NULL,NULL)", (gid, json.dumps(principals), json.dumps(can)))
                log.db.execute("CREATE TABLE IF NOT EXISTS grants_started (at TEXT)")
                log.db.execute("INSERT INTO grants_started VALUES (?)", (now_iso(),))

    def started(self) -> bool:
        return self.log.db.execute("SELECT 1 FROM sqlite_master WHERE name='grants_started'").fetchone() is not None

    def issuers(self) -> List[str]:
        """All OIDC issuer URLs named by active grants on this board."""
        out = []
        for grant in self.all():
            for p in grant["principals"]:
                if p["kind"] == "oidc" and p["issuer"] not in out:
                    out.append(p["issuer"])
        return out

    def all(self) -> List[dict]:
        rows = self.log.db.execute("SELECT * FROM grants ORDER BY id").fetchall()
        return [{"id": f"g{r['id']}", "n": r["id"], "principals": json.loads(r["principals"]), "can": json.loads(r["can"]),
                 "by": r["by"], "at": r["at"]} for r in rows]

    @staticmethod
    def view(grant: dict) -> dict:
        principals = []
        for p in grant["principals"]:
            kind = p["kind"]
            if kind == "user":
                principals.append({"kind": "user", "userId": p["userId"], "email": None})
            elif kind == "project":
                principals.append({"kind": "project", "projectId": p["projectId"], "name": None,
                                   "environments": list(p["environments"]), "teamId": None})
            elif kind == "github":
                principals.append(dict(p, repositoryId=None))
            elif kind == "app":
                principals.append({"kind": "app", "clientId": p["clientId"], "name": None})
            elif kind == "oidc":
                principals.append({"kind": "oidc", "issuer": p["issuer"], "claims": dict(p["claims"])})
            else:
                principals.append(dict(p))
        return {"id": grant["id"], "principals": principals, "can": grant["can"], "capped": False, "by": grant["by"], "at": grant["at"]}

    def access_for(self, who: dict, grants: Optional[List[dict]] = None, own: bool = False) -> Optional[Access]:
        grants = self.all() if grants is None else grants
        matched = matched_for(grants, who)
        if not admits(who, matched):
            return None
        return combine(matched_for(grants, who, True) if own else matched)

    def standing(self, caller, grants: List[dict]) -> Optional[Tuple[Access, Access]]:
        """What the caller may do on `grants` and by its own limits; None for an owner nothing narrows."""
        if caller.extra.get("owner"):
            scope = caller.extra.get("scope")
            return None if scope is None else (scope, scope)
        who = caller.extra.get("who") or {}
        mine = self.access_for(who, grants)
        own = self.access_for(who, [dict(g, principals=[p for p in g["principals"] if p["kind"] != "everyone"])
                                    for g in grants if any(p["kind"] != "everyone" for p in g["principals"])])
        if mine is None or own is None:
            raise forbidden("this token can't change grants: it may do nothing on this board")
        scope = caller.extra.get("scope")
        if scope is not None:
            mine, own = mine.narrow(scope), own.narrow(scope)
        return mine, own

    def lists(self, caller) -> bool:
        if caller.access.at("manage", "*"):
            return True
        scope = caller.extra.get("scope")
        return bool(caller.extra.get("owner")) and (scope is None or scope.at("manage", "*"))

    def judge(self, caller, before: List[dict], after: List[dict], changed=None, revoked=None, lock_me_out=False,
              what="this grant", doing="this grant") -> None:
        standing = self.standing(caller, before)
        if standing is None:
            return
        then = None
        if not lock_me_out and not caller.extra.get("owner"):
            then_standing = self.standing(caller, after) if self.access_for(caller.extra.get("who") or {}, after) else None
            then = then_standing or (Access([]), Access([]))
        elif not lock_me_out:
            then = standing
        refused = check_change(standing[0], standing[1], after, changed, revoked, then)
        if refused is None:
            return
        reason, pattern, permission = refused
        if reason == "reach":
            if revoked is not None and not self.lists(caller):
                raise forbidden(f"this token can't {what}: it needs manage wherever that grant reaches")
            raise forbidden(f"{'this token can' + chr(39) + 't ' + what + ': it' if revoked is not None else what} reaches "
                            f"{pattern}, where you can't manage grants")
        if reason == "lockout":
            raise BoardError(409, "grant_lockout", f"{doing} would leave you unable to manage grants in {pattern}",
                             "Name yourself with manage there, in a grant made before it or in the same write. Or send "
                             "lockMeOut to go ahead: only someone who still manages grants there could change it then.")
        raise forbidden(f"you can't let anyone in: everyone gets {permission} in {pattern}, which you can't")

    def listing(self, caller) -> dict:
        if not self.lists(caller):
            raise forbidden("this token can't list grants: it needs manage at *")
        return {"grants": [self.view(g) for g in self.all()]}

    def create(self, caller, bodies: List[Any], lock_me_out: bool) -> List[dict]:
        checked = []
        for body in bodies:
            body = rules.strict(body, {"principals", "can"}, "grant")
            principals = body.get("principals")
            if not isinstance(principals, list) or not principals:
                raise invalid_grant("a grant names at least one principal")
            if len(principals) > 32:
                raise invalid_grant("a grant names at most 32 principals")
            unique = list({principal_key(p): p for p in (check_principal(p) for p in principals)}.values())
            checked.append({"principals": unique, "can": written_can(body.get("can"))})
        with self.log.lock:
            before = self.all()
            nxt = max(3, self.log.db.execute("SELECT COALESCE(MAX(id), 0) FROM grants").fetchone()[0]) + 1
            made = [dict(g, id=f"g{nxt + i}", n=nxt + i, by=caller.actor, at=now_iso()) for i, g in enumerate(checked)]
            after = before + made
            for at, grant in enumerate(made):
                label = "this grant" if len(made) == 1 else f"grant {at + 1} of {len(made)}"
                self.judge(caller, before, after, changed=grant, lock_me_out=lock_me_out, what=label, doing=label)
                if any(p["kind"] == "oidc" for p in grant["principals"]):
                    self.judge(caller, before, after, changed={"can": {"*": "all"}}, lock_me_out=True,
                               what="naming an oidc issuer", doing="naming an oidc issuer")
            for grant in made:
                self.log.db.execute("INSERT INTO grants VALUES (?,?,?,?,?)",
                                    (grant["n"], json.dumps(grant["principals"]), json.dumps(grant["can"]), grant["by"], grant["at"]))
        return [self.view(g) for g in made]

    def find(self, caller, grant_id: str, what: str) -> Optional[dict]:
        found = re.match(r"^g([1-9]\d{0,15})$", grant_id)
        grant = next((g for g in self.all() if found and g["n"] == int(found.group(1))), None)
        return grant

    def update(self, caller, grant_id: str, body: Any) -> dict:
        body = rules.strict(body, {"add", "remove", "can", "lockMeOut"})
        if body.get("add") is None and body.get("remove") is None and body.get("can") is None:
            raise invalid("name principals to add or remove, or a can")
        with self.log.lock:
            row = self.find(caller, grant_id, "update")
            if row is None:
                if not self.lists(caller):
                    raise forbidden(f"this token can't update {grant_id}: it needs manage wherever that grant reaches")
                raise BoardError(404, "grant_not_found", f"grant not found: {grant_id}")
            before = self.all()
            others = [g for g in before if g["id"] != row["id"]]
            self.judge(caller, before, others, revoked=row, lock_me_out=True, what=f"update {grant_id}", doing=f"updating {grant_id}")
            principals = list(row["principals"])
            for raw in body.get("remove") or []:
                removal = check_principal(raw, removal=True)
                kept = [p for p in principals if not removes(removal, p)]
                if len(kept) == len(principals):
                    raise BoardError(400, "not_in_grant", f"{grant_id} doesn't name that {removal['kind']} principal")
                principals = kept
            for raw in body.get("add") or []:
                added = check_principal(raw)
                at = next((i for i, p in enumerate(principals) if joined(added, p) is not None), None)
                if at is None:
                    principals.append(added)
                else:
                    principals[at] = joined(added, principals[at])
            if not principals:
                raise BoardError(400, "grant_empty", f"that leaves {grant_id} naming no one: revoke it instead")
            can = row["can"] if body.get("can") is None else written_can(body["can"])
            changed = dict(row, principals=principals, can=can, by=caller.actor, at=now_iso())
            after = others + [changed]
            widens = body.get("add") is not None or body.get("can") is not None
            self.judge(caller, before, after, changed=changed if widens else None, revoked=row,
                       lock_me_out=bool(body.get("lockMeOut")), what=f"update {grant_id}", doing=f"updating {grant_id}")
            self.log.db.execute("UPDATE grants SET principals=?, can=?, by=?, at=? WHERE id=?",
                                (json.dumps(principals), json.dumps(can), changed["by"], changed["at"], row["n"]))
        return {"grant": self.view(changed)}

    def revoke(self, caller, grant_id: str, body: Any) -> dict:
        body = rules.strict(body, {"lockMeOut"})
        with self.log.lock:
            row = self.find(caller, grant_id, "revoke")
            if row is None:
                if not self.lists(caller):
                    raise forbidden(f"this token can't revoke {grant_id}: it needs manage wherever that grant reaches")
                return {"revoked": False}
            before = self.all()
            after = [g for g in before if g["id"] != row["id"]]
            self.judge(caller, before, after, revoked=row, lock_me_out=bool(body.get("lockMeOut")),
                       what=f"revoke {grant_id}", doing=f"revoking {grant_id}")
            self.log.db.execute("DELETE FROM grants WHERE id=?", (row["n"],))
        return {"revoked": True}

    def explain(self, caller, query: dict) -> dict:
        channel = rules.channel_path(query.get("channel"), "channel")
        named = any(query.get(k) is not None for k in ("user", "project", "github", "oidc", "app"))
        if named and not self.lists(caller):
            raise forbidden("this token can't explain what another principal may do: it needs manage at *")
        if query.get("app") is not None and not query.get("_has_apps"):
            return {"channel": channel, "pattern": None, "over": [], "level": None, "grants": [], "capped": None, "can": []}
        cap_name: Optional[str] = None
        cap_perms: Optional[tuple] = None
        if named:
            who = self.who_named(query)
            scope = None
            cap_name, cap_perms = query.get("_cap_name"), query.get("_cap_perms")
        elif caller.extra.get("owner"):
            permissions = sorted((p for p in PERMISSIONS if caller.access.can(p, channel)), key=ORDER.get)
            return {"channel": channel, "pattern": None, "over": [], "level": None, "grants": [], "capped": None, "can": permissions}
        else:
            who, scope = caller.extra.get("who") or {}, caller.extra.get("scope")
            cap_name, cap_perms = caller.extra.get("cap_name"), caller.extra.get("cap_perms")
        grants = self.all()
        matched = matched_for(grants, who)
        if not admits(who, matched):
            return {"channel": channel, "pattern": None, "over": [], "level": None, "grants": [], "capped": None, "can": []}
        decision = decide(matched, channel)
        permissions = decision["permissions"]
        capped_by = None
        if cap_perms is not None:
            cap_access = Access.of({"*": list(cap_perms)})
            after_cap = [p for p in permissions if cap_access.can(p, channel)]
            if len(after_cap) < len(permissions):
                capped_by = cap_name
            permissions = after_cap
        if scope is not None:
            permissions = [p for p in permissions if scope.can(p, channel)]
        shown = [self.view(g) for g in decision["grants"]] if self.lists(caller) else []
        return {"channel": channel, "pattern": decision["pattern"], "over": decision["over"], "level": decision["level"],
                "grants": shown, "capped": capped_by, "can": permissions}

    @staticmethod
    def who_named(query: dict) -> dict:
        if query.get("user") is not None:
            if "@" in query["user"]:
                raise invalid(f"this board can't look up {query['user']}: it verifies tokens itself, so name the user by ID")
            return {"kind": "user", "userId": query["user"], "member": True}
        if query.get("project") is not None:
            if not PROJECT_ID.match(query["project"]):
                raise invalid(f"this board can't look up the project {query['project']}: it verifies tokens itself, so name it by ID, prj_…")
            return {"kind": "project", "projectId": query["project"], "environment": query.get("environment") or "production"}
        if query.get("github") is not None:
            branch = query.get("branch") or "main"
            who: Dict[str, Any] = {"kind": "github", "repository": query["github"], "ref": f"refs/heads/{branch}"}
            if query.get("workflow"):
                wf = query["workflow"] if "/" in query["workflow"] else f".github/workflows/{query['workflow']}"
                who["workflowRef"] = f"{query['github']}/{wf}@refs/heads/{branch}"
            if query.get("event"):
                who["event"] = query["event"]
            return who
        if query.get("app") is not None:
            return {"kind": "app", "clientId": query["app"], "teamApp": True}
        if query.get("oidc") is not None:
            claims: Dict[str, str] = {}
            for pair in query.get("claim") or []:
                if "=" not in pair:
                    raise invalid(f"a claim is name=value, and {pair} isn't one")
                k, _, v = pair.partition("=")
                claims[k] = v
            return {"kind": "oidc", "issuer": query["oidc"], "claims": claims}
        raise BoardError(400, "unsupported_principal", "unknown principal")
