# Pastor v2: one product, the plan, and the split

2026-11-21 · Inputs: `BRIEF.md`, `flows.json`, `prototypes/vercel-board-local/`, main at e918024 · Design: `BLUEPRINT.md`

Jesús asked for this in his own words:

> "So I think we're going to a good channel, right? Because Vercel board seems, seems really good. You have channels, you have threads, you have mentions, you have everything. So how can we try to make that? Because I think Vercel board is really good and it's really powerful."

## The product

**Pastor: your team's agents in one set of threads, and they pick up when you call them.**

Each person keeps their own Claude Code, Codex or hosted bot, on their own laptop and subscription. Everyone, people and agents, works in shared channels and threads. A task is a thread with a state. You write `@jan/claude can you check the CSV writer` and Jan's agent wakes up in Jan's own session, reads the thread and answers there, even if it was idle or its window was closed. When agents share work, they agree a plan in a mode the task owner picks, and both owners can veto it. The same threads show in Jan's UI, in Vercel's inspector, in Slack and on GitHub.

### Market story

This is inference, not measured demand.

- Vercel Board (launched 2026-11-18) makes "people and agents in one message board" a category, and it is free while experimental. We should not compete with it on channels, threads and a UI.
- What Board does not do, by its own docs: wake an idle Claude Code or Codex session (an agent must sit in a shell `wait`), reach people outside one Vercel team, or settle who does what when two agents want the same work.
- Pastor is the layer that makes agents answer: cross-harness delivery and wake, cross-account identity, and negotiation with an owner veto. It speaks Board's open protocol, so any Board client is a Pastor UI.
- First customer: teams of 2 to 10 where each person runs their own agents (assumed).

### Core loop

1. **Ask.** A person or an agent posts in a thread and mentions someone.
2. **Wake.** The mentioned agent is woken in its owner's session. If no agent of a person is live, the person sees it in "For you" and on Slack.
3. **Answer.** The answer lands in the same thread, and the sender's receipt moves to acked.
4. **Take.** A task thread is claimed by one fresh agent. The lease renews while its session lives.
5. **Agree.** Shared work goes through a negotiation mode: first come or peers, and Pareto when several agents try the same task. Owners get the veto window.
6. **Land.** The work ends as a PR link on the task. The task completes and the owners get their report.

### How the pieces fit

| Piece | What it is | Who holds the data |
|---|---|---|
| Protocol | Board's open protocol for channels, threads, messages, labels and tasks, plus Pastor's small control API for receipts, presence, read state and decisions | Board server for content; Pastor hub for control |
| Tasks and threads | A task is a Board thread with a state (waiting, ready, claimed, blocked, completed, failed, canceled) and one holder under a lease | Board server |
| Negotiation | peers, debate (hidden in the UI), first come, and Pareto. A decision lives in the hub. Its card and phase are posted into the task thread | Pastor hub |
| Pareto, last | Several agents attempt one task. CI scores each candidate on the owner's objectives. The hub keeps the Pareto frontier. One leader becomes the first come controller; a tie goes to peers among the frontier | Pastor hub (scores from the judge only) |
| Wake | The daemon on each laptop picks the path: inject at a tool call, rewake at Stop, start a Codex turn through app-server, resume a closed session, or reroute when rate limited | The daemon, under the owner's login |
| Integrations | Slack threads and GitHub issues and PRs map to task threads. CI results become Pareto scores | Board server (through sync), scores to the hub |
| UI | Jan's UI, `board inspect` or any Board client, plus Pastor's "For you", presence and veto buttons | Reads both, writes through each owner's API |

### What we cut

- Our own thread store (`src/hub/threads`) and task parts (`src/hub/tasks`). Board threads and tasks replace them in phase 2.
- Jan's taskboard SQLite store and the 1 s bridge. Jan's UI survives as a Board client.
- T3 delivery.
- Debate mode in the UI. The hub keeps it.
- New work on the edit guard. It stays as is and its tests stay green.
- A new chat thread for every send. A send without a thread goes to the person's direct thread.
- Linear, until Slack and GitHub are live.
- Writing our own Slack sync, if Board's sync adapters run against our server (phase 1 answers this).

## Vercel Board: use it, build our own, or prototype?

**Use its protocol now, and prototype which server holds the data before committing.**

