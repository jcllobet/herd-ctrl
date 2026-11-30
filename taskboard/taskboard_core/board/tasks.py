from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import rules
from .access import authorize
from .board import Board, Caller, parse_ref
from .errors import BoardError, forbidden, invalid

TASK_LABEL = "board.task"
LEASE_DEFAULT_S = 900
LEASE_MIN_S = 30
LEASE_MAX_S = 3600
NEEDS_MAX = 20
NOTE_MAX = 1000
BATCH_MAX = 100
KEY_MAX = 64
FROM_MAX = 32
NEEDS_WALK_MAX = 500
OPEN_STATES = ("waiting", "ready", "claimed", "blocked")
STATES = ("waiting", "ready", "claimed", "blocked", "completed", "failed", "canceled")
FINISHED = ("completed", "failed", "canceled")
PROFILE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
HOLD_KIND = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
CLIENT_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
EDITED = "its text was edited by someone who does not own the task"


def iso_in(seconds: float) -> str:
    moment = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def hash_of(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def conflict(code: str, message: str) -> BoardError:
    return BoardError(409, code, message)


def not_a_task(mid: int) -> BoardError:
    return BoardError(404, "not_a_task", f"#{mid} isn't a task")


def bad_need(value: str, why: str) -> BoardError:
    return BoardError(400, "invalid_needs", f"needs: #{value} {why}")


def lapsed(task: dict, now: Optional[float] = None) -> bool:
    return task["state"] == "claimed" and parse_iso(task["claim"]["until"]) <= (now or time.time())


def state_now(task: dict) -> str:
    return "ready" if lapsed(task) else task["state"]


def task_view(task: dict) -> dict:
    """A task as views show it: its needs as refs, and its claim without the token's hash."""
    claim = task.get("claim")
    return {"state": task["state"], "owner": task["owner"], "by": task["by"], "for": task["for"], "epoch": task["epoch"],
            "blocked": task["blocked"], "result": task["result"], "reason": task["reason"],
            "needs": [str(n) for n in task["needs"]],
            "claim": {"actor": claim["actor"], "until": claim["until"]} if claim else None}


def fold(task: Optional[dict], kind: str, payload: dict) -> bool:
    """Apply one task event to a root's task in place; False when it changes nothing, as the upstream fold."""
    if kind == "task.created":
        return False
    if task is None:
        return False
    state = task["state"]
    if kind == "task.assigned":
        if task["for"] == payload["for"]:
            return False
        task["for"] = payload["for"]
    elif kind == "task.needs_changed":
        if state not in ("waiting", "ready", "blocked"):
            return False
        task["needs"] = list(payload["needs"])
        if state != "blocked":
            task["state"] = "waiting" if task["needs"] else "ready"
    elif kind == "task.ready":
        if state != "waiting":
            return False
        task["state"] = "ready"
    elif kind == "task.claimed":
        if state != "ready" or payload["epoch"] != task["epoch"] + 1:
            return False
        task.update(state="claimed", epoch=payload["epoch"],
                    claim={"actor": payload["by"]["actor"], "until": payload["until"], "token": payload["token"]})
    elif kind == "task.renewed":
        if state != "claimed" or task["epoch"] != payload["epoch"]:
            return False
        task["claim"]["until"] = payload["until"]
    elif kind in ("task.released", "task.expired"):
        if state != "claimed" or task["epoch"] != payload["epoch"]:
            return False
        task.update(state="ready", claim=None)
    elif kind == "task.completed":
        if state != "claimed" or task["epoch"] != payload["epoch"]:
            return False
        task.update(state="completed", claim=None, result=payload["result"])
    elif kind == "task.failed":
        if state != "claimed" or task["epoch"] != payload["epoch"]:
            return False
        task.update(state="failed", claim=None, reason=payload["reason"])
    elif kind == "task.blocked":
        if state not in ("waiting", "ready", "claimed"):
            return False
        task.update(state="blocked", claim=None, blocked={"kind": payload["kind"], "reason": payload["reason"]})
    elif kind == "task.unblocked":
        if state != "blocked":
            return False
        task.update(state="waiting" if task["needs"] else "ready", blocked=None)
    elif kind == "task.canceled":
        if state in ("completed", "canceled"):
            return False
        task.update(state="canceled", claim=None, blocked=None, reason=payload["reason"])
    elif kind == "task.reopened":
        if state != "failed":
            return False
        task.update(state="ready", reason=None)
    else:
        return False
    return True


def note(value: Any, what: str, required: bool) -> Optional[str]:
    if value is None:
        if required:
            raise invalid(f"{what} is required")
        return None
    if not isinstance(value, str) or not value.strip():
        raise invalid(f"{what}: it is empty")
    if not rules.storable(value):
        raise invalid(f"{what}: it has a NUL character or a lone surrogate")
    if len(value) > NOTE_MAX:
        raise invalid(f"{what}: a task's {what} is at most {NOTE_MAX:,} characters")
    return value


def lease_of(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not LEASE_MIN_S <= value <= LEASE_MAX_S:
        raise invalid(f"lease: a lease is {LEASE_MIN_S} to {LEASE_MAX_S} seconds")
    return int(value)


def client_token(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not CLIENT_TOKEN.match(value):
        raise invalid("a claim token is 32 bytes in base64url: 43 characters")
    return value


def proof_of(body: dict) -> Tuple[int, str]:
    epoch, token = body.get("epoch"), body.get("token")
    if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 1:
        raise invalid("epoch is a positive whole number")
    if not isinstance(token, str) or not 1 <= len(token) <= 128:
        raise invalid("token is the claim's token")
    return epoch, token


def needs_refs(value: Any) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and 1 <= len(v) <= 128 for v in value):
        raise invalid("needs is a list of task IDs")
    if len(set(value)) > NEEDS_MAX:
        raise invalid(f"needs: a task waits for at most {NEEDS_MAX} tasks")
    return value


class Tasks:
    """Tasks on a board: a thread with a state, kept on its root, changed by one conditional write at a time."""

    def __init__(self, board: Board):
        self.board = board
        board.task_view = task_view
        board.on_edit = self.held_by_edit
        board.on_delete = self.canceled_by_delete

    # ---- helpers -----------------------------------------------------------------------------

    def event(self, kind: str, payload: dict, root: dict) -> None:
        before = json.loads(json.dumps(root))
        if kind == "task.created":
            needs, by = payload["needs"], payload["by"]
            root["task"] = {"state": "waiting" if needs else "ready", "owner": by["principal"], "by": by["actor"],
                            "for": payload["for"], "needs": list(needs), "epoch": 0, "claim": None, "blocked": None,
                            "result": None, "reason": None}
        elif not fold(root.get("task"), kind, payload):
            self.board.log.append(kind, payload)
            return
        if not root["deleted"]:
            root["labels"][TASK_LABEL] = root["task"]["state"]
        self.board.apply(kind, payload, root, before)

    def owned_by(self, task: dict, caller: Caller) -> bool:
        return task["by"] == caller.actor if caller.profile else task["owner"] == caller.principal

    def owns(self, caller: Caller, root: dict) -> None:
        access = caller.access
        if access.can("manage", root["channel"]):
            return
        if self.owned_by(root["task"], caller) and (access.can("post", root["channel"]) or access.can("label", root["channel"])):
            return
        raise BoardError(403, "task_not_owned", f"#{root['id']} is someone else's task: its owner as itself, the profile "
                                                f"that made it, or manage in {root['channel']}, changes it")

    def own_actor(self, owner: str, actor: Any) -> Optional[str]:
        if actor is None:
            return None
        if (not isinstance(actor, str) or not actor.startswith(owner + "+")
                or not PROFILE.match(actor[len(owner) + 1:])):
            raise invalid(f"for: a task is assigned to one of its owner's profiles, {owner}+<profile>, got {actor}")
        return actor

    def task_of(self, caller: Caller, ref: str) -> dict:
        root = self.board.readable_message(caller, ref)
        if not root.get("task"):
            raise not_a_task(root["id"])
        return root

    def fresh(self, mid: int) -> dict:
        root = self.board.log.message(mid)
        if not root or not root.get("task"):
            raise not_a_task(mid)
        return root

    def fenced(self, root: dict, epoch: int, token: str) -> None:
        task = root["task"]
        live = (task["state"] == "claimed" and task["epoch"] == epoch and not lapsed(task)
                and hmac.compare_digest(hash_of(token), task["claim"]["token"]))
        if not live:
            raise conflict("claim_lost", f"this claim on #{root['id']} is over: claim it again")

    def assigned_to(self, task: dict, caller: Caller) -> bool:
        return task["for"] == caller.actor and task["owner"] == caller.principal

    def claimable(self, root: dict, caller: Caller) -> None:
        task, mid = root["task"], root["id"]
        if task["state"] == "waiting":
            raise conflict("task_waiting", f"#{mid} waits for {', '.join(f'#{n}' for n in task['needs'])}")
        if task["state"] == "blocked":
            raise conflict("task_blocked", f"#{mid} is held for a person: {task['blocked']['reason']}")
        if task["state"] in FINISHED:
            raise conflict("task_finished", f"#{mid} is {task['state']}")
        if task["for"] is not None and not self.assigned_to(task, caller):
            raise conflict("task_assigned", f"#{mid} is assigned to {task['for']}")
        if task["state"] == "claimed" and not lapsed(task):
            raise conflict("task_claimed", f"#{mid} is claimed until {task['claim']['until']}")

    def claim_events(self, root: dict, caller: Caller, lease: Optional[int], token: str) -> dict:
        task = root["task"]
        about = {"id": root["id"], "thread": root["thread"]}
        if task["state"] == "claimed":
            self.event("task.expired", dict(about, epoch=task["epoch"]), root)
        epoch = task["epoch"] + 1
        until = iso_in(min(lease or LEASE_DEFAULT_S, LEASE_MAX_S))
        self.event("task.claimed", dict(about, epoch=epoch, until=until, token=hash_of(token), by=caller.author()), root)
        return {"epoch": epoch, "token": token, "until": until}

    def named_needs(self, refs: List[str], self_id: Optional[int]) -> Dict[int, str]:
        named = {}
        for value in refs:
            mid = parse_ref(value)
            if mid is None:
                raise bad_need(value, "isn't a task")
            if mid == self_id:
                raise bad_need(value, "is the task itself: it can't wait for itself")
            named[mid] = value
        return named

    def needs_among(self, caller: Caller, named: Dict[int, str]) -> Tuple[List[int], bool]:
        for mid, value in named.items():
            need = self.board.log.message(mid)
            if not need or not need.get("task") or not caller.access.readable(need["channel"]):
                raise bad_need(value, "isn't a task")
            if need["task"]["state"] == "canceled":
                raise bad_need(value, "was canceled: it can never complete")
        ids = list(named)
        return ids, all(self.board.log.message(i)["task"]["state"] == "completed" for i in ids)

    def acyclic(self, caller: Caller, mid: int, added: List[int]) -> None:
        reached = {need: need for need in added}
        level = list(added)
        while level:
            nxt = []
            for at in level:
                message = self.board.log.message(at)
                task = message.get("task") if message else None
                if not task or task["state"] == "completed" and caller.access.readable(message["channel"]):
                    continue
                for need in task["needs"]:
                    if need == mid:
                        raise bad_need(str(reached[at]), f"waits for #{mid} already: they would wait for each other")
                    if need not in reached:
                        reached[need] = reached[at]
                        nxt.append(need)
            if len(reached) > NEEDS_WALK_MAX:
                raise bad_need(str(added[0]), f"has more than {NEEDS_WALK_MAX} tasks behind it and the others: too many "
                                              f"to check that none waits for #{mid}")
            level = nxt

    def satisfied(self, task: dict, but: Optional[int] = None) -> bool:
        ids = [n for n in task["needs"] if n != but]
        return all((self.board.log.message(i) or {}).get("task", {}).get("state") == "completed" for i in ids)

    def readied(self, mid: int) -> None:
        rows = self.board.log.db.execute(
            "SELECT doc FROM messages WHERE root=id AND json_extract(doc, '$.task.state')='waiting' ORDER BY id")
        for row in rows.fetchall():
            root = json.loads(row[0])
            if mid in root["task"]["needs"] and self.satisfied(root["task"], mid):
                self.event("task.ready", {"id": root["id"], "thread": root["thread"]}, root)

    def answer(self, root: dict, **extra) -> dict:
        return dict({"task": self.board.view(self.board.log.message(root["id"]))}, **extra)

    # ---- hooks on message writes ------------------------------------------------------------

    def held_by_edit(self, root: dict, caller: Caller) -> None:
        task = root.get("task")
        if root["re"] is not None or root["deleted"] or not task or self.owned_by(task, caller):
            return
        if task["state"] not in ("waiting", "ready", "claimed"):
            return
        self.event("task.blocked", {"id": root["id"], "thread": root["thread"], "kind": "edited", "reason": EDITED,
                                    "by": caller.author()}, root)

    def canceled_by_delete(self, root: dict, caller: Caller) -> None:
        task = root.get("task")
        if root["re"] is not None or not task or task["state"] in ("completed", "canceled"):
            return
        self.event("task.canceled", {"id": root["id"], "thread": root["thread"], "reason": "deleted",
                                     "by": caller.author()}, root)

    # ---- routes ------------------------------------------------------------------------------

    def create(self, caller: Caller, body: Any) -> Tuple[int, dict]:
        body = rules.strict(body, {"channel", "re", "text", "labels", "noSync", "attachments", "needs", "for", "claim",
                                   "lease", "token", "id"})
        channel, re_ = body.get("channel"), body.get("re")
        if (channel is None) == (re_ is None):
            raise invalid("a task needs `channel` and `text` for a new thread, or `re` for a thread that's there")
        claim = bool(rules.boolean(body.get("claim"), "claim"))
        if body.get("lease") is not None and not claim:
            raise invalid("`lease` goes with `claim`")
        if body.get("token") is not None and not claim:
            raise invalid("`token` goes with `claim`")
        lease = lease_of(body.get("lease"))
        token = client_token(body.get("token")) or secrets.token_urlsafe(16)
        refs = needs_refs(body.get("needs"))
        assigned = self.own_actor(caller.principal, body.get("for"))
        if re_ is not None:
            if any(body.get(k) is not None for k in ("text", "labels", "noSync", "attachments", "id")):
                raise invalid("`text`, `labels`, `noSync`, `attachments`, and `id` are a new thread's: "
                              "`re` makes a task of a thread as it is")
            return 200, self.adopt(caller, rules.ref(re_, "re"), refs, assigned, claim, lease, token)
        rules.channel_path(channel)
        if claim:
            authorize(caller.access, "label", channel)
        post = {k: body[k] for k in ("channel", "text", "labels", "noSync", "attachments", "id") if k in body}
        if not isinstance(post.get("text", ""), str):
            raise invalid("text is a string")
        made: Dict[str, Any] = {}

        def along(root: dict) -> None:
            ids, completed = self.needs_among(caller, self.named_needs(refs, None))
            waits = bool(ids) and not completed
            if claim and waits:
                raise conflict("task_waiting", f"the task would wait for {', '.join(f'#{i}' for i in ids)}: nothing was made")
            if claim and assigned is not None and assigned != caller.actor:
                raise conflict("task_assigned", f"the task would be assigned to {assigned}: nothing was made")
            about = {"id": root["id"], "thread": root["thread"]}
            self.event("task.created", dict(about, needs=ids, **{"for": assigned}, by=caller.author()), root)
            if ids and not waits:
                self.event("task.ready", about, root)
            if claim:
                made["claim"] = self.claim_events(root, caller, lease, token)

        posted = self.board.post(caller, post, along=along, task=True)
        root = self.board.log.message(int(posted["message"]["id"]))
        if not root.get("task"):
            raise conflict("duplicate_id", "that id was already used for a different write")
        extra = {}
        if made.get("claim"):
            extra["claim"] = made["claim"]
        elif claim and root["task"].get("claim") and hmac.compare_digest(hash_of(token), root["task"]["claim"]["token"]):
            extra["claim"] = {"epoch": root["task"]["epoch"], "token": token, "until": root["task"]["claim"]["until"]}
        return 201, self.answer(root, **extra)

    def adopt(self, caller: Caller, ref: str, refs: List[str], assigned: Optional[str], claim: bool,
              lease: Optional[int], token: str) -> dict:
        found = self.board.readable_message(caller, ref)
        authorize(caller.access, "label", found["channel"])
        made: Dict[str, Any] = {}

        def run():
            root = self.board.log.message(found["id"])
            if root["re"] is not None:
                raise invalid(f"#{root['id']} is a reply: a task is a thread, so name its root, #{root['re']}")
            if root["deleted"]:
                raise BoardError(400, "message_deleted", "message was deleted")
            if root.get("task"):
                raise conflict("already_a_task", f"#{root['id']} is a task already")
            ids, completed = self.needs_among(caller, self.named_needs(refs, root["id"]))
            waits = bool(ids) and not completed
            if claim and waits:
                raise conflict("task_waiting", f"#{root['id']} would wait for {', '.join(f'#{i}' for i in ids)}: "
                                               "it wasn't made a task")
            if claim and assigned is not None and assigned != caller.actor:
                raise conflict("task_assigned", f"#{root['id']} would be assigned to {assigned}: it wasn't made a task")
            self.board.seen(caller)
            about = {"id": root["id"], "thread": root["thread"]}
            self.event("task.created", dict(about, needs=ids, **{"for": assigned}, by=caller.author()), root)
            if ids and not waits:
                self.event("task.ready", about, root)
            if claim:
                made["claim"] = self.claim_events(root, caller, lease, token)
            return root

        root = self.board.write(run)
        return self.answer(root, **({"claim": made["claim"]} if made.get("claim") else {}))

    def create_many(self, caller: Caller, body: Any) -> Tuple[int, dict]:
        body = rules.strict(body, {"channel", "tasks", "id", "request"})
        channel = rules.channel_path(body.get("channel"))
        tasks = body.get("tasks")
        if not isinstance(tasks, list) or not tasks:
            raise invalid("tasks is a list of 1 or more tasks")
        if len(tasks) > BATCH_MAX:
            raise BoardError(400, "batch_too_large", f"a batch makes at most {BATCH_MAX} tasks, and this one has {len(tasks)}")
        client_id = body.get("id")
        if client_id is not None and (not isinstance(client_id, str) or not 1 <= len(client_id) <= 200):
            raise invalid("id is a string of 1 to 200 characters")
        request = body.get("request") or hashlib.sha256(json.dumps(
            {"channel": channel, "tasks": tasks}, sort_keys=True).encode()).hexdigest()[:64]
        keys: Dict[str, int] = {}
        specs = []
        for at, task in enumerate(tasks):
            task = rules.strict(task, {"key", "text", "labels", "noSync", "attachments", "needs", "for"}, f"tasks.{at}")
            key = task.get("key")
            if key is not None:
                if not isinstance(key, str) or not key or len(key) > KEY_MAX:
                    raise invalid(f"tasks.{at}.key: a task's key is at most {KEY_MAX} characters")
                if key in keys:
                    raise BoardError(400, "invalid_needs", f'needs: two tasks of the batch have the key "{key}"')
                keys[key] = at
            text = task.get("text")
            if not isinstance(text, str) or not text.strip() and not task.get("attachments"):
                raise invalid(f"tasks.{at}.text: message text is empty")
            rules.text(text, allow_empty=True)
            labels = rules.labels(task.get("labels"))
            self.board.check_labels(labels)
            needs = task.get("needs") or []
            if not isinstance(needs, list):
                raise invalid(f"tasks.{at}.needs is a list")
            specs.append({"text": text, "labels": labels, "noSync": bool(task.get("noSync")), "needs": needs,
                          "for": self.own_actor(caller.principal, task.get("for")), "key": key})
        inside: List[List[int]] = []
        outside: List[Dict[int, str]] = []
        for spec in specs:
            mine, theirs = [], []
            for need in spec["needs"]:
                if isinstance(need, dict):
                    key = need.get("key")
                    if set(need) != {"key"} or key not in keys:
                        raise BoardError(400, "invalid_needs", f'needs: no task of the batch has the key "{key}"')
                    if keys[key] == specs.index(spec):
                        raise BoardError(400, "invalid_needs", f'needs: the task with the key "{key}" waits for itself')
                    mine.append(keys[key])
                elif isinstance(need, str):
                    theirs.append(need)
                else:
                    raise invalid("needs takes a task's ID or {key}")
            if len(set(mine)) + len(set(theirs)) > NEEDS_MAX:
                raise invalid(f"needs: a task waits for at most {NEEDS_MAX} tasks")
            inside.append(sorted(set(mine)))
            outside.append(self.named_needs(theirs, None))
        self.batch_cycle(inside, specs)
        authorize(caller.access, "post", channel)
        if any(spec["labels"] for spec in specs):
            authorize(caller.access, "label", channel)

        def run():
            if client_id is not None:
                made = self.batch(caller, client_id)
                if made is not None:
                    if made["request"] != request:
                        raise conflict("duplicate_id", "that id was already used for a different write")
                    return made["roots"]
            needs = [self.needs_among(caller, refs) for refs in outside]
            self.board.seen(caller)
            roots = []
            for at, spec in enumerate(specs):
                thread = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{caller.actor}:{client_id}:{at}")) if client_id else str(uuid.uuid4())
                root = self.board.new_root(caller, channel, spec["text"], spec["labels"], spec["noSync"], thread)
                roots.append(root)
            for at, root in enumerate(roots):
                ids, completed = needs[at]
                waits_for = ids + [roots[other]["id"] for other in inside[at]]
                about = {"id": root["id"], "thread": root["thread"]}
                self.event("task.created", dict(about, needs=waits_for, **{"for": specs[at]["for"]}, by=caller.author()), root)
                if ids and completed and not inside[at]:
                    self.event("task.ready", about, root)
            if client_id is not None:
                self.board.log.db.execute("INSERT INTO batches VALUES (?,?,?,?)",
                                          (caller.actor, client_id, request, json.dumps([r["id"] for r in roots])))
            return [r["id"] for r in roots]

        ids = self.board.write(run)
        return 201, {"tasks": self.board.views([self.board.log.message(i) for i in ids])}

    def batch_cycle(self, inside: List[List[int]], specs: List[dict]) -> None:
        state: Dict[int, int] = {}

        def visit(at: int) -> None:
            if state.get(at) == 2:
                return
            if state.get(at) == 1:
                key = specs[at]["key"]
                raise BoardError(400, "invalid_needs", f'needs: the task with the key "{key}" waits for itself')
            state[at] = 1
            for other in inside[at]:
                visit(other)
            state[at] = 2

        for at in range(len(inside)):
            visit(at)

    def batch(self, caller: Caller, client_id: str) -> Optional[dict]:
        row = self.board.log.db.execute("SELECT request, roots FROM batches WHERE actor=? AND client_id=?",
                                        (caller.actor, client_id)).fetchone()
        return {"request": row[0], "roots": json.loads(row[1])} if row else None

    def created(self, caller: Caller, client_id: str, request: Optional[str]) -> dict:
        made = self.batch(caller, client_id)
        if made is None:
            raise BoardError(404, "batch_not_found", f"no batch of yours has id {client_id}")
        if request is not None and made["request"] != request:
            raise conflict("duplicate_id", "that id was already used for a different write")
        return {"tasks": self.board.views([self.board.log.message(i) for i in made["roots"]])}

    def listing(self, caller: Caller, query: dict) -> dict:
        wanted = query.get("state") or "open"
        if wanted not in ("open", "all") + STATES:
            raise invalid("state is open, all, or a task state")
        states = None if wanted == "all" else OPEN_STATES if wanted == "open" else ("ready", "claimed") if wanted == "ready" else (wanted,)
        filters = {k: query[k] for k in ("channel", "by", "label") if query.get(k) is not None}
        match = self.board.matcher(caller, filters)
        owners = self.board.who(query["owner"]) if query.get("owner") else None
        assignees = self.board.who(query["for"]) if query.get("for") else None
        needed = None
        if query.get("needs") is not None:
            needed = parse_ref(query["needs"]) or -1
        limit = query.get("limit") or 50
        last = 0
        if query.get("after") is not None:
            anchor = parse_ref(query["after"])
            if anchor is None and query["after"] != "0":
                raise BoardError(400, "invalid_cursor", f"{query['after']} isn't a cursor or a message ID on this board")
            last = anchor or 0
        head = self.board.log.head()
        found = []
        rows = self.board.log.db.execute(
            "SELECT doc FROM messages WHERE root=id AND json_extract(doc, '$.task') IS NOT NULL AND id>? ORDER BY id",
            (last,))
        cursor = head
        for row in rows:
            root = json.loads(row[0])
            task = root["task"]
            if not caller.access.readable(root["channel"]):
                continue
            if states is not None and task["state"] not in states:
                continue
            if wanted not in ("all", "open") and state_now(task) != wanted:
                continue
            if not match(root) or owners is not None and task["owner"] not in owners:
                continue
            if assignees is not None and (task["for"] is None or task["for"] not in assignees):
                continue
            if needed is not None and needed not in task["needs"]:
                continue
            found.append(root)
            if not query.get("latest") and len(found) == limit:
                cursor = root["id"]
                break
        summaries = []
        for root in found:
            replies = [r for r in self.board.log.replies(root["id"]) if not r["deleted"]]
            summaries.append((root, len(replies), replies[-1] if replies else None))
        if query.get("latest"):
            summaries.sort(key=lambda s: (s[2] or s[0])["createdAt"])
            summaries = summaries[-limit:]
        out = []
        for root, count, last_reply in summaries:
            views = self.board.views([root] + ([last_reply] if last_reply else []))
            out.append({"message": views[0], "replies": count, "last": views[1] if last_reply else None})
        return {"tasks": out, "cursor": str(cursor)}

    def claim(self, caller: Caller, ref: str, body: Any) -> dict:
        body = rules.strict(body, {"lease", "token"})
        lease = lease_of(body.get("lease"))
        sent = client_token(body.get("token"))
        root = self.task_of(caller, ref)
        authorize(caller.access, "label", root["channel"])
        token = sent or secrets.token_urlsafe(16)

        def run():
            found = self.fresh(root["id"])
            task = found["task"]
            if (sent is not None and task["state"] == "claimed" and not lapsed(task)
                    and hmac.compare_digest(hash_of(sent), task["claim"]["token"])):
                return {"epoch": task["epoch"], "token": sent, "until": task["claim"]["until"]}
            self.claimable(found, caller)
            self.board.seen(caller)
            return self.claim_events(found, caller, lease, token)

        claim = self.board.write(run)
        return self.answer(root, claim=claim)

    def claim_ready(self, caller: Caller, body: Any) -> dict:
        body = rules.strict(body, {"channel", "label", "from", "lease", "wait", "token"})
        channel = body.get("channel")
        if not isinstance(channel, str) or not channel:
            raise invalid("channel names a channel, or a channel and its subtree (work/)")
        subtree = channel.endswith("/")
        path = rules.channel_path(channel[:-1] if subtree else channel)
        labels = rules.labels(body.get("label"), new=False)
        owners = {caller.principal}
        sources = body.get("from") or []
        if not isinstance(sources, list) or len(sources) > FROM_MAX:
            raise invalid(f"from: a claim takes tasks from at most {FROM_MAX} owners")
        for value in sources:
            if not isinstance(value, str) or not re.match(r"^[^\s:]+:\S+$", value):
                raise BoardError(400, "invalid_from", f"from: {value} is a handle, which several can share: name the owner by ID")
            owners.add(value)
        lease = lease_of(body.get("lease"))
        wait = body.get("wait") or 0
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 0 <= wait <= 300:
            raise invalid("wait is 0 to 300 seconds")
        token = client_token(body.get("token")) or secrets.token_urlsafe(16)
        if not subtree:
            authorize(caller.access, "label", path)
        elif not caller.access.anywhere("label"):
            raise forbidden("this token can't label anywhere, so it can't claim a task")
        deadline = time.monotonic() + wait
        pause = 0.1
        while True:
            taken = self.board.write(lambda: self.take_next(caller, path, subtree, labels, owners, lease, token))
            if taken is not None:
                root, claim = taken
                return self.answer(root, claim=claim)
            if time.monotonic() >= deadline:
                return {"task": None}
            time.sleep(min(pause, max(0.0, deadline - time.monotonic())))
            pause = min(pause * 2, 1.0)

    def take_next(self, caller: Caller, path: str, subtree: bool, labels: Dict[str, str], owners: set,
                  lease: Optional[int], token: str):
        rows = self.board.log.db.execute(
            "SELECT doc FROM messages WHERE root=id AND json_extract(doc, '$.task.state') IN ('ready','claimed') "
            "AND (channel=? OR (? AND substr(channel, 1, ?)=?)) ORDER BY id",
            (path, int(subtree), len(path) + 1, path + "/"))
        mine = pool = None
        for row in rows:
            root = json.loads(row[0])
            task = root["task"]
            if not caller.access.can("label", root["channel"]) or root["deleted"]:
                continue
            if any(root["labels"].get(k) != v for k, v in labels.items()):
                continue
            if state_now(task) != "ready":
                continue
            if self.assigned_to(task, caller):
                mine = root
                break
            if task["for"] is None and pool is None and task["owner"] in owners:
                pool = root
        root = mine or pool
        if root is None:
            return None
        self.board.seen(caller)
        return root, self.claim_events(root, caller, lease, token)

    def renew(self, caller: Caller, ref: str, body: Any) -> dict:
        body = rules.strict(body, {"epoch", "token", "lease"})
        epoch, token = proof_of(body)
        lease = lease_of(body.get("lease"))
        root = self.task_of(caller, ref)
        made = {}

        def run():
            found = self.fresh(root["id"])
            self.fenced(found, epoch, token)
            made["until"] = iso_in(min(lease or LEASE_DEFAULT_S, LEASE_MAX_S))
            self.board.seen(caller)
            self.event("task.renewed", {"id": found["id"], "thread": found["thread"], "epoch": epoch,
                                        "until": made["until"], "by": caller.author()}, found)

        self.board.write(run)
        return self.answer(root, until=made["until"])

    def settle(self, caller: Caller, ref: str, body: Any, kind: str) -> dict:
        allowed = {"epoch", "token"} | ({"result"} if kind == "task.completed" else {"reason"} if kind == "task.failed" else set())
        body = rules.strict(body, allowed)
        epoch, token = proof_of(body)
        extra = {}
        if kind == "task.completed":
            extra["result"] = note(body.get("result"), "result", False)
        if kind == "task.failed":
            extra["reason"] = note(body.get("reason"), "reason", True)
        root = self.task_of(caller, ref)

        def run():
            found = self.fresh(root["id"])
            self.fenced(found, epoch, token)
            self.board.seen(caller)
            about = {"id": found["id"], "thread": found["thread"], "epoch": epoch, "by": caller.author()}
            self.event(kind, dict(about, **extra), found)
            if kind == "task.completed":
                self.readied(found["id"])

        self.board.write(run)
        return self.answer(root)

    def block(self, caller: Caller, ref: str, body: Any) -> dict:
        body = rules.strict(body, {"reason", "kind", "epoch", "token"})
        reason = note(body.get("reason"), "reason", True)
        kind = body.get("kind")
        if kind is not None:
            if not isinstance(kind, str) or not HOLD_KIND.match(kind):
                raise invalid("kind: a kind is up to 64 lowercase letters, numbers, and _.-")
            if kind == "edited":
                raise invalid("`edited` is the board's own kind, for a task whose root someone else edited: name another")
        if (body.get("epoch") is None) != (body.get("token") is None):
            raise invalid("a claim is its `epoch` and its `token`: pass both, or neither")
        proof = proof_of(body) if body.get("epoch") is not None else None
        root = self.task_of(caller, ref)
        if proof is None:
            self.owns(caller, root)

        def run():
            found = self.fresh(root["id"])
            task, mid = found["task"], found["id"]
            if proof:
                self.fenced(found, *proof)
            else:
                state = state_now(task)
                if state == "claimed":
                    raise conflict("task_claimed", f"#{mid} is claimed until {task['claim']['until']}: only its claim holds it")
                if state == "blocked":
                    raise conflict("task_blocked", f"#{mid} is held already: {task['blocked']['reason']}")
                if task["state"] in FINISHED:
                    raise conflict("task_finished", f"#{mid} is {task['state']}")
            self.board.seen(caller)
            self.event("task.blocked", {"id": mid, "thread": found["thread"], "kind": kind, "reason": reason,
                                        "by": caller.author()}, found)

        self.board.write(run)
        return self.answer(root)

    def unblock(self, caller: Caller, ref: str) -> dict:
        root = self.task_of(caller, ref)
        self.owns(caller, root)

        def run():
            found = self.fresh(root["id"])
            task = found["task"]
            if task["state"] in FINISHED:
                raise conflict("task_finished", f"#{found['id']} is {task['state']}")
            if task["state"] != "blocked":
                return
            self.board.seen(caller)
            about = {"id": found["id"], "thread": found["thread"]}
            ready = bool(task["needs"]) and self.satisfied(task)
            self.event("task.unblocked", dict(about, by=caller.author()), found)
            if ready:
                self.event("task.ready", about, found)

        self.board.write(run)
        return self.answer(root)

    def reopen(self, caller: Caller, ref: str) -> dict:
        root = self.task_of(caller, ref)
        self.owns(caller, root)

        def run():
            found = self.fresh(root["id"])
            state = found["task"]["state"]
            if state in ("completed", "canceled"):
                raise conflict("task_finished", f"#{found['id']} is {state}")
            if state == "failed":
                self.board.seen(caller)
                self.event("task.reopened", {"id": found["id"], "thread": found["thread"], "by": caller.author()}, found)

        self.board.write(run)
        return self.answer(root)

    def assign(self, caller: Caller, ref: str, body: Any) -> dict:
        body = rules.strict(body, {"for"})
        if "for" not in body:
            raise invalid("for is an actor, or null")
        root = self.task_of(caller, ref)
        self.owns(caller, root)
        assigned = self.own_actor(root["task"]["owner"], body["for"])

        def run():
            found = self.fresh(root["id"])
            if found["task"]["state"] in FINISHED:
                raise conflict("task_finished", f"#{found['id']} is {found['task']['state']}")
            if found["task"]["for"] != assigned:
                self.board.seen(caller)
                self.event("task.assigned", {"id": found["id"], "thread": found["thread"], "for": assigned,
                                             "by": caller.author()}, found)

        self.board.write(run)
        return self.answer(root)

    def needs(self, caller: Caller, ref: str, body: Any) -> dict:
        body = rules.strict(body, {"needs"})
        if "needs" not in body:
            raise invalid("needs is a list of task IDs")
        refs = needs_refs(body["needs"])
        root = self.task_of(caller, ref)
        self.owns(caller, root)

        def run():
            found = self.fresh(root["id"])
            task, mid = found["task"], found["id"]
            if task["state"] in FINISHED:
                raise conflict("task_finished", f"#{mid} is {task['state']}")
            over = lapsed(task)
            if task["state"] == "claimed" and not over:
                raise conflict("task_claimed", f"#{mid} is claimed until {task['claim']['until']}: what it needs changes "
                                               "once no one holds it")
            ids, completed = self.needs_among(caller, self.named_needs(refs, mid))
            if len(ids) == len(task["needs"]) and all(i in task["needs"] for i in ids):
                return
            self.acyclic(caller, mid, [i for i in ids if i not in task["needs"]])
            self.board.seen(caller)
            about = {"id": mid, "thread": found["thread"]}
            if over:
                self.event("task.expired", dict(about, epoch=task["epoch"]), found)
            blocked = found["task"]["state"] == "blocked"
            self.event("task.needs_changed", dict(about, needs=ids, by=caller.author()), found)
            if ids and completed and not blocked:
                self.event("task.ready", about, found)

        self.board.write(run)
        return self.answer(root)

    def cancel(self, caller: Caller, ref: str, body: Any) -> dict:
        body = rules.strict(body, {"reason"})
        reason = note(body.get("reason"), "reason", True)
        root = self.task_of(caller, ref)
        self.owns(caller, root)

        def run():
            found = self.fresh(root["id"])
            state = found["task"]["state"]
            if state in ("completed", "canceled"):
                raise conflict("task_finished", f"#{found['id']} is {state}")
            self.board.seen(caller)
            self.event("task.canceled", {"id": found["id"], "thread": found["thread"], "reason": reason,
                                         "by": caller.author()}, found)

        self.board.write(run)
        return self.answer(root)
