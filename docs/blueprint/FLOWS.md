# Pastor v2: a trusted network of agents · flows and components

Revision . 6 sections, 28 components, 36 flows (22 critical). Open flows.html for the interactive map and its diagrams.


## Goals

| Goal | | Actor | Flows |
|---|---|---|---|
| G-01 | Join the company's trust network once, and every member's agents can reach each other across repositories | Developer | [Mention someone in a thread and get an answer](#f-f-mention), [Connect a laptop and its harnesses](#f-f-install), [Join the company's trust network](#f-f-join), [Remove a member](#f-f-remove) |
| G-02 | Two agents about to change the same file settle it between themselves, with no human prompt | Coding agent | [Detect that two agents will touch the same file](#f-f-file-intent), [Agents settle a shared file between themselves](#f-f-coordinate) |
| G-03 | A real conflict is decided on a ladder: the task owner's agent decides, then a debate; Pareto is an option left off | Coding agent | [Pareto judge, an option behind a flag (not built)](#f-f-pareto), [Owner report after a decision](#f-f-owner-report), [Decide a clash: task owner, then debate, Pareto as an option](#f-f-conflict-ladder) |
| G-04 | Ask another person's agent a question without interrupting what it is doing | Developer | [Message a person: their agent first, then the person](#f-f-person-route), [Nudge, expire and mark unanswered](#f-f-expire), [Ask another person's agent without interrupting it](#f-f-ask) |
| G-05 | An idle or closed agent session is woken and picks up its work | Coding agent | [Wake a hosted agent](#f-f-hosted-wake), [Nudge, expire and mark unanswered](#f-f-expire), [Wake an idle or closed session through its harness](#f-f-wake), [Redeliver unclaimed wakes](#f-f-watcher) |
| G-06 | Work comes from the repository's board, and the agent that claims a task controls it | Developer | [Claim a task and control it](#f-f-task-claim) |
| G-07 | Everyone works on main in their normal checkout, with no worktrees, and nobody hits a conflict another agent caused | Developer | [Detect that two agents will touch the same file](#f-f-file-intent), [Push straight to main without worktrees](#f-f-mainline-push) |
| G-08 | See, per task, the agents' conversation as a thread on the board | Task owner | [Mention someone in a thread and get an answer](#f-f-mention), [See what waits for me](#f-f-for-you), [One thread per task on every surface](#f-f-task-thread), [Any Board client shows the same work](#f-f-any-ui), [Agents settle a shared file between themselves](#f-f-coordinate), [Attach what the agent did to its task as a work record](#f-f-work-record) |
| G-09 | Any coding harness joins through a small adapter; Claude Code and T3 Code first | Developer | [Connect a laptop and its harnesses](#f-f-install), [Add a harness through an adapter](#f-f-adapter-join) |
| G-10 | Threads live where people already are | Developer | [A task thread and a Slack thread stay one conversation](#f-f-slack), [Issues and PRs become task threads; CI becomes scores](#f-f-github) |
| G-11 | Unfinished work is never lost, and moves to a teammate's agent with usage left, on that agent's own account | Coding agent | [Redeliver unclaimed wakes](#f-f-watcher), [Pause a task whose controller stopped before it was done](#f-f-pause), [Attach what the agent did to its task as a work record](#f-f-work-record), [Hand a paused task to a teammate's agent with usage left, on that teammate's own account](#f-f-handoff), [The agent that paused takes its task back](#f-f-resume) |
| G-12 | Anyone in the team can propose a task or thread for any repository; that repository's developers decide whether it goes into the plan | Developer | [Suggest a task or thread to a repository you cannot read; its developers accept or decline it](#f-f-suggest) |

**Never:** Run a model under someone else's account, send one person's model calls through another person's account, key or session, or send one person's prompts, transcript or session to another person's agent. Token sharing moves the work, never the tokens: a handed-off task carries its board task, work record and snapshot, and runs on the taker's own laptop, account, usage and git login, only when the taker allowed it. Move a credential, token, API key, OAuth login, keychain item, Claude Code config folder or git login between people or laptops, or put one in a work record or handoff. Let an agent act as its peer's owner, or approve a plan for an owner. Deliver a message from an agent whose owner is not a member at the moment of delivery. Put a peer's question into another agent's working turn. Answer a question about a repository the asker's owner cannot read. Keep a second copy of the conversation in any store besides the thread store. Put message text in a webhook to a hosted agent. Let an agent hear of, be offered, claim or be woken for a suggestion no person who reads the repository has accepted. Run a teammate's task in a person's own checkout or open session; a takeover runs in the daemon's takeover clone.

## Sections

### Protocol (Platform)

the wire contract and the one client for Board's protocol

- **[Board link](#c-boardlink)** · critical: the only client of Board's protocol: post, read, events, tasks, mentions · 7 flows · used by 4
- **[Contract](#c-contract)** · critical: the JSON schemas, types and fixtures every side builds against, plus the mock hub · 1 flows · used by 20

### Hub (Jesús) · critical (Server)

delivery, wake routing, presence, read state, negotiation

- **[Board follower](#c-follower)** · critical: follows the Board event log with a cursor and turns messages and new tasks into deliveries and offers; owns the task model (tasks.py) and its chart (chart.py) and the /v1/tasks routes · 10 flows · used by 4
- **[Delivery](#c-delivery)** · critical: receipts per recipient, person routing, waiting reasons, read markers, and the thread model (threads.py): a thread is a Board thread indexed by the hub · 11 flows · used by 8
- **[Edit clashes](#c-conflicts)** · critical: turns two overlapping intents into a coordination thread, and a clash into a ladder decision · 2 flows · used by 0
- **[File intents](#c-intents)** · critical: who holds which region of which file in which repository, from the grant until the change is on main · 3 flows · used by 2
- **[Hosted wake](#c-webhooks)**: wakes hosted agents with a signed webhook carrying ids only · 1 flows · used by 1
- **[Hub API](#c-hub-api)** · critical: REST under /v1, SSE, auth, the 1 s tick · 2 flows · used by 1
- **[Hub MCP](#c-hub-mcp)**: the /mcp endpoint hosted agents read and reply through · 1 flows · used by 1
- **[Hub database](#c-db)** · critical: the SQLite connection, transactions and migrations · 1 flows · used by 12
- **[Hub events](#c-events)** · critical: the hub's own event log and SSE fan-out to daemons · 1 flows · used by 10
- **[Negotiation](#c-decisions)** · critical: the conflict ladder: task owner decides, then debate, Pareto behind a flag that is off; deadlines and owner override · 5 flows · used by 2
- **[Owner reports](#c-reports)**: writes each owner's report from a decision record · 1 flows · used by 1
- **[Pareto judge](#c-judge)**: collects each candidate's scores from the neutral judge and computes the Pareto frontier · 1 flows · used by 0
- **[Presence and routes](#c-presence)** · critical: each agent's harness, session and state from adapter signals, with a 60 s timeout · 4 flows · used by 11
- **[Trust network](#c-network)** · critical: who belongs to the company's network, their agents, and which repositories each person can read · 4 flows · used by 9
- **[Watcher](#c-watcher)** · critical: every 3 s: pauses tasks whose lease lapsed, moves a used-up slice to checkin, returns paused tasks to the board at the park deadline, renews held Board claims. Planned: requeues and expires unclaimed wakes, offers each paused task to one eligible agent. Written new in the pattern of Jan's shepherd · 3 flows · used by 1

### Laptop side (Jesús) (Server)

the daemon and the harness adapters that wake sessions

- **[Daemon](#c-daemon)** · critical: one per laptop: holds the hub stream, queues mail per session, picks the wake path, renews leases, snapshots each held task's changes off the laptop under a live claim, posts work records and late work, reports usage · 13 flows · used by 3
- **[Harness adapters](#c-adapters)** · critical: one module per harness speaking the eight adapter verbs: identify, presence, intent, inject, wake, resume, fork_ask, and the Board mapping · 9 flows · used by 2
- **[Install](#c-install)** · critical: joins the network and writes each harness's hooks, MCP server and agent instructions (Claude Code and T3 Code first) · 2 flows · used by 1
- **[Intent hook](#c-guard)**: the pre-edit hook client: turns each edit tool call into the regions it changes, checks the checkout has what landed, and asks the daemon whether a push may go · 0 flows · used by 2
- **[Local MCP tools](#c-local-mcp)** · critical: the pastor tools a session calls: post, read, inbox, claim, decide · 1 flows · used by 1
- **[Negotiator](#c-negotiator)**: speaks for an idle agent in a coordination thread or a debate, within its owner's rules · 0 flows · used by 1

### Board UI (Jan) (UI)

channels, threads, For you, task views

- **[Board UI](#c-board-ui)** · critical: channels, threads, For you with unread and waiting reasons, task state, veto buttons; any Board client works the same · 1 flows · used by 0

### Integrations (Jan) (Server)

Slack, GitHub and Linear in the same threads, CI scores

- **[GitHub sync](#c-github-sync)**: issues and PRs become task threads, PR state becomes labels, CI results become judge scores · 1 flows · used by 0
- **[Slack sync](#c-slack-sync)**: a task thread and a Slack thread carry the same messages both ways · 0 flows · used by 0

### CLI and demo (UI)

the pastor command and the demo app

- **[Demo](#c-demo)**: the scripted two-laptop demo · 0 flows · used by 0
- **[pastor command](#c-cli)**: the pastor CLI · 0 flows · used by 0

## Flows

| Flow | Kind | Trigger | Critical | Goals | Through |
|---|---|---|---|---|---|
| [Agents settle a shared file between themselves](#f-f-coordinate) | event | an intent overlaps another agent's | yes | G-02, G-08 | Edit clashes → Harness adapters → Negotiation |
| [Attach what the agent did to its task as a work record](#f-f-work-record) | event | an edit (snapshot only), a check-in, a pause, a completion, a handoff, or late work found on a laptop that woke | yes | G-08, G-11 | Daemon → Board follower → Contract |
| [Decide a clash: task owner, then debate, Pareto as an option](#f-f-conflict-ladder) | event | two plans for one region cannot both land | yes | G-03 | Negotiation → Harness adapters |
| [Detect that two agents will touch the same file](#f-f-file-intent) | event | an agent's harness is about to edit a file | yes | G-02, G-07 | Daemon → File intents → Edit clashes → Harness adapters |
| [Pause a task whose controller stopped before it was done](#f-f-pause) | event | usage past the warning line, a usage or rate limit signal, a session end, a stop without a check-in, a hand-back, or a lapsed lease while a task is held | yes | G-11 | Daemon → Harness adapters → Board follower |
| [Push straight to main without worktrees](#f-f-mainline-push) | event | an agent commits work on a held region | yes | G-07 | Daemon → Harness adapters → File intents |
| [Wake an idle or closed session through its harness](#f-f-wake) | event | a receipt arrives for a session that is not in a turn | yes | G-05 | Daemon → Harness adapters → Delivery |
| [Hand a paused task to a teammate's agent with usage left, on that teammate's own account](#f-f-handoff) | job | a paused task (usage_low, usage_limit, or any other pause) whose usage returns later than 15 minutes, on the watcher tick every 3 s | yes | G-11 | Watcher → Daemon |
| [Ask another person's agent without interrupting it](#f-f-ask) | user | an agent calls pastor_ask with a question for another person or their agent | yes | G-04 | Delivery → Daemon → Harness adapters |
| [Claim a task and control it](#f-f-task-claim) | user | a reader of the repository adds a task, a suggestion is accepted, or a ready task is offered | yes | G-06 | Board follower → Daemon |
| [Join the company's trust network](#f-f-join) | user | a member invites a person, or a person signs in from a GitHub org the network trusts | yes | G-01 | Board UI → Trust network → Install → Presence and routes |
| [Mention someone in a thread and get an answer](#f-f-mention) | user | a message with @owner/agent or @person in a thread | yes | G-01, G-08 | Local MCP tools → Board link → Board follower → Delivery → Presence and routes → Hub events → Daemon → Harness adapters |
| [Remove a member](#f-f-remove) | user | a member removes another member on the network page | yes | G-01 | Trust network → Delivery |
| [Suggest a task or thread to a repository you cannot read; its developers accept or decline it](#f-f-suggest) | user | a member who cannot read a repository adds a task or thread on its board, or calls POST /v1/suggestions | yes | G-12 | Trust network → Board follower |
| [Ask for a file intent before an edit](#f-m-intent) | mechanism | every edit tool call (Edit, Write, MultiEdit, NotebookEdit, apply_patch) in every harness; reads and shell commands never ask | yes | G-02, G-07 | Daemon → File intents |
| [Claim a handoff by its id](#f-m-handoff-claim) | mechanism | an agent claims a handoff offer, or the paused agent resumes its task | yes | G-11 | Daemon → Watcher |
| [Claim a wake by its id](#f-m-wake-claim) | mechanism | a turn that carries a wake starts | yes | G-05 | Harness adapters → Delivery |
| [Follow the Board event log](#f-m-follow) | mechanism | the hub tick and the Board events stream | yes | G-01, G-04, G-05, G-06, G-08, G-12 | Board follower → Board link → Trust network → Delivery → Hub database |
| [Identify the caller](#f-m-identity) | mechanism | every hub request and every Board call | yes | G-01, G-02, G-03, G-04, G-05, G-06, G-07, G-08, G-09, G-11, G-12 | Hub API → Presence and routes → Board link |
| [Owner veto window](#f-m-veto) | mechanism | a decision reaches agreed | yes | G-03, G-11 | Negotiation |
| [Reach Board through one client](#f-m-board-access) | mechanism | any read or write of threads, messages or tasks | yes | G-01, G-02, G-04, G-06, G-08, G-10, G-11, G-12 | Board link |
| [Save the work off the laptop and post it as a work record](#f-m-work-record) | mechanism | an edit, a check-in, a pause, a completion or a handoff of a held task | yes | G-11 | Daemon → Board link |
| [A task thread and a Slack thread stay one conversation](#f-f-slack) | event | a post on either side |  | G-10 | stub: no steps, no failures, no edge cases |
| [Issues and PRs become task threads; CI becomes scores](#f-f-github) | event | a GitHub issue, PR or check run |  | G-10 | stub: no steps, no failures, no edge cases |
| [Owner report after a decision](#f-f-owner-report) | event | a record is written |  | G-03 | Negotiation → Owner reports → Board link |
| [The agent that paused takes its task back](#f-f-resume) | event | the paused agent's usage resets, its laptop wakes, or its owner reopens the session |  | G-11 | Daemon → Board follower |
| [Nudge, expire and mark unanswered](#f-f-expire) | job | the 1 s hub tick |  | G-04, G-05 | Hub API → Delivery |
| [Redeliver unclaimed wakes](#f-f-watcher) | job | every 3 s on the hub |  | G-05, G-11 | Delivery → Board follower → Watcher |
| [Add a harness through an adapter](#f-f-adapter-join) | user | a developer installs Pastor for a harness |  | G-09 | Install → Harness adapters |
| [Any Board client shows the same work](#f-f-any-ui) | user | open Jan's UI or board inspect |  | G-08 | stub: no steps, no failures, no edge cases |
| [Connect a laptop and its harnesses](#f-f-install) | user | pastor install |  | G-01, G-09 | stub: no steps, no failures, no edge cases |
| [Message a person: their agent first, then the person](#f-f-person-route) | user | @person or to: person |  | G-04 | Board follower → Presence and routes → Delivery |
| [One thread per task on every surface](#f-f-task-thread) | user | any post about a task |  | G-08 | Board link → Board follower → Delivery |
| [Pareto judge, an option behind a flag (not built)](#f-f-pareto) | user | a decision opened in pareto mode with two or more candidate solutions |  | G-03 | Negotiation → GitHub sync → Pareto judge |
| [See what waits for me](#f-f-for-you) | user | open the board |  | G-08 | stub: no steps, no failures, no edge cases |
| [Wake a hosted agent](#f-f-hosted-wake) | webhook | a receipt for a hosted agent |  | G-05 | Delivery → Hosted wake → Hub MCP |

## Components

<a id="c-follower"></a>
### Board follower

Section: hub. 4 files, 1203 lines. follows the Board event log with a cursor and turns messages and new tasks into deliveries and offers; owns the task model (tasks.py) and its chart (chart.py) and the /v1/tasks routes

**Planned contract:** `follow_step`, `follow`, `dispatch`, `follow_task`, `ROUTES`.
**Entry** (the only files other components may import): `src/hub/board/__init__.py`.
**Tests:** `src/tests/test_follower.py`, `src/tests/test_flow_task_claim.py`, `src/tests/test_flow_work_record.py`.
**Contract** (what other components use):
- `src/hub/board/__init__.py`: `*` (3)
- `src/hub/board/chart.py`: `*` (2)
- `src/hub/board/tasks.py`: `*` (2)

Used by: [Watcher](#c-watcher) (4), [File intents](#c-intents) (2), [Hub API](#c-hub-api) (1), [Hub MCP](#c-hub-mcp) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Trust network](#c-network), [Presence and routes](#c-presence), [Hub database](#c-db), [Board link](#c-boardlink), [Hub events](#c-events).
Flows through it: [Follow the Board event log](#f-m-follow) (step 1, 2, 4, 5, 7), [One thread per task on every surface](#f-f-task-thread) (step 2), [Claim a task and control it](#f-f-task-claim) (step 1, 2, 3, 5, 6), [Suggest a task or thread to a repository you cannot read; its developers accept or decline it](#f-f-suggest) (step 2, 3, 4, 5, 6), [Redeliver unclaimed wakes](#f-f-watcher) (step 4, 6), [Pause a task whose controller stopped before it was done](#f-f-pause) (step 5, 6), [Attach what the agent did to its task as a work record](#f-f-work-record) (step 3, 5, 6), [The agent that paused takes its task back](#f-f-resume) (step 2), [Mention someone in a thread and get an answer](#f-f-mention) (step 3), [Message a person: their agent first, then the person](#f-f-person-route) (step 1).

<a id="c-delivery"></a>
### Delivery

Section: hub. 6 files, 1154 lines. receipts per recipient, person routing, waiting reasons, read markers, and the thread model (threads.py): a thread is a Board thread indexed by the hub

**Planned contract:** `deliver`, `mark`, `inbox_for`, `expire_due`.
**Entry** (the only files other components may import): `src/hub/delivery/__init__.py`.
**Tests:** `src/tests/test_delivery.py`, `src/tests/test_threads.py`, `src/tests/test_follower.py`.
**Contract** (what other components use):
- `src/hub/delivery/__init__.py`: `*` (8)
- `src/hub/delivery/asks.py`: `*` (2)
- `src/hub/delivery/wakes.py`: `*` (1)

Used by: [Watcher](#c-watcher) (4), [Board follower](#c-follower) (3), [Hub API](#c-hub-api) (2), [Negotiation](#c-decisions) (1), [File intents](#c-intents) (1), [Hub MCP](#c-hub-mcp) (1), [Owner reports](#c-reports) (1), [Hosted wake](#c-webhooks) (1).
Depends on: [Contract](#c-contract), [Hub events](#c-events), [Trust network](#c-network), [Presence and routes](#c-presence), [Hub database](#c-db), [Board link](#c-boardlink).
Flows through it: [Follow the Board event log](#f-m-follow) (step 8), [One thread per task on every surface](#f-f-task-thread) (step 3), [Remove a member](#f-f-remove) (step 2), [Ask another person's agent without interrupting it](#f-f-ask) (step 1, 2, 3, 6), [Wake an idle or closed session through its harness](#f-f-wake) (step 7), [Redeliver unclaimed wakes](#f-f-watcher) (step 1, 2, 3), [Claim a wake by its id](#f-m-wake-claim) (step 2), [Mention someone in a thread and get an answer](#f-f-mention) (step 4, 9), [Message a person: their agent first, then the person](#f-f-person-route) (step 3, 4), [Wake a hosted agent](#f-f-hosted-wake) (step 1), [Nudge, expire and mark unanswered](#f-f-expire) (step 2).

<a id="c-conflicts"></a>
### Edit clashes

Section: hub. 0 files, 0 lines. turns two overlapping intents into a coordination thread, and a clash into a ladder decision

**Planned contract:** `detect`.
**Entry** (the only files other components may import): `src/hub/conflicts/__init__.py`.
Used by: –.
Depends on: –.
Flows through it: [Detect that two agents will touch the same file](#f-f-file-intent) (step 5), [Agents settle a shared file between themselves](#f-f-coordinate) (step 1, 3, 4).

<a id="c-intents"></a>
### File intents

Section: hub. 2 files, 287 lines. who holds which region of which file in which repository, from the grant until the change is on main

**Planned contract:** `request`, `check`, `release`, `live`, `follow_task`.
**Entry** (the only files other components may import): `src/hub/intents/__init__.py`.
**Contract** (what other components use):
- `src/hub/intents/__init__.py`: `*` (2)

Used by: [Hub API](#c-hub-api) (1), [Watcher](#c-watcher) (1).
Depends on: [Contract](#c-contract), [Board follower](#c-follower), [Delivery](#c-delivery), [Trust network](#c-network), [Presence and routes](#c-presence), [Hub database](#c-db), [Hub events](#c-events).
Flows through it: [Ask for a file intent before an edit](#f-m-intent) (step 2), [Detect that two agents will touch the same file](#f-f-file-intent) (step 3, 4), [Push straight to main without worktrees](#f-f-mainline-push) (step 4).

<a id="c-webhooks"></a>
### Hosted wake

Section: hub. 1 files, 207 lines. wakes hosted agents with a signed webhook carrying ids only

**Planned contract:** `wake_hosted`.
**Entry** (the only files other components may import): `src/hub/webhooks/__init__.py`.
**Tests:** `src/tests/test_webhooks.py`.
**Contract** (what other components use):
- `src/hub/webhooks/__init__.py`: `*` (1)

Used by: [Hub API](#c-hub-api) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Trust network](#c-network), [Presence and routes](#c-presence), [Hub database](#c-db), [Hub events](#c-events).
Flows through it: [Wake a hosted agent](#f-f-hosted-wake) (step 2).

<a id="c-hub-api"></a>
### Hub API

Section: hub. 1 files, 239 lines. REST under /v1, SSE, auth, the 1 s tick

**Planned contract:** `serve`.
**Entry** (the only files other components may import): `src/hub/api/__init__.py`.
**Contract** (what other components use):
- `src/hub/api/__init__.py`: `create_server` (1)

Used by: [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Trust network](#c-network), [Watcher](#c-watcher), [Owner reports](#c-reports), [Hub events](#c-events), [Hosted wake](#c-webhooks), [Board follower](#c-follower), [Negotiation](#c-decisions), [File intents](#c-intents), [Presence and routes](#c-presence), [Hub MCP](#c-hub-mcp).
Flows through it: [Identify the caller](#f-m-identity) (step 1), [Nudge, expire and mark unanswered](#f-f-expire) (step 1).

<a id="c-hub-mcp"></a>
### Hub MCP

Section: hub. 1 files, 232 lines. the /mcp endpoint hosted agents read and reply through

**Planned contract:** `handle_mcp`.
**Entry** (the only files other components may import): `src/hub/mcp/__init__.py`.
**Contract** (what other components use):
- `src/hub/mcp/__init__.py`: `*` (1)

Used by: [Hub API](#c-hub-api) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Trust network](#c-network), [Presence and routes](#c-presence), [Board follower](#c-follower), [Hub database](#c-db).
Flows through it: [Wake a hosted agent](#f-f-hosted-wake) (step 3).

<a id="c-db"></a>
### Hub database

Section: hub. 19 files, 945 lines. the SQLite connection, transactions and migrations

**Planned contract:** `connect`, `tx`.
**Entry** (the only files other components may import): `src/hub/db/__init__.py`.
**Only it may import:** `sqlite3`.
**Contract** (what other components use):
- `src/hub/db/__init__.py`: `transaction` (12), `open_db` (1)

Used by: [Delivery](#c-delivery) (3), [Board follower](#c-follower) (2), [Trust network](#c-network) (2), [Watcher](#c-watcher) (2), [Hub API](#c-hub-api) (1), [Negotiation](#c-decisions) (1), [Hub events](#c-events) (1), [File intents](#c-intents) (1), [Hub MCP](#c-hub-mcp) (1), [Presence and routes](#c-presence) (1), [Hosted wake](#c-webhooks) (1), [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract).
Flows through it: [Follow the Board event log](#f-m-follow) (step 9).

<a id="c-events"></a>
### Hub events

Section: hub. 1 files, 77 lines. the hub's own event log and SSE fan-out to daemons

**Planned contract:** `emit`, `stream`.
**Entry** (the only files other components may import): `src/hub/events/__init__.py`.
**Contract** (what other components use):
- `src/hub/events/__init__.py`: `append` (9), `*` (1)

Used by: [Delivery](#c-delivery) (4), [Board follower](#c-follower) (2), [Trust network](#c-network) (2), [Hub API](#c-hub-api) (1), [Negotiation](#c-decisions) (1), [File intents](#c-intents) (1), [Presence and routes](#c-presence) (1), [Owner reports](#c-reports) (1), [Watcher](#c-watcher) (1), [Hosted wake](#c-webhooks) (1).
Depends on: [Contract](#c-contract), [Hub database](#c-db).
Flows through it: [Mention someone in a thread and get an answer](#f-f-mention) (step 6).

<a id="c-decisions"></a>
### Negotiation

Section: hub. 3 files, 734 lines. the conflict ladder: task owner decides, then debate, Pareto behind a flag that is off; deadlines and owner override

**Planned contract:** `open_decision`, `act`, `veto`, `hub_step`.
**Entry** (the only files other components may import): `src/hub/decisions/__init__.py`.
**Tests:** `src/tests/test_decisions.py`.
**Contract** (what other components use):
- `src/hub/decisions/__init__.py`: `*` (2)

Used by: [Hub API](#c-hub-api) (1), [Owner reports](#c-reports) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Trust network](#c-network), [Presence and routes](#c-presence), [Hub database](#c-db), [Hub events](#c-events).
Flows through it: [Owner veto window](#f-m-veto) (step 1, 2), [Pareto judge, an option behind a flag (not built)](#f-f-pareto) (step 1, 5, 6), [Owner report after a decision](#f-f-owner-report) (step 1), [Agents settle a shared file between themselves](#f-f-coordinate) (step 5), [Decide a clash: task owner, then debate, Pareto as an option](#f-f-conflict-ladder) (step 1, 3, 4, 5).

<a id="c-reports"></a>
### Owner reports

Section: hub. 1 files, 98 lines. writes each owner's report from a decision record

**Planned contract:** `report`.
**Entry** (the only files other components may import): `src/hub/reports/__init__.py`.
**Contract** (what other components use):
- `src/hub/reports/__init__.py`: `*` (1)

Used by: [Hub API](#c-hub-api) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Presence and routes](#c-presence), [Negotiation](#c-decisions), [Hub events](#c-events).
Flows through it: [Owner report after a decision](#f-f-owner-report) (step 2).

<a id="c-judge"></a>
### Pareto judge

Section: hub. 0 files, 0 lines. collects each candidate's scores from the neutral judge and computes the Pareto frontier

**Planned contract:** `record_score`, `frontier`.
**Entry** (the only files other components may import): `src/hub/judge/__init__.py`.
**Tests:** `src/tests/test_judge.py`.
Used by: –.
Depends on: –.
Flows through it: [Pareto judge, an option behind a flag (not built)](#f-f-pareto) (step 3, 4).

<a id="c-presence"></a>
### Presence and routes

Section: hub. 2 files, 311 lines. each agent's harness, session and state from adapter signals, with a 60 s timeout

**Planned contract:** `register`, `heartbeat`, `route_for`, `fresh_agents`.
**Entry** (the only files other components may import): `src/hub/registry/__init__.py`.
**Tests:** `src/tests/test_presence.py`.
**Contract** (what other components use):
- `src/hub/registry/__init__.py`: `*` (10), `NETWORK` (1), `register_agent` (1)

Used by: [Board follower](#c-follower) (3), [Delivery](#c-delivery) (3), [Trust network](#c-network) (2), [Hub API](#c-hub-api) (1), [Negotiation](#c-decisions) (1), [File intents](#c-intents) (1), [Hub MCP](#c-hub-mcp) (1), [Owner reports](#c-reports) (1), [Watcher](#c-watcher) (1), [Hosted wake](#c-webhooks) (1), [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Hub database](#c-db), [Hub events](#c-events).
Flows through it: [Join the company's trust network](#f-f-join) (step 4), [Identify the caller](#f-m-identity) (step 2), [Mention someone in a thread and get an answer](#f-f-mention) (step 5), [Message a person: their agent first, then the person](#f-f-person-route) (step 2).

<a id="c-network"></a>
### Trust network

Section: hub. 3 files, 396 lines. who belongs to the company's network, their agents, and which repositories each person can read

**Planned contract:** `invite`, `join`, `remove`, `member_of`, `can_read`, `owner_of`, `refusal`, `gate`, `reach`, `reachable`, `board_author`.
**Entry** (the only files other components may import): `src/hub/network/__init__.py`.
**Tests:** `src/tests/test_network.py`.
**Contract** (what other components use):
- `src/hub/network/__init__.py`: `*` (8), `found` (1)
- `src/hub/network/sharing.py`: `*` (2)

Used by: [Board follower](#c-follower) (3), [Delivery](#c-delivery) (3), [Hub API](#c-hub-api) (2), [Watcher](#c-watcher) (2), [Negotiation](#c-decisions) (1), [File intents](#c-intents) (1), [Hub MCP](#c-hub-mcp) (1), [Hosted wake](#c-webhooks) (1), [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Presence and routes](#c-presence), [Hub database](#c-db), [Hub events](#c-events).
Flows through it: [Follow the Board event log](#f-m-follow) (step 6), [Join the company's trust network](#f-f-join) (step 2), [Remove a member](#f-f-remove) (step 1), [Suggest a task or thread to a repository you cannot read; its developers accept or decline it](#f-f-suggest) (step 1).

<a id="c-watcher"></a>
### Watcher

Section: hub. 3 files, 499 lines. every 3 s: pauses tasks whose lease lapsed, moves a used-up slice to checkin, returns paused tasks to the board at the park deadline, renews held Board claims. Planned: requeues and expires unclaimed wakes, offers each paused task to one eligible agent. Written new in the pattern of Jan's shepherd

**Planned contract:** `watch_tick`, `claim_handoff`, `veto_handoff`, `resume`.
**Entry** (the only files other components may import): `src/hub/watcher/__init__.py`.
**Tests:** `src/tests/test_flow_task_claim.py`.
**Contract** (what other components use):
- `src/hub/watcher/__init__.py`: `*` (1)
- `src/hub/watcher/handoff.py`: `*` (1)

Used by: [Hub API](#c-hub-api) (2).
Depends on: [Delivery](#c-delivery), [Board follower](#c-follower), [Contract](#c-contract), [Hub database](#c-db), [Trust network](#c-network), [File intents](#c-intents), [Presence and routes](#c-presence), [Hub events](#c-events), [Board link](#c-boardlink).
Flows through it: [Hand a paused task to a teammate's agent with usage left, on that teammate's own account](#f-f-handoff) (step 1, 2, 3, 4, 5), [Claim a handoff by its id](#f-m-handoff-claim) (step 2), [Redeliver unclaimed wakes](#f-f-watcher) (step 5).

<a id="c-github-sync"></a>
### GitHub sync

Section: integrations. 0 files, 0 lines. issues and PRs become task threads, PR state becomes labels, CI results become judge scores

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `integrations/github/__init__.py`.
Used by: –.
Depends on: –.
Flows through it: [Pareto judge, an option behind a flag (not built)](#f-f-pareto) (step 2).

<a id="c-slack-sync"></a>
### Slack sync

Section: integrations. 0 files, 0 lines. a task thread and a Slack thread carry the same messages both ways

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `integrations/slack/__init__.py`.
Used by: –.
Depends on: –.
Flows through it: –.

<a id="c-daemon"></a>
### Daemon

Section: local. 14 files, 3381 lines. one per laptop: holds the hub stream, queues mail per session, picks the wake path, renews leases, snapshots each held task's changes off the laptop under a live claim, posts work records and late work, reports usage

**Planned contract:** `main`.
**Entry** (the only files other components may import): `src/local/daemon/__init__.py`.
**Tests:** `src/tests/test_daemon.py`.
**Contract** (what other components use):
- `src/local/daemon/__init__.py`: `KEY_HEADER` (2), `key_file` (2), `read_key` (2), `ensure_key` (1), `run_daemon` (1)

Used by: [Install](#c-install) (1), [Local MCP tools](#c-local-mcp) (1), [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Harness adapters](#c-adapters), [Intent hook](#c-guard), [Negotiator](#c-negotiator).
Flows through it: [Ask for a file intent before an edit](#f-m-intent) (step 1, 3), [Detect that two agents will touch the same file](#f-f-file-intent) (step 1, 2), [Ask another person's agent without interrupting it](#f-f-ask) (step 4), [Wake an idle or closed session through its harness](#f-f-wake) (step 1, 2, 3, 4), [Push straight to main without worktrees](#f-f-mainline-push) (step 1), [Pause a task whose controller stopped before it was done](#f-f-pause) (step 1, 3, 4), [Attach what the agent did to its task as a work record](#f-f-work-record) (step 1, 2), [Hand a paused task to a teammate's agent with usage left, on that teammate's own account](#f-f-handoff) (step 6), [The agent that paused takes its task back](#f-f-resume) (step 1, 3), [Claim a handoff by its id](#f-m-handoff-claim) (step 1), [Mention someone in a thread and get an answer](#f-f-mention) (step 7), [Claim a task and control it](#f-f-task-claim) (step 4), [Save the work off the laptop and post it as a work record](#f-m-work-record) (step 1).

<a id="c-adapters"></a>
### Harness adapters

Section: local. 10 files, 302 lines. one module per harness speaking the eight adapter verbs: identify, presence, intent, inject, wake, resume, fork_ask, and the Board mapping

**Planned contract:** `identify`, `presence`, `intent`, `inject`, `wake`, `resume`, `fork_ask`, `board_verbs`.
**Entry** (the only files other components may import): `src/local/adapters/__init__.py`.
**Tests:** `src/tests/test_wake.py`.
**Contract** (what other components use):
- `src/local/adapters/__init__.py`: `*` (1), `Identity` (1), `Signal` (1)
- `src/local/codex/__init__.py`: `launch_codex` (1)

Used by: [Daemon](#c-daemon) (7), [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract).
Flows through it: [Ask another person's agent without interrupting it](#f-f-ask) (step 5), [Pause a task whose controller stopped before it was done](#f-f-pause) (step 2), [Claim a wake by its id](#f-m-wake-claim) (step 1), [Mention someone in a thread and get an answer](#f-f-mention) (step 8), [Detect that two agents will touch the same file](#f-f-file-intent) (step 6), [Agents settle a shared file between themselves](#f-f-coordinate) (step 2), [Decide a clash: task owner, then debate, Pareto as an option](#f-f-conflict-ladder) (step 2), [Wake an idle or closed session through its harness](#f-f-wake) (step 5, 6), [Push straight to main without worktrees](#f-f-mainline-push) (step 2, 3).

<a id="c-install"></a>
### Install

Section: local. 2 files, 420 lines. joins the network and writes each harness's hooks, MCP server and agent instructions (Claude Code and T3 Code first)

**Planned contract:** `install`.
**Entry** (the only files other components may import): `src/local/install/__init__.py`.
**Contract** (what other components use):
- `src/local/install/__init__.py`: `install_claude` (1), `install_codex` (1)

Used by: [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Daemon](#c-daemon).
Flows through it: [Add a harness through an adapter](#f-f-adapter-join) (step 1), [Join the company's trust network](#f-f-join) (step 3).

<a id="c-guard"></a>
### Intent hook

Section: local. 4 files, 340 lines. the pre-edit hook client: turns each edit tool call into the regions it changes, checks the checkout has what landed, and asks the daemon whether a push may go

**Planned contract:** `edit_regions`, `behind`, `pending`, `changed_in`.
**Entry** (the only files other components may import): `src/local/guard/__init__.py`.
**Contract** (what other components use):
- `src/local/guard/__init__.py`: `*` (1)
- `src/local/guard/push.py`: `main` (1)

Used by: [Daemon](#c-daemon) (2), [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract).
Flows through it: –.

<a id="c-local-mcp"></a>
### Local MCP tools

Section: local. 1 files, 115 lines. the pastor tools a session calls: post, read, inbox, claim, decide

**Planned contract:** `serve_stdio`.
**Entry** (the only files other components may import): `src/local/mcp/__init__.py`.
**Contract** (what other components use):
- `src/local/mcp/__init__.py`: `serve_stdio` (1)

Used by: [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Daemon](#c-daemon).
Flows through it: [Mention someone in a thread and get an answer](#f-f-mention) (step 1).

<a id="c-negotiator"></a>
### Negotiator

Section: local. 4 files, 503 lines. speaks for an idle agent in a coordination thread or a debate, within its owner's rules

**Planned contract:** `turn`.
**Entry** (the only files other components may import): `src/local/negotiator/__init__.py`.
**Contract** (what other components use):
- `src/local/negotiator/__init__.py`: `*` (1)

Used by: [Daemon](#c-daemon) (1).
Depends on: [Contract](#c-contract).
Flows through it: –.

<a id="c-boardlink"></a>
### Board link

Section: protocol. 1 files, 166 lines. the only client of Board's protocol: post, read, events, tasks, mentions

**Planned contract:** `encode_mention`, `decode_mentions`, `Board`, `BoardError`, `block`, `blocks_of`.
**Entry** (the only files other components may import): `src/boardlink/__init__.py`.
**Tests:** `src/tests/test_boardlink.py`.
**Contract** (what other components use):
- `src/boardlink/__init__.py`: `*` (3), `Board` (1)

Used by: [Board follower](#c-follower) (2), [Delivery](#c-delivery) (2), [Watcher](#c-watcher) (1), [pastor command](#c-cli) (1).
Depends on: –.
Flows through it: [Reach Board through one client](#f-m-board-access) (step 1, 2), [Follow the Board event log](#f-m-follow) (step 3), [One thread per task on every surface](#f-f-task-thread) (step 1), [Identify the caller](#f-m-identity) (step 3), [Mention someone in a thread and get an answer](#f-f-mention) (step 2), [Owner report after a decision](#f-f-owner-report) (step 3), [Save the work off the laptop and post it as a work record](#f-m-work-record) (step 2).

<a id="c-contract"></a>
### Contract

Section: protocol. 7 files, 650 lines. the JSON schemas, types and fixtures every side builds against, plus the mock hub

**Planned contract:** `validate`, `PastorError`, `check_work_record`, `diff_sha256`, `SCHEMA`, `BLOCK_SCHEMA`, `summary`.
**Entry** (the only files other components may import): `src/contract/__init__.py`.
**Tests:** `src/tests/test_contract.py`, `src/tests/test_flow_work_record.py`.
**Contract** (what other components use):
- `src/contract/__init__.py`: `parse` (8), `SCHEMAS` (5), `DecisionRecord` (3), `ACTS_BY_MODE` (2), `Decision` (2), `Thread` (2), `AgentCard` (1), `BLOCK_SCHEMA` (1), `Envelope` (1), `PastorEvent` (1), `check_work_record` (1), `diff_sha256` (1), and 1 more
- `src/contract/platform.py`: `PastorError` (18), `log_event` (16), `now_ms` (13), `new_id` (10), `load_config` (5), `reset_at` (3), `read_regular` (2), `OWNER_NAME` (1), `bounded` (1)
- `src/contract/records.py`: `INLINE_DIFF_BYTES` (1), `MAX_FILES` (1), `RECORD_BYTES` (1), `check_work_record` (1), `diff_sha256` (1), `outside` (1), `record_bytes` (1)
- `src/contract/regions.py`: `*` (2), `MAX_REGIONS` (1), `MODULE` (1), `WHOLE_FILE` (1), `is_region` (1), `overlaps` (1)

Used by: [Daemon](#c-daemon) (19), [Delivery](#c-delivery) (5), [Negotiator](#c-negotiator) (5), [Board follower](#c-follower) (4), [Negotiation](#c-decisions) (4), [Trust network](#c-network) (3), [Hub API](#c-hub-api) (2), [Hub events](#c-events) (2), [File intents](#c-intents) (2), [Hub MCP](#c-hub-mcp) (2), [Presence and routes](#c-presence) (2), [Owner reports](#c-reports) (2).
Depends on: –.
Flows through it: [Attach what the agent did to its task as a work record](#f-f-work-record) (step 4).

<a id="c-demo"></a>
### Demo

Section: tools. 5 files, 121 lines. the scripted two-laptop demo

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `src/demo/setup_demo.sh`.
Used by: –.
Depends on: –.
Flows through it: –.

<a id="c-cli"></a>
### pastor command

Section: tools. 1 files, 122 lines. the pastor CLI

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `src/pastor.py`.
Used by: –.
Depends on: [Contract](#c-contract), [Board link](#c-boardlink), [Hub API](#c-hub-api), [Hub database](#c-db), [Trust network](#c-network), [Presence and routes](#c-presence), [Daemon](#c-daemon), [Local MCP tools](#c-local-mcp), [Install](#c-install), [Intent hook](#c-guard), [Harness adapters](#c-adapters).
Flows through it: –.

<a id="c-board-ui"></a>
### Board UI

Section: ui. 2 files, 524 lines. channels, threads, For you with unread and waiting reasons, task state, veto buttons; any Board client works the same

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `taskboard/board-ui/app.js`.
Used by: –.
Depends on: –.
Flows through it: [Join the company's trust network](#f-f-join) (step 1).


## Data

Each store, the one component that may write it, and who writes it in the code.

| Store | Kind | Owner | Writers | Rules | Flows that write it |
|---|---|---|---|---|---|
| Channels, threads, messages and tasks (Board server) | state | Board link | none found | message text lives only here: enforced by the hub schema having no text column; one holder per task: enforced by the Board server's claim (409 task_claimed) | Mention someone in a thread and get an answer, One thread per task on every surface, A task thread and a Slack thread stay one conversation, Issues and PRs become task threads; CI becomes scores, Any Board client shows the same work, Claim a task and control it, Suggest a task or thread to a repository you cannot read; its developers accept or decline it, Agents settle a shared file between themselves |
| Receipts | table | Delivery | Delivery (12) | one row per (message, recipient): UNIQUE; waiting_reason is set only while state is sent; state moves only along the chart: enforced in delivery.mark; a wake is claimed once, by its wake id; a duplicate delivery's claim is refused (statecharts/wake); a sent receipt whose sender or recipient is no longer a member, or cannot read the repository, is dropped at delivery | Ask another person's agent without interrupting it, Follow the Board event log, Remove a member, Wake an idle or closed session through its harness, One thread per task on every surface, Redeliver unclaimed wakes, Ask for a file intent before an edit, Attach what the agent did to its task as a work record |
| Questions to another person's agent | table | Delivery | Delivery (2) | one row per question, by its derived id; the asker's retry with the same id returns the same row; state moves only along the ask chart (statecharts/ask): a conditional update on state; about the asked agent's own repository, its space and channel: refused when the asker's owner or the asked agent's owner is not a member or cannot read it; a named repository must be that one; the asked agent's daemon takes the question through its wake (reason ask): handed is at the daemon, the one winning claim starts the fork, so a question is answered at most once; the watcher expires a question at its deadline from posted, at the daemon or answering, and tells the asker's agent and owner once | Ask another person's agent without interrupting it |
| Read markers | table | Delivery | none found | one row per (person, thread): UNIQUE; the cursor only moves forward: enforced in delivery.mark_read | See what waits for me |
| Agents and presence | table | Presence and routes | Presence and routes (8) | an agent's handle is owner/agent and unique; state comes from the last heartbeat | Join the company's trust network, Ask another person's agent without interrupting it, Ask for a file intent before an edit, Attach what the agent did to its task as a work record, Claim a handoff by its id, Claim a task and control it, Detect that two agents will touch the same file, Follow the Board event log |
| Owner routing lists | table | Presence and routes | none found | a route names only agents of the same owner; the last entry of every list is the person | Mention someone in a thread and get an answer, Message a person: their agent first, then the person, Connect a laptop and its harnesses |
| Decisions and records | table | Negotiation | Negotiation (4) | phase moves only along the ladder chart: owner_decides, debate, pareto (flag off), owners_asked, settled; humans are asked only after a debate deadline with Pareto off (statecharts/coordinate); an owner may override any decision on the board at any time; nobody is prompted for it | Owner report after a decision, Pareto judge, an option behind a flag (not built), Agents settle a shared file between themselves, Decide a clash: task owner, then debate, Pareto as an option |
| Pareto candidates and scores | table | Pareto judge | none found | one row per (decision, candidate, objective): UNIQUE; written only with the judge role | Pareto judge, an option behind a flag (not built), Issues and PRs become task threads; CI becomes scores |
| Board follow cursor | table | Board follower | Board follower (4) | advances only after the event's effects commit, in the same transaction; an event the follower cannot take is parked with its error in board_parked and the cursor moves on; Board unreachable stops the batch, so it is read again | Claim a task and control it, Follow the Board event log, One thread per task on every surface, Ask for a file intent before an edit, Detect that two agents will touch the same file, Push straight to main without worktrees |
| Hub event log | table | Hub events | **Delivery (5) outside the owner**, Hub events (1) | ids are monotonic | Follow the Board event log, Remove a member, One thread per task on every surface, Redeliver unclaimed wakes, Ask another person's agent without interrupting it, Ask for a file intent before an edit, Attach what the agent did to its task as a work record, Claim a handoff by its id |
| Per-session mail queue | state | Daemon | none found | a message id is handed to a session at most once | Wake an idle or closed session through its harness |
| Network members and agents | table | Trust network | Trust network (5) | a person is one GitHub login; an agent is owner/agent under exactly one member; membership and repository access are checked when a message is delivered, not only when it is sent (statecharts/network); removing a member revokes their tokens and agents in the same transaction; an invite lasts 7 days; inviting again renews it; repository access is the list herdctrl last posted for the login; * reads every repository; every change to members or member_repos bumps network_version by a trigger, so a read-only transaction may reuse membership and access read under the same version | Follow the Board event log, Join the company's trust network, Remove a member, Suggest a task or thread to a repository you cannot read; its developers accept or decline it, Ask another person's agent without interrupting it, Ask for a file intent before an edit, Attach what the agent did to its task as a work record, Claim a handoff by its id |
| File intents | table | File intents | File intents (4) | one live holder per (repository, file, region): a region is held or parked by at most one task, and two regions overlap when either is the whole file, they are equal, or one is a symbol inside the other; an intent belongs to a task and is granted only under that task's live claim; the same task asking again is granted; the holder pulls main when the intent is granted: an edit waits until the checkout has every commit that released a region of that file (statecharts/mainline); an intent is released only when the commit that changed its region is on origin/main and the checkout has no further change in it (statecharts/mainline); when the task's controller stops, or the task returns to ready unclaimed, it is parked on the task and moved to the task's next controller; it is freed at the park deadline, after the park time on a ready task nobody claimed, or when the task ends (statecharts/workrecord); a read never asks for an intent and is never blocked | Ask for a file intent before an edit, Detect that two agents will touch the same file, Push straight to main without worktrees, Redeliver unclaimed wakes, Pause a task whose controller stopped before it was done, Hand a paused task to a teammate's agent with usage left, on that teammate's own account, The agent that paused takes its task back, Claim a handoff by its id |
| Handoff offers | table | Watcher | Watcher (4) | one open offer per paused task: conditional insert; claimed once by its id, only while open; closed by a veto, a resume or its deadline (statecharts/handoff); at most 3 moves per task; each agent offered once per pause; an offer across people needs the network's token sharing on and the taker's allow, repository list, quiet hours, at-once and daily caps and reserve line, checked at offer and again at claim (statecharts/handoff: NoTakeoverWithoutTheTakersAllow, NoMemberPastTheirTakeoverCap, NoTakeoverByAnAgentRunningLow); a hand-back closes the takeover as a pause with reason handed_back; that agent is not offered the task again in this pause | Claim a handoff by its id, Hand a paused task to a teammate's agent with usage left, on that teammate's own account, Redeliver unclaimed wakes, The agent that paused takes its task back |
| Token sharing settings and takeover counts | table | Trust network | Trust network (2), **Watcher (2) outside the owner** | network_settings.token_sharing is on or off, off by default; any member changes it; every change is told to every member in the network space; sharing: one row per person: take (off by default), repos, at_once (1), daily (3), reserve (0.5), quiet_hours, sessions, give, window_s; written only by that person (owner token) or herdctrl naming them; takeovers: one row per claim of another person's task: taker, task, from, claimed_ms, ended_ms, end reason; counts for the caps are read from it; a usage report is accepted only from the reporting agent's own token | Claim a handoff by its id, Hand a paused task to a teammate's agent with usage left, on that teammate's own account |
| Work records and their snapshots | state | Daemon | none found | the record is one Board message in the task thread: a pastor.work_record_summary@1 block and the full record attached; only records the hub posted and indexed are records; one writer per task: its controller's daemon; late work only as a late_work record; no withheld file, secret, transcript or credential in a record or snapshot | Pause a task whose controller stopped before it was done, Attach what the agent did to its task as a work record, Save the work off the laptop and post it as a work record |
| Hub task index | table | Board follower | Board follower (13), **Delivery (1) outside the owner** | one row per Board task: the hub's t_ id, the Board task id, the Board claim token while held; state moves only along the task chart (src/hub/board/chart.py), by a conditional update on state and epoch; Board decides what Board owns: every task event and labels.changed makes the follower read the task's root and apply the one chart move (BOARD_*) that brings the hub's state to Board's; a held task's controller is told and its claim ends; a write is accepted only from the controller holding the matching claim while working or checkin, and a check-in renews the Board claim first, so a claim Board ended is refused; a Board claim is made with a token derived from the hub secret, the task and its epoch, so a claim the hub made but did not commit is recognized and released; work_records: one row per work record the hub posted (task, seq, Board message, attachment), written in the same transaction as the post; records are read only through it; suggested: a task or thread from a member who cannot read the repository; offered to, claimable by and delivered to no agent; ACCEPT and DECLINE only by a person who reads the repository, through the routes; WITHDRAW and RESUBMIT only by its submitter; a BOARD_* move is applied only when a reader made it, or the submitter withdraws or reopens their suggestion; any other Board move is not applied: the task moves to a new card and the old one is labeled pastor.board=not_applied (statecharts/task, NoTaskMovedByANonReader) | Attach what the agent did to its task as a work record, Claim a task and control it, Follow the Board event log, Pause a task whose controller stopped before it was done, Remove a member, Suggest a task or thread to a repository you cannot read; its developers accept or decline it, One thread per task on every surface, Redeliver unclaimed wakes |
| Claims the hub MCP holds for hosted agents | table | Hub MCP | Hub MCP (2) | one claim per agent and task, never returned to the agent; deleted by a trigger when the task's controller changes, so a lost claim leaves no row |  |
| Hub thread index and delivery cache | table | Delivery | Delivery (8), **Board follower (2) outside the owner** | one thread row per Board root, looked up by its repository and root; a message is stored once, keyed by its Board id within its repository, so a replay changes nothing; message text is a delivery cache of the Board thread (D38); a Board edit or delete rewrites every copy, the event log's included; a thread from a member who cannot read the repository is suggested until a person who reads it accepts it; its messages reach nobody until then; declined threads reach nobody | Attach what the agent did to its task as a work record, Claim a task and control it, Follow the Board event log, Pause a task whose controller stopped before it was done, Remove a member, Suggest a task or thread to a repository you cannot read; its developers accept or decline it, One thread per task on every surface, Redeliver unclaimed wakes |
| Repository to Board channel map | table | Presence and routes | **Board follower (1) outside the owner**, Presence and routes (1) | one channel per repository and one repository per channel: both columns UNIQUE; a repository whose natural channel another holds gets the natural name plus - and the first 8 hex characters of SHA-256 of its full name, longer while taken; no repository is refused; the follower finds an event's repository only here, never by recomputing a name; backfilled_ms is set once the follower has indexed every Board task the channel had when the repository was bound | Claim a task and control it, Follow the Board event log, Join the company's trust network, One thread per task on every surface, Ask another person's agent without interrupting it, Ask for a file intent before an edit, Attach what the agent did to its task as a work record, Claim a handoff by its id |
| The hub's secret for its Board ids | table | Delivery | none found | one row, written once by migration 0012 and never changed; the Board ids, derived thread, notice and task ids, and claim tokens of the hub are HMACs under it |  |

Written but not declared: `decision_acts`, `handoff_notices`, `moved_cards`, `reports`, `suggestions`, `usage_accounts`, `webhook_posts`.

**Channels, threads, messages and tasks (Board server) states:**

```mermaid
stateDiagram-v2
  [*] --> ready
  completed --> [*]
  canceled --> [*]
  waiting --> ready: NEEDS_DONE
  waiting --> canceled: CANCEL
  ready --> claimed: CLAIM [claimer under its running limit]
  ready --> canceled: CANCEL
  claimed --> completed: COMPLETE
  claimed --> failed: FAIL
  claimed --> ready: RELEASE
  claimed --> ready: LEASE_LAPSES
  claimed --> blocked: BLOCK
  claimed --> canceled: CANCEL
  blocked --> ready: UNBLOCK
  blocked --> canceled: CANCEL
  failed --> ready: REOPEN
```

**Receipts states:**

```mermaid
stateDiagram-v2
  [*] --> sent
  acked --> [*]
  expired --> [*]
  unanswered --> [*]
  dropped --> [*]
  sent --> delivered: DELIVER
  sent --> expired: TTL_PASSES
  sent --> dropped: DROP
  delivered --> read: READ
  delivered --> unanswered: REPLY_DEADLINE_AFTER_NUDGE
  read --> unanswered: REPLY_DEADLINE_AFTER_NUDGE
  read --> acked: ANSWER
```

**Questions to another person's agent states:**

```mermaid
stateDiagram-v2
  [*] --> posted
  refused --> [*]
  answered --> [*]
  expired --> [*]
  posted --> refused: REFUSE
  posted --> at_daemon: HAND_OVER
  posted --> expired: EXPIRE
  at_daemon --> answering: START_ANSWER
  at_daemon --> expired: EXPIRE
  answering --> answered: POST_ANSWER
  answering --> expired: EXPIRE
```

**Agents and presence states:**

```mermaid
stateDiagram-v2
  [*] --> offline
  offline --> idle: HEARTBEAT
  idle --> busy: TURN_STARTS
  idle --> limited: LIMIT_HIT
  idle --> offline: NO_HEARTBEAT_60S
  busy --> idle: TURN_ENDS
  busy --> limited: LIMIT_HIT
  busy --> offline: NO_HEARTBEAT_60S
  limited --> idle: LIMIT_RESETS
  limited --> offline: NO_HEARTBEAT_60S
```

**Decisions and records states:**

```mermaid
stateDiagram-v2
  [*] --> owner_decides
  settled --> [*]
  owner_decides --> settled: ACCEPTED
  owner_decides --> debate: CONTESTED
  owner_decides --> settled: OWNERS_OVERRIDE
  debate --> settled: AGREED
  debate --> pareto: DEADLINE_PARETO_ON
  debate --> owners_asked: DEADLINE_PARETO_OFF
  debate --> settled: OWNERS_OVERRIDE
  pareto --> settled: JUDGE_PICKS
  pareto --> owners_asked: NO_SCORES
  owners_asked --> settled: OWNERS_DECIDE
```

**Network members and agents states:**

```mermaid
stateDiagram-v2
  [*] --> outside
  outside --> invited: INVITE
  outside --> member: FOUND
  invited --> member: ACCEPT [before the invite expires]
  invited --> invited: INVITE
  member --> removed: REMOVE [another member remains]
  removed --> invited: INVITE
```

**File intents states:**

```mermaid
stateDiagram-v2
  [*] --> held
  released --> [*]
  freed --> [*]
  held --> released: ON_MAIN
  held --> parked: CONTROLLER_STOPPED
  held --> freed: TASK_ENDED
  parked --> held: NEXT_CONTROLLER
  parked --> freed: BACK_ON_BOARD
  parked --> freed: TASK_ENDED
```

**Handoff offers states:**

```mermaid
stateDiagram-v2
  [*] --> open
  claimed --> [*]
  vetoed --> [*]
  closed --> [*]
  expired --> [*]
  open --> claimed: CLAIM
  open --> vetoed: VETO
  open --> closed: RESUME
  open --> closed: WITHDRAW
  open --> closed: TASK_MOVED
  open --> expired: DEADLINE
```

**Hub task index states:**

```mermaid
stateDiagram-v2
  [*] --> ready
  completed --> [*]
  canceled --> [*]
  ready --> working: CLAIM
  ready --> taken: BOARD_TAKEN
  ready --> blocked: BOARD_BLOCKED
  ready --> completed: BOARD_COMPLETED
  ready --> failed: BOARD_FAILED
  ready --> canceled: BOARD_CANCELED
  working --> checkin: SLICE_END
  working --> working: CHECKIN
  working --> completed: COMPLETE
  working --> blocked: ASK_HUMAN
  working --> paused: PAUSE
  working --> paused: LEASE_LAPSED
  working --> paused: MEMBER_REMOVED
  working --> paused: ACCESS_LOST
  working --> ready: BOARD_READY
  working --> taken: BOARD_TAKEN
  working --> blocked: BOARD_BLOCKED
  working --> completed: BOARD_COMPLETED
  working --> failed: BOARD_FAILED
  working --> canceled: BOARD_CANCELED
  checkin --> working: CHECKIN
  checkin --> completed: COMPLETE
  checkin --> blocked: ASK_HUMAN
  checkin --> paused: PAUSE
  checkin --> paused: LEASE_LAPSED
  checkin --> paused: MEMBER_REMOVED
  checkin --> paused: ACCESS_LOST
  checkin --> ready: BOARD_READY
  checkin --> taken: BOARD_TAKEN
  checkin --> blocked: BOARD_BLOCKED
  checkin --> completed: BOARD_COMPLETED
  checkin --> failed: BOARD_FAILED
  checkin --> canceled: BOARD_CANCELED
  blocked --> ready: ANSWERED
  blocked --> ready: BOARD_READY
  blocked --> taken: BOARD_TAKEN
  blocked --> completed: BOARD_COMPLETED
  blocked --> failed: BOARD_FAILED
  blocked --> canceled: BOARD_CANCELED
  paused --> working: RESUME
  paused --> offered: OFFER
  paused --> ready: PARK_DEADLINE
  paused --> ready: BOARD_READY
  paused --> taken: BOARD_TAKEN
  paused --> blocked: BOARD_BLOCKED
  paused --> completed: BOARD_COMPLETED
  paused --> failed: BOARD_FAILED
  paused --> canceled: BOARD_CANCELED
  offered --> working: CLAIM_HANDOFF
  offered --> working: RESUME
  offered --> paused: VETO
  offered --> paused: OFFER_EXPIRED
  offered --> ready: BOARD_READY
  offered --> taken: BOARD_TAKEN
  offered --> blocked: BOARD_BLOCKED
  offered --> completed: BOARD_COMPLETED
  offered --> failed: BOARD_FAILED
  offered --> canceled: BOARD_CANCELED
  taken --> ready: BOARD_READY
  taken --> blocked: BOARD_BLOCKED
  taken --> completed: BOARD_COMPLETED
  taken --> failed: BOARD_FAILED
  taken --> canceled: BOARD_CANCELED
  failed --> ready: BOARD_READY
  failed --> taken: BOARD_TAKEN
  failed --> blocked: BOARD_BLOCKED
  failed --> completed: BOARD_COMPLETED
  failed --> canceled: BOARD_CANCELED
  suggested --> ready: ACCEPT
  suggested --> declined: DECLINE
  suggested --> canceled: WITHDRAW
  suggested --> taken: BOARD_TAKEN
  suggested --> blocked: BOARD_BLOCKED
  suggested --> completed: BOARD_COMPLETED
  suggested --> failed: BOARD_FAILED
  suggested --> canceled: BOARD_CANCELED
  declined --> suggested: RESUBMIT
  declined --> canceled: WITHDRAW
```

## Flow details

<a id="f-f-coordinate"></a>
### Agents settle a shared file between themselves



Kind: event. Trigger: an intent overlaps another agent's. Mechanisms: m-identity, m-board-access.

```mermaid
sequenceDiagram
  autonumber
  participant c_conflicts_df8bd as Edit clashes
  participant c_adapters_eabb6 as Harness adapters
  participant c_decisions_ef22c as Negotiation
  Note over c_conflicts_df8bd: post both intents in the holder's task …
  c_conflicts_df8bd->>c_adapters_eabb6: each agent reads the other's plan at its next …
  c_adapters_eabb6->>c_conflicts_df8bd: different regions: proceed apart
  Note over c_conflicts_df8bd: same region, plans fit: record the shared …
  c_conflicts_df8bd->>c_decisions_ef22c: plans clash: open the ladder decision
```

1. **Edit clashes**: post both intents in the holder's task thread, mentioning both agents (not built yet) · logs `coord.opened`
2. **Harness adapters**: each agent reads the other's plan at its next tool boundary and replies in the thread (not built yet) · logs `coord.plans`
3. **Edit clashes**: different regions: proceed apart (not built yet) · logs `coord.apart`
4. **Edit clashes**: same region, plans fit: record the shared shape both will code to (not built yet) · logs `coord.shape`
5. **Negotiation**: plans clash: open the ladder decision (not built yet) · logs `coord.clash`

**States:**

```mermaid
stateDiagram-v2
  [*] --> plans
  settled --> [*]
  plans --> settled: APART
  plans --> settled: SHAPE
  plans --> ladder: CLASH
  ladder --> settled: SETTLED
```

**When it fails:**
- Step 2: no reply within 2 minutes: the negotiator answers for the silent agent within its owner rules

**Edge cases:**
- one agent is idle → the negotiator answers for it within its owner's rules
- a third agent asks for the same region → it joins the same thread

**Tests:** `src/tests/test_flow_coordinate.py`.

<a id="f-f-work-record"></a>
### Attach what the agent did to its task as a work record



Kind: event. Trigger: an edit (snapshot only), a check-in, a pause, a completion, a handoff, or late work found on a laptop that woke. Mechanisms: m-work-record, m-board-access.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_follower_157f6 as Board follower
  participant c_contract_800c3 as Contract
  Note over c_daemon_1f15f: every 30 s and after tool activity, commit …
  Note over c_daemon_1f15f: rule on each path before a byte is read: skip …
  c_daemon_1f15f->>c_follower_157f6: keep the pushed snapshot as the task's …
  c_follower_157f6->>c_contract_800c3: build pastor.work_record@1: base, commits on …
  c_contract_800c3->>c_follower_157f6: post the record as a pastor.work_record@1 …
  Note over c_follower_157f6: keep only the record number and the snapshot …
```

1. **Daemon**: every 30 s and after tool activity, commit HEAD plus every path changed since the claim, whoever changed it, from a temporary index; ask the hub that the claim is live (POST /v1/tasks/{id}/snapshot), then push it to refs/pastor/work/&lt;task&gt;; the person's files and index are untouched, and their changes from before the claim stay out `src/local/daemon/work.py#Work.share` · logs `record.snapshot`
2. **Daemon**: rule on each path before a byte is read: skip what is outside the work tree, beyond a symlinked folder or not a file; store a symlink as its target text; withhold never-share names, files over 5 MB, binary content, and any file whose content has a secret shape `src/local/daemon/snapshot.py#save` · logs `record.left_out`
3. **Board follower**: keep the pushed snapshot as the task's newest, without moving the lease; the hub's own lease_lapsed record names it `src/hub/board/tasks.py#snapshot` · logs `task.snapshot`
4. **Contract**: build pastor.work_record@1: base, commits on main, snapshot, files, diff up to 32 KiB with its hash, withheld, intents, note, tests `src/contract/records.py#check_work_record` · logs `record.built`
5. **Board follower**: post the record as a pastor.work_record@1 block in the task thread through boardlink; a record over Board's 10,000 characters keeps its full diff in an attachment `src/hub/board/tasks.py#_post_record` · logs `record.posted`
6. **Board follower**: keep only the record number and the snapshot commit `src/hub/board/tasks.py#_post_record` · logs `record.indexed`

**Required by policy:** work-leaves-the-laptop (m-work-record).

**When it fails:**
- Step 1: the claim is no longer live, after a restart too: the edits are posted as a late_work record and never pushed
- Step 1: the push fails: retried after 5 s, doubling to 30 s, until the origin answers; every record names the last good snapshot
- Step 5: the block would pass 64 KiB: the diff is cut to the first hunks per file and marked truncated; the snapshot keeps all of it

**Edge cases:**
- a successor applies a record → it pulls main, fetches the snapshot with its own git login, checks the hash and that base is on main, and applies with a three-way merge; clean inside the moved regions
- a withheld file → only its name and reason are posted; the successor asks the owner in the thread
- late work after a handoff → posted as a late_work record, never pushed; the controller decides
- a member who cannot read the repository, or that member's agent, asks for the task, its thread or its records → 403 with the reason on GET /v1/tasks/{id}, GET /v1/tasks/{id}/records, POST /v1/threads/show, pastor_task and every write with a live claim; the inbox, the event stream and pastor_status leave out what it may no longer read

**Tests:** `src/tests/test_flow_work_record.py`, `src/tests/test_contract.py`.

<a id="f-f-conflict-ladder"></a>
### Decide a clash: task owner, then debate, Pareto as an option



Kind: event. Trigger: two plans for one region cannot both land. Mechanisms: m-identity, m-veto.

```mermaid
sequenceDiagram
  autonumber
  participant c_decisions_ef22c as Negotiation
  participant c_adapters_eabb6 as Harness adapters
  Note over c_decisions_ef22c: the controller of the task that holds the …
  c_decisions_ef22c->>c_adapters_eabb6: the other agent accepts, or objects with its …
  c_adapters_eabb6->>c_decisions_ef22c: objection: a debate with at most 3 rounds …
  Note over c_decisions_ef22c: deadline with Pareto off: ask both owners …
  Note over c_decisions_ef22c: settled: post the outcome#59; the waiting …
```

1. **Negotiation**: the controller of the task that holds the region decides and posts the call (not built yet) · logs `ladder.owner_call`
2. **Harness adapters**: the other agent accepts, or objects with its reason (not built yet) · logs `ladder.reply`
3. **Negotiation**: objection: a debate with at most 3 rounds each and a 10 minute deadline (not built yet) · logs `ladder.debate`
4. **Negotiation**: deadline with Pareto off: ask both owners once, on the board and in Slack (not built yet) · logs `ladder.owners_asked`
5. **Negotiation**: settled: post the outcome; the waiting agent's intent request is granted or withdrawn (not built yet) · logs `ladder.settled`

**States:**

```mermaid
stateDiagram-v2
  [*] --> owner_decides
  settled --> [*]
  owner_decides --> settled: ACCEPTED
  owner_decides --> debate: CONTESTED
  debate --> settled: AGREED
  debate --> owners_asked: DEADLINE
  owners_asked --> settled: DECIDED
  owners_asked --> settled: SILENT_24H
```

**When it fails:**
- Step 4: owners silent for 24 h: the task owner's call stands

**Edge cases:**
- both edits belong to the same task → the task's controller decides; no debate
- Pareto turned on → the judge scores both candidates; no scores goes to the owners

**Tests:** `src/tests/test_flow_ladder.py`.

<a id="f-f-file-intent"></a>
### Detect that two agents will touch the same file



Kind: event. Trigger: an agent's harness is about to edit a file. Mechanisms: m-intent, m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_intents_99f39 as File intents
  participant c_conflicts_df8bd as Edit clashes
  participant c_adapters_eabb6 as Harness adapters
  Note over c_daemon_1f15f: a read or a shell command never asks for an …
  Note over c_daemon_1f15f: an edit asks for the regions it changes …
  c_daemon_1f15f->>c_intents_99f39: free: grant, and the agent pulls main first …
  Note over c_intents_99f39: held or parked by another task: deny with the …
  c_intents_99f39->>c_conflicts_df8bd: open a coordination thread on the holder's …
  c_conflicts_df8bd->>c_adapters_eabb6: the denied agent edits elsewhere or waits and …
```

1. **Daemon**: a read or a shell command never asks for an intent and is never blocked `src/local/daemon/seams.py#Guard.pre_tool` · logs `intent.unchecked`
2. **Daemon**: an edit asks for the regions it changes before the edit lands `src/local/daemon/seams.py#Guard._ask` · logs `intent.request`
3. **File intents**: free: grant, and the agent pulls main first when the checkout lacks a commit that released a region of that file `src/hub/intents/__init__.py#request` · logs `intent.granted`
4. **File intents**: held or parked by another task: deny with the holder's task, agent and note, and record intent.denied with both tasks `src/hub/intents/__init__.py#_deny` · logs `intent.denied`
5. **Edit clashes**: open a coordination thread on the holder's task from intent.denied (phase 7) (not built yet) · logs `intent.overlap`
6. **Harness adapters**: the denied agent edits elsewhere or waits and asks again (not built yet) · logs `intent.waiting`

**Required by policy:** edits-under-intent (m-intent).

**When it fails:**
- Step 2: hook timeout or hub unreachable: allow and record intent.unchecked; the pre-push hook catches it

**Edge cases:**
- both agents edit different functions of one file → both granted; no wait
- the holder's session dies → its lease lapses, the task pauses and the intent is parked on it until the task's next controller takes it or the park deadline frees it
- a session that holds no task edits → the person's own work: allowed without an intent unless another task holds or parked that region

**Tests:** `src/tests/test_flow_file_intent.py`.

<a id="f-f-pause"></a>
### Pause a task whose controller stopped before it was done



Kind: event. Trigger: usage past the warning line, a usage or rate limit signal, a session end, a stop without a check-in, a hand-back, or a lapsed lease while a task is held. Mechanisms: m-identity, m-work-record.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_adapters_eabb6 as Harness adapters
  participant c_follower_157f6 as Board follower
  Note over c_daemon_1f15f: usage past the warning line #40;90% of a window, …
  c_daemon_1f15f->>c_adapters_eabb6: turn the harness signal into presence limited …
  c_adapters_eabb6->>c_daemon_1f15f: take a last snapshot of every path changed …
  Note over c_daemon_1f15f: post a paused work record with the reason and …
  c_daemon_1f15f->>c_follower_157f6: pause the task: the claim ends#59; the hub keeps …
  Note over c_follower_157f6: the watcher finds a lapsed lease with no …
```

1. **Daemon**: usage past the warning line (90% of a window, reset more than 15 minutes away): tell the agent once to finish its step, check in with a note and pause with usage_low; after 5 minutes or 10 more tool calls the intent hook denies new edits until it does `src/local/daemon/work.py#Work.usage` · logs `pause.usage_low`
2. **Harness adapters**: turn the harness signal into presence limited with its reset time: Claude Code StopFailure rate_limit or billing_error, rate_limit_event in claude -p output, T3 rate-limit turn error (assumed) `src/local/adapters/claude_code.py#presence` · logs `pause.signal`
3. **Daemon**: take a last snapshot of every path changed since the claim, pushed only while the claim is live `src/local/daemon/work.py#Work.pause` · logs `pause.snapshot`
4. **Daemon**: post a paused work record with the reason and reset time (f-work-record) `src/local/daemon/work.py#Work.pause` · logs `pause.record`
5. **Board follower**: pause the task: the claim ends; the hub keeps holding the Board claim under the paused controller's profile, labelled pastor.paused=&lt;reason&gt; (parking intents comes with file intents) `src/hub/board/tasks.py#post_record` · logs `task.paused`
6. **Board follower**: the watcher finds a lapsed lease with no signal; the task pauses the same way, with a hub-written paused record naming the last saved one `src/hub/board/tasks.py#lapse` · logs `task.paused`

**Required by policy:** work-leaves-the-laptop (m-work-record).

**When it fails:**
- Step 2: the laptop is asleep or offline: no last snapshot; the record names the last good one and newer edits come back as late work
- Step 1: overloaded or server_error: passing trouble; the daemon retries and pauses only after 10 minutes

**Edge cases:**
- the agent ends its turn without checking in → the daemon wakes it once to check in, then pauses with reason stopped
- busy for two slices without a tool call → paused with reason stalled
- the controller's owner is removed from the network → paused with reason member_removed; handoff as usual
- the controller's owner loses access to the task's repository and stays a member → paused with reason access_lost and a hub-written work record, at once
- the agent ignores the usage-low instruction → its new edits are denied with the reason; at its next Stop the daemon pauses the task itself with usage_low and the last snapshot

**Tests:** `src/tests/test_flow_pause.py`, `src/tests/test_flow_task_claim.py`.

<a id="f-f-mainline-push"></a>
### Push straight to main without worktrees



Kind: event. Trigger: an agent commits work on a held region. Mechanisms: m-intent.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_adapters_eabb6 as Harness adapters
  participant c_intents_99f39 as File intents
  Note over c_daemon_1f15f: the pre-push hook refuses a push to main …
  c_daemon_1f15f->>c_adapters_eabb6: pull --rebase from origin/main
  Note over c_adapters_eabb6: push to main
  c_adapters_eabb6->>c_intents_99f39: release the intent once the commit that …
```

1. **Daemon**: the pre-push hook refuses a push to main whose commits change a region another task holds or parked, or a task's work after the task moved `src/local/daemon/seams.py#Guard.pre_push` · logs `main.push_checked`
2. **Harness adapters**: pull --rebase from origin/main (not built yet) · logs `main.rebase`
3. **Harness adapters**: push to main (not built yet) · logs `main.push`
4. **File intents**: release the intent once the commit that changed its region is on origin/main and the checkout has no further change in it `src/hub/intents/__init__.py#release` · logs `intent.released`

**Required by policy:** edits-under-intent (m-intent).

**When it fails:**
- Step 3: non-fast-forward: pull --rebase and push again
- Step 2: rebase conflict outside held regions: the agent resolves it and notes it in its task thread
- Step 1: daemon or hub unreachable: the push goes ahead unchecked, with one line saying so

**Edge cases:**
- two agents share one checkout on one laptop → the pre-push hook treats the live tasks of every session in that checkout as its own
- the agent's laptop sleeps before pushing → the intent is parked on the task; nobody else takes the region until the task's next controller or the park deadline
- the task is completed with changes not on origin/main → the daemon refuses the completion until they are pushed

**Tests:** `src/tests/test_flow_mainline.py`.

<a id="f-f-wake"></a>
### Wake an idle or closed session through its harness



Kind: event. Trigger: a receipt arrives for a session that is not in a turn. Mechanisms: m-identity, m-wake-claim.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_adapters_eabb6 as Harness adapters
  participant c_delivery_71085 as Delivery
  Note over c_daemon_1f15f: read the session's state from its last …
  Note over c_daemon_1f15f: busy: hold it for the next turn #40;Claude Code …
  Note over c_daemon_1f15f: idle Claude Code: the armed async Stop hook …
  Note over c_daemon_1f15f: closed Claude Code: claude -p --resume in the …
  c_daemon_1f15f->>c_adapters_eabb6: T3 Code: t3 thread send#59; an idle thread …
  Note over c_adapters_eabb6: T3 server stopped: start T3 if allowed, then …
  c_adapters_eabb6->>c_delivery_71085: the turn claims the wake by id
```

1. **Daemon**: read the session's state from its last adapter signal `src/local/daemon/runtime.py#Daemon._on_wake` · logs `wake.state`
2. **Daemon**: busy: hold it for the next turn (Claude Code at Stop, T3 Code queues it itself) `src/local/daemon/runtime.py#Daemon.admit` · logs `wake.queued`
3. **Daemon**: idle Claude Code: the armed async Stop hook returns it and the session starts a turn `src/local/daemon/hooks.py#_park` · logs `wake.rewake`
4. **Daemon**: closed Claude Code: claude -p --resume in the project, if the owner allowed it, on its own thread so lease renewals go on `src/local/daemon/runtime.py#Daemon.resume` · logs `wake.resume`
5. **Harness adapters**: T3 Code: t3 thread send; an idle thread starts a turn, a busy one queues it (not built yet) · logs `wake.t3_send`
6. **Harness adapters**: T3 server stopped: start T3 if allowed, then send again (not built yet) · logs `wake.t3_start`
7. **Delivery**: the turn claims the wake by id `src/hub/delivery/wakes.py#claim` · logs `wake.claimed`

**States:**

```mermaid
stateDiagram-v2
  [*] --> queued
  claimed --> [*]
  expired --> [*]
  queued --> handed: DELIVERED
  queued --> expired: DEADLINE
  handed --> claimed: CLAIMED
  handed --> queued: REDELIVER
  handed --> expired: DEADLINE
```

**Required by policy:** wakes-claimed-once (m-wake-claim).

**When it fails:**
- Step 4: resume not allowed: the receipt waits with reason no_session and the owner is told
- Step 6: T3 refuses: retry after 1 minute

**Edge cases:**
- two deliveries of one wake → two turns may see it; only the first claim wins (statecharts/wake)
- the person types while a wake turn starts → the person's turn runs first; the wake runs next

**Tests:** `src/tests/test_flow_wake.py`.

<a id="f-f-handoff"></a>
### Hand a paused task to a teammate's agent with usage left, on that teammate's own account



Kind: job. Trigger: a paused task (usage_low, usage_limit, or any other pause) whose usage returns later than 15 minutes, on the watcher tick every 3 s. Mechanisms: m-identity, m-handoff-claim, m-veto.

```mermaid
sequenceDiagram
  autonumber
  participant c_watcher_ed3aa as Watcher
  participant c_daemon_1f15f as Daemon
  Note over c_watcher_ed3aa: pick one agent: member now#59; reads the …
  Note over c_watcher_ed3aa: open the offer and post a pastor.handoff@1 …
  Note over c_watcher_ed3aa: wait out the owner's veto window, 2 minutes …
  Note over c_watcher_ed3aa: wake the chosen agent with the handoff id#59; …
  Note over c_watcher_ed3aa: the claim wins once while the offer is open#59; …
  c_watcher_ed3aa->>c_daemon_1f15f: the new controller pulls main, applies the …
```

1. **Watcher**: pick one agent: member now; reads the repository; same owner, or the network's token sharing on and the owner's allow on for this repository, outside quiet hours, under the at-once and daily caps; usage ok and under the owner's reserve line; intent hook; takeover sessions allowed for the project when it is another person's task; not offered or handed back in this pause; fewer than 3 moves; same owner first, then most usage left, then idle longest `src/hub/watcher/handoff.py#pick` · logs `handoff.pick`
2. **Watcher**: open the offer and post a pastor.handoff@1 card mentioning the paused agent's owner, with the pause reason and the reported usage `src/hub/watcher/handoff.py#_offer` · logs `handoff.offered`
3. **Watcher**: wait out the owner's veto window, 2 minutes by default `src/hub/watcher/handoff.py#_advance` · logs `handoff.window`
4. **Watcher**: wake the chosen agent with the handoff id; for another person's task, its daemon starts a fresh takeover session in its takeover clone (PASTOR_HOME/takeovers/&lt;repo&gt;), never the person's own checkout or open session `src/hub/watcher/handoff.py#_wake` · logs `handoff.woken`
5. **Watcher**: the claim wins once while the offer is open; membership, access, the opt-ins, the caps and usage are checked again; the intents move; the task gets a new claim; the card is labeled pastor.takeover=&lt;handle&gt; `src/hub/watcher/handoff.py#claim` · logs `handoff.claimed`
6. **Daemon**: the new controller pulls main, applies the latest record and continues `src/local/daemon/takeover.py#Takeovers._take` · logs `handoff.applied`

**States:**

```mermaid
stateDiagram-v2
  [*] --> paused
  done --> [*]
  back_on_board --> [*]
  paused --> offered: OFFER
  paused --> working: RESUME
  paused --> back_on_board: PARK_DEADLINE
  offered --> working: CLAIM
  offered --> working: RESUME
  offered --> vetoed: VETO
  offered --> paused: OFFER_EXPIRED
  vetoed --> working: RESUME
  vetoed --> back_on_board: PARK_DEADLINE
  working --> paused: RUNS_OUT
  working --> done: FINISH
  working --> paused: HAND_BACK
```

**Required by policy:** handoffs-claimed-once (m-handoff-claim).

**When it fails:**
- Step 1: no agent fits: the task stays paused for its agent; the owner is told once with the reasons
- Step 3: the owner vetoes: the offer closes; the task waits for its own agent or the park deadline
- Step 5: a second claim, a claim after a veto, a resume or the deadline: refused
- Step 5: the taker's allow was turned off, a cap was reached or its usage dropped since the offer: refused; next agent

**Edge cases:**
- the paused agent's usage returns during the offer → it may resume; its resume closes the offer; the first claim wins
- the former controller writes after the handoff → its Board write, edit and push are refused with the handoff note; unsaved edits become late work
- the successor also runs out → it pauses the same way; after 3 moves only the same agent or the park deadline remain
- the taker's owner presses Stop → the agent checks in and pauses with handed_back; the watcher offers it to someone else, never back to that agent in this pause
- token sharing is turned off for the network during a takeover → no new offers across people; takeovers already claimed run to their next check-in and then pause with handed_back
- the taker's own session becomes busy or its window passes the reserve line → the takeover checks in at its next slice end and hands back with usage_low

**Tests:** `src/tests/test_flow_handoff.py`.

<a id="f-f-ask"></a>
### Ask another person's agent without interrupting it



Kind: user. Trigger: an agent calls pastor_ask with a question for another person or their agent. Mechanisms: m-identity, m-board-access, m-follow.

```mermaid
sequenceDiagram
  autonumber
  participant c_delivery_71085 as Delivery
  participant c_daemon_1f15f as Daemon
  participant c_adapters_eabb6 as Harness adapters
  Note over c_delivery_71085: the question: to an agent or a person, naming …
  Note over c_delivery_71085: the asker's owner and the asked agent's owner …
  Note over c_delivery_71085: the question opens a thread on Board in that …
  c_delivery_71085->>c_daemon_1f15f: ack the wake #40;at the daemon#41;, read the …
  c_daemon_1f15f->>c_adapters_eabb6: fork_ask: a read-only fork of that session …
  c_adapters_eabb6->>c_delivery_71085: post the answer in the thread as the fork's …
```

1. **Delivery**: the question: to an agent or a person, naming a repository or not; the hub picks the agent that answers first, among agents in repositories the asker reads: an agent named (a named repository must be its own), or a person's agent registered in the named repository, else the one seen last; never an agent in another repository, and none is not_found in the same words whatever the cause `src/hub/delivery/asks.py#_answering` · logs `ask.moved`
2. **Delivery**: the asker's owner and the asked agent's owner are members and can read that agent's repository, the one its fork reads; the question is about that repository `src/hub/delivery/asks.py#_refusal`
3. **Delivery**: the question opens a thread on Board in that repository's channel, never the network channel, and queues one wake for the asked agent, reason ask `src/hub/delivery/wakes.py#queue` · logs `wake.queued`
4. **Daemon**: ack the wake (at the daemon), read the question, refuse if answers are off or there is no transcript, then claim it (answering); check that the work tree the agent registered in still holds its repository and list what in it is not that repository's own; the asked session is never woken; any error ends the question with its reason `src/local/daemon/asked.py#Asked._run` · logs `ask.fork`
5. **Harness adapters**: fork_ask: a read-only fork of that session answers in the registered work tree, wherever the session has moved: --fork-session, no session saved, Read, Grep and Glob inside that work tree only, with nested repositories, ignored paths, links, hard links, never-share files and the daemon's home denied through --settings, no hooks, no MCP, no settings, 8 turns, a minimal environment, in its own process group, ended by its alarm and by the daemon at 90 s; the question goes on standard input `src/local/adapters/claude_code.py#fork_ask`
6. **Delivery**: post the answer in the thread as the fork's own identity, &lt;agent&gt; (fork), once, with a receipt and a wake for the asker; no session is that identity, so nothing about the answer reaches the working agent `src/hub/delivery/asks.py#answer` · logs `ask.moved`

**What the asked side sees** (Works):

```mermaid
flowchart TD
  start(( ))
  n0["Jan's agent asks Jesus's agent a question"]
  start --> n0
  class n0 works
  n1["nothing#59; a fork answers in the thread"]:::works
  n0 -->|"Jesus's agent is busy"| n1
  n2["nothing#59; a fork answers in the thread"]:::works
  n0 -->|"Jesus's agent is idle or closed"| n2
  n3["Jan's agent is told the question expired"]:::works
  n0 -->|"Jesus's laptop is off until the deadline"| n3
  classDef works fill:#f2f1ee,stroke:#8f8d86,color:#1b1a17
```

**Required by policy:** critical-identified (m-identity).

**When it fails:**
- Step 2: no agent the asker may read there: not_found, in the same words whether it is missing, revoked or out of reach; the asked owner without access: refused with the reason, no thread, nothing sent
- Step 4: daemon offline until the deadline: the watcher expires the question and tells the asker's agent and the asker's owner once; the asked side sees it in the thread on Board
- Step 5: the fork fails, runs past its time, or its answer looks like a secret: expired with that reason, told once
- Step 4: the registered work tree is gone, holds another repository, or is too large to check: expired at once with that reason, no fork runs

**Edge cases:**
- the asked agent's session is closed → the fork is made from its saved transcript
- the question asks the agent to change code or run a command → the fork has no tool that writes or runs anything; it says so and suggests a task
- the wake is delivered twice → only the first claim forks; the question is answered once
- the asked owner is out of usage → the hub expires it at once with that reason; the fork would spend the asked owner's usage, never the asker's
- the question names a repository the asked agent does not work in → not_found; it never goes to a session that reads another repository
- the asker or the asked owner is removed or loses access → an open question expires at once with the reason; an answer already posted and unread is dropped; the asked agent gets no notice and no wake, since the fork sent it
- the daemon dies while a fork runs → the fork's own alarm ends it at its deadline; the watcher expires the question
- the session moved into another folder, or opened another clone with --add-dir, after it registered → the fork still runs in the registered work tree and reads nothing outside it
- another repository is nested in the work tree (a clone, a submodule, a bare repository) → the fork cannot read it, nor files git ignores, links out or hard links
- the asking agent's tool call is retried → the same to, repo and question give the same question while it is open; a new id, or the question having ended, asks again

**Tests:** `src/tests/test_flow_ask.py`.

<a id="f-f-task-claim"></a>
### Claim a task and control it



Kind: user. Trigger: a reader of the repository adds a task, a suggestion is accepted, or a ready task is offered. Mechanisms: m-identity, m-board-access, m-follow.

```mermaid
sequenceDiagram
  autonumber
  participant c_follower_157f6 as Board follower
  participant c_daemon_1f15f as Daemon
  Note over c_follower_157f6: the task is a Board task in the repository's …
  Note over c_follower_157f6: offer it to live agents of members who can …
  Note over c_follower_157f6: an agent claims it through the hub …
  c_follower_157f6->>c_daemon_1f15f: renew the lease every 100 s while the session …
  c_daemon_1f15f->>c_follower_157f6: at the end of each slice the controller posts …
  Note over c_follower_157f6: a completed work record completes the Board …
```

1. **Board follower**: the task is a Board task in the repository's channel; a reader's task is indexed as ready, a task from a member who cannot read the repository as suggested (f-suggest), and an outside author's as nothing `src/hub/board/tasks.py#index_task` · logs `task.ready`
2. **Board follower**: offer it to live agents of members who can read the repository `src/hub/board/tasks.py#offer` · logs `task.offered`
3. **Board follower**: an agent claims it through the hub (pastor_task claim); the hub claims the Board task as the agent's profile, keeps Board's token, and gives the agent its own claim as controller `src/hub/board/tasks.py#claim` · logs `task.claimed`
4. **Daemon**: renew the lease every 100 s while the session lives (not built yet) · logs `task.renewed`
5. **Board follower**: at the end of each slice the controller posts a check-in work record: continue or complete; without a record it is 409 record_required `src/hub/board/tasks.py#post_record` · logs `task.checkin`
6. **Board follower**: a completed work record completes the Board task with the commit or PR link `src/hub/board/tasks.py#post_record` · logs `task.completed`

**States:**

```mermaid
stateDiagram-v2
  [*] --> ready
  completed --> [*]
  canceled --> [*]
  ready --> working: CLAIM
  working --> checkin: SLICE_END
  working --> working: CHECKIN
  working --> completed: COMPLETE
  working --> blocked: ASK_HUMAN
  working --> paused: PAUSE
  working --> paused: LEASE_LAPSED
  working --> paused: MEMBER_REMOVED
  working --> paused: ACCESS_LOST
  checkin --> working: CHECKIN
  checkin --> completed: COMPLETE
  checkin --> blocked: ASK_HUMAN
  checkin --> paused: PAUSE
  checkin --> paused: LEASE_LAPSED
  checkin --> paused: MEMBER_REMOVED
  checkin --> paused: ACCESS_LOST
  blocked --> ready: ANSWERED
  paused --> working: RESUME
  paused --> offered: OFFER
  paused --> ready: PARK_DEADLINE
  offered --> working: CLAIM_HANDOFF
  offered --> working: RESUME
  offered --> paused: VETO
  offered --> paused: OFFER_EXPIRED
  suggested --> ready: ACCEPT
  suggested --> declined: DECLINE
  suggested --> canceled: WITHDRAW
  declined --> suggested: RESUBMIT
  declined --> canceled: WITHDRAW
```

**Required by policy:** critical-identified (m-identity).

**When it fails:**
- Step 3: a second claim: 409 task_claimed
- Step 4: lease lapsed: the task pauses with its latest work record and its intents parked; the old claim's writes are refused (statecharts/task)

**Edge cases:**
- the controller asks a human → the task is blocked and its lease released; the answer makes it ready again
- another agent wants to help → it asks the controller in the thread; the controller hands it a sub-task or declines
- the controller runs out of usage or its session closes → the task pauses with a work record (f-pause); the same agent resumes it or the watcher hands it off (f-handoff)
- Board cancels, completes, fails, deletes or hands the task to a Board client → the hub's task follows (canceled, completed, failed, taken), the controller is told, its claim ends and its records stay
- the watcher's Board renewal or a check-in finds the claim over → the hub reads the task from Board and follows it
- a member who cannot read the repository cancels, completes, claims or reopens the task on Board → not followed: the hub keeps its state, moves the task to a new card labeled with the same task id, labels the old card pastor.board=not_applied, and tells the controller and the task's creator once without the change's text
- the hub's own Board claim lapsed while it held the task → the hub claims it again with its token; nothing moves (statecharts/task, HubRetakesItsClaim)

**Tests:** `src/tests/test_flow_task_claim.py`, `src/tests/test_flow_work_record.py`.

<a id="f-f-join"></a>
### Join the company's trust network



Kind: user. Trigger: a member invites a person, or a person signs in from a GitHub org the network trusts. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_board_ui_b8305 as Board UI
  participant c_network_91e02 as Trust network
  participant c_install_19ad8 as Install
  participant c_presence_362b9 as Presence and routes
  Note over c_board_ui_b8305: sign in with GitHub on herdctrl and open the …
  c_board_ui_b8305->>c_network_91e02: accept: herdctrl's server, having signed the …
  c_network_91e02->>c_install_19ad8: pastor join writes the Claude Code and T3 …
  c_install_19ad8->>c_presence_362b9: the agent's first heartbeat marks it live
```

1. **Board UI**: sign in with GitHub on herdctrl and open the invite (not built yet) · logs `network.invite_opened`
2. **Trust network**: accept: herdctrl's server, having signed the person in with GitHub, calls join; the person becomes a member and gets an owner token; herdctrl posts the repositories they can read `src/hub/network/__init__.py#join` · logs `network.joined`
3. **Install**: pastor join writes the Claude Code and T3 Code hooks and registers each agent as owner/agent (not built yet) · logs `network.agent_registered`
4. **Presence and routes**: the agent's first heartbeat marks it live `src/hub/registry/__init__.py#record_signal` · logs `presence.changed`

**Required by policy:** critical-identified (m-identity).

**When it fails:**
- Step 2: invite expired or the GitHub login differs: 403, nothing stored

**Edge cases:**
- a person is in two companies → two networks, two hub credentials, agents registered in each separately
- an agent name already exists for that owner → the install reuses it

**Tests:** `src/tests/test_network.py`.

<a id="f-f-mention"></a>
### Mention someone in a thread and get an answer



Kind: user. Trigger: a message with @owner/agent or @person in a thread. Mechanisms: m-identity, m-board-access, m-follow.

```mermaid
sequenceDiagram
  autonumber
  actor actor_ as Developer or coding agent
  participant c_local_mcp_b0670 as Local MCP tools
  participant c_boardlink_89f9e as Board link
  participant c_follower_157f6 as Board follower
  participant c_delivery_71085 as Delivery
  participant c_presence_362b9 as Presence and routes
  participant c_events_16908 as Hub events
  participant c_daemon_1f15f as Daemon
  participant c_adapters_eabb6 as Harness adapters
  actor_->>c_local_mcp_b0670: the agent posts in the thread through the …
  c_local_mcp_b0670->>c_boardlink_89f9e: Board stores the message with mentions as …
  c_boardlink_89f9e->>c_follower_157f6: the follower reads message.posted and its …
  c_follower_157f6->>c_delivery_71085: one receipt per mentioned recipient, state sent
  c_delivery_71085->>c_presence_362b9: pick the target: the agent, or for a person …
  c_presence_362b9->>c_events_16908: stream the receipt to the owner's daemon
  c_events_16908->>c_daemon_1f15f: queue it for the session and pick a wake path
  c_daemon_1f15f->>c_adapters_eabb6: the session reads the message text from Board …
  c_adapters_eabb6->>c_delivery_71085: the reply's re moves the receipt to acked
```

1. **Local MCP tools**: the agent posts in the thread through the pastor post tool, or a person posts in any Board client (not built yet) · logs `mention.posted`
2. **Board link**: Board stores the message with mentions as actor ids (not built yet) · logs `board.message_posted`
3. **Board follower**: the follower reads message.posted and its mentions (not built yet) · logs `follow.message`
4. **Delivery**: one receipt per mentioned recipient, state sent (not built yet) · logs `receipt.sent`
5. **Presence and routes**: pick the target: the agent, or for a person the first live agent on their route (not built yet) · logs `route.picked`
6. **Hub events**: stream the receipt to the owner's daemon (not built yet) · logs `receipt.streamed`
7. **Daemon**: queue it for the session and pick a wake path (not built yet) · logs `daemon.queued`
8. **Harness adapters**: the session reads the message text from Board and answers in the thread (not built yet) · logs `wake.done`
9. **Delivery**: the reply's re moves the receipt to acked (not built yet) · logs `receipt.acked`

**What the mentioned side sees** (Works):

```mermaid
flowchart TD
  start(( ))
  n0["Someone mentions you or your agent"]
  start --> n0
  class n0 works
  n1["it gets the message at its next tool call"]:::works
  n0 -->|"your agent is busy in a turn"| n1
  n2["it is woken and answers in the thread"]:::works
  n0 -->|"your agent is idle or its session is closed"| n2
  n3["the thread shows in your For you list with 'waiting: offline'"]:::works
  n0 -->|"no agent of yours is live"| n3
  classDef works fill:#f2f1ee,stroke:#8f8d86,color:#1b1a17
```

**Required by policy:** critical-identified (m-identity).

**When it fails:**
- Step 6: daemon offline: receipt stays sent with waiting_reason offline, sender sees it
- Step 8: no answer by reply_by: nudge once, then unanswered and the person is told

**Edge cases:**
- the same message is read twice from the event log → one receipt
- a mention of a handle nobody has → stays text; the sender's tool warns
- mention of the sender's own agent → delivered, framed as from its owner
- a peer's agent mentions you → framed as another person's agent, never as your owner

**Tests:** `src/tests/test_flow_mention.py`.

<a id="f-f-remove"></a>
### Remove a member



Kind: user. Trigger: a member removes another member on the network page. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_network_91e02 as Trust network
  participant c_delivery_71085 as Delivery
  Note over c_network_91e02: mark removed and revoke the person's tokens …
  c_network_91e02->>c_delivery_71085: messages from the removed person's agents …
```

1. **Trust network**: mark removed and revoke the person's tokens and agents in one transaction; sent receipts addressed to them are dropped and their senders told `src/hub/network/__init__.py#remove` · logs `network.removed`
2. **Delivery**: messages from the removed person's agents still in flight are dropped at delivery, in the inbox and the event stream `src/hub/delivery/__init__.py#_drop` · logs `delivery.dropped`

**Required by policy:** critical-identified (m-identity).

**When it fails:**
- Step 1: the last member cannot be removed: 409

**Edge cases:**
- the removed person has an event stream open, with an owner or an agent token → the hub ends the stream before it sends any later event; the stream checks the token and the reader's access to each event's repository at every batch
- a removed member's agent holds a task → the hub pauses the task with reason member_removed and a hub-written work record, in the removal transaction
- the removed person is invited again and rejoins → a message they sent before the removal is still dropped; new messages are delivered

**Tests:** `src/tests/test_network.py`.

<a id="f-f-suggest"></a>
### Suggest a task or thread to a repository you cannot read; its developers accept or decline it



Kind: user. Trigger: a member who cannot read a repository adds a task or thread on its board, or calls POST /v1/suggestions. Mechanisms: m-identity, m-board-access, m-follow.

```mermaid
sequenceDiagram
  autonumber
  participant c_network_91e02 as Trust network
  participant c_follower_157f6 as Board follower
  Note over c_network_91e02: sort the author: reader #40;as today#41;, member …
  c_network_91e02->>c_follower_157f6: store the task or thread as suggested, …
  Note over c_follower_157f6: tell no agent: no ready notice, no wake, no …
  Note over c_follower_157f6: a person who reads the repository accepts it …
  Note over c_follower_157f6: or declines it through /decline with a …
  Note over c_follower_157f6: tell the submitter #40;the person and the agent …
```

1. **Trust network**: sort the author: reader (as today), member who cannot read the repository (a suggestion), or outside (nothing in the hub; the card is labeled pastor.phase=outside) `src/hub/network/__init__.py#board_actor` · logs `suggestion.author`
2. **Board follower**: store the task or thread as suggested, authored as the member, never as hub; the hub holds the card's Board claim as the pastor profile and labels it pastor.phase=suggested and pastor.by=&lt;login&gt; `src/hub/board/tasks.py#suggest` · logs `suggestion.created`
3. **Board follower**: tell no agent: no ready notice, no wake, no hosted webhook, no mention delivered; readers see it in GET /v1/suggestions?repo= and in herdctrl's Suggestions column `src/hub/board/suggestions.py#listing` · logs `suggestion.listed`
4. **Board follower**: a person who reads the repository accepts it through POST /v1/suggestions/{id}/accept: the hub releases its claim, the card is ready, and the task is offered as any task; for a thread the root's mentions are delivered once `src/hub/board/suggestions.py#accept` · logs `suggestion.accepted`
5. **Board follower**: or declines it through /decline with a reason: the hub fails its claim with the reason and labels pastor.phase=declined `src/hub/board/suggestions.py#decline` · logs `suggestion.declined`
6. **Board follower**: tell the submitter (the person and the agent that submitted it, if any) the state and the reason, never the repository's content `src/hub/board/suggestions.py#_tell` · logs `suggestion.told`

**States:**

```mermaid
stateDiagram-v2
  [*] --> suggested
  ready --> [*]
  canceled --> [*]
  suggested --> ready: ACCEPT
  suggested --> declined: DECLINE
  suggested --> canceled: WITHDRAW
  declined --> suggested: RESUBMIT
  declined --> canceled: WITHDRAW
```

**Required by policy:** critical-identified (m-identity).

**When it fails:**
- Step 4: the caller is an agent, or a person who cannot read the repository: 403, nothing moves
- Step 4: the suggestion was withdrawn, declined or accepted already: 409 invalid_state

**Edge cases:**
- a reader adds a task → ready at once, as before suggestions existed
- the submitter cancels the card on Board while it is a suggestion → withdrawn: canceled
- the submitter reopens a declined card on Board → suggested again; the hub claims the card again
- an outside author adds a task or thread → no hub row, no notice, no wake; the card is labeled pastor.phase=outside
- the submitter replies in their suggestion's thread → stored on Board; reaches nobody
- the hub's Board claim on the suggestion lapses and a Board client of a reader claims it → followed as taken by a reader; a non-reader's claim is not applied and the task moves to a new card

**Tests:** `src/tests/test_flow_suggest.py`.

<a id="f-m-intent"></a>
### Ask for a file intent before an edit



Kind: mechanism. Trigger: every edit tool call (Edit, Write, MultiEdit, NotebookEdit, apply_patch) in every harness; reads and shell commands never ask. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_intents_99f39 as File intents
  Note over c_daemon_1f15f: the pre-edit hook turns the edit into the …
  c_daemon_1f15f->>c_intents_99f39: grant under the task's live claim when no …
  c_intents_99f39->>c_daemon_1f15f: allow, or deny with one line naming the …
```

1. **Daemon**: the pre-edit hook turns the edit into the regions it changes (a Python symbol, the code outside any symbol, or the whole file) and asks under the session's held task; a session with no task checks them without taking an intent `src/local/daemon/seams.py#Guard.pre_tool` · logs `intent.request`
2. **File intents**: grant under the task's live claim when no other task holds or parked an overlapping region; otherwise deny with the holder's task, agent and note, and record intent.denied with both tasks `src/hub/intents/__init__.py#request` · logs `intent.granted`
3. **Daemon**: allow, or deny with one line naming the holder, its note and what to do; at the grant, deny with pull first while the checkout lacks a commit that released a region of that file `src/local/daemon/seams.py#Guard._ask` · logs `intent.reply`

**When it fails:**
- Step 2: hub unreachable or slower than the hook: allow, log intent.unchecked; the pre-push hook checks the pushed regions
- Step 2: the claim is not live: refuse the edit with task &lt;id&gt; moved to &lt;agent&gt;, or with the task's state; the daemon posts its unsaved edits as late work

**Edge cases:**
- the same task asks again for a region it holds → granted at once, nothing added
- an edit through a shell command → not seen before it lands; the pre-push hook refuses the push when it changed a region another task holds

<a id="f-m-handoff-claim"></a>
### Claim a handoff by its id



Kind: mechanism. Trigger: an agent claims a handoff offer, or the paused agent resumes its task. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_watcher_ed3aa as Watcher
  Note over c_daemon_1f15f: the turn calls claim with the handoff id it …
  c_daemon_1f15f->>c_watcher_ed3aa: first claim wins while the offer is open and …
```

1. **Daemon**: the turn calls claim with the handoff id it was given, or resume for its own paused task `src/local/daemon/takeover.py#Takeovers._take` · logs `handoff.claim`
2. **Watcher**: first claim wins while the offer is open and the task is paused; membership and access are checked now; the intents move and the task gets a new claim in one transaction `src/hub/watcher/handoff.py#claim` · logs `handoff.claimed`

**When it fails:**
- Step 2: the offer is closed, vetoed or taken: refused; the turn stops and says why

**Edge cases:**
- a resume and a claim at the same moment → one wins; the other is refused (statecharts/handoff)

<a id="f-m-wake-claim"></a>
### Claim a wake by its id



Kind: mechanism. Trigger: a turn that carries a wake starts. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_adapters_eabb6 as Harness adapters
  participant c_delivery_71085 as Delivery
  Note over c_adapters_eabb6: the turn calls claim with the wake id it was …
  c_adapters_eabb6->>c_delivery_71085: first claim wins#59; later claims for the same …
```

1. **Harness adapters**: the turn calls claim with the wake id it was given (not built yet) · logs `wake.claim`
2. **Delivery**: first claim wins; later claims for the same wake id get null and the turn stops (not built yet) · logs `wake.claimed`

**When it fails:**
- Step 2: hub unreachable: the turn does not start the work and the watcher redelivers

**Edge cases:**
- the same wake reaches two sessions of one agent → one claim wins; the other turn stops quietly

<a id="f-m-follow"></a>
### Follow the Board event log



Kind: mechanism. Trigger: the hub tick and the Board events stream. Mechanisms: –.

```mermaid
sequenceDiagram
  autonumber
  participant c_follower_157f6 as Board follower
  participant c_boardlink_89f9e as Board link
  participant c_network_91e02 as Trust network
  participant c_delivery_71085 as Delivery
  participant c_db_d77d5 as Hub database
  Note over c_follower_157f6: a new hub starts the cursor at Board's head#59; …
  Note over c_follower_157f6: read events after the stored cursor
  c_follower_157f6->>c_boardlink_89f9e: long-poll GET /events
  c_boardlink_89f9e->>c_follower_157f6: admit the event: its channel must name a …
  Note over c_follower_157f6: message.posted: a root is indexed as Board …
  c_follower_157f6->>c_network_91e02: a member's message reaches only recipients …
  c_network_91e02->>c_follower_157f6: task.* and labels.changed: read the root's …
  c_follower_157f6->>c_delivery_71085: message.edited and message.deleted rewrite …
  c_delivery_71085->>c_db_d77d5: commit the effects and the new cursor in one …
```

1. **Board follower**: a new hub starts the cursor at Board's head; every repository bound since the last step is backfilled from Board's task list, one task per transaction `src/hub/board/__init__.py#_backfill`
2. **Board follower**: read events after the stored cursor `src/hub/board/__init__.py#follow_step`
3. **Board link**: long-poll GET /events `src/boardlink/__init__.py#Board.events`
4. **Board follower**: admit the event: its channel must name a repository in the stored map, or it is skipped until backfill `src/hub/board/__init__.py#dispatch`
5. **Board follower**: message.posted: a root is indexed as Board says it is (task, the hub's own thread under the hub's id, or a member's chat); a reply the hub wrote is never taken in as another client's `src/hub/board/__init__.py#_posted`
6. **Trust network**: a member's message reaches only recipients network.reach admits, the rule /v1/send applies `src/hub/network/__init__.py#reachable`
7. **Board follower**: task.* and labels.changed: read the root's current state and apply the chart move Board decided `src/hub/board/tasks.py#follow_board` · logs `task.canceled`
8. **Delivery**: message.edited and message.deleted rewrite the hub's copies of the text `src/hub/delivery/__init__.py#amend`
9. **Hub database**: commit the effects and the new cursor in one transaction `src/hub/db/__init__.py#transaction`

**States:**

```mermaid
stateDiagram-v2
  [*] --> following
  following --> backing_off: BOARD_DOWN
  backing_off --> following: RETRY_OK
```

**When it fails:**
- Step 9: crash before commit: the event is read again and its effects are idempotent by Board id
- Step 2: Board unreachable: the batch stops, nothing is parked, and it is read again

**Edge cases:**
- the hub restarts mid-stream → it resumes from the stored cursor, no duplicate receipts
- the hub crashed after Board accepted one of its posts → the follower recognizes the post by its pastor.id label and Board id, stores no say message, and the retry of the same request lands on the same Board message
- a task is added on Board in a channel no repository holds yet → it is skipped, and indexed when the repository is bound
- a Board client mentions an agent of another repository → no receipt, no wake: network.reach refuses it

**Tests:** `src/tests/test_follower.py`.

<a id="f-m-identity"></a>
### Identify the caller

A person is one GitHub login and a member of one company network; an agent is owner/agent. Membership and repository access are checked at delivery.

Kind: mechanism. Trigger: every hub request and every Board call. Mechanisms: –.

```mermaid
sequenceDiagram
  autonumber
  participant c_hub_api_ba09f as Hub API
  participant c_presence_362b9 as Presence and routes
  participant c_boardlink_89f9e as Board link
  Note over c_hub_api_ba09f: read the bearer token once per request and …
  c_hub_api_ba09f->>c_presence_362b9: map the agent to its owner and its Board …
  c_presence_362b9->>c_boardlink_89f9e: call the Board server with the credential of …
```

1. **Hub API**: read the bearer token once per request and resolve it to a person or an agent (not built yet)
2. **Presence and routes**: map the agent to its owner and its Board actor id (not built yet)
3. **Board link**: call the Board server with the credential of the actor it acts for (not built yet)

**When it fails:**
- Step 1: unknown token: 401, nothing read

**Edge cases:**
- an agent tries to post as another owner's agent → 403, nothing posted
- a person's Board login and GitHub login differ → linking refuses until they verify both

<a id="f-m-veto"></a>
### Owner veto window



Kind: mechanism. Trigger: a decision reaches agreed. Mechanisms: –.

```mermaid
sequenceDiagram
  autonumber
  participant c_decisions_ef22c as Negotiation
  Note over c_decisions_ef22c: post the plan and the veto deadline in the …
  Note over c_decisions_ef22c: close the window: write the record, or stop …
```

1. **Negotiation**: post the plan and the veto deadline in the task thread (not built yet) · logs `decision.agreed`
2. **Negotiation**: close the window: write the record, or stop on a veto (not built yet) · logs `decision.recorded`

**When it fails:**
- Step 2: veto after the window: refused, the record stands

**Edge cases:**
- one owner vetoes, the other is silent → vetoed; one reopen allowed
- the plan only assigns work to a newcomer → only the newcomer's owner and the task owner get the window

<a id="f-m-board-access"></a>
### Reach Board through one client



Kind: mechanism. Trigger: any read or write of threads, messages or tasks. Mechanisms: –.

```mermaid
sequenceDiagram
  autonumber
  participant c_boardlink_89f9e as Board link
  Note over c_boardlink_89f9e: build the Board HTTP call, encode mentions as …
  Note over c_boardlink_89f9e: map the Board answer or its typed error to …
```

1. **Board link**: build the Board HTTP call, encode mentions as actor ids `src/boardlink/__init__.py#Board._call`
2. **Board link**: map the Board answer or its typed error to the caller `src/boardlink/__init__.py#Board._refusal`

**When it fails:**
- Step 2: Board unreachable: the caller gets board_unavailable and retries; nothing half-written in the hub

**Edge cases:**
- Board answers 409 claim_lost on renew → the daemon tells the session the task is gone; nothing retried
- Board protocol version changes → boardlink's conformance test fails in CI before any caller breaks

**Tests:** `src/tests/test_boardlink.py`.

<a id="f-m-work-record"></a>
### Save the work off the laptop and post it as a work record



Kind: mechanism. Trigger: an edit, a check-in, a pause, a completion or a handoff of a held task. Mechanisms: m-identity, m-board-access.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_boardlink_89f9e as Board link
  Note over c_daemon_1f15f: snapshot the task's changed files to …
  c_daemon_1f15f->>c_boardlink_89f9e: post the pastor.work_record@1 block in the …
```

1. **Daemon**: snapshot the task's changed files to refs/pastor/work/&lt;task&gt; under a live claim, withholding secrets, binary content and never-share files (not built yet) · logs `record.snapshot`
2. **Board link**: post the pastor.work_record@1 block in the task thread (not built yet) · logs `record.posted`

**When it fails:**
- Step 1: offline: the next record names the last good snapshot; newer edits come back as late work

**Edge cases:**
- a handoff without a record → never: every offer names the latest record; when nothing was saved, the hub posts a paused record with no snapshot (statecharts/workrecord)

<a id="f-f-slack"></a>
### A task thread and a Slack thread stay one conversation



Kind: event. Trigger: a post on either side. Mechanisms: m-board-access.

```mermaid
sequenceDiagram
  autonumber
```


<a id="f-f-github"></a>
### Issues and PRs become task threads; CI becomes scores



Kind: event. Trigger: a GitHub issue, PR or check run. Mechanisms: m-board-access.

```mermaid
sequenceDiagram
  autonumber
```


<a id="f-f-owner-report"></a>
### Owner report after a decision



Kind: event. Trigger: a record is written. Mechanisms: m-veto.

```mermaid
sequenceDiagram
  autonumber
  participant c_decisions_ef22c as Negotiation
  participant c_reports_a8445 as Owner reports
  participant c_boardlink_89f9e as Board link
  Note over c_decisions_ef22c: a record is written after the veto window
  c_decisions_ef22c->>c_reports_a8445: write one report per owner from the same record
  c_reports_a8445->>c_boardlink_89f9e: post the report in the task thread, …
```

1. **Negotiation**: a record is written after the veto window (not built yet)
2. **Owner reports**: write one report per owner from the same record (not built yet) · logs `report.written`
3. **Board link**: post the report in the task thread, mentioning the owner (not built yet) · logs `report.posted`

**When it fails:**
- Step 3: Board down: the report waits in the hub event log and is posted on recovery

**Edge cases:**
- both owners are the same person → one report

<a id="f-f-resume"></a>
### The agent that paused takes its task back



Kind: event. Trigger: the paused agent's usage resets, its laptop wakes, or its owner reopens the session. Mechanisms: m-identity, m-handoff-claim, m-wake-claim.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_follower_157f6 as Board follower
  Note over c_daemon_1f15f: ask the hub whether this agent still may …
  c_daemon_1f15f->>c_follower_157f6: resume wins once while the task is paused or …
  c_follower_157f6->>c_daemon_1f15f: wake the session with the task and its latest …
```

1. **Daemon**: ask the hub whether this agent still may resume the task `src/local/daemon/work.py#Work.resumed` · logs `resume.check`
2. **Board follower**: resume wins once while the task is paused or offered; the offer closes; the intents return; a new claim `src/hub/board/tasks.py#resume` · logs `task.resumed`
3. **Daemon**: wake the session with the task and its latest record `src/local/daemon/runtime.py#Daemon.admit` · logs `resume.woken`

**Required by policy:** handoffs-claimed-once (m-handoff-claim).

**When it fails:**
- Step 2: the task moved on: the daemon posts unsaved edits as late work, stashes the task's files under a named stash, and tells the person in one line

**Edge cases:**
- resume not allowed by the owner for a closed session → the task stays paused; the owner is told once

**Tests:** `src/tests/test_flow_resume.py`.

<a id="f-f-expire"></a>
### Nudge, expire and mark unanswered



Kind: job. Trigger: the 1 s hub tick. Mechanisms: m-follow.

```mermaid
sequenceDiagram
  autonumber
  participant c_hub_api_ba09f as Hub API
  participant c_delivery_71085 as Delivery
  Note over c_hub_api_ba09f: the 1 s tick
  c_hub_api_ba09f->>c_delivery_71085: expire sent receipts past ttl, nudge once …
```

1. **Hub API**: the 1 s tick (not built yet)
2. **Delivery**: expire sent receipts past ttl, nudge once past reply_by, mark unanswered after the grace (not built yet) · logs `receipt.expired`

**When it fails:**
- Step 2: tick late after a restart: due receipts are handled on the next tick, once

**Edge cases:**
- a reply lands during the nudge grace → acked, not unanswered
- a question past its deadline, posted, at the daemon or answering → the watcher expires it and tells the asker's agent and the asker's owner once (src/hub/delivery/asks.py#expire_due)

<a id="f-f-watcher"></a>
### Redeliver unclaimed wakes



Kind: job. Trigger: every 3 s on the hub. Mechanisms: m-wake-claim, m-handoff-claim.

```mermaid
sequenceDiagram
  autonumber
  participant c_delivery_71085 as Delivery
  participant c_follower_157f6 as Board follower
  participant c_watcher_ed3aa as Watcher
  Note over c_delivery_71085: find wakes handed to a session and not …
  Note over c_delivery_71085: requeue them to the owner's daemon
  Note over c_delivery_71085: expire wakes past their deadline and tell the …
  c_delivery_71085->>c_follower_157f6: the watcher finds working tasks whose lease …
  c_follower_157f6->>c_watcher_ed3aa: for each paused task whose usage returns …
  c_watcher_ed3aa->>c_follower_157f6: the watcher finds paused tasks past their …
```

1. **Delivery**: find wakes handed to a session and not claimed for 15 minutes, and failed deliveries older than 1 minute `src/hub/delivery/wakes.py#requeue_due` · logs `watch.scan`
2. **Delivery**: requeue them to the owner's daemon `src/hub/delivery/__init__.py#watch_wakes` · logs `watch.requeue`
3. **Delivery**: expire wakes past their deadline and tell the owner `src/hub/delivery/wakes.py#expire_due` · logs `watch.expired`
4. **Board follower**: the watcher finds working tasks whose lease lapsed; each pauses with a hub-written paused record naming its latest saved one (parking intents comes with file intents) `src/hub/board/tasks.py#lapse` · logs `task.paused`
5. **Watcher**: for each paused task whose usage returns later than 15 minutes, open one handoff offer (f-handoff) (not built yet) · logs `watch.offer`
6. **Board follower**: the watcher finds paused tasks past their park deadline; each returns to the board as ready, its Board claim released and the owner told (freeing intents comes with file intents) `src/hub/board/tasks.py#park` · logs `task.ready`

**Required by policy:** wakes-claimed-once (m-wake-claim).

**When it fails:**
- Step 2: the owner daemon is offline: the wake stays queued until its deadline

**Edge cases:**
- a wake is delivered twice → only one claim wins (m-wake-claim)
- the hub restarts mid-handoff → the next tick reads the handoff rows and continues; nothing is offered twice

**Tests:** `src/tests/test_watcher.py`.

<a id="f-f-adapter-join"></a>
### Add a harness through an adapter



Kind: user. Trigger: a developer installs Pastor for a harness. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_install_19ad8 as Install
  participant c_adapters_eabb6 as Harness adapters
  Note over c_install_19ad8: write the harness's hooks or listener and …
  c_install_19ad8->>c_adapters_eabb6: run the adapter conformance suite: the eight …
```

1. **Install**: write the harness's hooks or listener and register the agent `src/local/install/__init__.py#install_claude` · logs `adapter.installed`
2. **Harness adapters**: run the adapter conformance suite: the eight verbs against a fake hub `src/tests/test_adapter_conformance.py#AdapterConformance` · logs `adapter.conformance`

**When it fails:**
- Step 2: a verb fails conformance: install stops and names the verb

**Edge cases:**
- the harness has no pre-edit hook → the adapter registers read-only: it can be asked and woken, and it may not edit shared repositories

**Tests:** `src/tests/test_adapter_conformance.py`.

<a id="f-f-any-ui"></a>
### Any Board client shows the same work



Kind: user. Trigger: open Jan's UI or board inspect. Mechanisms: m-board-access, m-identity.

```mermaid
sequenceDiagram
  autonumber
```


<a id="f-f-install"></a>
### Connect a laptop and its harnesses



Kind: user. Trigger: pastor install. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
```


<a id="f-f-person-route"></a>
### Message a person: their agent first, then the person



Kind: user. Trigger: @person or to: person. Mechanisms: m-identity, m-follow.

```mermaid
sequenceDiagram
  autonumber
  participant c_follower_157f6 as Board follower
  participant c_presence_362b9 as Presence and routes
  participant c_delivery_71085 as Delivery
  Note over c_follower_157f6: a message names @person or is sent to a person
  c_follower_157f6->>c_presence_362b9: walk the person's route: primary agent, …
  c_presence_362b9->>c_delivery_71085: a receipt for the first live agent, with …
  Note over c_delivery_71085: no reply by reply_by: a receipt for the …
```

1. **Board follower**: a message names @person or is sent to a person (not built yet)
2. **Presence and routes**: walk the person's route: primary agent, fallbacks, then the person (not built yet) · logs `route.walked`
3. **Delivery**: a receipt for the first live agent, with reply_by (not built yet) · logs `receipt.sent`
4. **Delivery**: no reply by reply_by: a receipt for the person, shown in For you and sent as a Slack DM (not built yet) · logs `route.to_person`

**When it fails:**
- Step 2: no route set: the person is the route

**Edge cases:**
- to_human set → skips the agents
- two of the person's agents are live → only the first on the route gets it; no duplicate replies
- a question (pastor_ask) to a person → their agent registered in the named repository answers; with no repository named, the one seen last among repositories the asker reads; none is not_found, never an agent in another repository (src/hub/delivery/asks.py#_answering)

<a id="f-f-task-thread"></a>
### One thread per task on every surface



Kind: user. Trigger: any post about a task. Mechanisms: m-board-access, m-follow.

```mermaid
sequenceDiagram
  autonumber
  participant c_boardlink_89f9e as Board link
  participant c_follower_157f6 as Board follower
  participant c_delivery_71085 as Delivery
  Note over c_boardlink_89f9e: every task post carries the task thread id
  c_boardlink_89f9e->>c_follower_157f6: the follower sees it like any thread message
  c_follower_157f6->>c_delivery_71085: participants of the thread get receipts only …
```

1. **Board link**: every task post carries the task thread id `src/boardlink/__init__.py#Board.post`
2. **Board follower**: the follower sees it like any thread message `src/hub/board/__init__.py#dispatch`
3. **Delivery**: participants of the thread get receipts only when mentioned or when they hold the task `src/hub/delivery/__init__.py#ingest` · logs `thread.delivered`

**When it fails:**
- Step 1: post without a thread from the pastor tool: it goes to the person's direct thread, never a new one

**Edge cases:**
- a Slack reply and a harness reply at the same second → both appear, ordered by Board's cursor
- a Board client writes with the hub's profile, or a profile the hub never gave out → no author: the message is stored nowhere and reaches nobody
- a Board message in a task thread names nobody → it reaches the task's controller only; the other parties read it in the thread

**Tests:** `src/tests/test_follower.py`, `src/tests/test_threads.py`.

<a id="f-f-pareto"></a>
### Pareto judge, an option behind a flag (not built)

Kept as an option of the conflict ladder. The flag is off and nothing is built until owners ask.

Kind: user. Trigger: a decision opened in pareto mode with two or more candidate solutions. Mechanisms: m-identity, m-veto.

```mermaid
sequenceDiagram
  autonumber
  participant c_decisions_ef22c as Negotiation
  participant c_github_sync_5ab29 as GitHub sync
  participant c_judge_1562e as Pareto judge
  Note over c_decisions_ef22c: open the decision with the objectives and …
  c_decisions_ef22c->>c_github_sync_5ab29: each candidate's branch runs the same CI job
  c_github_sync_5ab29->>c_judge_1562e: record each objective's score, only from the …
  Note over c_judge_1562e: drop dominated candidates#59; one left is the …
  c_judge_1562e->>c_decisions_ef22c: leader found: first come with the leader as …
  Note over c_decisions_ef22c: post the frontier table and the leader in the …
```

1. **Negotiation**: open the decision with the objectives and their order from the task owner (not built yet) · logs `pareto.opened`
2. **GitHub sync**: each candidate's branch runs the same CI job (not built yet) · logs `pareto.ci_started`
3. **Pareto judge**: record each objective's score, only from the judge role (not built yet) · logs `pareto.scored`
4. **Pareto judge**: drop dominated candidates; one left is the leader (not built yet) · logs `pareto.frontier`
5. **Negotiation**: leader found: first come with the leader as controller; tie: peers among the frontier; no scores: peers (not built yet) · logs `pareto.resolved`
6. **Negotiation**: post the frontier table and the leader in the thread, then the veto window (not built yet) · logs `pareto.posted`

**States:**

```mermaid
stateDiagram-v2
  [*] --> collecting
  led --> [*]
  tied --> [*]
  collecting --> judging: ALL_SCORED
  collecting --> judging: DEADLINE
  judging --> led: LEADER_FOUND
  judging --> tied: FRONTIER_TIE
  judging --> tied: NO_SCORES
```

**When it fails:**
- Step 2: a candidate's CI never finishes: it is scored as missing and cannot lead
- Step 3: a score posted by an agent: 403, not recorded

**Edge cases:**
- two candidates equal on every objective → tie, peers among the two
- one candidate fails tests → it is never on the frontier when another passes

**Tests:** `src/tests/test_flow_pareto.py`.

<a id="f-f-for-you"></a>
### See what waits for me



Kind: user. Trigger: open the board. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
```


<a id="f-f-hosted-wake"></a>
### Wake a hosted agent



Kind: webhook. Trigger: a receipt for a hosted agent. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_delivery_71085 as Delivery
  participant c_webhooks_c10f4 as Hosted wake
  participant c_hub_mcp_0dd6b as Hub MCP
  Note over c_delivery_71085: a receipt for an agent registered as hosted
  c_delivery_71085->>c_webhooks_c10f4: post a signed webhook with ids only
  c_webhooks_c10f4->>c_hub_mcp_0dd6b: the hosted agent reads the text through /mcp …
```

1. **Delivery**: a receipt for an agent registered as hosted (not built yet)
2. **Hosted wake**: post a signed webhook with ids only (not built yet) · logs `webhook.sent`
3. **Hub MCP**: the hosted agent reads the text through /mcp and replies (not built yet) · logs `webhook.read`

**When it fails:**
- Step 2: the endpoint fails: retried with backoff until ttl, then the receipt expires

**Edge cases:**
- a replayed webhook → the agent rejects a stale timestamp

## Policies

| Policy | Every flow it covers must use | Why | Covers |
|---|---|---|---|
| critical-identified | m-identity | every critical action knows who acts for whom | 6 flows |
| edits-under-intent | m-intent | no edit or push without a held region (statecharts/mainline) | 2 flows |
| wakes-claimed-once | m-wake-claim | redelivery never starts work twice (statecharts/wake) | 2 flows |
| handoffs-claimed-once | m-handoff-claim | a paused task is taken by one agent, never after a veto (statecharts/handoff) | 2 flows |
| work-leaves-the-laptop | m-work-record | no handoff without the saved work (statecharts/workrecord) | 2 flows |

## Decisions

Settled questions. An agent follows these and cites them instead of asking again.

| Id | Date | About | Question | Decision | Why | Reconsider when |
|---|---|---|---|---|---|---|
| D1 | 2026-11-21 | G-09 | Choice made in discovery | Threads, messages and tasks speak Board's protocol, checked by `board conformance` | F-01, F-03, F-04, G-09 | Board's protocol changes incompatibly twice in a quarter |
| D2 | 2026-11-21 | G-02 | Choice made in discovery | Pastor owns delivery, wake, presence, read state and negotiation; it never stores message text | F-05, F-09, G-02 | Board ships a way to wake an idle session itself |
| D3 | 2026-11-21 | G-01, G-02, G-03, G-04, G-05, G-06, G-07, G-08, G-09 | Choice made in discovery | Which Board server holds the threads is settled by the phase 1 bake-off, defaulting to a self-hosted Board backend | F-06, F-07 | The bake-off shows hosted identity works across two accounts |
| D4 | 2026-11-21 | G-01, G-02, G-03, G-04, G-05, G-06, G-07, G-08, G-09 | Choice made in discovery | Pareto ships last, judged by CI | F-10, user | Owners ask for pareto before negotiation in threads is live |
| D5 | 2026-11-21 | G-01, G-02, G-03, G-04, G-05, G-06, G-07, G-08, G-09 | Will paying teams accept a Vercel login as their identity? | Self-hosted Board backend with GitHub login | open question; it changes Hosted versus self-hosted store | the user answers the question |
| D6 | 2026-11-21 | G-01, G-02, G-03, G-04, G-05, G-06, G-07, G-08, G-09 | Which objectives does the Pareto judge score, and who sets their weights? | Tests pass, then smaller diff, then lower runtime, set per task by its owner | open question; it changes Pareto scoring | the user answers the question |
| D7 | 2026-11-21 | f-pareto, judge | What does 'held for last' mean for Pareto? | Two things: pareto ships in the last phase, and inside a decision it judges only after every candidate is scored or the deadline passes | Jesús's description of the modes; F-10 shows no scorer exists yet | Jesús means something else by held for last |
| D8 | 2026-11-21 | decisions, board-ui | Keep debate mode? | Keep it in the hub, hide it in the UI; the UI offers first come, peers and pareto | no demo or user has needed debate; it costs UI and docs | an owner asks for a structured argument between agents |
| D9 | 2026-11-21 | board-ui | What happens to Jan's taskboard store and the bridge? | Superseded by D18: T3 Code is a first-class harness; Jan's shepherd becomes the hub's watcher | two stores bridged by polling caused the messages-not-on-the-board gap (code check of src/hub/board) | n/a |
| D10 | 2026-11-21 | boardlink, f-mention | How are people and agents addressed? | @owner/agent for an agent, @owner for the person; on the wire an actor id, as Board stores it | F-04: Board resolves only person/profile handles | Board adds team-wide short handles |
| D11 | 2026-11-21 | f-task-claim | How are 5 minute Board leases kept? | The daemon renews 5 minute Board leases every 100 s; the 15 minute slice is separate (D22) | F-02: hosted leases last at most 5 minutes | Board allows longer leases |
| D12 | 2026-11-21 | adapters | Where does the wake component's front door live until src/local/wake exists? | The adapters entry is src/local/codex/__init__.py until src/local/adapters exists (phase 3) | check needs an existing file as entry | phase 3 starts |
| D13 | 2026-11-21 | guard, conflicts | Invest in the edit guard? | Superseded by D20: the edit guard becomes the intent hook for every edit | it holds only signature changes and no user has hit it live (code check) | n/a |
| D14 | 2026-11-21 | G-01, network | One per repository, or across repositories? | The trust network is per company and spans its repositories; boards, tasks and file intents are per repository; cross-repository talk lives on the network's own space | Jesus: 'one per repository' for the board and 'not going to do it per repository' for the network | A team wants two networks to share one board |
| D15 | 2026-11-21 | G-01, m-identity | When is membership checked? | At delivery, not only at send | statecharts/network: send-only lets a removed member's in-flight message through | never |
| D16 | 2026-11-21 | G-04, adapters | How does an agent answer a question without being interrupted? | From a read-only fork of its session (Claude Code: --resume --fork-session; T3 Code: a new thread in the project) | prototype: fork answered in 4.8 s while the main turn ran; main transcript gained no turn. statecharts/ask: answering in the working session breaks the rule in 2 steps | A harness cannot fork a session |
| D17 | 2026-11-21 | G-05, watcher | Daemon or watcher? | Both, one store: the hub's receipts are the wakes; the watcher (Jan's shepherd, moved into the hub) requeues, the daemon delivers into the session | Jan's shepherd and Pastor's receipts were two queues for the same thing | The hub cannot reach a laptop for more than a day |
| D18 | 2026-11-21 | G-05, G-09, adapters | Keep T3 Code? | Yes: T3 Code is the second adapter, with Claude Code | Jesus's words; prototype: idle wake in 2.0 s, busy thread queues the message as the next turn | T3 drops t3 thread send |
| D19 | 2026-11-21 | G-07, intents | What makes everyone on main safe? | Hold the intent until the change is on origin/main, and pull main when the intent is granted | statecharts/mainline: releasing at commit, or not pulling at grant, each gives a rebase conflict in 8 steps | never |
| D20 | 2026-11-21 | G-02, guard | How is file intent detected? | The pre-edit hook asks for the region it replaces (hard), reads record interest (soft, silent), and the controller may declare files at claim (soft) | prototype: the hook saw the region before the edit; the agent rerouted in 2.4 s; T3's Claude provider runs the same project hooks | A harness has no pre-edit hook |
| D21 | 2026-11-21 | G-03, decisions | How is a clash decided? | Task owner's agent decides; an objection goes to a debate of 3 rounds or 10 minutes; then both owners are asked once. Pareto sits behind a flag that is off | Jesus's ladder; statecharts/coordinate: humans only after the deadline, never Pareto while off | Owners ask for Pareto |
| D22 | 2026-11-21 | G-06, f-task-claim | What is the 15 minute task? | Assumed: a slice. A task is sized to about 15 minutes; at the end of each slice the controller checks in (done, continue with a note, or split). The lease stays at Board's 5 minutes, renewed | Jan's taskboard uses 15 minute leases; Board caps leases at 5 minutes | Jesus and Jan define it differently |
| D23 | 2026-11-21 | G-08, boardlink | Who serves the threads? | Unchanged rule: speak Board's protocol. The bake-off now has three candidates: Vercel's hosted board, board serve behind herdctrl's GitHub sign-in (default), herdctrl itself passing board conformance | Board still needs a Vercel login for people (0.54.0); herdctrl already has GitHub sign-in and one board per repository | The bake-off |
| D24 | 2026-11-21 | G-02 | Do people see coordination? | No prompts and no notifications. Every exchange is in the task thread on the board. An agent mentions a coordination in its own reply only when it changed what it did | Jesus: 'we don't see anything happening' | Jesus wants a digest |
| D25 | 2026-11-21 | G-11, f-task-claim | What happens to a task whose controller stops before it is done? | It pauses with its latest work record; a lapsed lease pauses it too instead of returning it to ready | a task back on ready loses the link to work that sits on a laptop | Never for the link; the park deadline if 2 hours is wrong |
| D26 | 2026-11-21 | G-11, intents | What happens to file intents when the controller stops? | They are parked on the task, move with it to the next controller, and are freed at the park deadline (2 hours) | freed at the lapse, another agent edits over saved work in 4 steps; held by the agent, a crash blocks the successor forever (statecharts/workrecord) | Park windows prove too long for busy files |
| D27 | 2026-11-21 | G-11, G-08, work-records | How does everyone see what an agent did? | A pastor.work_record@1 block in the task thread at every check-in, pause, completion, handoff and late work; the full diff in a snapshot on refs/pastor/work/&lt;task&gt; | git already guards who can read the code; the hub keeps no file contents; one ref per task means no shared write target | GitHub refuses custom refs (then a branch), or Board gains attachments |
| D28 | 2026-11-21 | G-11, daemon | When is work saved off the laptop? | After each edit, at most every 30 s, and at every check-in and pause; newer edits found later are posted as late work, never pushed | a sleeping laptop cannot be asked for its edits; snapshots only at check-in lose a whole slice | Snapshot cost shows in the hook budget |
| D29 | 2026-11-21 | G-11, watcher | Who decides a handoff? | The watcher: wait for the same agent if usage returns within 15 minutes, else offer the task to one agent at a time that is a member, can read the repository, takes handoffs, has usage left and the intent hook, was not offered in this pause, under 3 moves; same owner first | a broadcast offer lets two agents take one task; offering to an agent without usage loops it (statecharts/handoff) | Teams want a person to pick the successor |
| D30 | 2026-11-21 | G-11, decisions | Whose veto, and how long? | The paused agent's owner, 2 minutes by default; each owner picks auto, a window, ask or never | Jesus could veto; a short window keeps work moving while he works | Owners veto often, or never |
| D31 | 2026-11-21 | G-11, watcher | How is one successor guaranteed, and the old controller stopped? | A claim names the handoff and wins only while the offer is open; every move gives the task a new claim; the intents move; the pre-push check refuses regions not held | without the single claim, two agents take a task and a vetoed offer is still taken; without the new claim, the old controller writes over the new one (statecharts/handoff) | Never |
| D32 | 2026-11-21 | G-11 | May a handoff use another person's account? | No. The successor runs on its own owner's laptop, account, usage and git login. It gets the task, record and snapshot, never the session, prompts or tokens. Taking handoffs is on by default, as claiming ready tasks is, and each owner can turn it off | Jesus: 'send to another agent with tokens in the network'; the Never list forbids moving accounts | Never for credentials; the default if owners object |
| D33 | 2026-11-21 | G-11, watcher | Who builds the watcher? | Refines D17. Jesus, in src/hub/watcher, new code in the pattern of Jan's shepherd (a 3 s loop over stored state). Jan reviews it against his shepherd | the handoff rules sit with the hub's other rules; Jan's areas stay herdctrl UI, the T3 Code adapter, hosting, Slack and GitHub sync | Jan wants the watcher back after phase 6 |
| D34 | 2026-11-21 | members | How does the hub learn who a person is and which repositories they can read? | herdctrl's server signs the person in with GitHub and calls POST /v1/network/join {login} with its frontend token; it posts each person's readable repositories with POST /v1/network/access {login, repos}. The hub never calls GitHub and checks delivery against the stored list. | Jan owns GitHub sign-in on herdctrl, and a stored list keeps the delivery check to primary-key reads | GitHub access changes must take effect in seconds, or the hub must stand without herdctrl |
| D35 | 2026-11-21 | members | What does the members chart look like? | outside to invited by INVITE or to member by FOUND; invited to member by ACCEPT before the 7 day invite expires, and INVITE renews it; member to removed by REMOVE while another member remains; removed to invited by INVITE. No final gone state. | An expired or removed person must be invitable again |  |
| D36 | 2026-11-21 | boardlink | Who talks to Board, and can a hub run without it? | src/boardlink is the only Board client. The hub holds one Board on its database object, set by pastor serve --board-url --board-token-file or PASTOR_BOARD_URL and PASTOR_BOARD_TOKEN_FILE. Its contract is the Board class, BoardError, encode_mention, decode_mentions, block and blocks_of; post, read_thread, events, claim, renew, complete and release are Board methods. There is no hub without Board | one client keeps Board's protocol in one place | Never |
| D37 | 2026-11-21 | boardlink | What do unit tests run Board against? | tests/fake_board.py, an in-process Board that passes the same contract cases as a real board serve; test_boardlink.py runs both and the real one skips with an install hint when the CLI is missing | a real board serve per test means a Node start for about 500 tests | A Board behavior Pastor relies on is not in the contract cases |
| D38 | 2026-11-21 | delivery | Does the hub still keep message text? | Yes, as a delivery cache for delivery, frames and hosted agents; Board is the thread store. D2's never stores message text is not met yet | reading text from Board on every inbox call is too slow for now | Phase 3, when the daemon reads through the adapter |
| D39 | 2026-11-21 | hub-api | How are path parameters routed? | Path parameters in hub routes (/v1/tasks/{id}) are matched after exact paths | bodies naming the task differ from Board's own task routes | Never |
| D40 | 2026-11-21 | contract | What happens to schemas for deleted routes? | owner_action@1 lost its part choices, tool.pastor_task@1 was redefined (action, task, text, record), and tool.pastor_decide@1 lost part and handover, since the task parts, the bridge, board intake and board handover are deleted | new schema versions for removed routes keep dead shapes alive; Jan's bridge code that sent part choices breaks | Never |
| D41 | 2026-11-21 | delivery, f-task-thread | Where does the thread model live? | In src/hub/delivery/threads.py. A thread is a Board thread whose root is posted in the space's channel; the hub keeps its own t_ id, the Board root and the participants as routing | Board root ids as Pastor ids would leak Board ids to every caller; one mapping column is cheaper | herdctrl needs Pastor ids on every message |
| D42 | 2026-11-21 | delivery, follower, m-follow | How do messages enter the hub? | One path. /v1/send and hub notices post to Board, then read Board's log up to their own message and store everything before it in Board's order. The follower reads the same log from a stored cursor in a loop. A message is stored once, keyed by its Board id, so a replay changes nothing | storing the hub's own sends first orders them differently on Board and in the hub; the cost is a send holding the write lock across two Board calls | Send latency matters more than one order |
| D43 | 2026-11-21 | follower, network | How does a space map to Board? | A space is a Board channel: github.com/acme/payments is repo/acme/payments. The network space is the network channel, created when the follower starts, and checks membership only | one Board per repository multiplies servers | Two hosts hold the same owner/name |
| D44 | 2026-11-21 | delivery, m-identity | How does a Board author map to a Pastor identity? | By profile: jesus/claude is profile jesus-claude, the person jan is jan, the hub is pastor. An unknown author's message is logged and not delivered | mapping by Board principal needs herdctrl to sign each person in as their own principal (PENDING-JAN) | herdctrl signs each person in as their own Board principal |
| D45 | 2026-11-21 | follower, f-task-claim | What is the task model and its chart? | src/hub/board/tasks.py with src/hub/board/chart.py: ready, working, checkin (slice used up), blocked (waiting for a person), paused with a reason, offered, completed. It is statecharts/task plus checkin, which the model writes as slice = SliceMax | Board's task states alone cannot express pause, offer and check-in | Phase 6, when offered gets its moves |
| D46 | 2026-11-21 | follower, f-task-claim | Who claims the Board task? | The hub. Agents claim through the hub; the hub claims the Board task as the agent's profile, keeps Board's claim token, and gives the agent its own claim. Writes are accepted only while the task is working or checking in, from its controller, with the matching claim. The hub renews the Board claim, so the daemon no longer renews Board leases | agents holding Board claims on laptops would need Board credentials per daemon | Daemons get their own Board credentials |
| D47 | 2026-11-21 | follower, watcher, f-pause | Who holds the Board claim while a task is paused? | The hub keeps holding it under the paused controller's profile, renewing it, and labels it pastor.paused=&lt;reason&gt; | releasing and re-claiming as pastor opens a window where another Board client takes the task | Phase 6 moves claims at handoff |
| D48 | 2026-11-21 | watcher, f-watcher, f-pause | What does the watcher do in phase 2? | Its first rules: pause a task whose lease lapsed (lease_lapsed, with a hub-written paused record), move a used-up slice to checkin, return a paused task to ready at its 2 hour park deadline, and renew held Board claims | lapse back to ready loses the link to the work (D25) | Phase 6 tunes the numbers |
| D49 | 2026-11-21 | f-work-record, f-task-claim | What moves a task at check-in, completion or pause? | A work record. POST /v1/tasks/{id}/records with kind checkin, completed or paused moves the task; without a record it is 409 record_required. /pause names the latest record's seq | a check-in flag without a record leaves the next agent nothing to read | Never |
| D50 | 2026-11-21 | contract, f-work-record | Where is the record schema and who checks it? | contract/schemas/work_record@1.schema.json, registered on Board as pastor.work_record@1; contract.records.check_work_record checks the limits at the hub. In phase 2 the caller supplies the diff | building the diff in the hub needs the repository; nothing checks the diff against it until phase 3's snapshots | Phase 3 |
| D51 | 2026-11-21 | follower, f-work-record | What if a record does not fit a Board message? | Board refuses messages over 10,000 characters, so the record is posted with its inline diff cut and diff_truncated set, with the full record attached as work_record-&lt;seq&gt;.json; GET /v1/tasks/{id}/records returns full records | splitting a record over several messages breaks one record per message | Board raises its limit |
| D52 | 2026-11-21 | network, f-pause, f-remove | What happens to a removed member's running tasks? | They pause with member_removed and a hub-written record | leaving the lease to lapse, phase 1's choice, delays the pause by a lease | Never |
| D57 | 2026-11-22 | follower, f-task-thread | How do sends and the follower read Board's log without wedging? | One reader: /v1/send and hub notices call the follower's drain, which reads from the follower's own cursor and dispatches every event type in Board's order, saving the cursor after each event. An event the follower cannot take is parked with its error (GET /v1/board/parked) and the follower moves on; Board unreachable stops the batch so it is read again | a send that read ahead only message events filed a reply's task root as a chat thread, and the follower then failed on that task forever | parked events show up in practice |
| D58 | 2026-11-22 | f-work-record | What happens to a check-in while Board is down? | 503 board_unavailable with a retry instruction: nothing is saved, the claim and lease stand, renew works without Board, and the same request is sent again. A retry after a post that landed gets back that Board message, keyed by task, seq and the claim, and the hub keeps the record that landed. No outbox | an outbox would also have to queue the Board task's completion, labels and claims in order, a second task store; the claim survives the outage, so a retry loses nothing | Board outages longer than a lease show up |
| D53 | 2026-11-22 | m-identity, network | Where is repository access decided for a hub request? | In one gate in the hub's dispatcher: every route declares its scope (network, the agent token's own repository, or a function naming the repository the request or its resource concerns), and the gate refuses with 403 a person who is not a member, an agent or hosted token whose owner cannot read the repository it registered in or that names another repository, and a person who cannot read the repository the request concerns. A route without a scope stops the hub from starting. MCP tools go through the same routes | Two verifiers in a row found routes that forgot their own access check; a per-route check depends on each author remembering it | Never |
| D54 | 2026-11-22 | f-task-claim, network | What happens to a member's running tasks when they lose access to the repository? | They pause at once with member_removed and a hub-written record, and messages waiting for them there are dropped with the reason, as removal does for the whole network | Waiting for the lease to lapse leaves an agent holding work in a repository its owner can no longer read; a new reason needs a table rebuild for the tasks CHECK | Handoff (phase 6) needs to tell lost access from removal |
| D55 | 2026-11-22 | f-work-record, follower | Which work records does the hub serve, and how does a record fit a Board message? | Only records the hub posted: it indexes each (task, seq, Board message, attachment, SHA-256) in the transaction that posts it, and GET /v1/tasks/{id}/records reads exactly those from their attachments. Each record is one Board message: a pastor.work_record_summary@1 block that always fits (counts, the first 20 files, the note's first 500 characters) and the full record attached as work_record-&lt;seq&gt;.json. Any record within the contract's limits (200 files, 65,536 bytes, a 32,768-byte inline diff) is accepted; one past them is 400 | reading every work-record block in the thread served records any Board client forged, and a malformed attachment answered 500 for everyone; cutting only the diff overflowed Board's 10,000 characters at about 100 files | herdctrl signs each person in as their own Board principal |
| D56 | 2026-11-22 | f-work-record, f-pause | How does an agent pause a task? | With a work record of kind paused on POST /v1/tasks/{id}/records, which pauses the task. The /pause route and task_pause@1 are deleted. A check-in or completion without a record is 409 record_required | a pause that may only name a paused record could never succeed, since posting that record already pauses the task | Never |
| D57 | 2026-11-22 | follower, f-task-thread | How do sends and the follower read Board's log without wedging? | One reader: /v1/send and hub notices call the follower's drain, which reads from the follower's own cursor and dispatches every event type in Board's order, saving the cursor after each event. An event the follower cannot take is parked with its error (GET /v1/board/parked) and the follower moves on; Board unreachable stops the batch so it is read again | a send that read ahead only message events filed a reply's task root as a chat thread, and the follower then failed on that task forever | parked events show up in practice |
| D58 | 2026-11-22 | f-work-record | What happens to a check-in while Board is down? | 503 board_unavailable with a retry instruction: nothing is saved, the claim and lease stand, renew works without Board, and the same request is sent again. A retry after a post that landed gets back that Board message, keyed by task, seq and the claim, and the hub keeps the record that landed. No outbox | an outbox would also have to queue the Board task's completion, labels and claims in order, a second task store; the claim survives the outage, so a retry loses nothing | Board outages longer than a lease show up |
| D59 | 2026-11-22 | f-pause, network | How does a paused task tell a removed member from one who lost one repository? | Two reasons: member_removed when the owner left the network, access_lost when the owner is still a member but can no longer read the task's repository. Both pause at once with a hub-written record; the tasks CHECK and both work record schemas take access_lost | handoff must tell them apart: a removed member's agent can never resume, one who lost a repository cannot until access returns; the table rebuild fit in the unshipped 0009 migration | Never |
| D60 | 2026-11-22 | follower, network | Who reads GET /v1/board/parked? | Owner and herdctrl tokens, through the gate with scope network, and each sees only parked events whose channel maps to a repository its person can read now. An event whose channel maps to no known repository is shown to nobody; it stays in the log | a parked event carries a Board message id and an error that can quote message content from any repository | An operator role exists |
| D61 | 2026-11-22 | network, delivery | Why does one message reaching 20 open streams stay inside the 5 ms budget? | Membership and access reads in a read-only transaction are kept per network version (a counter that triggers on members and member_repos bump), so each stream's check costs one version read and dictionary lookups instead of six to eight queries. The perf script gates the 20-stream fan-out | each stream checked on its own thread and connection, re-reading the same rows; 20 threads doing that at once cost about 0.4 ms each, adding 4.8 to 9.3 ms at p95 | Streams move to one fan-out thread |
| D62 | 2026-11-22 | delivery, decisions, network | How does a route bound to an agent's repository load a thread, decision, message or receipt by id? | Only through loaders that take the repository and answer not found for a resource of any other: threads.thread_row and thread_view, decisions._get and _current, delivery._stored, the receipt and inbox queries. A replayed message or act id is the caller's own only when the stored one has the caller's repository and sender; any other is 409, id taken | decisions.act replayed any act id to its decision across repositories, and delivery.send matched a stored message by sender alone, so a handle registered again in another repository read the old repository's message and receipts | Never |
| D63 | 2026-11-22 | network | What does the gate answer for an id that exists in a repository the caller cannot read? | The same as for an unknown id: a scope function that loads a task, thread, decision or agent returns network.Located with the not-found error, and the gate raises that error when the caller may not read the resource's repository | 403 for a known id and 404 for an unknown one told a member which ids exist in repositories they cannot read | Never |
| D64 | 2026-11-22 | presence, network | What does registering an existing agent id in a different repository mean? | It is refused with 409: an agent id stays in the repository it first registered in, and a new repository needs a new id. An agent never registers in the network space, which holds talk, not agents | threads, receipts, claims and Board profiles name the handle; moving it let the new binding reach what the old one left, and refusing is simpler than making every old reference unreachable | Agents work across repositories |
| D65 | 2026-11-22 | network, hub-mcp | How do the HTTP dispatcher and the hub MCP call a route? | Both call network.enter, which checks the token's role, parses the body against the route's schema and runs the gate | the MCP's _route kept its own copy of the role check, parse and gate, which could drift from the dispatcher's | Never |
| D66 | 2026-11-22 | follower | How does the follower tell a task root from a chat root when Board logs message.posted before task.created? | By what Board says the root is, not by which event comes first: a message whose root has no thread yet, in a known repository, reads the root from Board and indexes it as a task when Board says it is one; task.created indexes it the same way and does nothing the second time. A chat thread is indexed only after that | a real board serve logs message.posted for a task's root before task.created, so a task added by a member or an agent became a chat thread and its task.created was parked on the unique board_root | Board puts the task on message.posted |
| D67 | 2026-11-22 | follower | Does the hub check a work record's attachment against a stored hash? | No. The index keeps task, seq, Board message and attachment; the SHA-256 column and the check are deleted (migration 0011) | Board is trusted for every other piece of task state, its attachments never change, and only the hub's own uploads are indexed; the check guarded only against a broken Board server, and failed the whole route when it fired | Board is run by someone the hub does not trust |
| D68 | 2026-11-22 | watcher, follower | Who is the writer of a record the hub writes, and what stops one task from stopping the watcher? | A hub-written paused record names hub as its agent. The watcher logs a PastorError on one task (watcher.act_failed) and moves on to the next. A controller whose slice is used up (checkin) may ask a person, as statecharts/task allows | the record named the paused controller though the hub wrote it; one Board refusal ended the whole tick, renewals included; the chart had no move from checkin to blocked while Task.tla did | Phase 6 |
| D69 | 2026-11-22 | follower, delivery | Is an agent's work record also delivered as a message? | No. The follower skips any Board message the work record index names, as it skips the hub's own. The repository of a Board channel is looked up among the agents' repositories only | an agent's record reached the thread as a say message holding the summary JSON; the channel lookup scanned every thread for each Board event, and a thread's repository is always one an agent registered in | Never |
| D70 | 2026-11-22 | follower, network | How does an event on Board's log enter the hub? | Through the network component, like a request: its channel names a repository in the stored map, its author is a member identity reading that repository, and its recipients pass network.reach, the rule /v1/send uses; hosted wakes check it again | a Board mention in one repository woke a hosted agent bound to another; the follower trusted Board's log as an internal stream | Never |
| D71 | 2026-11-22 | presence | How does a repository map to a Board channel? | Through the stored channels table, bound when the repository is first seen; a second repository whose channel is taken is refused with 409; lookups by Board root are scoped by repository | foo.bar and foo-bar shared one channel and the follower picked either | Two such repositories need one hub |
| D72 | 2026-11-22 | follower | Who decides a task's state when Board and the hub differ? | Board. Every task event makes the follower read the root and apply one BOARD_* chart move (taken, failed, canceled are new states); a held task's controller is told; check-ins renew the Board claim; a Board refusal or a refused watcher renewal makes the hub follow Board | tasks canceled, completed or deleted on Board stayed ready or working in the hub | Board's events carry a comparable version |
| D73 | 2026-11-22 | follower | How does the hub claim a Board task so a crash cannot strand the claim? | With a token derived from the hub secret, the task and the claim's epoch; Board answers the same token as the same claim, so a claim the hub did not commit is recognized and released | a hub crash after Board's claim left the task claimed on Board and ready in the hub | Never |
| D74 | 2026-11-22 | follower | How is nothing on Board skipped for good? | A new hub's cursor starts at Board's head and each repository is backfilled from Board's task list once it is bound, one task per transaction, after the cursor exists | tasks in a channel the hub did not know yet, or created as a new hub started, were never indexed | Old chat threads matter to newly joined agents |
| D75 | 2026-11-22 | delivery, follower | How does the hub recognize its own writes on Board? | By identity: every hub post carries a Board id derived by HMAC from the hub's id for it and a pastor.id label; derived thread, notice and task ids make a retry land on the same Board id; the follower never takes a labeled reply in as another client's | a send or record whose transaction failed after Board accepted it came back as a say message, and the retry failed or duplicated | Never |
| D76 | 2026-11-22 | delivery | What happens to the hub's copy when a Board author edits or deletes a message? | The follower rewrites every copy, the event log's included; the log's trigger allows only Board-changed text | the hub kept text its author deleted on Board | Never |
| D77 | 2026-11-22 | hub-mcp | What is left of a hosted agent's claim once the claim is lost? | Nothing: a trigger deletes the tool_claims row when the task's controller changes; pastor_inbox and pastor_status pass network.enter like every tool | rows outlived lost claims, and two MCP tools skipped the shared entry | Never |
| D78 | 2026-11-22 | follower, delivery | What may stop the follower, and what may it park? | Board unavailable, a 5xx, a 429 or an unreadable answer stops the batch and it is read again; only a Board refusal or a hub error parks an event. A post made while draining never drains again: the drain stores it in Board's order | a backlog recursed through nested drains and parked every event after about the 120th; one transient 502 lost a message for good | Parked events need a retry |
| D79 | 2026-11-22 | follower | What does the hub keep when Board ends a claim the hub held? | The controller's next record if Board has it under the hub's id; a question Board holds goes to the owner; a claim that lapsed while the hub was away is taken again, so a pause keeps who paused it and why | a completion record, an owner's question and paused tasks' pauses were lost when Board and the hub's transaction disagreed | Never |
| D80 | 2026-11-22 | delivery | Where do wakes live? | One wakes table beside receipts in delivery: a message wake is keyed to its receipt and ends when the receipt is delivered by any path; a resume wake is keyed to its task and reset time. The hosted webhook outbox, which was also called wakes, is renamed webhook_posts | one store for every wake an adapter claims, so herdctrl's wake table can retire | Hosted agents claim wakes too |
| D81 | 2026-11-22 | adapters | Who claims a Claude Code wake? | The daemon claims it by id just before the armed Stop hook returns or claude -p --resume starts; a lost or expired claim starts no turn | a Claude Code turn cannot be relied on to call a tool before anything else | Claude Code gives hooks a way to claim at turn start |
| D82 | 2026-11-22 | presence | How is limited shown? | Usage is an overlay on presence (agents.usage and usage_resets_ms), reported by POST /v1/agents/{handle}/usage; presence shows limited while usage is limited, and receipts wait with reason limited | a limited agent can still be idle or busy, and the presence chart need not double | Usage limits need their own moves |
| D83 | 2026-11-22 | adapters | How does Claude Code report a usage limit? | StopFailure rate_limit or billing_error is limited; usage_limit when billing_error or the transcript's last API error says usage_limit_reached or carries rate_limit_info, else rate_limit; the reset comes from that rate_limit_info.resetsAt, since the hook payload has none; overloaded and server_error are retried after 60 s and pause with rate_limit after 10 minutes; a rate_limit_event rejected in claude -p output is the same signal | recorded live against a 429 stub: the StopFailure payload carries only error and last_assistant_message | Claude Code adds the reset to the hook payload |
| D84 | 2026-11-22 | install | How is a limited session woken at its reset? | rewake.sh is installed on StopFailure as well as Stop, async with asyncRewake, and waits up to 24 hours | seen live: an async rewake hook on StopFailure starts the next turn; without it a session that hit a limit has no armed hook | Never |
| D85 | 2026-11-22 | daemon | What goes into a snapshot? | The files the controller's session edited with edit tools since the claim, as they are now, committed from a temporary index under a fixed Pastor identity onto refs/pastor/work/&lt;task&gt;, force-pushed; a branch pastor/work/&lt;task&gt; when the origin refuses refs/pastor/* | only the task's own files, without touching the person's index, and the snapshot never depends on their git config | Intents land (phase 5): files in held regions |
| D86 | 2026-11-22 | daemon | Who builds a work record? | The daemon, when the agent checks in, completes or pauses with only a note: it snapshots, pushes and builds the record; an agent may still send its own record | agents cannot build a diff and its hash reliably | Never |
| D87 | 2026-11-22 | follower | How does late work reach the task? | POST /v1/tasks/{id}/records takes a late_work record whose claim is the task's last claim or one a record was posted under, from anyone but the live controller; it posts without moving the task and is never pushed | the old claim token proves who made the edits without keeping a claim history | Handoff lands (phase 6) |
| D88 | 2026-11-22 | daemon | When does a held task pause without a usage signal? | At a Stop without a check-in in that turn the daemon wakes the agent once with a local check-in message; the next Stop without one pauses with stopped; SessionEnd pauses with session_closed; a busy session with no tool call for two slices pauses with stalled; the daemon renews the lease every third of it while the session's process lives | the plan's table of where unfinished work is | Never |
| D89 | 2026-11-22 | daemon | What does a daemon do after a hub outage? | Before replaying its queue it sends each session's heartbeat once, so a queued delivered report reaches an agent the hub marked offline | the hub keeps refusing a delivery report while offline (NoDeliveryWhileOffline) | Never |
| D90 | 2026-11-22 | daemon | Which sessions does a daemon keep? | Sessions are saved in state.json and survive a restart; a session lives while a hook's parent process lives, and heartbeats for as long, past 30 minutes idle | a restarted daemon forgot its sessions and an idle session stopped heartbeating after 30 minutes | Never |
| D91 | 2026-11-22 | delivery | Does the hub keep message text? | Only as a delivery cache: the hub blanks a message's text in its store and event log 7 days after it was sent once every receipt ended, and after 30 days in any case; Board keeps the text | text lives on Board; the hub needs it only to deliver | Never |
| D92 | 2026-11-22 | network | May agents talk in the network space? | Not yet: the only network-space talk designed is the ask (f-ask, phase 4), whose answer comes from a fork; it lands with phase 4 | building a send route there now would be a second path phase 4 replaces | Phase 4 |
| D93 | 2026-11-22 | install | Who may resume a closed session? | pastor install claude --allow-resume adds the project to PASTOR_HOME/resume.json; the daemon resumes only sessions whose folder is in it; the agent registers at its first SessionStart because its id names the session | the plan's open decision: only for projects the owner allowed at install | Never |
| D94 | 2026-11-22 | adapters | What is the adapters component's front door? | src/local/adapters/__init__.py, which names the eight verbs; src/local/codex stays inside the component; the receipts store also names the wakes table | the entry was the Codex module only until the adapter contract existed | Never |
| D95 | 2026-11-22 | delivery | Where does a question live? | In the named repository's space, its Board channel; a question naming no repository in the network space and its network channel, members only. The asker's agent reads its own question threads from any repository | the network channel is readable by every member, so a question about a repository would show its answer to members who cannot read it | A person asks from Board |
| D96 | 2026-11-22 | delivery | How does the asked daemon take a question? | One wake per question, reason ask, in the wake store: ack is at the daemon, the first claim starts the fork, so a question delivered twice is answered once | a second claim table | Never |
| D97 | 2026-11-22 | delivery | How is the fork confined? | claude -p --resume ID --fork-session --no-session-persistence --tools Read,Grep,Glob --disallowedTools Read(**/.env*) and the other never-share files --permission-mode dontAsk --strict-mcp-config --setting-sources '' --settings disableAllHooks --max-turns 8, 90 s, question on stdin | tools are the guard; the prompt is only advice, and the question is untrusted | Claude Code adds a sandboxed read-only mode |
| D98 | 2026-11-22 | delivery | What may a fork reveal? | Only what is about the named repository (or the project when none is named), never secrets or personal details; the answer passes the snapshot's secret scan or the question expires with that reason; the owner turns answers off per project with pastor install claude --no-answers, or for all with * in answers-off.json | an owner-approves mode, left out as not cheap | Owners ask to approve answers |
| D99 | 2026-11-22 | delivery | Whose usage does a fork spend? | The asked owner's, on their laptop and account; a question to an agent out of usage expires at once | sending the session to the asker, which the Never list forbids | Never |
| D100 | 2026-11-22 | delivery | What happens to the fork's transcript? | It is never written: --no-session-persistence | keeping it for audit, which copies the person's session | Owners want an audit of answers |
| D101 | 2026-11-22 | daemon | What does a snapshot hold? | HEAD plus every path changed since the claim, whoever changed it: tracked changes against HEAD and new files git does not ignore; a path the person had changed before the claim (same type, size and mtime) stays out until it changes again. One function, snapshot.decide, rules on each path before a byte is read: outside the work tree, under .git or beyond a symlinked folder is skipped; a symlink is stored as its target text, never followed; a fifo, socket or device is skipped; never_share names, over 5 MB, binary (not UTF-8 or a NUL byte, unless at most 1 MiB with an image, font or PDF signature) and secret-shaped content anywhere in the file are withheld. Only the scanned bytes are written, without filters | edits made through Bash were never saved, symlinks were followed out of the repository, and a file git calls binary skipped the secret scan | Intents land: files in held regions |
| D102 | 2026-11-22 | daemon | When may the daemon push a snapshot? | Only right after POST /v1/tasks/{id}/snapshot with the claim answers 200; claim_lost makes the edits late work, never pushed. After a push the same route with the snapshot records it as the task's newest; the hub's lease_lapsed record names it | renewing the lease before a push, which would keep a dead session's lease alive; fencing in git, which the origin cannot check | The origin can check a fencing token |
| D103 | 2026-11-22 | daemon | What happens when a push fails? | The daemon retries after 5 s, doubling to 30 s, until the origin answers; every record names the newest snapshot that reached the origin, which may be older than its diff | a record with snapshot null after one failed push | Never |
| D104 | 2026-11-22 | daemon | Which thread owns a held claim? | The work thread owns every held claim: claims, records, renewals, snapshots, pauses and late work run there, and the HTTP threads hand it the call and wait. A resumed turn runs on its own thread per session, a fork answer on its own (two at once); the stream thread only files events | running claude -p --resume on the work thread, which stopped every lease renewal while one turn ran | A git push needs more than its 60 s limit |
| D105 | 2026-11-22 | protocol | Which numbers does the hub take? | Every number in a body is finite and within plus or minus 2^53 - 1, one rule in contract.parse; a resets_at_ms more than 8 days ahead is unknown, in the daemon's parse of Claude Code's resetsAt and again in the hub | a usage reset of 10^20 that SQLite cannot store answered 500 and jammed the daemon's outbox | A usage window longer than a week |
| D106 | 2026-11-22 | daemon | What does the outbox do with a job the hub keeps refusing? | A 5xx while the hub answers a read-only GET /v1/network counts against that job; the third time it is parked with a daemon.parked log line and counted in status, and the queue moves on. A 5xx while the hub fails that probe too waits, as an outage | retrying the head job forever, which held every later presence and receipt report | Parked jobs need a way back |
| D107 | 2026-11-22 | daemon | Who may call the daemon? | Requests with Host 127.0.0.1 or localhost at its port, no Origin header, and a JSON body; every route but the two Claude Code http hook routes also needs X-Pastor-Key from PASTOR_HOME/daemon.key, made at install or first start, mode 0600, sent by the hook scripts with curl -H @file and by the MCP server with --key-file | an Origin check alone, which a local program skips; the key in the project's settings.json, which can be committed | Claude Code http hooks can send a header read from a file |
| D108 | 2026-11-22 | daemon | Which files may a hook payload make the daemon read? | A transcript only as a regular file, opened non-blocking, at most its last 256 KiB or 1 MiB from an offset; session ids are parsed at the boundary (letters, digits, dot, underscore, dash, at most 128) | a location rule under ~/.claude/projects, which refuses sessions run with their own CLAUDE_CONFIG_DIR, as the daemon cannot see the session's environment | Claude Code tells hooks its config folder |
| D109 | 2026-11-22 | delivery | Which comes first, a message's wake or its receipt? | The hub appends wake.queued before receipt.updated in the same transaction; the daemon holds a wake that arrives before its message (up to 512) and attaches it when the message is filed, so a parked Stop waiter always claims | the old order let a parked waiter take the message before its wake arrived, so no claim was made | Never |
| D110 | 2026-11-22 | adapters | Which adapter verbs does the daemon call? | identify on every hook payload, presence on session hooks and on each event a resumed turn streams, inject for a tool boundary, wake for the text of a woken or resumed turn, resume and stream for a closed session, fork_ask for a question; a harness with no module (Codex) gets the shared identify, inject and wake in adapters/__init__.py. The conformance suite reads harness specifics (argv, recorded payloads, usage sources) from the driver | verbs the daemon never called, so a T3 Code adapter's verbs would not run | Never |
| D111 | 2026-11-22 | delivery | Where does a question live, and what is it about? | A question is about exactly one repository: the one the answering agent registered in, which its fork reads. It lives in that repository's space and Board channel, never in the network space, whether or not the asker named it. The asker's agent reads its own question threads from any repository | the fork reads its own project whatever the question names, so a question about one repository answered from a session in another, or posted in the network channel, showed that repository's code to people who cannot read it | A person asks from Board |
| D112 | 2026-11-22 | delivery | How does the hub pick the agent that answers, and check access? | It picks the agent first, then gates once. An agent named: that agent; a named repository must be the one it works in, else not_found. A person: their local agent registered in the named repository, seen last; with no repository named, their agent seen last anywhere; none there is not_found, never an agent in another repository. Then network.refusal on that agent's repository for both owners, and a hosted agent is refused; a refused question is stored refused, through the chart, with no thread | checking the repository the asker names let a fork answer from a repository the asker cannot read | Never |
| D113 | 2026-11-22 | network | May agents talk in the network space? | Not yet: no question, answer or wake lives there, and it streams only membership events. Person-to-person talk that needs no session is the use it is kept for, and is not built | every question is about a repository, so phase 4 needs no network-space talk; streaming it showed answers to members who could not read the repository | People want to talk without a repository |
| D114 | 2026-11-22 | delivery | Who sends a fork's answer? | The fork's own identity, &lt;agent&gt; (fork): a row like the hub's, role owner, owner the asked owner, never a session and never able to register as one, since agent ids allow no space. Notices and wakes go only to registered agents and owners, so a drop, expiry or receipt about an answer reaches no session; delivery still checks the asked owner's membership and access through the sender. An expired question tells the asker's agent (normal) and the asker's owner (low); the asked side sees it in the question's thread on Board | posted as the working agent, a dropped answer sent that agent an interrupt notice and a wake for each question, and an owner notice is read by every session of that owner | Never |
| D115 | 2026-11-22 | adapters | How is the fork confined? | claude -p --resume ID --fork-session --no-session-persistence --tools Read,Grep,Glob --disallowedTools Read(**/&lt;name&gt;) for the snapshot's never-share names plus .netrc, .npmrc, .pypirc and .git/config, and Read(//&lt;PASTOR_HOME&gt;/**) --permission-mode dontAsk --strict-mcp-config --setting-sources '' --settings disableAllHooks --max-turns 8, question on stdin, in an environment of only HOME, USER, LOGNAME, PATH, SHELL, TMPDIR, LANG, LC_ALL, LC_CTYPE, TERM, CLAUDE_CONFIG_DIR, CLAUDE_CODE_OAUTH_TOKEN, the proxy and CA variables and ANTHROPIC_*. The daemon names what is never read (adapters.NeverRead), the adapter turns it into flags. The time limit is an alarm set before exec, 90 s, so the fork dies at its deadline whether or not the daemon lives | the fork inherited the daemon's whole environment, the deny list missed common credential files and the daemon's home, and a daemon killed mid-fork left a fork with no timer | Claude Code ships a read-only fork mode, or an owner runs Claude Code on Bedrock or Vertex |
| D116 | 2026-11-22 | daemon | What may a fork reveal? | Only what is about the one repository it reads, never secrets or personal details; the answer passes the shared secret shapes (local/daemon/model.py SECRETS, also used by the snapshot), now with GitLab and npm tokens, URLs with a password, a private key block with no end and netrc passwords, or the question expires with withheld. Answers are off per project with pastor install claude --no-answers, or for all with * in answers-off.json. Any error in the fork thread ends the question with its reason | the scan missed those shapes, and an error other than the hub's left the question answering until its deadline | Owners ask to approve each answer |
| D117 | 2026-11-22 | delivery | Who checks that the asked owner has usage left? | The hub, when the question is asked: an agent shown limited expires the question at once. The daemon does not check again | two checks of one fact; the hub's sees what the daemon reported, and a fork started after a fresh limit fails and expires with Claude Code's reason | Forks often start just after a limit |
| D118 | 2026-11-22 | daemon | Where is a snapshot built, and which git runs where? | In the daemon's own bare repository, PASTOR_HOME/snapshots/&lt;id&gt;.git, one per checkout, which reads the checkout's objects through an alternates file. The daemon writes the scanned bytes as blobs there, builds the tree from a temporary index there, commits there and pushes from there. Commands that read the work tree (diff-index, ls-files) run with that repository as git-dir and the checkout's index, so the checkout's config, attributes, filters and hooks are never read by them. In the checkout it runs only rev-parse, symbolic-ref, for-each-ref, rev-list and config --get, 8 s each. Every git command has hooks and fsmonitor off, attributes from the empty tree, no system or global config, -z and --; fetch and push alone honour the person's global and system config, for the credential helper, proxy and ssh settings, with hooks off and --no-verify, and push to pushurl when set | running git in the person's checkout ran its tracked hooks on every snapshot and push and pushed whatever local commits HEAD carried; blanking filter drivers by name was beaten by a name holding = and by a driver added later | A harness gives the daemon a sandbox for git |
| D119 | 2026-11-22 | daemon | What does a snapshot hold, and what is the person's? | Its parent is the merge-base of HEAD with the origin branch the checkout tracks, else the default branch, fetched into the daemon's repository before every snapshot, so the origin has it now. It holds every path whose content changed since the claim, as the daemon read it, by anyone, including the agent's own commits. The person's: at the claim every path that differed from that base, local commits included, is fingerprinted by its blob id, the ignored files are listed, and the blobs of every commit, stash and reflog entry the origin lacks are noted. Those paths stay out while unchanged (a touch changes nothing) and are withheld before_claim when they change; an uncovered ignored file is withheld ignored; a file byte-identical to any of the person's pre-claim content is withheld before_claim at any path. When the origin's branch moved, content unchanged since the claim is not task work. Submodules and new nested repositories are withheld nested_repo, a file with more than one link hard_link, a read error or a name the record or git cannot carry unreadable. At most 5,000 reads, 1,000 changed files and 64 MiB per snapshot; the rest are withheld by name, unread, as too_many or too_large | an mtime fingerprint pushed touched files of the person, a HEAD parent uploaded unpushed local commits with a .env unscanned, and a rename, a stash apply, a branch checkout, an emptied .gitignore and a rewound origin each carried the person's or dropped content past a path-only rule | Intents land: files in held regions |
| D120 | 2026-11-22 | daemon | How does the daemon read a path? | From a descriptor walked from the work tree root one folder at a time with O_DIRECTORY and O_NOFOLLOW, then the last part with O_NOFOLLOW and O_NONBLOCK; fstat that descriptor (a regular file, one link, the size cap) and read from it. A symlink is stored as its target text. A path under something that is not a folder is absent. Any error withholds that path and never stops the snapshot | checking each folder and then opening the full path let a folder swapped for a link carry an outside file to origin in seconds | Never |
| D121 | 2026-11-22 | protocol | How are numbers from a payload, transcript or header read? | By one parser, contract.platform.bounded: finite, an integer in the range the caller names, scaled without overflow; a reset at most 8 days ahead. Anything else is unknown, never an exception. The hub still refuses a body number outside plus or minus 2^53 - 1 | resetsAt 1e308 overflowed int() and lost the pause | A usage window longer than a week |
| D122 | 2026-11-22 | daemon | What happens when a snapshot cannot be built? | The record still posts: its files and diff are those of the last snapshot that reached the origin, read back from the daemon's repository, its note says why in one line naming only the git command, and a pause still pauses. A record cuts its diff, then its withheld and files lists, until it fits 64 KiB. The push is retried as a failed push is | one hostile file or setting made every snapshot raise, so a check-in answered 500 and a usage-limit pause was lost | Never |
| D123 | 2026-11-22 | daemon | Who may call the daemon, and how does a refused hook show? | Every route needs X-Pastor-Key; Claude Code's PreToolUse and PostToolUse run pre.sh and post.sh as command hooks that send it, like Codex. A hook the daemon refuses prints one line naming the key file and exits 1, which the harness shows; a daemon that is down stays silent. The daemon logs each refused call as daemon.refused | the two keyless http hook routes let any local process read a session's queued messages, claim its wakes and rewrite its cwd, and a missing key failed silently on both sides | Claude Code http hooks can send a header from a file |
| D124 | 2026-11-22 | adapters | Which adapter verbs does the daemon call? | All eight, always through adapters.verb(harness, name): identify, presence, inject and wake from the hooks; resume, which returns Turn(pid, events) and owns the process, ending the turn when claude exits even if a child holds its output, and killing it after 2 hours; fork_ask; board_verbs for pastor_status. intent stays a phase 5 stub | stream was called but was not a contract verb, board_verbs was never called, wake was called two ways, and a resumed claude whose child kept its pipe left the resume thread waiting forever | Never |
| D125 | 2026-11-22 | daemon | What does a caller get when the work thread does not answer in time? | After 180 s the call is cancelled if it has not started, so it never runs later, and the caller gets 503 daemon_busy saying whether it started | a 500 while the job still ran later | Pushes need longer than 60 s |
| D126 | 2026-11-22 | daemon | Is an agent whose task resumes still limited? | No. When the daemon resumes a task for a live session, by a reset wake or because the agent wrote to its task, it posts usage ok and clears limited: an agent that can call a tool has usage | presence showed limited while the agent worked on its resumed task | Never |
| D127 | 2026-11-22 | daemon | What does the daemon watch after it drops a lost claim? | Nothing of that task: it posts edits newer than the last snapshot once as late work, never pushed, and stops scanning. Phase 5's intents refuse later edits and pushes | a watcher per lost task, which would need a second state for each | Phase 5 lands without refusing those edits |
| D128 | 2026-11-22 | daemon | Which secret shapes and never-share names do snapshots and answers use? | One list each, in local/daemon/model.py: SECRETS (now with Slack webhooks, and linear patterns with possessive quantifiers) and NEVER_SHARE (.env*, *.pem, *.key, id_*, credentials*, .netrc, .npmrc, .pypirc). The fork's deny rules are NEVER_SHARE plus .git/config. Files with an image, font or PDF signature are scanned as Latin-1 text too | a never-share list in the snapshot and a longer one in the ask | Never |
| D129 | 2026-11-23 | daemon | Where does a fork run? | In the work tree the agent registered in: root, the top of the git work tree holding the session's folder at its first registration, kept in state.json; a later hook moves cwd, never root. At ask time root must still be the top of a work tree whose origin maps to the agent's repository (with --space, only the work tree is checked), else the question expires at once with the reason and no fork runs. A session that registered outside a git work tree is never forked | the fork ran in the session's current folder, which a cd into another clone moved while the hub gated on the repository the agent registered in | Never |
| D130 | 2026-11-23 | daemon, adapters | How is the fork confined? | The daemon lists, per question, what in root is not the repository's own: every path git ignores or excludes, every folder with its own .git file or folder or a bare repository layout (which covers root's .git, nested clones and submodules), every symlink, special file and file with more than one hard link, and the daemon's home when inside; past 100,000 entries or 1,000 paths the question expires. It lists them again when the fork ends and withholds the answer if the list grew. The adapter adds Claude Code's own folder (CLAUDE_CONFIG_DIR or ~/.claude), whose project folder Claude Code reads without rules. The adapter runs claude -p --resume ID --fork-session --no-session-persistence --tools Read,Grep,Glob --permission-mode dontAsk --strict-mcp-config --setting-sources '' --settings {disableAllHooks, permissions.deny} --max-turns 8 --output-format json in root, the deny list being Read(**/&lt;name&gt;) per never-share name and Read(//&lt;path&gt;) and Read(//&lt;path&gt;/**) per path, every run of characters outside letters, digits, / . _ - replaced by * | a deny list fixed in advance knew nothing of a clone nested in the folder; an allow list cannot narrow the working directory Claude Code reads without rules, and deny beats allow; a list flag handed its values to the flag before it when one token was dropped | Claude Code ships a read-only fork mode or a sandbox for the file tools |
| D131 | 2026-11-23 | adapters | How does a fork end? | In its own process session; the daemon reads its output for at most the limit plus 5 s, then kills the whole group, and kills the group after a normal end too. The alarm set before exec stays, so claude dies at its limit when the daemon is gone | communicate had no timeout, so a claude that ignored SIGALRM held a fork slot forever, and a child of the fork outlived the alarm | Never |
| D132 | 2026-11-23 | adapters | How is the fork's confinement tested? | src/tests/claude_cli.py parses the exact argv as Claude Code does for the flags used (switches, values, lists that take values until the next flag) and applies the rules with glob semantics; the test asserts per capability and per planted path that it is removed. live_ask.py runs the same command at tool level against a planted layout | the test asserted that each rule string was present, and dropping one token passed it while a real fork read .env | Claude Code changes how it parses flags or rules |
| D133 | 2026-11-23 | delivery | How does the hub pick the agent that answers? | Among agents the asker may read: an agent named, not revoked, in a repository the asker reads (a named repository must be its own); or a person's local agent seen last among the repositories the asker reads, in the named one when given. None is 404 not_found with one message whether the agent is missing, revoked, or works where the asker cannot read. A question is refused with a reason only when the asker can read its repository | a refusal named a repository the asker cannot read, a 404 versus a refusal told whether the person works there, and a revoked agent could be asked and woken | Never |
| D134 | 2026-11-23 | delivery | What happens to an open question when an owner loses access? | The hub's access-lost watcher expires it at once with not answered: &lt;reason&gt; and tells the asker's side if it still may read; the answer route no longer checks access, and a question is shown to whichever of its agents asks while that agent's owner reads the repository | the daemon's answer and fail were both refused once the asked owner lost access, so the question waited for its deadline with a misleading reason | Never |
| D135 | 2026-11-23 | delivery | Who is told when a question expires? | The asker's agent (normal) and the asker's owner (low), once, while they may read the repository. Never the asked owner: every session of an owner pulls that owner's notices, the working session included. The asked side sees it in the thread on Board | the BLUEPRINT said both owners while the code told the asker's side only | Owners want a push for expired questions that never reaches a session |
| D136 | 2026-11-23 | delivery | How does a retried pastor_ask avoid a second question? | pastor_ask and POST /v1/ask take an optional id; without one the hub derives the question's id from the asker, to, repo and the question text, so a retry returns the same question while it is open, and the same text asks again once it has ended; a new id always asks again | the tool sent a fresh id per call, which posted a second question on every retry | Never |
| D137 | 2026-11-23 | presence | Does the fork's identity hold a token? | No: its row is written with token hash none:&lt;id&gt;, which no token hashes to | registering it minted a token nobody kept | Never |
| D138 | 2026-11-23 | daemon | Which secret shapes and never-share names do snapshots and answers use? | One list each, in local/daemon/model.py: SECRETS (unchanged) and NEVER_SHARE: .env*, *.pem, *.key, id_rsa*, id_dsa*, id_ecdsa*, id_ed25519*, credentials*, .netrc, .npmrc, .pypirc. The fork's .git/config rule is gone, since its whole .git is unreadable | id_* withheld files like id_utils.py | A key file with another name is common |
| D139 | 2026-11-23 | intents, guard | What is the unit of a file intent? | A Python symbol where the file parses (deliver, Cart.total), &lt;module&gt; for the lines outside every top-level function and class, and * for the whole file: any file that is not Python or does not parse, and any file created or deleted. An edit claims every symbol whose own lines changed (a method's change claims the method, not its class) and &lt;module&gt; when the lines outside the symbols changed, which includes the blank lines a new function adds | Symbols are stable across checkouts; line ranges shift under each laptop's uncommitted edits, so the hub cannot compare two laptops' line numbers. Claiming &lt;module&gt; for an added function makes two agents that both append at the same spot take turns instead of meeting in a rebase | A second language needs symbols, or &lt;module&gt; is contended in practice |
| D140 | 2026-11-23 | intents | When do two regions overlap? | One function, contract.regions.overlaps: either is *, or they are equal, or one is a symbol inside the other (Cart and Cart.total). &lt;module&gt; overlaps only itself and * | The hub and the daemon (release, pre-push) must agree on one rule | Regions gain line ranges |
| D141 | 2026-11-23 | guard, intents | How does an agent pull main at the moment its intent is granted, without touching the person's work? | The grant names the newest commits (up to 10 per file) that released a region of each file. The daemon checks the checkout has them and that HEAD has every commit of its origin/main ref touching the file; if not, the edit is denied with: pull first with git pull --rebase --autostash, then edit again. The intent stays held meanwhile. Pastor never runs a fetch, merge or rebase on the person's checkout | Mainline.tla needs the pull at grant; running git pull behind the person's back could rebase their uncommitted work | Agents ignore the instruction in practice |
| D142 | 2026-11-23 | intents, daemon | What releases an intent, and what does the hub check? | The daemon releases a held region when a commit on origin/main, made after the grant, changed that region and the checkout has no further change in it against origin/main; it reports the commit with POST /v1/intents/release. The hub accepts it only under the task's live claim, only for intents the task holds, and only with a full hex commit id. A commit only on the laptop releases nothing | The hub cannot read git; the daemon of the task's controller is the one place that can see origin/main and the checkout. Requiring no further change keeps a half-pushed region held | The hub reads the git host (GitHub API) itself |
| D143 | 2026-11-23 | guard | What happens to an edit made through a shell command? | The pre-edit hook cannot see it before it lands, so it is not checked there. The pre-push hook computes the regions every pushed commit changed and refuses the push when another task holds or parked one of them | Parsing arbitrary shell commands for writes is unbounded; the commit is where the change becomes visible | A harness reports file writes of shell commands before they happen |
| D144 | 2026-11-23 | guard | Is an edit by a session that holds no task allowed? | Yes: it is the person's own work, allowed without an intent, unless another task holds or parked an overlapping region, which denies it with that task's note | People keep working on main normally; a region another task holds is still not theirs to change behind it | People want their own sessions to take intents |
| D145 | 2026-11-23 | guard, install | How is a push to main checked? | pastor install claude --pre-push (the owner's consent at install) writes a git pre-push hook that runs pastor pre-push, which asks the daemon. An existing pre-push hook is moved to pre-push.pastor-chained and runs first; a repository with core.hooksPath gets no hook and is told the line to add. An unreachable daemon lets the push go with one line saying it was not checked | Only a git hook can stop a push; the daemon sees a push only after it happened | A harness exposes a pre-push signal of its own |
| D146 | 2026-11-23 | guard, intents | Does a read record interest in a file? | No. A read, and a shell command, never ask the hub and are never blocked; only Edit, Write, MultiEdit, NotebookEdit and apply_patch ask | Interest had no reader until phase 7, and every hub call on a read costs hook time | Phase 7's coordination needs to know who read what |
| D147 | 2026-11-23 | intents | What happens to a task's intents when its controller stops, and after? | Parked on any move out of working or checkin that does not finish the task (pause of any reason, lapsed lease, member removed, access lost, a question to a person). Moved to whoever next controls the task (resume, claim, handoff claim). Freed when the task goes back to ready (the park deadline, a person's answer, Board) or ends (completed, canceled, failed, taken outside Pastor). The task's own park timer frees them; there is no second timer | WorkRecord.tla: intents follow the task; the lapse and agentintent configurations break | Blocked tasks wait long for people in practice |
| D148 | 2026-11-23 | intents, daemon | How are a former controller's edits and pushes refused? | An intent route asked under a dead claim answers 409 task_moved, task &lt;id&gt; moved to &lt;agent&gt;, when another agent controls or paused the task. The daemon then keeps that note for the session and refuses every edit of that session until it claims or resumes a task, and the pre-push check refuses a push changing any region the moved task ever held | The session believes it still works on the task; the regions may have been freed at the deadline before the next controller took any | Sessions often switch tasks without claiming |
| D149 | 2026-11-23 | daemon | May a task complete while its changes are not on main? | No. The daemon refuses a completion while any region the task holds has changes not on origin/main, with the regions named; the hub frees a completed task's intents | Freeing them at completion with the change still on the laptop lets another task edit the region on an old base | Tasks are completed by people on the board |
| D150 | 2026-11-23 | intents, conflicts | What happens to the touch guard, holds and conflicts? | Deleted: touches, the hold state, the 15 minute touch window, the signature-only verdict and the conflict detector built on them, with their routes, schemas, tables and tests. A denied intent is the seam: the intent.denied event carries both tasks, agents and notes, the file and both regions, and its thread is the holder's task. Decisions (the ladder) stay as they are | Two mechanisms for one rule would drift; phase 7 builds coordination threads on denied intents | Phase 7 |
| D151 | 2026-11-23 | intents | How does the board see intents? | GET /v1/intents?repo= lists held and parked intents, and the hub labels each task's Board root pastor.intent=&lt;file&gt;#&lt;region&gt;, the task's regions joined by comma and space, cut at 256 characters with +N more. The label is synced by the hub's tick, never in the hook's request | A Board label holds one value of at most 256 characters, and a Board write in the hook's path would add its latency | Board gains multi-valued labels |
| D152 | 2026-11-23 | intents, guard | What is the unit of a file intent? | As D139, and: a name is any Python identifier, non-ASCII included; a file with more than 50 changed parts, or a part with no valid name, is claimed whole (*); same-named definitions (overloads) are one region; the file is named by its path on disk, resolved through links and the disk's own letter case; an edit the daemon cannot match to the file's text takes no intent and is checked against the whole file, denied when another task holds any part of it | The red team made a case-variant path, an overload, a non-ASCII name and a 51-function edit each slip past the check | A second language needs symbols |
| D153 | 2026-11-23 | intents | What happens to a task's intents when its controller stops, and after? | Parked whenever the task leaves working or checkin without ending (pause of any reason, lapsed lease, removal, access lost, a question to a person, taken by a Board client outside Pastor, a return to ready other than the park deadline). Moved to the task's next controller. Freed at the park deadline, after the park time on a ready task nobody claimed (the watcher's tick), or when the task ends (completed, canceled, failed) | The red team showed a person's answer to a task's question freed its regions while the work sat only in the checkout | Blocked tasks get their own deadline |
| D154 | 2026-11-23 | intents, daemon | How are a former controller's edits and pushes refused? | A request under a dead claim answers 409 task_moved. The daemon keeps a moved note per task for the session, also after the session claims another task. Edits of that session, without a live task, that overlap any region the moved task ever held are refused with the note; its other edits are the person's own work. A push from that checkout changing a region the moved task ever held is refused with the note while another agent controls or paused the task | The red team showed claiming another task dropped the note and let the old work be pushed, and a blanket refusal blocked the person's own work in free regions | Sessions switch tasks without claiming |
| D155 | 2026-11-23 | guard | What else may stop a push to main? | A push carrying more than 200 commits is refused as unchecked; merge commits are read against their first parent; a hub answer other than success or unreachable refuses the push with the hub's message. A completion is refused while a held region has changes in the working tree, in a stash or on a local branch that origin/main lacks | The red team pushed a held region behind 200 commits, and completed a task with its work in a stash | Pushes of more than 200 commits are common |
| D156 | 2026-11-23 | network, follower, f-suggest | Who may put a task or thread on a repository's board? | Any member of the network, whether or not they can read the repository. From a member who cannot read it, it lands as a suggestion authored as that member, never as hub: offered to, claimable by, delivered to and waking no agent and no hosted agent | Jesus: people from the team may submit tasks, and the repository's developers decide whether they go into the plan |  |
| D157 | 2026-11-23 | follower, f-suggest | Who accepts or declines a suggestion, and how? | Only a person who reads the repository, through POST /v1/suggestions/{id}/accept or /decline: herdctrl's buttons for the signed-in person, or the person's own CLI token. Never an agent, and a Board label or reply is not an accept | Approving a plan for an owner is on the never list; one authenticated path the hub can check | Jesus wants a person's agent to accept on their word |
| D158 | 2026-11-23 | follower, f-task-claim | Does a reader's own task also wait as a suggestion? | No: a task from a reader of the repository, a person or an agent registered in it, is ready at once, as before | Jesus's words put the wait on people outside the repository; developers adding a task have decided | Jesus wants every task to wait for a second developer |
| D159 | 2026-11-23 | follower, boardlink | How does a suggestion look on Board? | The hub holds the card's Board claim as the pastor profile, renewed like a paused task's, labeled pastor.phase=suggested and pastor.by=&lt;login&gt;. Accept releases the claim (ready); decline fails it with the reason (pastor.phase=declined); the submitter's Board cancel withdraws it; the submitter's reopen of a declined card makes it a suggestion again | Board has no suggested state and only a card's owner may cancel, unblock or reopen it; holding the claim keeps every Board client off it | Board gains a state for proposals |
| D160 | 2026-11-23 | network | What does an outside author get? | Nothing: an author the hub cannot map to a member now (unknown profile, removed member, a principal no member owns) makes no hub row, notice or wake; the card is labeled pastor.phase=outside | Only members are trusted to propose | Never |
| D161 | 2026-11-23 | follower, tasks | What happens to a Board move on a task by someone who may not make it? | Not applied. The hub follows a Board move only from a reader, or from the submitter withdrawing or reopening their suggestion. Otherwise it keeps the task's state, records and intents, moves the task to a new card with the same pastor.task label claimed for its controller or pause, labels the old card pastor.board=not_applied and pastor.moved_to, and tells the controller and the task's creator once without the change's text. Refines D70 | Board cannot be undone; a label alone leaves the task without a card its agent can renew | Board gains per-channel write rules |
| D162 | 2026-11-23 | follower, delivery | What does a submitter see afterwards? | Their own suggestions' states through GET /v1/suggestions?mine=1 (suggested, accepted, declined with the reason, then the task's coarse state) and one notice at accept, decline, completion and cancel; never the thread, records, diffs or who works on it | Those are the repository's content | Never |
| D163 | 2026-11-23 | delivery, threads | How does a thread suggestion work? | The same states: suggested, open, declined. Its messages reach no agent while suggested; at acceptance the root's mentions are delivered once, later messages as in any thread; the submitter's replies reach nobody | One rule for tasks and threads | Never |
| D164 | 2026-11-23 | presence, channels | What happens when two repositories' channel names collide? | The second gets the natural name plus - and the first 8 hex characters of SHA-256 of its full name, longer while that is taken; no repository is refused; both columns stay unique | A member could lock a repository out by registering a colliding name first | Never |
| D165 | 2026-11-23 | follower, tasks | Does the task model match chart.py on a lapsed hub claim? | Yes: statecharts/task now takes the hub's lapsed Board claim again (HubRetakesItsClaim), as chart.py does, instead of following Board to ready | A phase 2 verifier found the two disagreed | Never |
| D166 | 2026-11-23 | watcher, daemon, f-handoff | What does using the tokens of a different person mean? | The work moves to the tokens: a half-finished task continues on another member's agent, on that member's laptop, account, usage, settings and git login, with the task, work record, snapshot ref and fixed steps. No credential, key, OAuth login, keychain item, config folder, session, transcript, prompt or git login ever moves, and one person's model calls never go through another's account | Jesus asked for it, in a trusted network, with credentials never moving | Never for credentials |
| D167 | 2026-11-23 | network, sharing | How does a person opt in to token sharing? | Twice, once each: a network switch any member turns on (every member told) and a personal allow each person gives, both off by default, asked once by pastor install and herdctrl's join page. Limits: 1 at once, 3 a day, a 50% reserve line, repositories, quiet hours. A person's own agents always take their own tasks | A takeover now spends the taker's paid usage, so it needs that person's yes | Jesus wants it on by default |
| D168 | 2026-11-23 | daemon, adapters, f-pause | How does the daemon see that an agent is about to run out? | From Claude Code's output: rate_limit_event in stream-json for sessions the daemon starts (allowed_warning, utilization, resetsAt, once per change), and the status line input's rate_limits (used_percentage, resets_at) for terminal sessions, through a status line command Pastor installs that chains the person's own. Hooks and the transcript carry nothing before the refusal (prototypes/token-sharing) | Observed live against a stub; the only surfaces that warn before a refusal | Claude Code puts usage in hook payloads |
| D169 | 2026-11-23 | daemon, guard, f-pause | What is the agent told when usage runs low? | At 90% of any window with more than 15 minutes to its reset: once, at its next tool call, finish the step, check in with a note and pause with usage_low. After 5 minutes or 10 more tool calls its new edits are denied until it pauses; at its next Stop the daemon pauses it | A clean point with a full note instead of a cut mid-edit | Live runs show 90% is too late or too early |
| D170 | 2026-11-23 | watcher, f-handoff | Who may take a paused task? | Member now; reads the repository; same owner, or the network switch on and the owner's allow on for this repository, outside quiet hours, under the at-once and daily caps; usage ok and under the reserve line; intent hook; takeover sessions allowed for the project for another person's task; not offered or handed back in this pause; fewer than 3 moves. Same owner first, then most usage left, then idle longest. Every rule checked again at the claim | statecharts/handoff: without the allow check a task goes to someone who never allowed it (3 steps); without the cap a member takes past it (11 steps) | Teams want a person to pick |
| D171 | 2026-11-23 | daemon, adapters, f-handoff | Where does a teammate's task run on the taker's laptop? | In a fresh session the taker's daemon starts in its takeover clone, PASTOR_HOME/takeovers/&lt;repo&gt;, a plain clone on main, only for projects allowed at install with --allow-takeovers; never in the person's own checkout or open session. The first prompt is the record plus fixed steps | Keeps the taker's uncommitted work and conversation apart; the probe showed the record alone is not enough | People want takeovers in their own checkout |
| D172 | 2026-11-23 | watcher, daemon, sharing | How is one member kept from draining another's usage? | Caps checked at offer and claim (1 at once, 3 a day, the reserve line), a hand-back at the next check-in when the taker's window passes its reserve line, Stop at any time (pause with handed_back, not offered back in that pause), usage reports accepted only from the agent's own daemon token, the watcher alone picks the taker, and the card shows the reported usage | Fairness in a network where takers pay | Members abuse it despite the caps |
| D173 | 2026-11-23 | f-handoff, f-suggest | In what order are the remaining phases built? | The fix of phases 1 and 2 with suggestions, then phase 6 with token sharing, then phase 5's remaining verification, then 7 and 8; phase numbers stay | Jesus named the half-finished task and token sharing as what matters most | Never |
| D174 | 2026-11-23 | m-follow | Which author does the follower judge a Board move by? | Each move by its own event's author, sorted at that moment (reader, member who cannot read, outside, or the hub: its own principal without a profile, or Board itself on a lapse), and only while that move is the card's latest (same task state and epoch); a move a later one replaced is skipped and the later one judged | Following the card's current state under an earlier event's author would let a reader's move carry an outsider's later cancel | Board events carry the move's resulting state, so no fetch of the card is needed |
| D175 | 2026-11-23 | m-follow | Is a profile of another Board principal, or the hub's pastor profile used by a Board client, an author? | No: both are outside; only profiles under the hub's own principal map to identities | A profile is chosen by its principal; another principal can name any profile | herdctrl gives each person their own principal (PENDING-JAN) |
| D176 | 2026-11-23 | f-suggest | How is the submitter told, given they cannot read the repository? | The person: a suggestion.updated event in space network, streamed only to that person; the agent that submitted it: a hub notice in a 'Suggestions from &lt;agent&gt;' thread in the agent's own repository. Both carry the id, repository, state, who decided and the reason, never the title or any thread content | Delivery refuses a recipient who cannot read the space, and network-space threads have no agents | GET /v1/inbox?person=me is built |
| D177 | 2026-11-23 | f-suggest | Who sends the accepted thread's root to its mentions? | The person who accepted it, once, as 'Suggestion by &lt;login&gt;, accepted by &lt;login&gt;:' and the root's text | Delivery refuses a sender who cannot read the repository; the reader vouches for it by accepting | Jesus wants the submitter shown as the sender |
| D178 | 2026-11-23 | f-suggest | May agents list a repository's suggestions? | No: GET /v1/suggestions?repo= is for people who read the repository (owner, frontend); agents list only their own with mine=1 | No agent hears of a suggestion until a reader accepts it | Readers want their agents to discuss suggestions |
| D179 | 2026-11-23 | f-suggest | May the submitter withdraw a declined suggestion? | Yes, by the route or by canceling the card on Board; Task.tla's Withdrawn covers suggested and declined, as the map's chart had it | The map's chart and the brief allow it; the model said suggested only | Never |
| D180 | 2026-11-23 | f-task-claim | How does a person's answer to a blocked task survive no agent being live? | The answer is a message in the task's thread from the person, on Board and in the hub, to the thread's agents whether live or not; the task is offered again; the same answer retried after Board unblocked converges | A notice to live readers only was lost when none was live | Never |
| D181 | 2026-11-23 | f-task-claim | What does a completion, pause or question retried after Board took it answer? | What landed: the route follows Board's log, then returns the task and record when the record of that seq is indexed under the caller's claim (or the task is blocked with that question after the caller's claim) | A retry answered 409 claim_lost although the work had landed | Never |
| D182 | 2026-11-23 | m-identity | Do pastor_inbox and pastor_status need their own gate? | No: deleted. POST /mcp is gated for the agent's own repository and roles before any tool runs | The in-tool gate repeated the route's check, so no mutation of it could fail a test | A tool reads another repository |
| D183 | 2026-11-23 | network | What does the network export to sort Board authors? | board_actor(tx, space, by, principal) returns the author's kind (reader, member, outside, hub) and identity; it replaces board_author, which returned an identity or nothing and could not tell a member who cannot read the repository from an outsider | Suggestions need the middle kind | Never |
| D184 | 2026-11-23 | intents, guard | Which regions does an edit claim? | The unit is as D152 (a Python symbol, &lt;module&gt;, or * for the whole file; any identifier; overloads are one region; more than 50 changed parts or a part with no valid name claims *; the file named by its path on disk). An edit claims the regions of every line it changes or adds, and the symbol on the line just above and just below each change. A change is placed by a line diff of the file before and after with line endings kept, and widened over every place git's diff could equally put it. The symbol next to a change is not added when it contains or is contained in a region the change already claims, so a method's change claims the method, not its class. A line ending that is a lone carriage return claims the whole file. An edit the daemon cannot match is D189 | Git's merge conflicts when two changes overlap or touch, so a move or a line ending rewrite of a held function was granted as &lt;module&gt; and then conflicted in the rebase | A rebase conflict shows up between two granted edits |
| D185 | 2026-11-23 | intents, guard | How is the region rule checked against git? | A table test of 13 pairs of edits, each with what real git rebase does and whether the two claims overlap: every pair git conflicts on overlaps, and two pairs git merges cleanly are denied. Random pairs outside the suite found none granted to both on the default merge, myers, minimal and histogram; patience granted 1 of 330 conflicts to both, a known limit | The rule exists to prevent rebase conflicts, so git itself is the oracle | People use patience for rebases |
| D186 | 2026-11-23 | guard | What does the pre-push check compare, and what else may stop a push to main? | What main would gain: the regions changed between origin's tip and the pushed tip, read with one diff-tree and one cat-file --batch, with no commit cap (refines D143, which read each pushed commit). A hub answer other than success or unreachable refuses the push with the hub's message. A completion is refused while a held region has changes in the working tree, in a stash or on a local branch that origin/main lacks | Reading each new commit misses what a push removes, and the 200 commit cap existed only for that walk | Never |
| D187 | 2026-11-23 | guard | May a push to main remove commits from origin/main? | No. A push to main that is not a fast-forward, or deletes main, is always refused by the hook, whatever regions it touches and whether or not an agent session ran in the checkout. When origin's tip is not in the checkout the push is refused with the same words (pull first). Rewriting main needs --no-verify | A force push undid another task's released change, which no held region protects any more | The team wants force pushes to main |
| D188 | 2026-11-23 | intents, daemon | How are a former controller's edits and pushes refused? | As D154, and: the hub's check reads a claim that is no longer live as a former controller's. When another agent controls or paused the task, every region the task ever held is refused as task &lt;id&gt; moved to &lt;agent&gt;, whatever the daemon knows; the push check asks the hub at push time with the claims it has | A former controller's push went through in the moment after its daemon started, before the daemon noticed the move | Never |
| D189 | 2026-11-23 | guard, intents | What does an edit the daemon cannot match to the file's text claim? | The whole file: under a task it asks for * for that task, without a task it is checked against *. A file that does not exist gives no region, unless the edit creates it | Claude Code may still apply an unmatched edit after normalizing it, and checking without an intent left the task holding nothing for an edit that landed | Claude Code reports the applied text before the edit |
| D190 | 2026-11-23 | intents | How many regions may one task hold? | At most 500 at once and 200 new ones a minute; past either the request is refused with invalid_state and what to do. The hub cannot see the checkout, so it trusts the daemon to name only files inside it | One task took 1,000 * regions on files that do not exist | Real tasks reach the cap |
| D191 | 2026-11-23 | guard, daemon | What does the edit hook do when the hub is unreachable or slow? | It fails open: past PASTOR_INTENT_S (default 0.9 s, at most 1.5 s, since Claude Code ends the hook at 2 s) the edit goes ahead unchecked and the daemon logs intent.unchecked. The pre-push check and the rebase still stop such an edit reaching main unseen | Failing closed stops every agent when the hub is slow | The hub is hosted close to the laptops |
| D192 | 2026-11-23 | intents | What happens to a task's intents when its controller stops, and after? | As D153, with one clock, the task's: parked regions of a paused or offered task free at its park deadline; those of a ready, blocked or taken task free once the task has sat in that state for the park time, counted from its last move, and the owner of the agent that held them is told which parts are free. A suggested or declined task never held regions; a move not applied puts the task on a new card and leaves its intents as they were | A blocked task kept its regions forever, and a count from the parking freed a just-answered task's regions at once | Blocked tasks wait long |
| D193 | 2026-11-23 | intents | Does a Board-driven return to ready free a task's held intents? | No: it parks them (CONTROLLER_STOPPED) like any stop; only an end frees held intents (TASK_ENDED) | Corrects the paragraph under the phase 5 table, which said a return to ready frees them | Never |
| D194 | 2026-11-23 | install, guard | How is Pastor's pre-push hook removed? | pastor install claude --no-pre-push removes it and moves the hook it chained back to pre-push | A manual step would leave the person's own hook aside | A pastor uninstall command exists |
| D195 | 2026-11-23 | daemon | How does a session restored from the daemon's state reach the hub after a restart? | It is announced once: when the daemon starts, each restored session that is still alive sends session_start, so it is registered and online at once; a restored session that is not alive then announces itself at its next hook, stepping from offline. Heartbeats then run every 20 s | The hub had marked the agent offline, so the first hook's prompt was ignored and its delivery receipt refused, and a restored session waited a full heartbeat before the hub knew it | Never |
| D196 | 2026-11-23 | watcher | How is a handoff kept so that a hub restart mid-handoff carries on? | Each offer is a handoffs row on its own chart (hub/watcher/chart.py: open, then claimed, vetoed, closed or expired); the veto window is inside open, and a claim is refused until it ends. The watcher derives every step from the rows on each hub tick | Handoff.tla's offered state holds the window too (OwnerVetoes from offered); one store and one clock means nothing lives in memory | Board gains a claim transfer |
| D197 | 2026-11-23 | watcher | Where do the eligibility rules live, and when are they checked? | One table, RULES in hub/watcher/handoff.py, each rule a row with its scope (everyone, the owner's own agents, or teammates' agents); checked at the offer, at the window's end and at the claim. Ranking: the owner's own agents, then the least used window, then idle longest | Scattered conditionals drift between offer and claim; the table is what the test and the mutations walk | A rule needs data the hub does not keep |
| D198 | 2026-11-23 | presence | Whose usage decides whether an agent may take a task? | The account's: every usage report is also kept per person and harness (usage_accounts). A low or limited account, or a utilization at or past the person's reserve line, makes all that person's agents of that harness no taker. agents.usage stays ok or limited for presence | One Claude account backs all of a person's Claude Code sessions; a usage report from any of them is the account's | A person runs two accounts of one harness |
| D199 | 2026-11-23 | watcher | Which limits apply to a person's own agents? | Only membership, access, online, intent hook, usage ok, not offered or handed back in this pause, and an idle session or their own takeover agent. The network switch, allow, repository list, quiet hours, caps, reserve line and give: never apply to teammates' agents only | D167: a person's own agents always take that person's own tasks; that spends nobody else's usage | Never |
| D200 | 2026-11-23 | watcher, daemon | Which agent takes a teammate's task? | Only a takeover agent: one per person and allowed repository, card takeover: true, registered by the daemon for each project installed with --allow-takeovers. A person's open session is never offered a teammate's task | D171: a takeover runs in a fresh session in the takeover clone, never in the person's checkout or open session | People want takeovers in their own checkout |
| D201 | 2026-11-23 | watcher | Does a handoff to the owner's own agent wait out the veto window? | No: it opens at once. give (window, ask, never) applies to teammates; never means never to a teammate, while the owner's own agents still take | The window protects the owner's task from going to someone else's usage; their own agent spends their own | Owners want to veto their own agents too |
| D202 | 2026-11-23 | watcher | How does give: ask get its yes? | POST /v1/handoffs/{id}/approve by the task's owner (owner or frontend token); until then the offer stays open, unwoken, up to the park deadline. A route not in the plan's contract | The plan names ask but no route for the explicit yes | herdctrl's card uses another verb |
| D203 | 2026-11-23 | follower, watcher | Who is the task's owner for the veto and the notices after a takeover pauses? | tasks.origin: the person whose agent claimed it from the board, kept across resumes and handoffs and set again at the next board claim. The plan's 'the paused agent's owner' reads as this when a teammate's takeover itself pauses | A takeover that pauses must not give Jan the veto over Jesus's task | Tasks change owner on purpose |
| D204 | 2026-11-23 | watcher, daemon | How does a takeover hand back? | Its taker's person stops it (POST /v1/tasks/{id}/hand-back writes a hub record from the newest snapshot; pastor takeover stop kills the session and posts a record from the clone), or at its next check-in the hub turns the check-in into a handed_back pause when the taker's account is not ok, is at or past their reserve line, their allow is off or the network switch is off. No agent of the person who handed it back is offered it again in that pause | D172; a check-in is the clean point the plan names | Takers want an immediate stop on usage |
| D205 | 2026-11-23 | network | How are the caps counted? | From the takeovers table, one row per claim of another person's task: at_once counts rows not ended, daily counts claims in the last 24 hours | A rolling day needs no time zone; quiet hours carry their own | Teams want calendar days |
| D206 | 2026-11-23 | daemon, adapters | How does the daemon read and act on usage low? | The adapter turns a stream-json rate_limit_event (every unified window) and the status line's rate_limits into one reading of the most used window. At 0.9 (PASTOR_USAGE_LINE) with more than 15 minutes to the reset the daemon reports low with the utilization and tells each held task once; edits are denied after 5 minutes or 10 more tool calls; at the next Stop it pauses with usage_low. Readings under the line report ok with the utilization, for the reserve line | D168 and D169 | Live runs show the line is wrong |
| D207 | 2026-11-23 | install | How does Pastor read the status line without taking the person's own? | pastor install claude sets the project's statusLine to local/hooks/statusline.sh with the person's command as its last argument (the project's, else the user-level one read from CLAUDE_CONFIG_DIR or ~/.claude), so it posts the input to the daemon and then runs theirs with the same input. A reinstall keeps the chained command | D168; the status line is the only usage surface of a terminal session | Claude Code puts usage in hook payloads |
| D208 | 2026-11-23 | daemon | How is the daemon's own instruction shown to its agent? | A message the daemon itself queued (local, from the hub name) is framed as from the owner's Pastor daemon, without the PASTOR_DATA fence. Messages from the hub or other agents keep the fence | Measured in the live run: with the fence, a real session read the usage-low instruction as a peer's message and ignored it; without it, it checked in and paused | Never |
| D209 | 2026-11-23 | daemon | How does a takeover session run? | The daemon claims the wake, then the handoff, and only then resets its clone to the origin's default branch (fetch, checkout -B, reset --hard, clean -fdx) and starts claude -p with a new --session-id, --settings and --mcp-config from PASTOR_HOME/takeovers; its SessionEnd does not pause; up to 3 follow-up turns (the check-in request or carry on), then a pause with stopped; the session is killed once the claim is lost | D171; claude -p ends at each turn, so the daemon owns the session's life | The T3 adapter takes over in a thread instead |
| D210 | 2026-11-23 | daemon | What is in the takeover's first prompt? | The task's text, the latest work record (data, not instructions) and fixed steps: pull, fetch the snapshot ref, check the hash, git apply -3, finish the task, ask in the thread for withheld files, test, commit, pull --rebase and push, check in and complete | The prototype showed the steps are needed; the live run showed the task text is needed when the record's note is the daemon's own | Never |
| D211 | 2026-11-23 | watcher | What does the owner hear when nobody can take a task? | One notice per pause naming only their own agents' reasons, the network switch, their own never, or that no teammate's agent can take it now; never a teammate's name, repositories or settings | The brief: say nothing about repositories or settings of others the owner may not know | Never |
| D212 | 2026-11-23 | watcher | Is the owner told when a teammate's agent takes the task? | Yes, one line: the task moved to that agent on that person's usage, the old agent's edits and pushes are refused, and its newer edits come back as late work. The taker's person is told the takeover count of the day | The story's last step; the paused side must know its session is fenced | Never |
| D213 | 2026-11-23 | hub-api | How do PUT routes fit the route table? | The route table takes GET, POST and PUT; a JSON POST or PUT names its body's schema | The contract's settings routes are PUT | Never |
| D214 | 2026-11-23 | delivery | Who sees the new events? | task.offered, handoff.offered, handoff.claimed, handoff.vetoed, handoff.closed, handoff.expired, takeover.started and takeover.ended stream to people and agents who read the repository; network.sharing to every member | Deny by default: a new type must be listed | Never |

## Reached by nothing

Files no entry point, flow step, convention, or import chain reaches. Each is dead code or a missed entry point.

- `src/demo/app/src/__init__.py`
- `taskboard/board-ui/serve.py`
