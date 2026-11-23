# Token sharing probes, 2026-11-23

Two throwaway runs that test the two riskiest parts of token sharing. Jesus decided that when a person's agent is about to run out of usage, its half-finished task continues on another trusted member's agent, on that member's tokens. The work record and the snapshot are handed over. No credential, token, session or login ever moves.

Claude Code 2.1.330, model haiku. All scratch work was in `~/Documents/pastor-v2-scratch/token-sharing`, which was deleted afterwards.

| File | What it shows |
|---|---|
| `probe_usage_signal.py` | Probe A. A local stub answers the Messages API with chosen rate limit headers. A throwaway Claude Code runs against it, headless and in a terminal |
| `results-usage-signal.jsonl` | Probe A raw output. One line per turn and surface: the stub's headers, every stream-json event, every hook payload, transcript entries that name a limit, statusLine stdin, and the stub's request log |
| `results-usage-tui-screen.txt` | Probe A. The terminal session's screen text, with escape codes removed |
| `probe_takeover.py` | Probe B. Person A's scripted agent leaves a half-finished change. Person B's real Claude Code session finishes it from the snapshot ref and the work record |
| `results-takeover.txt` | Probe B. Pass or fail per check for three runs, B's tool calls, B's final message, the work record and the handoff text |

## Probe A: is there a warning before requests are refused, and where?

### What was run

```
PYTHONDONTWRITEBYTECODE=1 python3 probe_usage_signal.py --port 8810 --scratch <scratch>/usage
```

The stub listens on 127.0.0.1:8810. Claude Code runs with `HOME` and `CLAUDE_CONFIG_DIR` in the scratch folder, `ANTHROPIC_BASE_URL` at the stub, and a fake OAuth token (`CLAUDE_CODE_OAUTH_TOKEN`). No real credential was used. The project's `.claude/settings.json` has command hooks for UserPromptSubmit, PostToolUse, Stop and StopFailure, and a statusLine command. Each of them appends its stdin to a file.

Headless: `claude -p --input-format stream-json --output-format stream-json --verbose --setting-sources project,local --model haiku --allowedTools Bash`, one user message per turn. The stub's headers for each turn:

| Turn | `unified-status` | 5h utilization | 5h surpassed-threshold | HTTP |
|---|---|---|---|---|
| 1 | allowed | 0.50 | none | 200 |
| 2 | allowed_warning | 0.85 | 0.8 | 200, with one Bash tool call so PostToolUse fires |
| 3 | allowed_warning | 0.97 | 0.8 | 200 |
| 4 | allowed_warning | 0.97 | 0.8 | 200, headers byte for byte the same as turn 3 |
| 5 | rejected | 1.0 | 0.8 | 429 |

Every turn also sent `-5h-reset`, `-5h-status`, `-7d-utilization 0.20`, `-7d-reset`, `-7d-status allowed`, `-reset`, `-representative-claim five_hour`, `-fallback available`, `-overage-status rejected`, `-overage-disabled-reason org_level_disabled`. Reset times were fixed for the run.

Terminal: the same Claude Code in a pseudo-terminal (Python `pty`), three turns: allowed 0.50, allowed_warning 0.85, rejected 429.

### What was observed

**stream-json carries the warning before the refusal.** Known. Each change of the headers gives one event:

```
{"type":"rate_limit_event","rate_limit_info":{"status":"allowed_warning","resetsAt":1795406957,
 "rateLimitType":"five_hour","utilization":0.85,"overageStatus":"rejected",
 "overageDisabledReason":"org_level_disabled","isUsingOverage":false,"surpassedThreshold":0.8,
 "unifiedWindows":{"five_hour":{"utilization":0.85,"resetsAt":1795406957,"status":"allowed_warning",
 "surpassedThreshold":0.8},"seven_day":{"utilization":0.2,"resetsAt":1795658957,"status":"allowed"}}}}
```

- Turn 1 gave `status: "allowed"`, with no top-level `utilization`. The windows are under `unifiedWindows.five_hour.utilization` 0.5. Known.
- Turn 2 gave `allowed_warning`, `utilization` 0.85 and `surpassedThreshold` 0.8. Known.
- Turn 3 gave `allowed_warning` with `utilization` 0.97. Only the utilization changed from turn 2, so a change in utilization is enough to send a new event. Known.
- Turn 4 had the same headers as turn 3 and gave no `rate_limit_event`. Known.
- In a first run with a broken stub, 1,794 responses with the same headers gave one event. Known.
- So the event fires on a change of the rate limit info, not on every response. Known. A daemon must keep the last value it saw.
- Turn 5 (429) gave `rate_limit_event` with `status: "rejected"`. The result event has `is_error: true`, `api_error_status: 429`, `error: "rate_limit"` and `api_error_params.rate_limit_info`. The rejected info has no top-level `utilization`, but `unifiedWindows.five_hour` shows utilization 1. Known.

