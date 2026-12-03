# Pastor protocol: extraction plan

Pastor lets one person's coding agent work with another person's agent without either person in the loop: messages, questions answered without interrupting, safe edits on one `main` without worktrees, conflicts settled on a ladder, and unfinished work handed to a teammate's agent when the first one runs out of usage.

This repository extracts that protocol from `jcllobet/pastor-ai` (Python, the **reference**, pinned in `spec/reference/PYTHON_REF`) and rebuilds it in Go, with no dependency on Board or any other UI. Board, Slack, GitHub and herdctrl become **bridges**: separate processes that read the hub's event stream and call its API. The core never imports them.

## Principles

1. **Spec first.** `spec/` is the protocol: state machines as data (`spec/charts`), wire types as JSON Schema (`spec/schemas`, with fixtures), safety properties as TLA+ models (`spec/tla`), and the HTTP API (`SPEC.md`). The Go code loads the charts and schemas; it does not restate them.
2. **The Python reference is the oracle.** Behaviour is ported, not reinvented. Where the Go hub differs on purpose (no Board, faster internals), `SPEC.md` says so.
3. **Black-box conformance.** `conformance/` drives a hub over HTTP only. It runs against the Go hub in CI and can run against the Python reference, so "nothing was forgotten" is a test result, not a claim.
4. **Every chart move is tested.** A coverage test fails while any transition in `spec/charts` is never taken by the suite.
5. **One binary.** `pastor` is the hub, the daemon, the hook client, the MCP server and the CLI. Install is one command; no Python, no curl in hooks.

## What Board did, and what replaces it

| Board gave | Replaced by |
|---|---|
| Thread and message storage, one channel per repository | `threads` and `messages` tables in the hub (they existed before migration 0008) |
| Task claim, lease and epoch | The hub's `tasks` table already holds claims; leases move into it |
| Cards (`pastor.*@1` blocks) and labels for the UI | Events on `/v1/events`; a bridge renders them |
| Moves by Board clients outside Pastor (taken, failed, outside cancels) | Gone. Only the hub moves a task; a reader cancels through the API |
| Board-only tables | Dropped: `board_follow`, `board_parked`, `moved_cards`, `channels`, `intent_labels`, `tool_claims` |

## Milestones

| # | Milestone | Done when |
|---|---|---|
| M0 | Spec extracted: 12 charts, 56 schemas with fixtures, 8 TLA+ models, reference schema | In `spec/`. Done |
| M1 | Go core: SQLite store (one writer, read pool, WAL), router with roles, scope and schema per route, errors as in the reference, event log with in-process fan-out and SSE resume by `Last-Event-ID`, tick loop, chart engine, contract validation, `pastor serve` | Core tests green; every chart and schema loads |
| M2 | Hub components on the core. A: registry, presence, usage, messages, receipts, threads, wake, ask, webhooks, remote MCP. B: intents, coordination ladder, decisions. C: network, membership, sharing, tasks, work records, suggestions, handoff watcher | Ported unit tests green per component |
| M3 | The laptop side: daemon (SSE, snapshots, work records, takeover clone, usage check-in), `pastor hook` replacing the shell hooks, Claude Code and Codex adapters, local MCP server, `pastor install` | Adapter conformance suite green |
| M4 | Conformance: black-box HTTP suite, chart coverage, TLA+ models in CI | Green in CI against the Go hub |
| M5 | Speed and ease: benchmarks against the reference's numbers, one-command install, `pastor approve / deny / share / doctor` | Pre-edit hook p95 under 5 ms locally; install to first message under 2 minutes |
| M6 | Bridges as separate processes: Board first, then Slack | A message in Slack reaches an agent and back |
| M7 | Live: two `PASTOR_HOME`s on one Mac, then two laptops, the handoff story end to end | The reference plan's live checks pass |

## Reference numbers to beat (Python, local)

Send a message p95 11.9 ms; guard an edit p95 11.1 ms; hook scripts p95 11.7 ms; delivery into a session p95 0.5 ms (`spec/reference`, from `src/tests/budget_results.json`).
