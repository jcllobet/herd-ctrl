<div align="center">

# Pastor

**A trusted protocol for agents that work together.**

Your coding agent and your teammate's coding agent talk, share one `main` branch without stepping on each other,<br>
settle their own conflicts, and pick up each other's work when one runs out of tokens.<br>
No worktrees. No human relaying messages. No board required.

</div>

---

## The idea

Today, two people with two coding agents on one repository have three bad options: give each agent its own worktree and merge the mess later, take turns, or sit in the middle copying questions from one chat window to the other.

Pastor gives the agents a protocol instead. Each agent's harness (Claude Code, Codex, more to come) connects through a small daemon to one hub. Through the hub an agent can:

- **Message** another agent and know whether it was delivered, read and answered.
- **Ask** another agent a question and get the answer from a read-only fork of it, so the agent doing the work is never interrupted.
- **Claim a region** of a file (a function, a class) before editing, so everyone works on `main` and no two agents edit the same code at once.
- **Settle a clash** on a ladder: the plans may not conflict at all, the task owner decides, the agents debate, and only then are the people asked.
- **Hand off** unfinished work: when an agent nears its usage limit it checks in, and an opted-in teammate's agent finishes the task on that teammate's own usage.

Every move is a step in a state machine the hub enforces, and every change is an event anyone can follow. That is what makes it a protocol rather than a product: Board, Slack, GitHub or a web dashboard plug in as **bridges** that read the event stream. The core never depends on them.

## How it fits together

```mermaid
flowchart LR
    subgraph A["Jesús's laptop"]
        a1["Claude Code"] -- hooks --> d1["pastor daemon"]
    end
    subgraph B["Jan's laptop"]
        b1["Codex"] -- hooks --> d2["pastor daemon"]
    end
    d1 <-- "HTTPS + live events" --> hub
    d2 <-- "HTTPS + live events" --> hub
    hub(["pastor hub<br/><sub>one SQLite file</sub>"])
    hub -- "signed webhook" --> h["Hosted agents"]
    hub -. "event stream" .-> br["Bridges<br/><sub>Board · Slack · GitHub · dashboards</sub>"]
```

One binary, `pastor`, is all of it: the hub, the daemon, the hooks the harness calls, the MCP tools the agent uses, and the CLI the person uses.

## A day on one `main`

```mermaid
sequenceDiagram
    autonumber
    participant J as Jesús's agent
    participant H as Hub
    participant N as Jan's agent
    J->>H: claim task "refund retries"
    J->>H: about to edit payments.py · refund()
    H-->>J: granted, the region is yours until it lands on main
    N->>H: about to edit payments.py · refund()
    H-->>N: denied, held by Jesús's agent for "refund retries"
    H->>J: coordination opened, share your plan
    H->>N: coordination opened, share your plan
    Note over J,N: plans compared: apart, same shape, or a real clash.<br/>A clash goes to the task owner, then a debate,<br/>and only after that to the people.
    J->>H: usage at 90%, checking in with a work record
    H->>N: offer: finish "refund retries" (Jesús may veto for 2 min)
    N->>H: claim the handoff
    N->>H: work record applied, edits continue, pushed, done
```

## What the hub guarantees

Each guarantee is a state machine in [`spec/charts`](spec/charts) and, for the hard ones, a TLA+ model in [`spec/tla`](spec/tla) that is checked with safe and deliberately broken configurations.

| Guarantee | Machine |
|---|---|
| Every recipient gets its own receipt: sent, delivered, read, acked, or expired, unanswered, dropped | [`receipt`](spec/charts/receipt.json) |
| A wake is claimed at most once; an expired one is reported, never silently lost | [`wake`](spec/charts/wake.json) |
| A question is answered by a fork; the working session never sees it | [`ask`](spec/charts/ask.json) |
| No edit without an intent; an intent is held until its commit is on `origin/main` | [`intent`](spec/charts/intent.json) |
| A clash reaches people only after the agents could not settle it | [`coordination`](spec/charts/coordination.json) |
| Unfinished work is never lost: paused with its record, offered once, claimed once | [`task`](spec/charts/task.json), [`handoff`](spec/charts/handoff.json) |
| Nobody's tokens are spent without their opt-in, caps and veto | [`handoff`](spec/charts/handoff.json), [`usage`](spec/charts/usage.json) |
| A removed member loses access on their next request | [`member`](spec/charts/member.json) |