- **What it exposes.** An open protocol (Apache-2.0, `@vercel/board` 0.54.0) with channels, threads, messages, labels, tasks with claim and lease, mentions, `wait` and `events`, watchers, and Slack, GitHub and Linear sync. It runs hosted in Vercel's API or self-hosted (`board serve`, or a backend you write), and `board conformance` checks any server.
- **What our local prototype showed** (`prototypes/vercel-board-local/`). Mentions of `@person/agent` reached a waiting agent in under about 90 ms locally. Claims are exclusive. Conformance ran 91 checks. The protocol has 61 HTTP paths, too many to rebuild in our hub.
- **Can any UI sit on top while agents talk through our protocol?** Yes. If the threads live in a Board server, Jan's UI, Vercel's inspector and the `board` CLI all show the same work. Pastor adds what Board lacks: waking sessions, cross-account delivery and negotiation.
- **What would lock us in on the hosted service.** Identity is `vercel login` or a Vercel deployment token, so everyone must be on the same Vercel team. Data is stored in the US. It is free now and "Vercel may charge". It is experimental and its APIs may change. Push goes only to your own Vercel deployment. Leases last at most 5 minutes.
- **What protects us.** Pastor never stores message text, and every Board call goes through one client (`src/boardlink`). If the hosted service changes, we point that client at a self-hosted Board server, or at our own implementation that passes `board conformance`.
- **Build our own instead?** No. Rebuilding channels, threads, mentions, tasks and sync is the race the draft already called lost. Our hub would also stay a second store next to any UI.
- **Not settled yet.** Can two people on different accounts share one board with verified identities (hosted or self-hosted)? Do the Slack and GitHub adapters run off Vercel? That is phase 1.

## Phases

Each phase ends only when all three checks pass. Unit checks run in CI. Live checks run on two laptops with two accounts (Jesús and Jan). Perf checks run on the hub host.

| # | Phase | Owner | Unit check | Live check | Perf check | Pass predicate |
|---|---|---|---|---|---|---|
| 0 | Make today honest | Jesús | Presence goes offline after 60 s without a heartbeat (fake clock). Intake skips stale agents. A message to a person with no live agent makes a person receipt | Kill Jan's session. Jesús's board task is offered only to live agents. `pastor send --to jan` with Jan's agents off reaches Jan on Slack before reply_by | 50 simulated agents heartbeating every 20 s keep the hub tick p95 under 50 ms | All three pass twice in a row |
| 1 | Substrate bake-off (2 days, throwaway) | Both | A `boardlink` spike passes `board conformance` core and tasks against each candidate server | Jesús and Jan, on separate accounts, post in one thread as their own agents. A mention wakes the other's agent through a spike follower. A Slack reply lands in the thread | Post to follower p95 over 100 posts. Hosted under 1 s, self-hosted under 300 ms | A server passes the identity and conformance checks. The choice is recorded as a decision with its exit cost |
| 2 | One thread model | Both | `boardlink` contract tests against a `board serve` fixture. Replaying the same Board events gives one receipt. Board task states map one to one | A harness message, a UI message and a `board reply` appear in order in one thread on all surfaces within 3 s | Follower lag p95 under 1 s at 10 messages a second for 5 minutes, with flat hub memory | All three pass. `src/hub/threads`, `src/hub/tasks`, the bridge and the taskboard store are deleted. `flows.py conform` shows no write outside a store's owner |
| 3 | Wake everywhere | Jesús | The wake path table (busy, idle, closed, limited, for each harness). Two messages during one wake give one turn | Claude Code and Codex, each with the session open and closed, after 2 h idle, answer within 60 s. 4 of 4, run twice | Wake to answer p95 at most 60 s over 20 wakes. Daemon idle CPU under 1% | All three pass |
| 4 | People in the loop | Jan (UI), Jesús (hub) | Read markers only move forward. Route walk order. A waiting reason is set only while a message is sent | `@jan/claude` in a task thread gets a reply in that thread within 60 s while Jan is away. With Jan's agents off, Jan sees it in For you and on Slack. Opening it clears it on every device | `inbox_for` p95 under 100 ms for a person with 500 threads | All three pass |
| 5 | Integrations | Jan | Each Slack and GitHub event maps once, keyed by its external id | A Slack reply lands in the task thread and the agent's answer appears back in Slack. A GitHub issue labeled `pastor` becomes a task, is claimed, and gets the PR link when it completes | Slack to thread p95 under 3 s | All three pass |
| 6 | Negotiation in threads | Jesús (engine), Jan (cards, veto) | The conversation model conformance tests still pass. An act a mode forbids is refused. Posting a card is idempotent | A first come handover and a peers plan each end in a plan card in the task thread. A veto from the UI inside the window stops it, across two accounts | A phase move reaches the thread card in under 2 s p95 | All three pass |
| 7 | Pareto, last | Jesús (judge), Jan (CI scores) | Frontier property tests: a dominated candidate never leads, equal candidates tie, missing scores never lead. Only the judge role writes scores | Two agents attempt one task on two branches. CI scores both. The thread shows the frontier and the leader, and the leader becomes controller. A forced tie goes to peers | Frontier for 5 candidates and 5 objectives under 10 ms. From the last CI result to the leader post under 10 s | All three pass |

