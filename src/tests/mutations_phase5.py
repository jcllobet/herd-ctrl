import os
import re
import subprocess
import sys

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WALK = "tests.test_intents.IntentChartTest.test_an_intent_is_held_parked_moved_released_and_freed_along_its_chart"
TABLE = "tests.test_intents.WhoGetsWhichRegionTest.test_each_request_is_granted_or_denied_with_the_holders_note"
HOOK = "tests.test_flow_file_intent.FileIntentTest.test_each_edit_asks_for_its_region_and_a_read_never_asks"
MAINLINE = ("tests.test_flow_mainline.ReleaseOnMainTest."
            "test_an_intent_is_released_only_once_its_commit_is_on_origin_main_and_the_next_holder_pulls_first")
PUSH = ("tests.test_flow_mainline.PrePushTest."
        "test_a_push_to_main_is_refused_when_it_changes_another_tasks_region_or_a_former_controllers_work")
CONFORMANCE = ("tests.test_adapter_conformance.AdapterConformance."
               "test_intent_asks_before_an_edit_and_denies_with_the_holders_note")
STORE = "tests.test_hub_db.DbTest.test_store_rules_hold_in_the_schema"
REGIONS, INTENTS, SEAMS, WORK = "contract/regions.py", "hub/intents/__init__.py", "local/daemon/seams.py", "local/daemon/work.py"
cases = [
    ("the whole file overlaps nothing", REGIONS, "    if WHOLE_FILE in (a, b):\n        return True\n", "", TABLE),
    ("a symbol does not overlap the symbols inside it", REGIONS,
     "a == b or a.startswith(b + \".\") or b.startswith(a + \".\")", "a == b", TABLE),
    ("the same task asking again is denied", INTENTS, "clashes = _clashes(live, wanted, [task[\"id\"]])",
     "clashes = _clashes(live, wanted, [])", TABLE),
    ("a parked region is free to take", INTENTS,
     "AND file IN ({','.join('?' * len(files))}) \"\n                      \"AND state IN ('held', 'parked')",
     "AND file IN ({','.join('?' * len(files))}) \"\n                      \"AND state IN ('held')", TABLE),
    ("a request needs no live claim", INTENTS, "    if not board.tasks.holds(row, caller.agent, claim):",
     "    if False:", TABLE),
    ("a former controller is told nothing about the move", INTENTS,
     "return PastorError(\"task_moved\", f\"task {row['id']} moved to {who}\"",
     "return PastorError(\"task_moved\", f\"task {row['id']} is gone\"", TABLE),
    ("a pause leaves the regions held", INTENTS, "step, states = \"CONTROLLER_STOPPED\", (\"held\",)",
     "step, states = \"CONTROLLER_STOPPED\", (\"parked\",)", WALK),
    ("the next controller does not get the parked regions", INTENTS,
     "step, states = \"NEXT_CONTROLLER\", (\"parked\",)", "step, states = \"NEXT_CONTROLLER\", (\"released\",)", WALK),
    ("the park deadline frees nothing", INTENTS, "step, states = \"BACK_ON_BOARD\", LIVE",
     "step, states = \"BACK_ON_BOARD\", (\"released\",)", WALK),
    ("a completed task's regions linger", INTENTS, "step, states = \"TASK_ENDED\", LIVE",
     "step, states = \"TASK_ENDED\", (\"released\",)", WALK),
    ("the label goes under another key", INTENTS, "set={LABEL: wanted}", "set={\"pastor.other\": wanted}", WALK),
    ("one task may hold a region another task holds", "hub/db/migrations/0016_intents.sql",
     "CREATE UNIQUE INDEX intents_one_live", "CREATE INDEX intents_one_live", STORE),
    ("a read asks for the whole file", "local/guard/tools.py", "\"NotebookEdit\": _notebook,",
     "\"NotebookEdit\": _notebook, \"Read\": lambda i, r: _notebook({\"notebook_path\": i[\"file_path\"]}, r),", HOOK),
    ("a denied intent lets the edit through", SEAMS, "        if not body[\"granted\"]:\n            return body[\"reason\"]",
     "        if False:\n            return body[\"reason\"]", HOOK),
    ("the adapter answers every intent with allow", "local/adapters/__init__.py",
     "    if not denied:\n        return {}\n", "    return {}\n", CONFORMANCE),
    ("edits outside a task skip held regions", SEAMS, "                reason = self._own_work(s, edits)",
     "                reason = None", HOOK),
    ("a paused claim is not checked before an edit", SEAMS,
     "held, moved = self.d.work.held(s) or self.d.work.paused(s), self.d.work.moved(s)",
     "held, moved = self.d.work.held(s), self.d.work.moved(s)", HOOK),
    ("a moved task leaves no note behind", WORK, "        if why:\n            self.d.state.keep_claim(s, task, {\"moved\"",
     "        if False:\n            self.d.state.keep_claim(s, task, {\"moved\"", HOOK),
    ("no pull at grant", SEAMS, "        commit = guard.behind(root, files, body.get(\"landed\") or {})",
     "        commit = None", MAINLINE),
    ("a local commit releases the region", WORK, "        ref = guard.main_ref(root)\n        tip",
     "        ref = \"HEAD\"\n        tip", MAINLINE),
    ("a region with further changes is released", WORK, "            if id(i) in waiting:\n                continue\n", "",
     MAINLINE),
    ("a task completes with its changes off main", WORK, "        if action == \"complete\":\n"
     "            self.on_main_first(s, task, held)\n", "", MAINLINE),
    ("a push into another task's region goes through", SEAMS, "        lines += [PUSH_HELD.format(",
     "        lines += [] and [PUSH_HELD.format(", PUSH),
    ("a former controller's push goes through", SEAMS,
     "former = [task for task, held in list(s.claims.items()) if held.get(\"moved\") or held.get(\"paused\")]",
     "former = []", PUSH),
    ("a holder's own push is refused", INTENTS,
     "        if row is not None and board.tasks.holds(row, caller.agent, held[\"claim\"]):", "        if False:", PUSH),
    ("install replaces the existing pre-push hook", "local/install/__init__.py", "        os.rename(path, chained)",
     "        os.remove(path)", PUSH),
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
