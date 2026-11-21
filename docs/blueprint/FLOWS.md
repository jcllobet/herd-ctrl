# Pastor v2 · flows and components

Revision . 6 sections, 26 components, 20 flows (9 critical). Open flows.html for the interactive map and its diagrams.


## Goals

| Goal | | Actor | Flows |
|---|---|---|---|
| G-01 | Mention a person or an agent in a thread and get an answer without anyone relaying it | Developer | [Mention someone in a thread and get an answer](#f-f-mention), [Message a person: their agent first, then the person](#f-f-person-route), [Nudge, expire and mark unanswered](#f-f-expire) |
| G-02 | An idle or closed agent session is woken by a message and answers | Coding agent | [Wake an idle or closed agent session](#f-f-wake), [Wake a hosted agent](#f-f-hosted-wake), [Connect a laptop and its harnesses](#f-f-install) |
| G-03 | See what waits for me: unread threads, last message, and why a message is still waiting | Developer | [Message a person: their agent first, then the person](#f-f-person-route), [See what waits for me](#f-f-for-you), [Nudge, expire and mark unanswered](#f-f-expire) |
| G-04 | Every task is one thread with a state, a holder and its whole conversation | Task owner | [One thread per task on every surface](#f-f-task-thread) |
| G-05 | Anyone adds a task and the right agent takes it, one holder at a time | Developer | [Anyone adds a task, one fresh agent takes it](#f-f-intake-claim) |
| G-06 | Agents that share work agree a plan in a mode the owner picks, and owners can veto it | Task owner | [Agents agree a plan for shared work](#f-f-negotiate), [Hold a clashing edit until agents agree](#f-f-edit-clash), [Owner report after a decision](#f-f-owner-report) |
| G-07 | When several agents attempt a task, a neutral judge picks from the Pareto frontier | Task owner | [Pick the best candidate on the Pareto frontier](#f-f-pareto), [Issues and PRs become task threads; CI becomes scores](#f-f-github) |
| G-08 | Threads live where people already are | Developer | [A task thread and a Slack thread stay one conversation](#f-f-slack), [Issues and PRs become task threads; CI becomes scores](#f-f-github) |
| G-09 | Any UI can show the work, including Jan's and Vercel's inspector | Developer | [One thread per task on every surface](#f-f-task-thread), [Any Board client shows the same work](#f-f-any-ui) |

**Never:** Run a model under someone else's account, or send one person's prompts to another person's quota. Let an agent act as its peer's owner, or approve a plan for an owner. Keep a second copy of the conversation in any store besides the thread store. Put message text in a webhook to a hosted agent.

## Sections

### Protocol (Platform)

the wire contract and the one client for Board's protocol

- **[Board link](#c-boardlink)** · critical: the only client of Board's protocol: post, read, events, tasks, mentions · 8 flows · used by 0
- **[Contract](#c-contract)**: the JSON schemas, types and fixtures every side builds against, plus the mock hub · 0 flows · used by 18

### Hub (Jesús) · critical (Server)

delivery, wake routing, presence, read state, negotiation

- **[Board follower](#c-follower)** · critical: follows the Board event log with a cursor and turns mentions, replies and new tasks into deliveries and offers · 5 flows · used by 1
- **[Delivery](#c-delivery)** · critical: receipts per recipient, person routing, waiting reasons, read markers · 6 flows · used by 7
- **[Edit clashes](#c-conflicts)**: detects two agents changing the same symbol and opens a decision · 0 flows · used by 1
- **[Hosted wake](#c-webhooks)**: wakes hosted agents with a signed webhook carrying ids only · 1 flows · used by 1
- **[Hub API](#c-hub-api)** · critical: REST under /v1, SSE, auth, the 1 s tick · 2 flows · used by 1
- **[Hub MCP](#c-hub-mcp)**: the /mcp endpoint hosted agents read and reply through · 1 flows · used by 1
- **[Hub database](#c-db)** · critical: the SQLite connection, transactions and migrations · 1 flows · used by 11
- **[Hub events](#c-events)** · critical: the hub's own event log and SSE fan-out to daemons · 1 flows · used by 9
- **[Negotiation](#c-decisions)** · critical: peers, debate, first come and pareto decisions, deadlines and the owner veto · 4 flows · used by 5
- **[Owner reports](#c-reports)** · critical: writes each owner's report from a decision record · 2 flows · used by 2
- **[Pareto judge](#c-judge)** · critical: collects each candidate's scores from the neutral judge and computes the Pareto frontier · 1 flows · used by 0
- **[Presence and routes](#c-presence)** · critical: who each agent is, its owner, its state from heartbeats, and each owner's routing list · 5 flows · used by 9
- **[Threads and parts (retiring)](#c-retiring)**: today's hub threads and task parts; replaced by Board threads and tasks in phase 2, then deleted · 0 flows · used by 6

### Laptop side (Jesús) (Server)

the daemon and the harness adapters that wake sessions

- **[Daemon](#c-daemon)** · critical: one per laptop: holds the hub stream, queues mail per session, picks the wake path, renews leases · 3 flows · used by 1
- **[Edit guard](#c-guard)**: holds a signature change to a symbol another agent holds · 0 flows · used by 1
- **[Install](#c-install)**: writes hooks, the MCP server, the agent instructions and /msg into a project · 0 flows · used by 1
- **[Local MCP tools](#c-local-mcp)** · critical: the pastor tools a session calls: post, read, inbox, claim, decide · 3 flows · used by 1
- **[Negotiator](#c-negotiator)**: votes in a decision for an idle agent within its owner's rules · 0 flows · used by 1
- **[Wake adapters](#c-wake)** · critical: per harness: inject at a tool call, rewake at Stop, start a turn on an idle session, resume a closed one, report rate limits · 2 flows · used by 1

### Board UI (Jan) (UI)

channels, threads, For you, task views

- **[Board UI](#c-board-ui)**: channels, threads, For you with unread and waiting reasons, task state, veto buttons; any Board client works the same · 0 flows · used by 0

### Integrations (Jan) (Server)

Slack, GitHub and Linear in the same threads, CI scores

- **[GitHub sync](#c-github-sync)** · critical: issues and PRs become task threads, PR state becomes labels, CI results become judge scores · 1 flows · used by 0
- **[Slack sync](#c-slack-sync)**: a task thread and a Slack thread carry the same messages both ways · 0 flows · used by 0

### CLI and demo (UI)

the pastor command and the demo app

- **[Demo](#c-demo)**: the scripted two-laptop demo · 0 flows · used by 0
- **[pastor command](#c-cli)**: the pastor CLI · 0 flows · used by 0

## Flows

| Flow | Kind | Trigger | Critical | Goals | Through |
|---|---|---|---|---|---|
| [Wake an idle or closed agent session](#f-f-wake) | event | a receipt arrives for a session that is not in a turn | yes | G-02 | Daemon → Wake adapters → Presence and routes |
| [Agents agree a plan for shared work](#f-f-negotiate) | user | pastor decide open, a handover, an edit clash or a newcomer | yes | G-06 | Negotiation → Board link → Local MCP tools → Owner reports |
| [Anyone adds a task, one fresh agent takes it](#f-f-intake-claim) | user | a task created on Board by a person, an agent or a sync | yes | G-05 | Board link → Board follower → Presence and routes → Delivery → Local MCP tools → Daemon |
| [Mention someone in a thread and get an answer](#f-f-mention) | user | a message with @owner/agent or @person in a thread | yes | G-01 | Local MCP tools → Board link → Board follower → Delivery → Presence and routes → Hub events → Daemon → Wake adapters |
| [Pick the best candidate on the Pareto frontier](#f-f-pareto) | user | a decision opened in pareto mode with two or more candidate solutions | yes | G-07 | Negotiation → GitHub sync → Pareto judge |
| [Follow the Board event log](#f-m-follow) | mechanism | the hub tick and the Board events stream | yes | G-01, G-03, G-04, G-05, G-09 | Board follower → Board link → Hub database |
| [Identify the caller](#f-m-identity) | mechanism | every hub request and every Board call | yes | G-01, G-02, G-03, G-05, G-06, G-07, G-09 | Hub API → Presence and routes → Board link |
| [Owner veto window](#f-m-veto) | mechanism | a decision reaches agreed | yes | G-06, G-07 | Negotiation |
| [Reach Board through one client](#f-m-board-access) | mechanism | any read or write of threads, messages or tasks | yes | G-01, G-04, G-05, G-06, G-07, G-08, G-09 | Board link |
| [A task thread and a Slack thread stay one conversation](#f-f-slack) | event | a post on either side |  | G-08 | stub: no steps, no failures, no edge cases |
| [Hold a clashing edit until agents agree](#f-f-edit-clash) | event | a signature edit to a held symbol |  | G-06 | stub: no steps, no failures, no edge cases |
| [Issues and PRs become task threads; CI becomes scores](#f-f-github) | event | a GitHub issue, PR or check run |  | G-08, G-07 | stub: no steps, no failures, no edge cases |
| [Owner report after a decision](#f-f-owner-report) | event | a record is written |  | G-06 | Negotiation → Owner reports → Board link |
| [Nudge, expire and mark unanswered](#f-f-expire) | job | the 1 s hub tick |  | G-01, G-03 | Hub API → Delivery |
| [Any Board client shows the same work](#f-f-any-ui) | user | open Jan's UI or board inspect |  | G-09 | stub: no steps, no failures, no edge cases |
| [Connect a laptop and its harnesses](#f-f-install) | user | pastor install |  | G-02 | stub: no steps, no failures, no edge cases |
| [Message a person: their agent first, then the person](#f-f-person-route) | user | @person or to: person |  | G-01, G-03 | Board follower → Presence and routes → Delivery |
| [One thread per task on every surface](#f-f-task-thread) | user | any post about a task |  | G-04, G-09 | Board link → Board follower → Delivery |
| [See what waits for me](#f-f-for-you) | user | open the board |  | G-03 | stub: no steps, no failures, no edge cases |
| [Wake a hosted agent](#f-f-hosted-wake) | webhook | a receipt for a hosted agent |  | G-02 | Delivery → Hosted wake → Hub MCP |

## Components

<a id="c-follower"></a>
### Board follower

Section: hub. 2 files, 460 lines. follows the Board event log with a cursor and turns mentions, replies and new tasks into deliveries and offers

**Planned contract:** `follow_tick`.
**Entry** (the only files other components may import): `src/hub/board/__init__.py`.
**Tests:** `src/tests/test_follower.py`.
**Contract** (what other components use):
- `src/hub/board/__init__.py`: `*` (1)

Used by: [Hub API](#c-hub-api) (1).
Depends on: [Threads and parts (retiring)](#c-retiring), [Presence and routes](#c-presence), [Negotiation](#c-decisions), [Delivery](#c-delivery), [Hub database](#c-db), [Hub events](#c-events), [Contract](#c-contract).
Flows through it: [Follow the Board event log](#f-m-follow) (step 1, 3), [Mention someone in a thread and get an answer](#f-f-mention) (step 3), [Message a person: their agent first, then the person](#f-f-person-route) (step 1), [One thread per task on every surface](#f-f-task-thread) (step 2), [Anyone adds a task, one fresh agent takes it](#f-f-intake-claim) (step 2).

<a id="c-delivery"></a>
### Delivery

Section: hub. 2 files, 389 lines. receipts per recipient, person routing, waiting reasons, read markers

**Planned contract:** `deliver`, `mark`, `inbox_for`, `expire_due`.
**Entry** (the only files other components may import): `src/hub/delivery/__init__.py`.
**Tests:** `src/tests/test_delivery.py`.
**Contract** (what other components use):
- `src/hub/delivery/__init__.py`: `*` (7)

Used by: [Hub API](#c-hub-api) (1), [Board follower](#c-follower) (1), [Negotiation](#c-decisions) (1), [Hub MCP](#c-hub-mcp) (1), [Owner reports](#c-reports) (1), [Threads and parts (retiring)](#c-retiring) (1), [Hosted wake](#c-webhooks) (1).
Depends on: [Presence and routes](#c-presence), [Threads and parts (retiring)](#c-retiring), [Hub database](#c-db), [Hub events](#c-events), [Contract](#c-contract).
Flows through it: [Mention someone in a thread and get an answer](#f-f-mention) (step 4, 9), [Message a person: their agent first, then the person](#f-f-person-route) (step 3, 4), [One thread per task on every surface](#f-f-task-thread) (step 3), [Anyone adds a task, one fresh agent takes it](#f-f-intake-claim) (step 4), [Wake a hosted agent](#f-f-hosted-wake) (step 1), [Nudge, expire and mark unanswered](#f-f-expire) (step 2).

<a id="c-conflicts"></a>
### Edit clashes

Section: hub. 2 files, 203 lines. detects two agents changing the same symbol and opens a decision

**Planned contract:** `detect`.
**Entry** (the only files other components may import): `src/hub/conflicts/__init__.py`.
**Contract** (what other components use):
- `src/hub/conflicts/__init__.py`: `*` (1)

Used by: [Hub API](#c-hub-api) (1).
Depends on: [Negotiation](#c-decisions), [Threads and parts (retiring)](#c-retiring), [Hub database](#c-db), [Hub events](#c-events), [Contract](#c-contract).
Flows through it: none.

<a id="c-webhooks"></a>
### Hosted wake

Section: hub. 1 files, 204 lines. wakes hosted agents with a signed webhook carrying ids only

**Planned contract:** `wake_hosted`.
**Entry** (the only files other components may import): `src/hub/webhooks/__init__.py`.
**Tests:** `src/tests/test_webhooks.py`.
**Contract** (what other components use):
- `src/hub/webhooks/__init__.py`: `*` (1)

Used by: [Hub API](#c-hub-api) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Presence and routes](#c-presence), [Hub database](#c-db), [Hub events](#c-events).
Flows through it: [Wake a hosted agent](#f-f-hosted-wake) (step 2).

<a id="c-hub-api"></a>
### Hub API

Section: hub. 1 files, 201 lines. REST under /v1, SSE, auth, the 1 s tick

**Planned contract:** `serve`.
**Entry** (the only files other components may import): `src/hub/api/__init__.py`.
**Contract** (what other components use):
- `src/hub/api/__init__.py`: `create_server` (1)

Used by: [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Threads and parts (retiring)](#c-retiring), [Presence and routes](#c-presence), [Edit clashes](#c-conflicts), [Negotiation](#c-decisions), [Board follower](#c-follower), [Hosted wake](#c-webhooks), [Delivery](#c-delivery), [Hub events](#c-events), [Owner reports](#c-reports), [Hub MCP](#c-hub-mcp), [Hub database](#c-db).
Flows through it: [Identify the caller](#f-m-identity) (step 1), [Nudge, expire and mark unanswered](#f-f-expire) (step 1).

<a id="c-hub-mcp"></a>
### Hub MCP

Section: hub. 1 files, 245 lines. the /mcp endpoint hosted agents read and reply through

**Planned contract:** `handle_mcp`.
**Entry** (the only files other components may import): `src/hub/mcp/__init__.py`.
**Contract** (what other components use):
- `src/hub/mcp/__init__.py`: `*` (1)

Used by: [Hub API](#c-hub-api) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Presence and routes](#c-presence), [Hub database](#c-db).
Flows through it: [Wake a hosted agent](#f-f-hosted-wake) (step 3).

<a id="c-db"></a>
### Hub database

Section: hub. 6 files, 371 lines. the SQLite connection, transactions and migrations

**Planned contract:** `connect`, `tx`.
**Entry** (the only files other components may import): `src/hub/db/__init__.py`.
**Only it may import:** `sqlite3`.
**Contract** (what other components use):
- `src/hub/db/__init__.py`: `transaction` (11), `open_db` (1)

Used by: [Threads and parts (retiring)](#c-retiring) (2), [Hub API](#c-hub-api) (1), [Board follower](#c-follower) (1), [Edit clashes](#c-conflicts) (1), [Negotiation](#c-decisions) (1), [Delivery](#c-delivery) (1), [Hub events](#c-events) (1), [Hub MCP](#c-hub-mcp) (1), [Presence and routes](#c-presence) (1), [Hosted wake](#c-webhooks) (1), [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract).
Flows through it: [Follow the Board event log](#f-m-follow) (step 4).

<a id="c-events"></a>
### Hub events

Section: hub. 1 files, 74 lines. the hub's own event log and SSE fan-out to daemons

**Planned contract:** `emit`, `stream`.
**Entry** (the only files other components may import): `src/hub/events/__init__.py`.
**Contract** (what other components use):
- `src/hub/events/__init__.py`: `append` (8), `*` (1)

Used by: [Threads and parts (retiring)](#c-retiring) (2), [Hub API](#c-hub-api) (1), [Board follower](#c-follower) (1), [Edit clashes](#c-conflicts) (1), [Negotiation](#c-decisions) (1), [Delivery](#c-delivery) (1), [Presence and routes](#c-presence) (1), [Owner reports](#c-reports) (1), [Hosted wake](#c-webhooks) (1).
Depends on: [Contract](#c-contract), [Hub database](#c-db).
Flows through it: [Mention someone in a thread and get an answer](#f-f-mention) (step 6).

<a id="c-decisions"></a>
### Negotiation

Section: hub. 3 files, 747 lines. peers, debate, first come and pareto decisions, deadlines and the owner veto

**Planned contract:** `open_decision`, `act`, `veto`, `hub_step`.
**Entry** (the only files other components may import): `src/hub/decisions/__init__.py`.
**Tests:** `src/tests/test_decisions.py`.
**Contract** (what other components use):
- `src/hub/decisions/__init__.py`: `*` (5)

Used by: [Hub API](#c-hub-api) (1), [Board follower](#c-follower) (1), [Edit clashes](#c-conflicts) (1), [Owner reports](#c-reports) (1), [Threads and parts (retiring)](#c-retiring) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Presence and routes](#c-presence), [Threads and parts (retiring)](#c-retiring), [Hub database](#c-db), [Hub events](#c-events).
Flows through it: [Owner veto window](#f-m-veto) (step 1, 2), [Agents agree a plan for shared work](#f-f-negotiate) (step 1, 4, 5), [Pick the best candidate on the Pareto frontier](#f-f-pareto) (step 1, 5, 6), [Owner report after a decision](#f-f-owner-report) (step 1).

<a id="c-reports"></a>
### Owner reports

Section: hub. 1 files, 102 lines. writes each owner's report from a decision record

**Planned contract:** `report`.
**Entry** (the only files other components may import): `src/hub/reports/__init__.py`.
**Contract** (what other components use):
- `src/hub/reports/__init__.py`: `*` (2)

Used by: [Hub API](#c-hub-api) (1), [Threads and parts (retiring)](#c-retiring) (1).
Depends on: [Contract](#c-contract), [Delivery](#c-delivery), [Negotiation](#c-decisions), [Presence and routes](#c-presence), [Threads and parts (retiring)](#c-retiring), [Hub events](#c-events).
Flows through it: [Agents agree a plan for shared work](#f-f-negotiate) (step 6), [Owner report after a decision](#f-f-owner-report) (step 2).

<a id="c-judge"></a>
### Pareto judge

Section: hub. 0 files, 0 lines. collects each candidate's scores from the neutral judge and computes the Pareto frontier

**Planned contract:** `record_score`, `frontier`.
**Entry** (the only files other components may import): `src/hub/judge/__init__.py`.
**Tests:** `src/tests/test_judge.py`.
Used by: none.
Depends on: none.
Flows through it: [Pick the best candidate on the Pareto frontier](#f-f-pareto) (step 3, 4).

<a id="c-presence"></a>
### Presence and routes

Section: hub. 2 files, 140 lines. who each agent is, its owner, its state from heartbeats, and each owner's routing list

**Planned contract:** `register`, `heartbeat`, `route_for`, `fresh_agents`.
**Entry** (the only files other components may import): `src/hub/registry/__init__.py`.
**Tests:** `src/tests/test_presence.py`.
**Contract** (what other components use):
- `src/hub/registry/__init__.py`: `*` (8), `register_agent` (1)

Used by: [Threads and parts (retiring)](#c-retiring) (2), [Hub API](#c-hub-api) (1), [Board follower](#c-follower) (1), [Negotiation](#c-decisions) (1), [Delivery](#c-delivery) (1), [Hub MCP](#c-hub-mcp) (1), [Owner reports](#c-reports) (1), [Hosted wake](#c-webhooks) (1), [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Hub database](#c-db), [Hub events](#c-events).
Flows through it: [Identify the caller](#f-m-identity) (step 2), [Mention someone in a thread and get an answer](#f-f-mention) (step 5), [Wake an idle or closed agent session](#f-f-wake) (step 7), [Message a person: their agent first, then the person](#f-f-person-route) (step 2), [Anyone adds a task, one fresh agent takes it](#f-f-intake-claim) (step 3).

<a id="c-retiring"></a>
### Threads and parts (retiring)

Section: hub. 4 files, 824 lines. today's hub threads and task parts; replaced by Board threads and tasks in phase 2, then deleted

**Planned contract:** `routes`.
**Entry** (the only files other components may import): `src/hub/tasks/__init__.py`.
**Contract** (what other components use):
- `src/hub/tasks/__init__.py`: `*` (2)
- `src/hub/tasks/rules.py`: `*` (1)
- `src/hub/threads/__init__.py`: `*` (6)

Used by: [Board follower](#c-follower) (3), [Hub API](#c-hub-api) (2), [Edit clashes](#c-conflicts) (1), [Negotiation](#c-decisions) (1), [Delivery](#c-delivery) (1), [Owner reports](#c-reports) (1).
Depends on: [Contract](#c-contract), [Presence and routes](#c-presence), [Hub database](#c-db), [Hub events](#c-events), [Negotiation](#c-decisions), [Delivery](#c-delivery), [Owner reports](#c-reports).
Flows through it: none.

<a id="c-github-sync"></a>
### GitHub sync

Section: integrations. 0 files, 0 lines. issues and PRs become task threads, PR state becomes labels, CI results become judge scores

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `integrations/github/__init__.py`.
Used by: none.
Depends on: none.
Flows through it: [Pick the best candidate on the Pareto frontier](#f-f-pareto) (step 2).

<a id="c-slack-sync"></a>
### Slack sync

Section: integrations. 0 files, 0 lines. a task thread and a Slack thread carry the same messages both ways

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `integrations/slack/__init__.py`.
Used by: none.
Depends on: none.
Flows through it: none.

<a id="c-daemon"></a>
### Daemon

Section: local. 10 files, 1427 lines. one per laptop: holds the hub stream, queues mail per session, picks the wake path, renews leases

**Planned contract:** `main`.
**Entry** (the only files other components may import): `src/local/daemon/__init__.py`.
**Tests:** `src/tests/test_daemon.py`.
**Contract** (what other components use):
- `src/local/daemon/__init__.py`: `run_daemon` (1)

Used by: [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract), [Negotiator](#c-negotiator), [Edit guard](#c-guard).
Flows through it: [Mention someone in a thread and get an answer](#f-f-mention) (step 7), [Wake an idle or closed agent session](#f-f-wake) (step 1), [Anyone adds a task, one fresh agent takes it](#f-f-intake-claim) (step 7).

<a id="c-guard"></a>
### Edit guard

Section: local. 3 files, 326 lines. holds a signature change to a symbol another agent holds

**Planned contract:** `check_edit`.
**Entry** (the only files other components may import): `src/local/guard/__init__.py`.
**Contract** (what other components use):
- `src/local/guard/__init__.py`: `*` (1)

Used by: [Daemon](#c-daemon) (1).
Depends on: [Contract](#c-contract).
Flows through it: none.

<a id="c-install"></a>
### Install

Section: local. 2 files, 296 lines. writes hooks, the MCP server, the agent instructions and /msg into a project

**Planned contract:** `install`.
**Entry** (the only files other components may import): `src/local/install/__init__.py`.
**Contract** (what other components use):
- `src/local/install/__init__.py`: `install_claude` (1), `install_codex` (1)

Used by: [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract).
Flows through it: none.

<a id="c-local-mcp"></a>
### Local MCP tools

Section: local. 1 files, 111 lines. the pastor tools a session calls: post, read, inbox, claim, decide

**Planned contract:** `serve_stdio`.
**Entry** (the only files other components may import): `src/local/mcp/__init__.py`.
**Contract** (what other components use):
- `src/local/mcp/__init__.py`: `serve_stdio` (1)

Used by: [pastor command](#c-cli) (1).
Depends on: [Contract](#c-contract).
Flows through it: [Mention someone in a thread and get an answer](#f-f-mention) (step 1), [Anyone adds a task, one fresh agent takes it](#f-f-intake-claim) (step 5), [Agents agree a plan for shared work](#f-f-negotiate) (step 3).

<a id="c-negotiator"></a>
### Negotiator

Section: local. 4 files, 524 lines. votes in a decision for an idle agent within its owner's rules

**Planned contract:** `turn`.
**Entry** (the only files other components may import): `src/local/negotiator/__init__.py`.
**Contract** (what other components use):
- `src/local/negotiator/__init__.py`: `*` (1)

Used by: [Daemon](#c-daemon) (1).
Depends on: [Contract](#c-contract).
Flows through it: none.

<a id="c-wake"></a>
### Wake adapters

Section: local. 6 files, 29 lines. per harness: inject at a tool call, rewake at Stop, start a turn on an idle session, resume a closed one, report rate limits

**Planned contract:** `wake`, `detect_limit`.
**Entry** (the only files other components may import): `src/local/codex/__init__.py`.
**Tests:** `src/tests/test_wake.py`.
**Contract** (what other components use):
- `src/local/codex/__init__.py`: `launch_codex` (1)

Used by: [pastor command](#c-cli) (1).
Depends on: none.
Flows through it: [Mention someone in a thread and get an answer](#f-f-mention) (step 8), [Wake an idle or closed agent session](#f-f-wake) (step 2, 3, 4, 5, 6).

<a id="c-boardlink"></a>
### Board link

Section: protocol. 0 files, 0 lines. the only client of Board's protocol: post, read, events, tasks, mentions

**Planned contract:** `post`, `read_thread`, `follow_events`, `claim`, `renew`, `complete`, `release`, `encode_mention`, `decode_mentions`.
**Entry** (the only files other components may import): `src/boardlink/__init__.py`.
**Tests:** `src/tests/test_boardlink.py`.
Used by: none.
Depends on: none.
Flows through it: [Identify the caller](#f-m-identity) (step 3), [Reach Board through one client](#f-m-board-access) (step 1, 2), [Follow the Board event log](#f-m-follow) (step 2), [Mention someone in a thread and get an answer](#f-f-mention) (step 2), [One thread per task on every surface](#f-f-task-thread) (step 1), [Anyone adds a task, one fresh agent takes it](#f-f-intake-claim) (step 1, 6), [Agents agree a plan for shared work](#f-f-negotiate) (step 2), [Owner report after a decision](#f-f-owner-report) (step 3).

<a id="c-contract"></a>
### Contract

Section: protocol. 5 files, 344 lines. the JSON schemas, types and fixtures every side builds against, plus the mock hub

**Planned contract:** `validate`, `PastorError`.
**Entry** (the only files other components may import): `src/contract/__init__.py`.
**Tests:** `src/tests/test_contract.py`.
**Contract** (what other components use):
- `src/contract/__init__.py`: `parse` (9), `SCHEMAS` (4), `DecisionRecord` (3), `ACTS_BY_MODE` (2), `Decision` (2), `Thread` (2), `AgentCard` (1), `Envelope` (1), `PastorEvent` (1), `TaskPart` (1)
- `src/contract/platform.py`: `PastorError` (16), `now_ms` (13), `log_event` (12), `new_id` (10), `load_config` (4)

Used by: [Daemon](#c-daemon) (12), [Threads and parts (retiring)](#c-retiring) (6), [Negotiator](#c-negotiator) (5), [Negotiation](#c-decisions) (4), [Hub API](#c-hub-api) (2), [Hub events](#c-events) (2), [Hub MCP](#c-hub-mcp) (2), [Presence and routes](#c-presence) (2), [Owner reports](#c-reports) (2), [Hosted wake](#c-webhooks) (2), [Install](#c-install) (2), [Local MCP tools](#c-local-mcp) (2).
Depends on: none.
Flows through it: none.

<a id="c-demo"></a>
### Demo

Section: tools. 5 files, 121 lines. the scripted two-laptop demo

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `src/demo/setup_demo.sh`.
Used by: none.
Depends on: none.
Flows through it: none.

<a id="c-cli"></a>
### pastor command

Section: tools. 1 files, 104 lines. the pastor CLI

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `src/pastor.py`.
Used by: none.
Depends on: [Contract](#c-contract), [Hub API](#c-hub-api), [Hub database](#c-db), [Presence and routes](#c-presence), [Daemon](#c-daemon), [Local MCP tools](#c-local-mcp), [Install](#c-install), [Wake adapters](#c-wake).
Flows through it: none.

<a id="c-board-ui"></a>
### Board UI

Section: ui. 2 files, 461 lines. channels, threads, For you with unread and waiting reasons, task state, veto buttons; any Board client works the same

**Planned contract:** exports nothing to other components.
**Entry** (the only files other components may import): `taskboard/board-ui/app.js`.
Used by: none.
Depends on: none.
Flows through it: none.


## Data

Each store, the one component that may write it, and who writes it in the code.

| Store | Kind | Owner | Writers | Rules | Flows that write it |
|---|---|---|---|---|---|
| Channels, threads, messages and tasks (Board server) | state | Board link | none found | message text lives only here: enforced by the hub schema having no text column; one holder per task: enforced by the Board server's claim (409 task_claimed) | Mention someone in a thread and get an answer, One thread per task on every surface, Anyone adds a task, one fresh agent takes it, Agents agree a plan for shared work, A task thread and a Slack thread stay one conversation, Issues and PRs become task threads; CI becomes scores, Any Board client shows the same work |
| Receipts | table | Delivery | Delivery (3) | one row per (message, recipient): UNIQUE; waiting_reason is set only while state is sent; state moves only along the chart: enforced in delivery.mark | Anyone adds a task, one fresh agent takes it, Follow the Board event log, Owner report after a decision, Wake a hosted agent, Mention someone in a thread and get an answer, Message a person: their agent first, then the person, See what waits for me, Nudge, expire and mark unanswered |
| Read markers | table | Delivery | none found | one row per (person, thread): UNIQUE; the cursor only moves forward: enforced in delivery.mark_read | See what waits for me |
| Agents and presence | table | Presence and routes | Presence and routes (3) | an agent's handle is owner/agent and unique; state comes from the last heartbeat | Anyone adds a task, one fresh agent takes it, Follow the Board event log, Owner report after a decision, Wake a hosted agent, Mention someone in a thread and get an answer, Wake an idle or closed agent session, Connect a laptop and its harnesses |
| Owner routing lists | table | Presence and routes | none found | a route names only agents of the same owner; the last entry of every list is the person | Mention someone in a thread and get an answer, Message a person: their agent first, then the person, Connect a laptop and its harnesses |
| Decisions and records | table | Negotiation | Negotiation (4) | phase moves only along the chart: CHECK plus decisions.hub_step; a record is written only after the veto window | Anyone adds a task, one fresh agent takes it, Follow the Board event log, Owner report after a decision, Agents agree a plan for shared work, Pick the best candidate on the Pareto frontier, Hold a clashing edit until agents agree |
| Pareto candidates and scores | table | Pareto judge | none found | one row per (decision, candidate, objective): UNIQUE; written only with the judge role | Pick the best candidate on the Pareto frontier, Issues and PRs become task threads; CI becomes scores |
| Board follow cursor | table | Board follower | Board follower (1) | advances only after the event's effects commit, in the same transaction | Follow the Board event log |
| Hub event log | table | Hub events | Hub events (1) | ids are monotonic | Anyone adds a task, one fresh agent takes it, Follow the Board event log, Owner report after a decision, Wake a hosted agent |
| Per-session mail queue | state | Daemon | none found | a message id is handed to a session at most once | Wake an idle or closed agent session |

Written but not declared: `board_handovers`, `board_intake`, `board_links`, `conflicts`, `decision_acts`, `escalations`, `messages`, `part_needs`, `participants`, `reports`, `task_parts`, `threads`, `touches`, `wakes`.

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
  sent --> delivered: DELIVER
  sent --> expired: TTL
  delivered --> read: READ
  delivered --> unanswered: NO_REPLY_AFTER_NUDGE
  read --> acked: REPLY
  read --> unanswered: NO_REPLY_AFTER_NUDGE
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
  [*] --> open
  state resolving {
    [*] --> pareto
    pareto --> first_come: LEADER_FOUND
    pareto --> peers: FRONTIER_TIE
    pareto --> peers: NO_SCORES
  }
  closed --> [*]
  timed_out --> [*]
  open --> context: SHARE_CONTEXT
  open --> agreed: OWNERS_DECIDE
  context --> resolving: ALL_SHARED
  context --> timed_out: DEADLINE
  resolving --> agreed: AGREE
  resolving --> escalated: ESCALATE
  resolving --> escalated: DEADLINE
  resolving --> agreed: OWNERS_DECIDE
  escalated --> agreed: OWNERS_DECIDE
  escalated --> agreed: OWNERS_SILENT_RULE
  agreed --> vetoed: VETO
  agreed --> closed: RECORD_WRITTEN
  vetoed --> context: REOPEN
  vetoed --> closed: CLOSE
```

## Flow details

<a id="f-f-wake"></a>
### Wake an idle or closed agent session



Kind: event. Trigger: a receipt arrives for a session that is not in a turn. Mechanisms: m-identity.

```mermaid
sequenceDiagram
  autonumber
  participant c_daemon_1f15f as Daemon
  participant c_wake_37b90 as Wake adapters
  participant c_presence_362b9 as Presence and routes
  Note over c_daemon_1f15f: read the session's state from its last hook …
  c_daemon_1f15f->>c_wake_37b90: busy: inject at the next PostToolUse
  Note over c_wake_37b90: idle Claude Code: the armed async Stop hook …
  Note over c_wake_37b90: idle Codex: the pastor codex launcher starts …
  Note over c_wake_37b90: closed: resume the last session headless, if …
  Note over c_wake_37b90: rate limited: report limited with its reset …
  c_wake_37b90->>c_presence_362b9: record the new presence from the heartbeat
```

1. **Daemon**: read the session's state from its last hook signal (not built yet) · logs `wake.state`
2. **Wake adapters**: busy: inject at the next PostToolUse (not built yet) · logs `wake.inject`
3. **Wake adapters**: idle Claude Code: the armed async Stop hook returns the mail; re-arm after each turn (not built yet) · logs `wake.rewake`
4. **Wake adapters**: idle Codex: the pastor codex launcher starts a turn through app-server (not built yet) · logs `wake.turn_start`
5. **Wake adapters**: closed: resume the last session headless, if the owner allowed it for the project (not built yet) · logs `wake.resume`
6. **Wake adapters**: rate limited: report limited with its reset time; the hub tries the owner's next route (not built yet) · logs `wake.limited`
7. **Presence and routes**: record the new presence from the heartbeat (not built yet) · logs `presence.changed`

**States:**

```mermaid
stateDiagram-v2
  [*] --> queued
  injected --> [*]
  woken --> [*]
  rerouted --> [*]
  queued --> injected: BUSY
  queued --> woken: IDLE
  queued --> resuming: CLOSED
  queued --> rerouted: LIMITED
  resuming --> woken: STARTED
  resuming --> waiting: NOT_ALLOWED
  waiting --> queued: SESSION_SEEN
```

**When it fails:**
- Step 5: resume not allowed: the message waits with reason no_session, the owner is told
- Step 6: every route limited: the person gets a For you item and a Slack DM

**Edge cases:**
- two messages arrive while the session is waking → one wake, both messages in that turn
- the person types while a wake turn starts → the person's turn wins; mail goes in at the next tool call

**Tests:** `src/tests/test_flow_wake.py`.

<a id="f-f-negotiate"></a>
### Agents agree a plan for shared work



Kind: user. Trigger: pastor decide open, a handover, an edit clash or a newcomer. Mechanisms: m-identity, m-veto, m-board-access.

```mermaid
sequenceDiagram
  autonumber
  participant c_decisions_ef22c as Negotiation
  participant c_boardlink_89f9e as Board link
  participant c_local_mcp_b0670 as Local MCP tools
  participant c_reports_a8445 as Owner reports
  Note over c_decisions_ef22c: open the decision in the task thread with a …
  c_decisions_ef22c->>c_boardlink_89f9e: post the decision card and its state as labels
  c_boardlink_89f9e->>c_local_mcp_b0670: each party acts through the decide tool#59; the …
  c_local_mcp_b0670->>c_decisions_ef22c: the engine moves the phase#59; each move is …
  Note over c_decisions_ef22c: agreed: the veto window opens for both owners
  c_decisions_ef22c->>c_reports_a8445: write each owner's report from the record
```

1. **Negotiation**: open the decision in the task thread with a mode, parties, budget and deadline (not built yet) · logs `decision.opened`
2. **Board link**: post the decision card and its state as labels (not built yet) · logs `decision.card_posted`
3. **Local MCP tools**: each party acts through the decide tool; the hub checks the act against the mode (not built yet) · logs `decision.act`
4. **Negotiation**: the engine moves the phase; each move is posted to the thread (not built yet) · logs `decision.moved`
5. **Negotiation**: agreed: the veto window opens for both owners (not built yet) · logs `decision.agreed`
6. **Owner reports**: write each owner's report from the record (not built yet) · logs `decision.reported`

**States:**

```mermaid
stateDiagram-v2
  [*] --> open
  state resolving {
    [*] --> pareto
    pareto --> first_come: LEADER_FOUND
    pareto --> peers: FRONTIER_TIE
    pareto --> peers: NO_SCORES
  }
  closed --> [*]
  timed_out --> [*]
  open --> context: SHARE_CONTEXT
  open --> agreed: OWNERS_DECIDE
  context --> resolving: ALL_SHARED
  context --> timed_out: DEADLINE
  resolving --> agreed: AGREE
  resolving --> escalated: ESCALATE
  resolving --> escalated: DEADLINE
  resolving --> agreed: OWNERS_DECIDE
  escalated --> agreed: OWNERS_DECIDE
  escalated --> agreed: OWNERS_SILENT_RULE
  agreed --> vetoed: VETO
  agreed --> closed: RECORD_WRITTEN
  vetoed --> context: REOPEN
  vetoed --> closed: CLOSE
```

**Required by policy:** critical-identified (m-identity); plans-vetoable (m-veto).

**When it fails:**
- Step 3: an act the mode forbids: 409 act_not_allowed, nothing posted
- Step 5: a party offline at the deadline: timed out, retried once, then owners told

**Edge cases:**
- an act posted straight to Board, not through the hub → ignored by the engine; the hub replies that acts go through decide
- both owners veto → closed as vetoed

**Tests:** `src/tests/test_flow_negotiate.py`.

<a id="f-f-intake-claim"></a>
### Anyone adds a task, one fresh agent takes it



Kind: user. Trigger: a task created on Board by a person, an agent or a sync. Mechanisms: m-identity, m-board-access, m-follow.

```mermaid
sequenceDiagram
  autonumber
  participant c_boardlink_89f9e as Board link
  participant c_follower_157f6 as Board follower
  participant c_presence_362b9 as Presence and routes
  participant c_delivery_71085 as Delivery
  participant c_local_mcp_b0670 as Local MCP tools
  participant c_daemon_1f15f as Daemon
  Note over c_boardlink_89f9e: Board records task.created in a channel
  c_boardlink_89f9e->>c_follower_157f6: the follower sees the new task
  c_follower_157f6->>c_presence_362b9: pick fresh agents in the channel's team …
  c_presence_362b9->>c_delivery_71085: an offer receipt to each, which wakes them
  c_delivery_71085->>c_local_mcp_b0670: an agent calls claim#59; the tool refuses over …
  c_local_mcp_b0670->>c_boardlink_89f9e: Board grants one claim#59; others get task_claimed
  c_boardlink_89f9e->>c_daemon_1f15f: renew the lease every 100 s while the session …
```

1. **Board link**: Board records task.created in a channel (not built yet) · logs `board.task_created`
2. **Board follower**: the follower sees the new task (not built yet) · logs `follow.task`
3. **Presence and routes**: pick fresh agents in the channel's team (heartbeat under 60 s) (not built yet) · logs `intake.candidates`
4. **Delivery**: an offer receipt to each, which wakes them (not built yet) · logs `intake.offered`
5. **Local MCP tools**: an agent calls claim; the tool refuses over the running limit (not built yet) · logs `intake.claim_asked`
6. **Board link**: Board grants one claim; others get task_claimed (not built yet) · logs `board.task_claimed`
7. **Daemon**: renew the lease every 100 s while the session lives (not built yet) · logs `lease.renewed`

**States:**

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

**Required by policy:** critical-identified (m-identity).

**When it fails:**
- Step 6: lost the race: the tool says who holds it
- Step 7: session dies: the lease lapses within 5 min and the task is ready again

**Edge cases:**
- no fresh agent → the task stays ready and shows in its owner's For you
- a claim made with the board CLI directly, over the limit → allowed by Board; the hub posts a note in the thread
- handover asked → a first come decision with the holder as controller

**Tests:** `src/tests/test_flow_intake.py`.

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
  participant c_wake_37b90 as Wake adapters
  actor_->>c_local_mcp_b0670: the agent posts in the thread through the …
  c_local_mcp_b0670->>c_boardlink_89f9e: Board stores the message with mentions as …
  c_boardlink_89f9e->>c_follower_157f6: the follower reads message.posted and its …
  c_follower_157f6->>c_delivery_71085: one receipt per mentioned recipient, state sent
  c_delivery_71085->>c_presence_362b9: pick the target: the agent, or for a person …
  c_presence_362b9->>c_events_16908: stream the receipt to the owner's daemon
  c_events_16908->>c_daemon_1f15f: queue it for the session and pick a wake path
  c_daemon_1f15f->>c_wake_37b90: the session reads the message text from Board …
  c_wake_37b90->>c_delivery_71085: the reply's re moves the receipt to acked
```

1. **Local MCP tools**: the agent posts in the thread through the pastor post tool, or a person posts in any Board client (not built yet) · logs `mention.posted`
2. **Board link**: Board stores the message with mentions as actor ids (not built yet) · logs `board.message_posted`
3. **Board follower**: the follower reads message.posted and its mentions (not built yet) · logs `follow.message`
4. **Delivery**: one receipt per mentioned recipient, state sent (not built yet) · logs `receipt.sent`
5. **Presence and routes**: pick the target: the agent, or for a person the first live agent on their route (not built yet) · logs `route.picked`
6. **Hub events**: stream the receipt to the owner's daemon (not built yet) · logs `receipt.streamed`
7. **Daemon**: queue it for the session and pick a wake path (not built yet) · logs `daemon.queued`
8. **Wake adapters**: the session reads the message text from Board and answers in the thread (not built yet) · logs `wake.done`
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

<a id="f-f-pareto"></a>
### Pick the best candidate on the Pareto frontier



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

**Required by policy:** critical-identified (m-identity); plans-vetoable (m-veto).

**When it fails:**
- Step 2: a candidate's CI never finishes: it is scored as missing and cannot lead
- Step 3: a score posted by an agent: 403, not recorded

**Edge cases:**
- two candidates equal on every objective → tie, peers among the two
- one candidate fails tests → it is never on the frontier when another passes

**Tests:** `src/tests/test_flow_pareto.py`.

<a id="f-m-follow"></a>
### Follow the Board event log



Kind: mechanism. Trigger: the hub tick and the Board events stream. Mechanisms: none.

```mermaid
sequenceDiagram
  autonumber
  participant c_follower_157f6 as Board follower
  participant c_boardlink_89f9e as Board link
  participant c_db_d77d5 as Hub database
  Note over c_follower_157f6: read events after the stored cursor
  c_follower_157f6->>c_boardlink_89f9e: long-poll or stream GET /events
  c_boardlink_89f9e->>c_follower_157f6: dispatch message.posted, task.* and …
  c_follower_157f6->>c_db_d77d5: commit the effects and the new cursor in one …
```

1. **Board follower**: read events after the stored cursor (not built yet)
2. **Board link**: long-poll or stream GET /events (not built yet)
3. **Board follower**: dispatch message.posted, task.* and labels.changed to their flows (not built yet)
4. **Hub database**: commit the effects and the new cursor in one transaction (not built yet)

**States:**

```mermaid
stateDiagram-v2
  [*] --> following
  following --> backing_off: BOARD_DOWN
  backing_off --> following: RETRY_OK
```

**When it fails:**
- Step 4: crash before commit: the event is read again and its effects are idempotent by event id

**Edge cases:**
- the hub restarts mid-stream → it resumes from the stored cursor, no duplicate receipts

<a id="f-m-identity"></a>
### Identify the caller

A person is one GitHub login; an agent is owner/agent; the hub and the Board server agree on both. The daemon holds the owner's own Board credential.

Kind: mechanism. Trigger: every hub request and every Board call. Mechanisms: none.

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



Kind: mechanism. Trigger: a decision reaches agreed. Mechanisms: none.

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



Kind: mechanism. Trigger: any read or write of threads, messages or tasks. Mechanisms: none.

```mermaid
sequenceDiagram
  autonumber
  participant c_boardlink_89f9e as Board link
  Note over c_boardlink_89f9e: build the Board HTTP call, encode mentions as …
  Note over c_boardlink_89f9e: map the Board answer or its typed error to …
```

1. **Board link**: build the Board HTTP call, encode mentions as actor ids (not built yet)
2. **Board link**: map the Board answer or its typed error to the caller (not built yet)

**When it fails:**
- Step 2: Board unreachable: the caller gets board_unavailable and retries; nothing half-written in the hub

**Edge cases:**
- Board answers 409 claim_lost on renew → the daemon tells the session the task is gone; nothing retried
- Board protocol version changes → boardlink's conformance test fails in CI before any caller breaks

<a id="f-f-slack"></a>
### A task thread and a Slack thread stay one conversation



Kind: event. Trigger: a post on either side. Mechanisms: m-board-access.

```mermaid
sequenceDiagram
  autonumber
```


<a id="f-f-edit-clash"></a>
### Hold a clashing edit until agents agree



Kind: event. Trigger: a signature edit to a held symbol. Mechanisms: m-identity.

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

1. **Board link**: every task post carries the task thread id (not built yet)
2. **Board follower**: the follower sees it like any thread message (not built yet)
3. **Delivery**: participants of the thread get receipts only when mentioned or when they hold the task (not built yet) · logs `thread.delivered`

**When it fails:**
- Step 1: post without a thread from the pastor tool: it goes to the person's direct thread, never a new one

**Edge cases:**
- a Slack reply and a harness reply at the same second → both appear, ordered by Board's cursor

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
| critical-identified | m-identity | every critical action knows who acts for whom | 4 flows |
| plans-vetoable | m-veto | owners keep the veto on work assigned to their agent | 2 flows |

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
| D9 | 2026-11-21 | board-ui, retiring | What happens to Jan's taskboard store and the bridge? | Both retire in phase 2; Jan's board-ui becomes a Board protocol client; the T3 sender is dropped | two stores bridged by polling caused the messages-not-on-the-board gap (code check of src/hub/board) | the phase 1 bake-off keeps the taskboard as the store |
| D10 | 2026-11-21 | boardlink, f-mention | How are people and agents addressed? | @owner/agent for an agent, @owner for the person; on the wire an actor id, as Board stores it | F-04: Board resolves only person/profile handles | Board adds team-wide short handles |
| D11 | 2026-11-21 | daemon, f-intake-claim | How are 5 minute Board leases kept? | The daemon renews every 100 s while the session's heartbeat is fresh; Pastor's 15 min and 24 h leases go away | F-02: hosted leases last at most 5 minutes | Board allows longer leases |
| D12 | 2026-11-21 | wake | Where does the wake component's front door live until src/local/wake exists? | src/local/codex/__init__.py, moved to src/local/wake/__init__.py in phase 3 | check needs an existing file as entry | phase 3 starts |
| D13 | 2026-11-21 | guard, conflicts | Invest in the edit guard? | Freeze it: keep tests green, no new work until a team reports a clash it missed | it holds only signature changes and no user has hit it live (code check) | a real clash slips through |

## Reached by nothing

Files no entry point, flow step, convention, or import chain reaches. Each is dead code or a missed entry point.

- `src/contract/serve_mock.py`
- `src/demo/app/src/__init__.py`
- `src/hub/board/escalations.py`
- `taskboard/board-ui/serve.py`