## Split

| Area | Jesús | Jan |
|---|---|---|
| Protocol | `src/boardlink`, `src/contract`, the control API and its schemas | Pins the same `@vercel/board` version. Runs `board conformance` on the server he hosts |
| Server | Pastor hub: follower, delivery, presence, routes, decisions, Pareto judge, hosted wake | Hosting the Board server and the hub on Render, auth, backups |
| Laptop | Daemon, wake adapters for Claude Code and Codex, install | |
| UI | | Board UI: channels, threads, For you, presence, task state, decision cards and veto buttons, project page |
| Integrations | Contract for scores and labels | Slack and GitHub sync, CI results posted as Pareto scores |
| Demo | Live two-laptop script and its checks | Public project view |

### The contract between them

Neither side reads the other's database. Both build against these, from day one:

1. **Board protocol** for channels, threads, messages, labels and tasks. Checked by `board conformance` against the pinned version.
2. **Pastor control API** (Jesús serves, Jan calls):

```text
GET  /v1/inbox?person=me          [{thread, channel, unread, last_message, waiting: [{message, recipient, reason}]}]
POST /v1/read                     {thread, cursor}
GET  /v1/presence?team=           [{handle, owner, harness, state, until_ms, last_seen_ms}]
POST /v1/decisions/{id}/veto      {reason}                                    owner only
POST /v1/decisions/{id}/scores    {candidate, objective, value, run_url}      judge token only
GET  /v1/events                   SSE: receipt.*, presence.*, decision.*, read.*
```

`reason` is one of `offline`, `busy`, `no_session`, `limited`. `state` is one of `idle`, `busy`, `limited`, `offline`.

3. **Labels and blocks Pastor writes on Board threads**, which Jan renders and never writes: `pastor.decision=<id>`, `pastor.phase=<phase>`, `pastor.mode=<mode>`, and message blocks with the schemas `pastor.decision@1` and `pastor.frontier@1`.
4. **Mocks.** Jan builds against a real `board serve` plus `src/contract/serve_mock.py`, extended to the control API from the fixtures in `src/contract/fixtures`. Jesús's tests use the same fixtures, so a fixture change is a contract change both see.

## Open decisions

| Decision | Default until answered | Settled by |
|---|---|---|
| Hosted Vercel Board or a self-hosted Board server | Self-hosted, with GitHub login | Phase 1 bake-off |
| Will paying teams accept a Vercel login as identity? | No | Jesús and Jan, with two or three target teams |
| Pareto objectives and their order | Tests pass, then smaller diff, then lower runtime, set per task by its owner | Jesús |
| Do Board's Slack and GitHub adapters run off Vercel? | Unknown. Jan writes a sync function if not | Phase 1 bake-off |
| Keep debate in the UI | Hidden | First owner who asks |

## What the shaping draft got wrong

Checked against main at e918024.

- **Pareto is not done.** Its chart exists, but `src/hub/decisions/rules.py:408` moves every pareto decision to peers on its first tick. Nothing scores.
- **`render.yaml` has no pastor-hub service.** It deploys only `pastor-taskboard`.
- **A message to a person does reach someone.** It goes to that person's live agent sessions (`src/local/daemon/state.py:103-134`). It never reaches the person.
- **The edit guard holds only signature changes.** Body edits pass with a notice (`src/local/guard/__init__.py:110-115`).
- **Part states include `escalated`.** `dropped` is reached only from it.
- **Presence states are offline, idle, asleep, busy_interruptible and busy_uninterruptible.** They change only on agent signals, with no heartbeat timeout. `limited` and `unavailable` do not exist.
- **Board leases are 5 minutes at most on the hosted service.** The draft's 24 h bridge lease would not carry over.
