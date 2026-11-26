import os
import re
import subprocess
import sys

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CASE = "tests.test_flow_handoff."
TABLE = CASE + "EligibilityTest.test_each_rule_refuses_an_agent_on_its_own_and_the_paused_owners_agents_come_first"
WALK = CASE + "HandoffTest.test_a_paused_task_walks_the_handoff_chart_as_Handoff_tla_does"
CLAIM = CASE + "HandoffTest.test_a_claim_wins_once_only_while_its_offer_is_open_and_its_taker_still_fits"
NOBODY = CASE + "HandoffTest.test_with_nobody_to_take_it_the_owner_is_told_once_and_nothing_of_others"
SOON = CASE + "HandoffTest.test_a_usage_pause_that_resets_soon_waits_for_its_own_agent"
RESTART = CASE + "HandoffTest.test_the_watcher_carries_on_a_handoff_from_the_stored_rows_after_a_restart"
VETO = CASE + "HandoffTest.test_the_owners_veto_setting_decides_when_the_taker_is_woken"
BACK = CASE + "HandoffTest.test_a_takeover_handed_back_by_its_taker_or_past_the_reserve_line_is_not_offered_back"
HOPS = CASE + "HandoffTest.test_a_task_stops_moving_after_three_moves_and_its_owner_is_told_once"
PROMPT = CASE + "TakeoverTest.test_the_takeover_prompt_applies_only_a_well_formed_snapshot_of_the_newest_saved_record"
TAKEOVER = (CASE + "TakeoverTest."
            "test_a_handoff_wake_claims_once_and_starts_one_session_in_the_takeover_clone_with_only_the_record")
LOW = ("tests.test_flow_pause.UsageLowTest."
       "test_usage_past_the_line_tells_the_agent_once_denies_its_edits_after_the_grace_and_pauses_it_at_stop")
HANDOFF, TASKS = "hub/watcher/handoff.py", "hub/board/tasks.py"
WORK, ADAPTER = "local/daemon/work.py", "local/adapters/claude_code.py"
TAKER = "local/daemon/takeover.py"


def rule(code: str, holds: str) -> tuple:
    scope = holds.split(",", 1)[0]
    return f"(\"{code}\", {holds}),", f"(\"{code}\", {scope}, lambda t, p: True),"