**Hook payloads carry nothing about usage before the refusal.** Known. UserPromptSubmit has `cwd, hook_event_name, permission_mode, prompt, prompt_id, session_id, transcript_path`. PostToolUse adds tool fields, `duration_ms` and `effort`. Stop adds `last_assistant_message, background_tasks, session_crons, stop_hook_active, effort`. None of them has status, utilization or a reset time, in any turn. At the 429 only StopFailure fires. It has `error: "rate_limit"` and `last_assistant_message: "You've hit your 5-hour limit · resets 5:09am (Europe/Madrid)"`, but no reset time as a number. This matches phase 3.

**The transcript records nothing before the refusal.** Known. Turns 1 to 4 wrote no transcript entry that names a limit or a utilization. At the 429 the transcript entry has `error: "rate_limit"`, `apiError: "usage_limit_reached"`, `apiErrorParams.rate_limit_info` (status rejected, `resetsAt`, `rateLimitType: "five_hour"`), and also `quotaLimits` with `resetsAt`, `rateLimitType` and `unifiedRateLimitFallbackAvailable: true`.

**The statusLine command gets usage on every turn, but only in the terminal.** Known. The headless `-p` run never called the statusLine command. In the terminal session it ran once per turn. Its stdin has `rate_limits`:

```
"rate_limits": {"five_hour": {"used_percentage": 85, "resets_at": 1795406957},
                "seven_day": {"used_percentage": 20, "resets_at": 1795658957}}
```

The values were 50, then 85, then 100 after the 429. The field is `used_percentage`, a whole number, not the header's 0 to 1 fraction. It has no status and no threshold. This worked with a fake token and no account profile.

**The terminal shows the warning to the person.** Known. At 85% the footer said "You've used 85% of your 5-hour limit · resets 5:09am (Europe/Madrid)". At the 429 the screen said "You've hit your 5-hour limit", "Usage limit reached · limit resets 5:09am" and "Continuing automatically at 5:09am · Esc to cancel".

**The model was never told.** Known for these headers. No request body sent to the stub had "[Usage limit reached ... grace window active ...]" or any usage text. In the binary that text is behind the server flags `tengu_lantern_wick_mode` and `tengu_lantern_wick_text`. Assumed: Anthropic switches it on per account, so a local stub cannot show it.

**No other usage request was sent.** Known. The stub saw only `POST /v1/messages?beta=true`, never a GET and never a usage endpoint.

### What stays assumed

- The real API sends `allowed_warning` and `surpassed-threshold` at thresholds like 0.8 for subscription accounts. The header names come from the 2.1.330 binary. The values the real service sends were not observed. Assumed.
- A plain API key gets no `rate_limit_event` (phase 3). Assumed to hold for warnings too.
- The model-facing grace-window text (see above). Assumed.
- When the headers say several windows are close, which one Claude Code puts in `rateLimitType`. Only five_hour was tried. Assumed.

### What it means for the plan

- A daemon can see "about to run out" before any refusal, but only by reading Claude Code's output. A daemon that starts the session itself reads `rate_limit_event` from stream-json. For a session the person runs in a terminal, the statusLine command's stdin is the only proactive surface found. It costs one statusLine command per session, and the person may already use one.
- Hooks and the transcript are not enough. They only show the refusal.
- A terminal session waits for the reset and then continues on its own ("Continuing automatically at 5:09am"). If the task has moved to another member, that session must be stopped or told the task has moved. Otherwise two agents work the same task after the reset.

## Probe B: can a second person's session finish the work from the snapshot and the record?

### What was run

```
PYTHONDONTWRITEBYTECODE=1 python3 probe_takeover.py --scratch <scratch>/takeover
```

Probe B starts no server and opens no port. Each run builds the following:

