# Pastor: instructions for agents

The design is in `docs/blueprint/`: `flows.json` is the map, `flows.html` shows it, `BLUEPRINT.md` explains it, `PLAN.md` gives the phases and who builds what. `tools/flows/` is a copy of the flows scripts once approved; update it by copying again.

## Before you change a file

Run `python3 -I tools/flows/flows.py brief docs/blueprint/flows.json <file>`. It shows the component, its front door, its rules, the flows through it, and the decisions already taken. Follow those decisions and cite their id.

## Where code goes

| To add | Put it in | Copy |
|---|---|---|
| A call to the Board server | `src/boardlink` | none yet: the first one sets the pattern |
| A reaction to a Board event | `src/hub/board` (follower) | `src/hub/board/__init__.py` |
| A receipt, routing or read rule | `src/hub/delivery` | `src/hub/delivery/receipts.py` |
| A decision mode or rule | `src/hub/decisions` | `src/hub/decisions/rules.py` |
| A harness verb (identify, presence, intent, inject, wake, resume, fork_ask, board verbs) | `src/local/adapters/<harness>.py` | `src/local/hooks/rewake.sh`, and `taskboard/taskboard_core/notifications.py#listen` for T3 Code |
| A membership or repository-access rule | `src/hub/network` | none yet: the first one sets the pattern |
| A file intent rule | `src/hub/intents` | `src/hub/conflicts/__init__.py` |
| Redelivery or expiry of a wake | `src/hub/watcher` | `taskboard/taskboard_core/shepherd.py` (read it; do not edit it) |
| A pause, resume or handoff rule | `src/hub/watcher` | the wake redelivery in `src/hub/watcher` once built; the shepherd's 3 s loop until then |
| A snapshot or work record | `src/local/daemon`, with its schema `src/contract/schemas/work_record.json` and a fixture | `src/contract/fixtures` |
| A ladder step | `src/hub/decisions` | `src/hub/decisions/rules.py` |
| A schema for a message or tool | `src/contract/schemas` with a fixture | `src/contract/fixtures` |
| A test | `src/tests` | `src/tests/test_flow_hosted.py` |

A change that fits no row is a design change: record it with `flows.py decide` before the code.

A test exists only for behavior a user or caller can observe, and the map names it: an edge case, a failure, an outcome, or a chart walk.

## The one way

| Concern | Mechanism | Held by |
|---|---|---|
| Who is calling | m-identity in `src/hub/api` | policy critical-identified in `conform` |
| Board threads, messages, tasks | `src/boardlink` only | `boundaries`: no other component calls the Board server |
| Reacting to Board | the follower's cursor | `src/tests/test_follower.py` replay test |
| Owner override | m-veto in `src/hub/decisions` | ladder chart in `statecharts/coordinate` |
| Edits under an intent | m-intent, the pre-edit hook in `src/local/guard` | policy edits-under-intent in `conform`; `statecharts/mainline` in CI |
| One claim per wake | m-wake-claim in `src/hub/delivery` | policy wakes-claimed-once in `conform`; `statecharts/wake` in CI |
| One claim per handoff | m-handoff-claim in `src/hub/watcher` | policy handoffs-claimed-once in `conform`; `statecharts/handoff` in CI |
| Work leaves the laptop | m-work-record in `src/local/daemon` | policy work-leaves-the-laptop in `conform`; `statecharts/workrecord` in CI |
| Data access | `src/hub/db` | `boundaries`: only `db` imports `sqlite3` |
| Errors | `PastorError` from `src/contract` | contract tests |

## Checks

`python3 -I tools/flows/flows.py gate docs/blueprint/flows.json` runs them all, and the pre-push hook and CI run the same command.

- `check`: a file in no component or two, a goal with no flow, a flow with phases and no chart, a critical flow still a stub.
- `boundaries`: an import the map forbids between areas, past a component's entry, or of a package outside its owner.
- `conform`: a write outside a store's owner, a status set outside its chart, a file outside its layout place, a test the map does not name, contract drift.
- `python3 -m unittest discover -s src/tests` and `board conformance` against the team's Board server.
- The adapter conformance suite for each harness adapter.
- The eight models in `docs/blueprint/statecharts/`, through `statecharts/check.sh`: every safe configuration passes and every naive configuration still breaks its named rule.

When one fails, fix the code, or change the map with `flows.py decide`. Do not push with `--no-verify`.

## The map

Change it only through its commands: `decide`, `learn`, `built`, `contract`. When you build a step, record its function with `flows.py built <map> <flow> <step> <file#symbol>`. Picking up work: run `flows.py status` and do its first step.

When the user corrects you, add a guard that fails on the mistake, prove it fires, and record it with `flows.py learn`.

## Tests: fewer, anchored to behavior

Jesus: "Make sure please do not abuse the amount of test that you create, okay? That is a common issue that you have."

Write the fewest tests that guard each behavior. Before a phase goes to its verifier, read /Users/jesusmanuelrg/.claude/skills/prune-tests/SKILL.md and apply it to the tests that phase added or touched: delete tests that guard the past, nothing, or the implementation, and duplicates. Report how many were pruned.