cases = [
    ("naive noclaim: a claim is not tied to an open offer", HANDOFF,
     "    if offer[\"state\"] != chart.INITIAL:\n        return None, PastorError(\"claim_lost\"",
     "    if False:\n        return None, PastorError(\"claim_lost\"", CLAIM),
    ("naive nousage: the taker's usage is not checked", HANDOFF,
     *rule("usage_not_ok", "ALL, lambda t, p: t.usage == \"ok\""), TABLE),
    ("naive nofence: a former controller's claim is still accepted", TASKS,
     "    return (row[\"state\"] in chart.RUNNING and row[\"controller\"] == agent and row[\"claim_hash\"] is not None\n"
     "            and hmac.compare_digest(row[\"claim_hash\"], _hash(claim)))", "    return row[\"claim_hash\"] is not None",
     WALK),
    ("naive nooptin: the taker's allow is not checked", HANDOFF,
     *rule("allow_off", "OTHERS, lambda t, p: t.terms.take == \"on\""), TABLE),
    ("naive nocap: the at-once cap is not checked", HANDOFF,
     *rule("at_once_cap", "OTHERS, lambda t, p: t.running < t.terms.at_once"), TABLE),
    ("the daily cap is not checked", HANDOFF, *rule("daily_cap", "OTHERS, lambda t, p: t.today < t.terms.daily"),
     TABLE),
    ("the network switch is not checked", HANDOFF, *rule("token_sharing_off", "OTHERS, lambda t, p: p.sharing_on"),
     TABLE),
    ("the reserve line is not checked", HANDOFF, *rule(
        "reserve_line", "OTHERS, lambda t, p: t.utilization is None or t.utilization < t.terms.reserve"), TABLE),
    ("quiet hours are not checked", HANDOFF,
     *rule("quiet_hours", "OTHERS, lambda t, p: not sharing.quiet(t.terms.quiet_hours, p.now)"), TABLE),
    ("the repository list is not checked", HANDOFF, *rule(
        "repository_not_listed", "OTHERS, lambda t, p: \"*\" in t.terms.repos or p.space in t.terms.repos"), TABLE),
    ("a member who cannot read the repository is offered it", HANDOFF, *rule("cannot_read", "ALL, lambda t, p: t.reads"),
     TABLE),
    ("someone who left the network is offered it", HANDOFF, *rule("not_a_member", "ALL, lambda t, p: t.member"), TABLE),
    ("a teammate's task goes into a person's open session", HANDOFF,
     *rule("not_a_takeover_session", "OTHERS, lambda t, p: t.takeover"), TABLE),
    ("an agent is offered the same task twice in one pause", HANDOFF,
     *rule("offered_in_this_pause", "ALL, lambda t, p: not t.offered"), TABLE),
    ("a taker who handed it back is offered it again", HANDOFF,
     *rule("handed_back_in_this_pause", "ALL, lambda t, p: not t.handed_back"), TABLE),
    ("agents of other people come first", HANDOFF, "    return (taker.owner != pause.origin, ",
     "    return (taker.owner == pause.origin, ", TABLE),
    ("a veto leaves the offer open", HANDOFF, "    _close_offer(tx, tasks.task_row(tx, offer[\"task\"]), offer, \"VETO\", "
     "reason or \"vetoed\", caller.owner)", "    pass", WALK),
    ("a vetoed pause is offered to the next agent", HANDOFF,
     "    if row[\"state\"] != \"paused\" or _vetoed(tx, row) or", "    if row[\"state\"] != \"paused\" or", WALK),
    ("anyone may veto", HANDOFF, "    if caller.owner != offer[\"owner\"]:", "    if False:", WALK),
    ("the veto window does not hold back the claim", HANDOFF,
     "    if offer[\"opens_ms\"] is None or now < offer[\"opens_ms\"]:\n        return None",
     "    if False:\n        return None", WALK),
    ("an expired offer is still claimable", HANDOFF,
     "    if now >= offer[\"deadline_ms\"]:\n        _close_offer(tx, row, offer, \"DEADLINE\", \"deadline\", caller.agent)",
     "    if False:\n        _close_offer(tx, row, offer, \"DEADLINE\", \"deadline\", caller.agent)", CLAIM),
    ("the claim does not check the taker again", HANDOFF, "    why = _still(tx, row, offer, now)\n    if why:\n"
     "        _close_offer(tx, row, offer, \"WITHDRAW\", why, caller.agent)",
     "    why = None\n    if why:\n        _close_offer(tx, row, offer, \"WITHDRAW\", why, caller.agent)", CLAIM),
    ("a resume leaves the offer open", HANDOFF,
     "            _move(tx, offer, \"RESUME\" if event == \"RESUME\" else \"TASK_MOVED\", actor, event.lower())", "            pass",
     CLAIM),
    ("the handoff card is not labeled on Board", TASKS, "    wanted.update(_handoff_labels(tx, row))\n", "", WALK),
    ("the owner is told on every tick", HANDOFF, "    if told and network.member_of(tx, pause.origin):",
     "    if network.member_of(tx, pause.origin):", NOBODY),
    ("the owner is told who refused and why", HANDOFF,
     "        reasons.append(\"no teammate's agent can take it now\")",
     "        reasons.append(\", \".join(f\"{t.owner}: {w}\" for t, w in refused))", NOBODY),
    ("a pause that resets soon is handed off at once", HANDOFF,
     "    return (row[\"paused_reason\"] in USAGE_REASONS and resets is not None", "    return (False", SOON),
    ("the window's end is kept only in memory", HANDOFF,
     "    if offer[\"woken_ms\"] is not None or offer[\"opens_ms\"] is None or now < offer[\"opens_ms\"]:",
     "    if True:", RESTART),
    ("the takeover runs in the person's own checkout", TAKER,
     "            s.takeover, s.space, s.cwd, s.root = project, space, clone, clone",
     "            s.takeover, s.space, s.cwd, s.root = project, space, project, project", TAKEOVER),
    ("the takeover prompt leaves out the three-way merge", TAKER, "4. Apply it: git diff {base} {commit} | git apply -3",
     "4. Apply it.", TAKEOVER),
    ("the status line's percentage is read as a fraction", ADAPTER,
     "return _used(payload[\"rate_limits\"], \"used_percentage\", \"resets_at\", 100.0, \"status_line\")",
     "return _used(payload[\"rate_limits\"], \"used_percentage\", \"resets_at\", 1.0, \"status_line\")", LOW),
    ("a warning names only the top-level window", ADAPTER,
     "        windows = dict(info.get(\"unifiedWindows\") or {})", "        windows = {}", LOW),
    ("the agent is told on every reading", WORK, "            if held.get(\"low_ms\"):\n                continue\n", "",
     LOW),
    ("usage past the line is not low", WORK, "used.utilization >= _env(\"PASTOR_USAGE_LINE\", 0.9)",
     "used.utilization > 1", LOW),
    ("edits are never denied after the grace", WORK, "                return DENIED.format(task=task)",
     "                return None", LOW),
    ("a low agent is asked to check in at Stop, not paused", WORK,
     "            if held.get(\"low_ms\"):\n                self.pause(s, task, \"usage_low\", held.get(\"low_resets\"))\n"
     "            elif", "            if", LOW),
    ("the hub reads the taker's account as always ok", HANDOFF,
     "    if row is None:\n        return \"ok\", None", "    if True:\n        return \"ok\", None", CLAIM),
    ("the veto window is not waited out", HANDOFF, "\"window\": now + window_s * 1000,", "\"window\": now,", VETO),
    ("ask opens without a yes", HANDOFF, "\"ask\": None}[give]", "\"ask\": now}[give]", VETO),
    ("the owner's yes does not wake the taker", HANDOFF, "        _wake(tx, _row(tx, id), now)\n", "", VETO),
    ("never gives to teammates anyway", HANDOFF,
     *rule("owner_never_gives", "OTHERS, lambda t, p: p.give != \"never\""), VETO),
    ("anyone hands back a task", HANDOFF,
     "network.owner_of(row[\"controller\"] or \"\") != caller.owner", "False", BACK),
    ("the reserve line is not checked at a takeover's check-in", HANDOFF, "tasks.HAND_BACK.append(over_reserve)\n", "",
     BACK),
    ("a handed back task is offered to the same person's other agent", HANDOFF,
     "    handed = pause.reason == \"handed_back\"", "    handed = False", BACK),
    ("a task keeps moving past three moves", HANDOFF, "MAX_HOPS = 3", "MAX_HOPS = 4", HOPS),
    ("the owner is not told the task moved", HANDOFF, "        delivery.notify(tx, thread=row[\"id\"], space=row[\"space\"], "
     "to=[offer[\"owner\"]], urgency=\"normal\",", "        delivery.notify(tx, thread=row[\"id\"], space=row[\"space\"], "
     "to=[], urgency=\"normal\",", WALK),
    ("the daemon's own instruction is fenced as a peer's data", "local/daemon/model.py",
     "    if message.get(\"local\") and sender == HUB:", "    if False:", LOW),
    ("the takeover prompt leaves out the task", TAKER, "The task: {title}", "The task:", TAKEOVER),
    ("a busy takeover agent is offered a second task", HANDOFF,
     *rule("takeover_busy", "ALL, lambda t, p: not t.takeover or t.holding == 0"), TABLE),
    ("record fields reach the takeover's shell steps unchecked", TAKER,
     "    if (HEX.match(str(snap.get(\"commit\"))) and HEX.match(str(record.get(\"base\")))",
     "    if (snap.get(\"commit\") and record.get(\"base\")", PROMPT),
    ("late work hides the snapshot from the taker", TAKER,
     "if r.get(\"kind\") != \"late_work\"), {\"diff_sha256\": \"\"})", "), {\"diff_sha256\": \"\"})", PROMPT),
    ("a takeover session edits outside its clone", "local/daemon/seams.py",
     "        late = self.d.work.past_grace(s) or self._outside_clone(s, tool_input)",
     "        late = self.d.work.past_grace(s)", TAKEOVER),
    ("two repositories with one name share a clone", TAKER,
     "    return re.sub(r\"[^A-Za-z0-9._-]+\", \"-\", space).strip(\"-.\") + \"-\" + hashlib.sha256(space.encode()).hexdigest()[:8]",
     "    return space.rsplit(\"/\", 1)[-1]", TAKEOVER),
    ("a turn with no reading clears a low account", "hub/registry/__init__.py",
     " WHERE NOT (excluded.state = 'ok' AND \"\n               \"excluded.utilization IS NULL AND usage_accounts.state = 'low')\"",
     "\"", LOW),
]
env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
survived = 0
for name, path, old, new, test in cases:
    original = open(path).read()
    assert original.count(old) == 1, (name, original.count(old))
    open(path, "w").write(original.replace(old, new))
    try:
        r = subprocess.run([PY, "-m", "unittest", test], capture_output=True, text=True, timeout=300, env=env)
        tail = [l for l in r.stderr.splitlines() if re.match(r"^\w*(Error|Exception)\b|^FAIL|^OK", l)]
        survived += r.returncode == 0
        print(f"{'CAUGHT' if r.returncode else 'SURVIVED'} {name}: {test}: {' | '.join(tail[:2])[:240]}", flush=True)
    except subprocess.TimeoutExpired:
        print(f"CAUGHT {name}: {test}: the test did not finish in 300 s", flush=True)
    finally:
        open(path, "w").write(original)
r = subprocess.run([PY, "-m", "unittest", *dict.fromkeys(c[4] for c in cases)], capture_output=True, text=True, env=env)
print("restored:", r.stderr.strip().splitlines()[-1])
sys.exit(1 if survived or r.returncode else 0)
