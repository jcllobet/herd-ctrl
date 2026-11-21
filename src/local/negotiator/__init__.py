import hashlib
import json
import os
from typing import List, Optional

from local.negotiator import cli, prompt
from local.negotiator.turn import DECISION_ACTS, Said, turn
from contract.platform import load_config, log_event


class Memory:

    def __init__(self, home: str, agent: str, decision: str):
        name = hashlib.sha256(f"{agent}\n{decision}".encode()).hexdigest()[:24]
        self.path = os.path.join(home, "negotiator", f"{name}.jsonl")

    def add(self, said: Said) -> None:
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as file:
            file.write(json.dumps(said.as_json(), ensure_ascii=False) + "\n")

    def said(self) -> List[Said]:
        try:
            with open(self.path, encoding="utf-8") as file:
                lines = file.read().splitlines()
        except OSError:
            return []
        out, seen = [], set()
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item["id"] not in seen:
                seen.add(item["id"])
                out.append(Said(item["id"], item["by"], item["act"], item["text"], tuple(item["data"])))
        return out


def _heard(event: dict) -> Optional[Said]:
    data = event.get("data") or {}
    if event.get("type") != "decision.act" or not data.get("message") or data.get("act") not in DECISION_ACTS:
        return None
    return Said(data["message"], event.get("actor", ""), data["act"], data.get("text", ""), tuple(data.get("data") or ()))


def _from_thread(shown: dict) -> List[Said]:
    return [Said(m["id"], m["from"], m["act"], m["text"], tuple(m.get("data") or ()))
            for m in shown.get("messages") or [] if m.get("act") in DECISION_ACTS]


def next_act(decision: dict, context: dict) -> Optional[dict]:
    me, owner = context["agent"], context["owner"]
    home = load_config().home
    memory = Memory(home, me, decision["id"])
    heard = _heard(context.get("event") or {})
    if heard is not None and heard.by != me:
        memory.add(heard)
    shown = context.get("thread")
    if shown:
        decision = shown.get("decision") or decision
    said = _from_thread(shown) if shown else memory.said()
    move = turn(decision, said, me)
    if not move.acts:
        return None
    owner_file = prompt.read_owner([os.path.join(home, "owner.md"),
                                    os.path.join(context.get("cwd") or home, ".pastor", "owner.md")])
    session = prompt.summary(context.get("transcript_path"))
    thread_view = (shown or {}).get("thread") or {}
    task = thread_view.get("app") == "task" or any("parts" in (b.get("value") or {}) for s in said for b in s.data)
    text = prompt.build(me=me, owner=owner, decision=decision, turn=move, said=said, owner_file=owner_file,
                        session=session, topic=thread_view.get("topic", ""), task=task)
    answer = cli.ask(text, schema=prompt.schema(move, decision["standing"], task), owner=owner, home=home)
    envelope = None if answer is None else prompt.read_answer(
        answer, turn=move, me=me, thread=decision["thread"], parties=decision["standing"], task=task)
    if envelope is None:
        log_event("negotiator.no_act", agent=me, decision=decision["id"], acts=list(move.acts),
                  reason="no answer" if answer is None else "unusable answer")
        return None
    public = "\n".join([owner_file.public, decision.get("question", ""), thread_view.get("topic", "")]
                       + [s.text for s in said] + list(decision["standing"]))
    if prompt.leak(owner_file.private, public, envelope) is not None:
        log_event("negotiator.no_act", agent=me, decision=decision["id"], act=envelope["act"],
                  reason="the answer gave away a private line")
        return None
    memory.add(Said(envelope["id"], me, envelope["act"], envelope["text"], tuple(envelope.get("data") or ())))
    log_event("negotiator.act", agent=me, decision=decision["id"], act=envelope["act"])
    return envelope
