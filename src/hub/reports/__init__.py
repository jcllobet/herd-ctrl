from typing import Dict, List, Mapping, Optional

from contract import DecisionRecord
from hub import decisions, delivery, registry, threads
from hub.events import append
from contract.platform import PastorError, log_event, new_id, now_ms

ROUTES: list = []
TASK_KINDS = ("plan", "amendment")
TEXT_LIMIT = 4000

DECIDED_BY = {
    "parties": "Every party accepted this plan.",
    "controller": "The first mover decided it as controller.",
    "owners": "An owner decided it.",
    "rule": "The owners did not answer, so the policy rule chose the latest plan.",
}
PROVISIONAL = ("It is provisional: either owner can reopen the question by opening a new discussion on it "
               "(pastor_discuss).")
NOTICES = {
    "decision.escalated": ('The agents did not settle "{topic}" within their budget, so it is now up to you and '
                           "the other owner. Decide, veto or change the mode from the Pastor frontend, or tell "
                           "your agent what you want."),
    "decision.timed_out": 'The decision on "{topic}" timed out because a party went offline. Nothing was decided.',
}


def compose(record: DecisionRecord, *, owner: str, topic: str, kind: str,
            owner_of: Mapping[str, Optional[str]]) -> str:
    subject = "the task plan" if kind in TASK_KINDS else "the decision"
    lines = [f'Pastor report for {owner}: {subject} on "{topic}", record {record["id"]}.',
             DECIDED_BY[record["decided_by"]]]
    if record["provisional"]:
        lines.append(PROVISIONAL)
    plan = record["plan"]
    lines.append("The plan, in this order:" if plan else "The record has no plan steps.")
    mine = []
    for step in plan:
        whose = owner_of.get(step["agent"])
        label = "your agent" if whose == owner else f"{whose}'s agent" if whose else "no owner"
        refs = f" ({', '.join(step['refs'])})" if step.get("refs") else ""
        lines.append(f"{step['step']}. {step['agent']}, {label}: {step['does']}{refs}")
        if whose == owner:
            mine.append(step["step"])
    if mine:
        steps = f"step {mine[0]}" if len(mine) == 1 else f"steps {', '.join(map(str, mine[:-1]))} and {mine[-1]}"
        start = "it goes first" if mine[0] == 1 else f"step {mine[0]} starts once step {mine[0] - 1} is done"
        lines.append(f"Your agent does {steps}; {start}.")
    elif plan:
        lines.append("None of your agents has a step in this plan.")
    text = "\n".join(lines)
    return text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT - 3] + "..."


def _owner_of(tx, agent: str) -> Optional[str]:
    try:
        return registry.card_of(tx, agent)["owner"]
    except PastorError:
        return None


def _parties_by_owner(tx, thread: dict) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for p in thread["participants"]:
        owner = _owner_of(tx, p["agent"]) if p["role"] == "party" else None
        if owner and owner != delivery.HUB:
            out.setdefault(owner, []).append(p["agent"])
    return out


def _event_data(record: DecisionRecord, owner: str, kind: str, thread: str, text: str) -> dict:
    subject = {"task": thread} if kind in TASK_KINDS else {"decision": record["decision"]}
    return {"owner": owner, **subject, "text": text, "record": record["id"]}


def report_for(tx, *, record: DecisionRecord, thread: str, owner: str, kind: str = "decision") -> dict:
    stored = tx.execute("SELECT text FROM reports WHERE record = ? AND owner = ? AND kind = ?",
                        (record["id"], owner, kind)).fetchone()
    if stored is not None:
        return _event_data(record, owner, kind, thread, stored["text"])
    view = threads.thread_view(tx, thread)
    agents = _parties_by_owner(tx, view).get(owner)
    if not agents:
        raise PastorError("invalid_input", f"{owner} has no agent among the parties of {thread}",
                          "Report only to the owners of the thread's parties.")
    owner_of = {step["agent"]: _owner_of(tx, step["agent"]) for step in record["plan"]}
    text = compose(record, owner=owner, topic=view["topic"], kind=kind, owner_of=owner_of)
    log_event("report.created", record=record["id"], owner=owner, kind=kind)
    return _deliver(tx, record, owner, kind, thread, text, agents)


def _deliver(tx, record: DecisionRecord, owner: str, kind: str, thread: str, text: str, agents: List[str]) -> dict:
    sent = delivery.notify(tx, thread=thread, to=agents, text=text,
                           data=[{"schema": "decision_record@1", "value": record}])
    tx.execute("INSERT INTO reports(id, record, owner, kind, task, message, text, created_ms) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
               (new_id("rp_"), record["id"], owner, kind, thread if kind in TASK_KINDS else None,
                sent["message"]["id"], text, now_ms()))
    data = _event_data(record, owner, kind, thread, text)
    append(tx, space=sent["message"]["space"], type="report.delivered", actor="hub", data=data, thread=thread)
    return data


def _on_decision(tx, event: dict) -> None:
    kind = event["type"]
    if kind != "decision.made" and kind not in NOTICES:
        return
    thread = threads.thread_view(tx, event["thread"])
    parties = _parties_by_owner(tx, thread)
    if kind in NOTICES:
        if parties:
            delivery.notify(tx, thread=thread["id"], to=[a for agents in parties.values() for a in agents],
                            text=NOTICES[kind].format(topic=thread["topic"]))
        return
    if thread["app"] == "task":
        return
    for owner in parties:
        report_for(tx, record=event["data"], thread=thread["id"], owner=owner)


decisions.subscribe("reports", _on_decision)