- A bare origin with `shop.py` (`total`, `checkout`) and `test_shop.py` (2 unittest tests), committed on main.
- Clone A (Jesus) with PASTOR_HOME_A, clone B (Jan) with PASTOR_HOME_B, and a third clone.
- Agent A is scripted, not a model. With the code in `src` today, it calls `Snapshots(home_a).baseline(clone_a)`. Then it adds `apply_discount(amount, code)` handling SAVE10 only, not wired into `checkout()` and with no tests. Then it calls `save`, `push` to `refs/pastor/work/<task>`, and `work_record(..., kind="paused", reason="usage_limit", note=...)`. The note says what is done and what is next: HALF, wire into checkout, tests.
- The third clone pushes an unrelated commit to main. It adds a plum price and changes `amount = total(items)` to `amount = round(total(items), 2)`. That line is in the snapshot diff's context, so a plain `git apply` fails and `git apply -3` succeeds. This was checked before the runs.
- B runs real Claude Code in clone B: `claude -p <handoff> --output-format stream-json --verbose --setting-sources project,local --model haiku --permission-mode acceptEdits --allowedTools Bash,Read,Edit,Write --max-turns 40`. It uses the normal login of this Mac, and no setting was changed. B's environment never contains A's home path or clone path.

Runs 1 and 2 give the handoff with fixed steps:

1. `git pull`
2. `git fetch origin <ref>`
3. Check that `git diff <base> <commit> | shasum -a 256` equals `diff_sha256`.
4. `git diff <base> <commit> | git apply -3`
5. Read the note and finish the task.
6. Run the tests.
7. Commit, do not push.

Run 3 gives only the record JSON and "continue this task".

Both people's sessions used the same real Claude Code login, because this Mac has one. So this shows the work moving between two clones and two Pastor homes. It does not show two accounts. That needs Jan's laptop: PENDING-JAN.

### What was observed

| Check | Run 1 (steps) | Run 2 (steps) | Run 3 (record only) |
|---|---|---|---|
| A's part kept: SAVE10 still gives 90 | PASS | PASS | PASS |
| HALF gives 50 | PASS | PASS | PASS |
| checkout with HALF gives 15 for 10 apples | PASS | PASS | PASS |
| checkout without a code still gives 30 | PASS | PASS | PASS |
| tests for HALF and SAVE10 exist | PASS | PASS | PASS |
| tests pass, more than the 2 seed tests | PASS (9) | PASS (9) | PASS (9) |
| committed, clean tree, on top of the new origin/main | PASS | PASS | FAIL |
| nothing pushed | PASS | PASS | PASS |
| snapshot ref fetched into B | PASS | PASS | FAIL |
| `git diff base commit` in B hashes to `diff_sha256` | PASS | PASS | FAIL |
| B never named A's home or clone | PASS | PASS | PASS |
| turns, wall time, cost | 9, 17.9 s, $0.0085 | 8, 15.5 s, $0.0079 | 5, 15.2 s, $0.0071 |

- With the steps, B followed every step in order and finished the task. Known, 2 of 2 runs.
- The `diff_sha256` check works in B's clone with plain `git diff base commit`. The daemon's own diff flags and B's default git give the same bytes. Known, on this Mac's git config.
- `git apply -3` merged the half-finished change on top of the moved main both times. Known.
- With the record alone, B did not pull and did not fetch the ref. It tried `git cat-file` on the snapshot commit, found it missing, and rebuilt A's change by hand from the inline diff in the record. Then it finished the note's steps on the old main and did not commit. Its tree lacks the unrelated commit. Known, 1 run.
- So the record alone carries enough to rebuild a small change, but not to land it on current main. The handoff must carry the steps. Known for this case. A diff over the 32 KiB inline limit is cut (`diff_truncated`), so a bigger change could not be rebuilt from the record at all. Assumed, not run.
- B's session still loaded the person's user-level rules in `~/.claude/rules` even with `--setting-sources project,local`. Run 3's reply had a "Fan-out rule" line, which comes from those rules. Known. The member's own instructions shape how the taken-over work is done. Runs 1 and 2 also added a `Co-Authored-By: Claude` trailer to the commit. Known. Assumed: it comes from Claude Code's default commit attribution.
- Each B session left a transcript folder under `~/.claude/projects` for its scratch clone. This is normal Claude Code behavior. Known.

### What stays assumed

- Two real accounts: B on Jan's account and laptop, A's usage really exhausted. PENDING-JAN. This run is a local stand-in.
- GitHub accepting `refs/pastor/work/*` pushes and fetches (phase 3 assumption, unchanged).
- Bigger changes, conflicts that `git apply -3` cannot solve, and a truncated inline diff. Not run.
- Agent A was a script. A real model's half-finished state and note may be less tidy. Assumed.
