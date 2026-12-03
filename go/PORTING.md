# Porting a component from the Python reference

The reference is `jcllobet/pastor-ai` at the commit in `spec/reference/PYTHON_REF`, checked out at `../pastor-v2` (Python sources under `../pastor-v2/src`). Port behaviour, not text: the Go code should do exactly what the Python does, minus Board.

## Where things go

| Python | Go |
|---|---|
| `hub/<component>/` | `internal/<component>/` (same name; `hub/board/tasks.py` and `suggestions.py` → `internal/tasks`) |
| `hub/db/migrations/*.sql` | `internal/store/schema/NNNN_<component>.sql`, one file per component, numbered by layer: registry 0100, network 0200, delivery 0300, webhooks 0400, tasks 0500, intents 0600, decisions 0700, conflicts 0800, watcher 0900, mcp 1000, reports 1010. Write the table's **final** shape (read `spec/reference/schema.python.sql`), minus Board columns. Core tables (`agents`, `members`, `member_repos`, `network_version`, `hub_secret`, `events`) are in `0001_core.sql`; add columns there only if a reference column is missing |
| a `chart.py` / `STATES` / `TRANSITIONS` | `chart.Load("<name>").Move(state, EVENT)`. Never restate transitions in Go. If a move the code makes is not in `spec/charts/*.json`, the chart is wrong: fix the JSON and say so in the commit |
| `PastorError(code, message, hint)` | `platform.Errorf(code, hint, format, args...)`. Keep codes and HTTP statuses identical; keep messages close |
| `append(tx, space=, type=, actor=, data=, thread=)` | `events.Append(tx, space, type, actor, thread, data)`; event types must be in `spec/schemas/event@1.schema.json`'s enum (add new ones there) |
| `transaction(db)` / `transaction(db, write=False)` | `db.Write(func(tx *store.Tx) error {...})` / `db.Read(...)`; `tx.after_commit.append(f)` → `tx.AfterCommit(f)` |
| `registry.authenticate`, `network.gate/refusal/can_read/found` | `internal/access` (already ported, cached). Any write to `agents` calls `access.AgentsChanged(tx)`; any write to `members`/`member_repos` calls `access.NetworkChanged(tx)` |
| route dicts `{"method","path","roles","scope","schema","handler"}` | `hub.Route{Method, Path, Roles, Scope, Schema, Handle}` added in `Register(h)`. Scope `network.SPACE` → `hub.Network`, `network.OWN` → `hub.Own`, a scope function → `hub.ByFunc`; `network.located(repo, missing)` → return `(repo, missing, nil)` |
| ticks in `component_ticks()` | `h.AddTick(hub.Tick{Name, Run})` in `Register` |
| `now_ms()` / `FakeClock` | `platform.NowMS()` / `platform.SetFakeClock(ms)` (call `.Stop()` in cleanup) |
| `new_id(prefix)` | `platform.NewID(prefix)` |
| callbacks between components (`board.tasks.on_move(follow_task)`) | the same: the lower layer exposes `OnMove(func(...))`, the upper layer registers in its `Register`. Imports go downward only: registry, network → delivery → webhooks, tasks → intents, decisions → conflicts, watcher → mcp, reports |
| `delivery.may_stream` | set `h.Visible` in `delivery.Register` |

## What Board did, and what to do instead

- **Threads and messages** were stored on Board (`hub/delivery/threads.py`, `boardlink`). Store them in the hub: `threads` and `messages` tables (the reference's `0001_schema.sql` had them before `0008_board_threads.sql`), ordered by a per-thread `seq`. A message another Board client posted (`b_<id>`) no longer exists.
- **Cards and labels** (`boardlink.block(schema, data)`, `set_labels`, `pastor.*@1` blocks): drop the Board write. Whatever the card showed must be in the event the same code path appends, so a bridge can render it. If the reference appended no event there, append one and add its type to `event@1`.
- **The follower** (`hub/board/__init__.py follow`, `BOARD_*` task events, `board_follow`, `board_parked`, `moved_cards`, `channels`, `intent_labels`, `tool_claims`): delete. Only the hub moves a task. A reader cancels a task through the API (`CANCEL` in `spec/charts/task.json`).
- **Claims and leases** on Board tasks: the hub's `tasks` table holds the claim token, epoch and lease expiry itself.
- `BoardError`, `board_refused`, `board_unavailable`: gone.
- **`board_verbs`** (the eighth adapter verb, in `pastor_status`) and any text about a task being "on the board": gone. A task nobody holds is ready to claim.

## Tests

- Port the reference's tests for the component (`../pastor-v2/src/tests/test_*.py` that exercise it) as Go tests in the package, over HTTP against a real hub on a temp database (see `internal/hub/hub_test.go` for the fixture). Drop cases that only test Board. Keep the test names recognizable.
- Every transition in the component's charts must be taken by some test: `chart.Untaken()` lists those that were not. A component is done when its charts have no untaken moves in its own test run, or the gap is explained in the commit.
- `go vet ./... && go test ./...` green before each commit.

## Style

Plain Go, standard library first (the only dependency is `modernc.org/sqlite`). Short functions, names from the reference. No comments that restate code; a comment says why. No dead code, no TODOs left behind: if something is out of scope, write it in the commit message.
