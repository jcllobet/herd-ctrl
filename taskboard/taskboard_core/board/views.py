from __future__ import annotations

import json
from typing import Dict, Optional

ID_FIELDS = ("id", "re", "replyTo")
HIDDEN_EVENTS = {"actor.seen", "message.synced", "message.files_synced", "task.renewed"}
MESSAGE_KEYS = ("id", "channel", "text", "re", "replyTo", "thread", "labels", "reactions", "by", "noSync", "origin",
                "from", "createdAt", "editedAt", "deleted", "undelivered", "attachments", "links")


def ref(value) -> Optional[str]:
    return None if value is None else str(value)


def actor_view(actor: Optional[dict], with_id: bool = False) -> Optional[dict]:
    """An actor as people see it: kind, handle, name, avatar, and who it acts through."""
    if actor is None:
        return None
    out = {"id": actor["id"]} if with_id else {}
    out.update(kind=actor["kind"], handle=actor["handle"], name=actor["name"], avatar=actor.get("avatar"))
    for key in ("via", "platform"):
        if actor.get(key) is not None:
            out[key] = actor[key]
    if actor.get("verified"):
        out["verified"] = True
    return out


def message_view(message: dict, actors: Dict[str, dict], task_view=None) -> dict:
    """A message as clients read it: its IDs as strings, its author, its blocks, and its task on a root."""
    out = {key: message.get(key) for key in MESSAGE_KEYS}
    for key in ID_FIELDS:
        out[key] = ref(message.get(key))
    out["links"] = [dict(link, message=ref(link.get("message"))) for link in message.get("links", [])]
    out["version"] = message["version"]
    out["revision"] = message["revision"]
    if message.get("schedule"):
        out["schedule"] = {"id": f"s{message['schedule']['id']}", "n": message["schedule"]["n"]}
    if message.get("task") and task_view is not None:
        out["task"] = task_view(message["task"])
    out["author"] = actor_view(actors.get(message["by"]["actor"]))
    out["blocks"] = message.get("blocks", [])
    return out


def payload_view(payload: dict) -> dict:
    out = {}
    for key, value in payload.items():
        if key in ("token", "blocks"):
            continue
        if key in ID_FIELDS:
            out[key] = ref(value)
        elif key == "needs":
            out[key] = [ref(v) for v in value]
        elif key == "links":
            out[key] = [dict(link, message=ref(link.get("message"))) for link in value]
        elif key == "schedule" and isinstance(value, dict):
            out[key] = {"id": f"s{value['id']}", "n": value["n"]}
        else:
            out[key] = value
    return out


def event_view(row, actors: Dict[str, dict], task_view=None) -> dict:
    payload = json.loads(row["payload"])
    out = {"cursor": str(row["idx"]), "type": row["type"], "createdAt": row["created_at"], "payload": payload_view(payload)}
    if row["snapshot"]:
        out["message"] = message_view(json.loads(row["snapshot"]), actors, task_view)
    by = payload.get("by")
    if isinstance(by, dict) and by.get("actor") in actors:
        out["actor"] = actor_view(actors[by["actor"]], with_id=True)
    return out