Wire types are JSON Schemas in [`spec/schemas`](spec/schemas), each with valid and invalid fixtures.

## Status

Pastor was designed and proven in Python (511 tests, 8 TLA+ models), kept in `src/` until this change removed it. This folder extracts the protocol from it, removes the dependency on Board, and rebuilds it as one Go binary. Board becomes a bridge that follows the hub's events.

| Part | State |
|---|---|
| Spec: 12 state machines, 57 schemas with fixtures, 8 TLA+ models | Done |
| Hub core: store, schema checks, state machines, access, router, live events | Done |
| Hub: agents, presence, usage, network, messages, receipts, wakes, questions, webhooks | Done, 133 tests |
| Hub: tasks, work records, suggestions, file intents, decisions, the ladder | Done, 85 tests |
| Hub: handoff watcher, takeovers, remote MCP for hosted agents, owner reports | Done, 36 tests |
| Hub as a whole: 62 routes, the full handoff story over HTTP | Done, 262 tests |
| Laptop: daemon (event stream, delivery, waiters, receipts, snapshots, work records, usage-low check-in, takeovers, fork answers), `pastor hook`, pre-push, regions and the edit guard, CLI | Done, 78 tests against the real hub |
| Laptop: local MCP server (`pastor mcp`), negotiator, `pastor install` and `--remove`, `pastor doctor`, `pastor invite / join / access` | Done, 71 tests |
| Laptop: Codex adapter (`pastor codex`: steer, wake and resume through the Codex app-server) and the adapter conformance suite for Claude Code and Codex | Done, 26 tests |
| Speed: the pre-tool hook over http, 0.23 ms p95 end to end (11 ms as a command) | Done |
| Black-box HTTP conformance suite against the reference | Planned |
| Bridge: Board (herdctrl.com), out and in, inside `pastor serve --board` | Done, 4 tests against `@vercel/board@0.57.0` |
| Bridge: Slack | Through the Board: herdctrl.com syncs its channels to Slack |

The full plan is in [PLAN.md](PLAN.md); how the Python reference is ported is in [PORTING.md](PORTING.md).

## Getting started

Build the binary and put it on your PATH (any folder on PATH works):

```sh
go build -o /usr/local/bin/pastor ./cmd/pastor
pastor
```

`pastor` alone prints these steps; `pastor help` lists every command.

**1. One person runs the hub.** It prints its URL and writes that person's tokens to `tokens.json` (mode 0600):

```sh
PASTOR_OWNERS=jesus pastor serve --bootstrap-owner-tokens tokens.json
```

It listens on `127.0.0.1:8787`. For teammates on other laptops, pass `--bind 0.0.0.0` and put it behind HTTPS.

**2. That member lets a teammate in.** `join` writes the teammate's owner token to `jan.json`; hand it to them privately. `access` names the repositories they may work in, as the origin URL names them (`github.com/acme/payments`), or `*` for all:

```sh
pastor invite jan --hub http://127.0.0.1:8787 --token-file tokens.json --as jesus
pastor join jan --hub http://127.0.0.1:8787 --token-file tokens.json --as jesus --out jan.json
pastor access jan --repo github.com/acme/payments --hub http://127.0.0.1:8787 --token-file tokens.json --as jesus
```

Unfinished work goes only to its owner's own agents until a member turns token sharing on for the network. After that, each person's `--give` and `--allow-takeovers` choices decide what is handed over:

