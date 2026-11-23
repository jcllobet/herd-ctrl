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
WAITING = ("tests.test_intents.WaitingForAPersonTest."
           "test_a_task_waiting_for_a_person_keeps_its_regions_parked_for_the_park_time_then_frees_them")
REGION = "tests.test_flow_file_intent.RegionTest.test_an_edit_claims_the_parts_of_the_file_it_changes"
GIT = ("tests.test_flow_file_intent.RegionsAgreeWithGitTest."
       "test_two_edits_claim_overlapping_regions_whenever_git_conflicts_on_them")
RESTART = ("tests.test_daemon.HubLinkTest."
           "test_a_restarted_daemon_heartbeats_its_open_idle_session_at_once_even_past_30_minutes")
REGIONS, INTENTS, SEAMS, WORK = "contract/regions.py", "hub/intents/__init__.py", "local/daemon/seams.py", "local/daemon/work.py"
GUARD, MAPPING = "local/guard/__init__.py", "local/guard/regions.py"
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
    ("the park deadline frees nothing", INTENTS, "step, states = \"BACK_ON_BOARD\", (\"parked\",)",
     "step, states = \"BACK_ON_BOARD\", (\"released\",)", WALK),
    ("a person's answer frees the regions", INTENTS, "    elif event == \"PARK_DEADLINE\":",
     "    elif after[\"state\"] == task_chart.INITIAL:", WAITING),
    ("a ready task nobody claims keeps its regions parked", "hub/watcher/__init__.py",
     "        intents.free_unclaimed(tx, now)\n", "", WAITING),
    ("too many parts of a file are named one by one", MAPPING,
     "    if len(touched) > MAX_REGIONS or not all(is_region(name) for name in touched):", "    if False:", REGION),
    ("a change does not claim the symbol on the line next to it", MAPPING,
     "        touched |= owners | {name for name in next_to if not any(overlaps(name, own) for own in owners)}",
     "        touched |= owners", GIT),
    ("a change is placed where difflib puts it, not where git could", MAPPING, "        owners = set(",
     "        up = down = 0\n        owners = set(", GIT),
    ("lines are compared without their line endings", MAPPING, "        self.lines = _lines(source)",
     "        self.lines = _lines(source.replace(\"\\r\\n\", \"\\n\"))", GIT),
    ("a method's change claims its class", MAPPING, " if not any(overlaps(name, own) for own in owners)}", "}", REGION),
    ("a name that is not ASCII is no region", REGIONS, "all(part.isidentifier() for part in region.split(\".\"))",
     "all(part.isascii() and part.isidentifier() for part in region.split(\".\"))", REGION),
    ("a path in another letter case is another file", "local/guard/__init__.py", "_on_disk(top, rel.split(os.sep))",
     "rel.replace(os.sep, \"/\")", REGION),
    ("an edit that cannot be matched takes no intent", GUARD,
     "return {file: [WHOLE_FILE]} if file is not None and read(named) is not None else {}", "return {}", HOOK),
    ("a moved task's session is refused everywhere", SEAMS, "if claims else self._check(s, edits, [])",
     "if claims else (LOST.format(why=\"moved\") if self.d.work.former(s) else self._check(s, edits, []))", HOOK),
    ("a moved task's regions are not checked for a session without a task", SEAMS,
     "\"former\": self.d.work.former(s)}", "\"former\": []}", HOOK),
    ("work in a stash counts as on main", "local/guard/__init__.py", "        found.update(changed_in(root, commit, file))\n",
     "        pass\n", MAINLINE),
    ("claiming another task forgets the moved one", WORK,
     "        held = {k: v for k, v in (s.claims.get(task) or {}).items() if k != \"moved\"}",
     "        for other, kept in list(s.claims.items()):\n            if kept.get(\"moved\"):\n"
     "                self.d.state.keep_claim(s, other, None)\n"
     "        held = {k: v for k, v in (s.claims.get(task) or {}).items() if k != \"moved\"}", PUSH),
    ("a push that removes commits from main goes through", SEAMS, "            if there and (tip is None or",
     "            if False and (tip is None or", PUSH),
    ("a read asks for the whole file", "local/guard/tools.py", "\"NotebookEdit\": _notebook,",
     "\"NotebookEdit\": _notebook, \"Read\": lambda i, r: _notebook({\"notebook_path\": i[\"file_path\"]}, r),", HOOK),
    ("a denied intent lets the edit through", SEAMS,
     "            if not body[\"granted\"]:\n                return body[\"reason\"]",
     "            if False:\n                return body[\"reason\"]", HOOK),
    ("the adapter answers every intent with allow", "local/adapters/__init__.py",
     "    if not denied:\n        return {}\n", "    return {}\n", CONFORMANCE),
    ("edits outside a task skip held regions", SEAMS, "if claims else self._check(s, edits, [])",
     "if claims else None", HOOK),
    ("a paused claim is not checked before an edit", SEAMS,
     "claims = self.d.work.held(s) or self.d.work.paused(s)", "claims = self.d.work.held(s)", HOOK),
    ("a moved task leaves no note behind", WORK, "        if why:\n            self.d.state.keep_claim(s, task, {\"moved\"",
     "        if False:\n            self.d.state.keep_claim(s, task, {\"moved\"", HOOK),
    ("no pull at grant", SEAMS, "        commit = guard.behind(root, files, landed)",
     "        commit = None", MAINLINE),
    ("a local commit releases the region", WORK, "        ref = guard.main_ref(root)\n        tip",
     "        ref = \"HEAD\"\n        tip", MAINLINE),
    ("a region with further changes is released", WORK, "            if id(i) in waiting or base == head:",
     "            if base == head:", MAINLINE),
    ("a task completes with its changes off main", WORK, "        if action == \"complete\":\n"
     "            self.on_main_first(s, task, held)\n", "", MAINLINE),
    ("a push into another task's region goes through", SEAMS, "        lines += [PUSH_HELD.format(",
     "        lines += [] and [PUSH_HELD.format(", PUSH),
    ("a former controller's push goes through", SEAMS,
     "former = self.d.work.former(s) + [task for task, _ in self.d.work.paused(s)]", "former = []", PUSH),
    ("a holder's own push is refused", INTENTS, "            mine.append(row[\"id\"])\n",
     "            former.append(row[\"id\"])\n", PUSH),
    ("a dead claim at check is dropped instead of read as moved", INTENTS, "        else:\n            former.append(row[\"id\"])",
     "        else:\n            pass", TABLE),
    ("a release frees another task's region", INTENTS,
     "\"SELECT {COLUMNS} FROM intents WHERE task = ? AND file = ? AND region = ? AND state = 'held'\",\n"
     "                         (task[\"id\"], item[\"file\"], item[\"region\"])",
     "\"SELECT {COLUMNS} FROM intents WHERE file = ? AND region = ? AND state = 'held'\",\n"
     "                         (item[\"file\"], item[\"region\"])", TABLE),
    ("a release takes any commit id", INTENTS, "    if not COMMIT.match(commit):", "    if False:", TABLE),
    ("a canceled task keeps its regions", INTENTS, "    elif after[\"state\"] in task_chart.FINAL or",
     "    elif after[\"state\"] == \"completed\" or", WALK),
    ("an agent of another repository is told who holds the task", INTENTS,
     "\"path\": \"/v1/intents/request\", \"scope\": _task_space", "\"path\": \"/v1/intents/request\", \"scope\": network.OWN",
     TABLE),
    ("one task holds any number of regions", INTENTS, "    if held + adding > TASK_REGIONS:", "    if False:", TABLE),
    ("one task takes any number of regions a minute", INTENTS, "    if recent + adding > TASK_REGIONS_PER_MINUTE:",
     "    if False:", TABLE),
    ("a ready task's parked regions free on the clock of their parking", INTENTS, "AND t.updated_ms <= ?",
     "AND i.updated_ms <= ?", WAITING),
    ("a task waiting for a person keeps its regions parked forever", INTENTS,
     "WHERE i.state = 'parked' AND t.state NOT IN \"", "WHERE i.state = 'parked' AND t.state != 'blocked' AND t.state NOT IN \"",
     WAITING),
    ("the owner is not told the waiting task's regions are free", INTENTS, "        if network.member_of(tx, owner):\n"
     "            delivery.notify", "        if False:\n            delivery.notify", WAITING),
    ("removing the hook leaves the person's own hook aside", "local/install/__init__.py", "        os.rename(chained, path)",
     "        os.remove(chained)", PUSH),
    ("a restarted daemon waits a full beat before it announces its sessions", "local/daemon/runtime.py",
     "            self._beat()\n            self.stop.wait(HEARTBEAT_S)", "            self.stop.wait(HEARTBEAT_S)\n            self._beat()",
     RESTART),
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