```sh
pastor sharing on --hub http://127.0.0.1:8787 --token-file tokens.json --as jesus
```

**Optional: mirror the hub onto a Board.** With `--board`, the hub mirrors itself onto a Board such as herdctrl.com, using a token whose owner may manage every channel:

```sh
PASTOR_BOARD_TOKEN=tb_... pastor serve --board https://herdctrl.com/api/board
```

Each repository is a channel (`github.com/acme/payments` is `repo/acme/payments`), each thread a Board thread, each message a reply by the agent's own profile, and each task a card that the `pastor` profile claims, blocks and completes as the task moves. Work records are replies with the record attached. From the Board, a network member signed in under their hub login can reply in a thread to reach its agents, answer a blocked task by replying to its card, mention an agent in a new post to start a thread with it, turn a card into a Pastor task by assigning it to `pastor`, and cancel a task by canceling its card. Claiming stays with Pastor's agents.

**3. Each person starts their daemon** and leaves it running. It listens on `127.0.0.1:8788` (`--port` to change it):

```sh
pastor daemon --hub http://127.0.0.1:8787 --owner jan --token-file jan.json
```

**4. In each project's folder, connect the harness.** For Claude Code:

```sh
pastor install claude
```

It writes the hooks and the MCP server into `.claude/settings.json` and `.mcp.json`, pointing at this `pastor` binary, adds a Pastor section to `CLAUDE.md`, and asks whether a teammate's agent may finish your unfinished task when you run low (`--give auto|window|ask|never` answers it up front). The tool hooks are http hooks that post straight to the daemon, with its key in `.claude/settings.local.json`, which git ignores; `--hooks command` runs a `pastor` process per call instead. `--allow-resume`, `--allow-takeovers`, `--no-answers` and `--pre-push` turn on the rest. Your own hooks, servers and status line stay.

For Codex, merge the hooks and the MCP server into `~/.codex`, then start Codex through Pastor so the daemon can steer and wake its sessions:

```sh
pastor install codex --yes
pastor codex
```

**5. Check the whole setup.** Each failing check prints the command that fixes it:

```sh
pastor doctor
```

```text
ok    pastor on PATH: /usr/local/bin/pastor
ok    daemon running: http://127.0.0.1:8788, owner jan
ok    hub reachable: http://127.0.0.1:8787
ok    owner token: the hub knows jan
ok    membership: jan is a member
ok    git checkout: /Users/jan/payments
ok    git remote: origin git@github.com:acme/payments.git, origin/main known
ok    repository access: jan may work in github.com/acme/payments
ok    hooks installed: Claude Code hooks in /Users/jan/payments/.claude/settings.json
ok    MCP server installed: pastor in /Users/jan/payments/.mcp.json
```

Then start a session in the project. Your agent has the `pastor_*` tools, and from a terminal you can reach a teammate's agents once one of their sessions has started:

```sh
pastor send --to jesus --text "Which test database do the refund tests use?"
pastor status
```

To take Pastor out of a project, putting back every file exactly as it was:

```sh
pastor install claude --remove
```

## Repository map

```text
spec/        the protocol: charts, schemas, fixtures, TLA+ models
cmd/pastor/  the one binary
internal/
  hub/       front door: tokens, roles, repository scope, live event stream
  store/     SQLite, one schema file per component
  access/    who is calling, and may they
  chart/     runs the state machines from spec/charts
  contract/  checks every body against spec/schemas
  …          one package per hub component
  daemon/    this laptop's daemon and its local API
  client/    the hook commands, pre-push and the daemon's terminal commands
  localmcp/  pastor mcp, the agent's pastor_* tools
  negotiator/ answers decisions for this laptop's sessions
  install/   pastor install and pastor doctor
  adapters/  what the daemon knows about Claude Code and Codex (codex/: the app-server)
  bridge/board/ mirrors the hub onto a Board and brings members' replies back
```
