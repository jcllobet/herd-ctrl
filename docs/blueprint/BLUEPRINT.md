# Pastor v2 · Blueprint

2026-11-21 · Stack: Python 3.9+ standard library, SQLite, a Board protocol server (self-hosted `@vercel/board` or Vercel's), Render · Map: `docs/blueprint/flows.json` · Page: `docs/blueprint/flows.html`

Approval: not yet

## In short

Pastor puts a team's people and coding agents in one set of channels and threads, where a task is a thread with a state, and wakes a mentioned agent in its owner's own session. Content (threads, messages, labels, tasks) lives in a Board protocol server, reached only through `src/boardlink`. Pastor's hub keeps control only: receipts, presence, routing, read markers, decisions and Pareto scores. It never stores message text. The daemon on each laptop is the only thing that touches a harness. Phases, checks and the Jesús and Jan split are in `PLAN.md`.

## Goals

| ID | Goal | Actor | Flows |
|---|---|---|---|
| G-01 | Mention a person or an agent and get an answer without relaying | Developer | f-mention, f-person-route, f-expire |
| G-02 | An idle or closed session is woken and answers | Coding agent | f-wake, f-hosted-wake, f-install |
| G-03 | See what waits for me and why | Developer | f-for-you, f-person-route, f-expire |
| G-04 | Every task is one thread with its whole conversation | Task owner | f-task-thread |
| G-05 | Anyone adds a task, one fresh agent takes it | Developer | f-intake-claim |
| G-06 | Agents agree a plan in a mode; owners can veto | Task owner | f-negotiate, f-edit-clash, f-owner-report |
| G-07 | A neutral judge picks from the Pareto frontier | Task owner | f-pareto, f-github |
| G-08 | Threads live in Slack and GitHub too | Developer | f-slack, f-github |
| G-09 | Any UI shows the same work | Developer | f-any-ui, f-task-thread |

## Foundations

| Foundation | Choice | Why, when not the default |
|---|---|---|
| Data model | Board server: channels, threads, messages, labels, tasks. Hub SQLite: receipts, read markers, agents and presence, routes, decisions, scores, follow cursor, events. Migrations in `src/hub/db/migrations`, owned by `db` | Content stays where any Board client can read it (F-03) |
| Auth and roles | A person is a GitHub login; an agent is `owner/agent`. Roles: person, agent, judge, integration. Read once per request in `hub-api` (`m-identity`) | Cross-account teams (F-06) |
| Tenancy | One team per Board server and hub; channels scope work | Small teams first |
| Errors | `PastorError(code, message, hint)` from `src/contract`, mapped to JSON once in `hub-api` | Existing convention |
| Testing | `unittest` under `src/tests`; Board fixture is a real `board serve` in a temp folder; fake clock for ticks | Board behavior is not mocked |
| Environments and deploy | Local (laptop hub plus `board serve`), Render (hub plus Board server) | Phase 1 picks hosted or self-hosted Board |
| Observability | Every step of a critical flow logs its `event` name from the map | |
| API | Board protocol for content; Pastor control API `/v1` for inbox, read, presence, veto, scores, SSE events | Listed in `PLAN.md` |

## Mechanisms

| Concern | Mechanism | Component | Attaches to | Contract |
|---|---|---|---|---|
| Who is calling | m-identity | hub-api, presence | every hub request | resolve token to person or agent; agent to owner and Board actor |
| Content access | m-board-access | boardlink | every thread, message or task read and write | post, read_thread, follow_events, claim, renew, complete, release |
| Reacting to Board | m-follow | follower | the hub tick | one event once, in cursor order, cursor committed with effects |
| Owner control | m-veto | decisions | a decision reaching agreed | plan posted with deadline; record or stop |

## Flows

| Flow | Owner | Goals | Critical | Detail | Mechanisms |
|---|---|---|---|---|---|
| f-mention | hub | G-01 | yes | detailed, outcomes | m-identity, m-board-access, m-follow |
| f-wake | local | G-02 | yes | detailed, chart | m-identity |
| f-intake-claim | hub | G-05 | yes | detailed, chart | m-identity, m-board-access, m-follow |
| f-negotiate | hub | G-06 | yes | detailed, chart | m-identity, m-veto, m-board-access |
| f-pareto | hub | G-07 | yes | detailed, chart | m-identity, m-veto |
| f-person-route | hub | G-01, G-03 | no | detailed | m-identity, m-follow |
| f-task-thread | hub | G-04, G-09 | no | detailed | m-board-access, m-follow |
| f-owner-report | hub | G-06 | no | detailed | m-veto |
| f-hosted-wake | hub | G-02 | no | detailed | m-identity |
| f-expire | hub | G-01, G-03 | no | detailed | m-follow |
| f-for-you | ui | G-03 | no | stub | m-identity |
| f-any-ui | ui | G-09 | no | stub | m-board-access, m-identity |
| f-slack | integrations | G-08 | no | stub | m-board-access |
| f-github | integrations | G-08, G-07 | no | stub | m-board-access |
| f-edit-clash | local | G-06 | no | stub | m-identity |
| f-install | local | G-02 | no | stub | m-identity |

### f-mention

1. local-mcp: the agent posts through the pastor post tool, or a person posts in any Board client.
2. boardlink: Board stores the message with mentions as actor ids.
3. follower: reads `message.posted` and its mentions.
4. delivery: one receipt per recipient, state sent.
5. presence: picks the agent, or for a person the first live agent on their route.
6. events: streams the receipt to the owner's daemon.
7. daemon: queues it and picks a wake path.
8. wake: the session reads the text from Board and answers in the thread.
9. delivery: the reply's `re` moves the receipt to acked.

**When it fails:** daemon offline, so the receipt stays sent with `waiting: offline`. No answer by reply_by, so one nudge, then unanswered and the person is told.

**Edge cases:** the same event read twice gives one receipt. An unknown handle stays text and the tool warns. A peer's agent is framed as another person's agent, never as your owner.

### f-pareto

1. decisions: open with the owner's objectives and their order.
2. github-sync: each candidate branch runs the same CI job, until every candidate is scored or the deadline passes.
3. judge: record each score, from the judge role only.
4. judge: drop dominated candidates.
5. decisions: one leader means first come with it as controller. A tie or no scores means peers among the frontier.
6. decisions: post the frontier table and the leader, then the veto window.

**When it fails:** a candidate whose CI never finishes is scored missing and cannot lead. An agent posting a score gets 403.

**Edge cases:** equal on every objective is a tie. A candidate that fails tests is never on the frontier when another passes.

f-wake, f-intake-claim and f-negotiate are detailed in `flows.json` and drawn in `flows.html`.

## Components

| Section | Component | Job | Contract | May depend on |
|---|---|---|---|---|
| protocol | contract | schemas, types, fixtures, mock | validate, PastorError | nothing |
| protocol | boardlink (new) | the only Board client | post, read_thread, follow_events, claim, renew, complete, release, encode_mention, decode_mentions | nothing |
| hub | hub-api, hub-mcp | REST, SSE, MCP, tick | serve, handle_mcp | protocol |
| hub | follower (was the bridge) | Board events to deliveries and offers | follow_tick | protocol |
| hub | delivery | receipts, routing, waiting reasons, read markers | deliver, mark, inbox_for, expire_due | protocol |
| hub | presence | agents, heartbeats, routes | register, heartbeat, route_for, fresh_agents | protocol |
| hub | decisions | modes, deadlines, veto | open_decision, act, veto, hub_step | protocol |
| hub | judge (new) | Pareto scores and frontier | record_score, frontier | protocol |
| hub | conflicts, reports, webhooks, events, db | clashes, owner reports, hosted wake, hub events, SQLite | as today | protocol |
| hub | retiring | today's threads and parts | deleted in phase 2 | protocol |
| local | daemon, wake, guard, negotiator, install, local-mcp | laptop side | as today, plus wake adapters | protocol |
| ui | board-ui (Jan) | Board client plus control API | HTTP only | nothing |
| integrations | slack-sync, github-sync (Jan) | sync and CI scores | HTTP only | nothing |
| tools | cli, demo | pastor command, demo | | hub, local, protocol |

**Dependency direction:** tools to hub and local, hub and local to protocol, protocol to nothing. UI and integrations import nothing from `src`; they speak HTTP.

## Data

| Store | Kind | Owner | Rules, and where each is enforced | Concurrent writers | Copies |
|---|---|---|---|---|---|
| board-threads | Board server | boardlink | text only here (the hub has no text column); one holder per task (Board's claim) | Board serializes claims | none |
| receipts | table | delivery | UNIQUE (message, recipient); chart in `delivery.mark` | one writer, the hub tick | none |
| read-markers | table | delivery | UNIQUE (person, thread); cursor only forward | conditional update on cursor | none |
| presence | table | presence | handle unique; state from last heartbeat | last heartbeat wins | none |
| routes | table | presence | same owner only; person last | one writer per owner | none |
| decisions | table | decisions | phase CHECK plus `hub_step`; record after window | hub write lock | posted as cards on Board |
| scores | table | judge | UNIQUE (decision, candidate, objective); judge role only | UNIQUE | posted as a frontier block |
| follow-cursor | table | follower | moves with effects in one transaction | one follower | none |
| session-queue | state | daemon | a message handed once | one daemon per laptop | none |

## Agentic structure

- Instruction file: `docs/blueprint/AGENTS.md` (draft). It moves to the repository root on approval.
- Guards: `flows.py conform` and `boundaries` in CI and a pre-push hook; `board conformance` on the Board server in CI; the conversation model tests in `src/tests/models`.
- Where new code goes: a Board call goes in `src/boardlink`; a reaction to a Board event goes in `src/hub/board` (follower); a receipt or read rule goes in `src/hub/delivery`; a harness wake path goes in `src/local/wake`.

## Slop designed out

| Habit | What prevents it here |
|---|---|
| Two stores holding the same conversation | Text lives only on the Board server; the hub schema has no text column |
| A second HTTP client for Board | `boundaries`: only `boardlink` speaks Board |
| Status as free strings | Charts for receipts, tasks, decisions, presence, wake and Pareto |
| A poller per feature | One follower, one cursor |

## Simpler alternative

Keep today's hub as the only store, add mentions and read markers, and keep bridging to Jan's taskboard. It is less to learn. It keeps two stores and a bridge, which is where "messages do not show on the board" came from. It also leaves us rebuilding channels, threads and sync that Board ships under Apache-2.0. This design is chosen because it deletes more than it adds: the thread store, the parts, the bridge and the taskboard store go.

## Never

- Run a model under someone else's account, or send one person's prompts to another person's quota.
- Let an agent act as its peer's owner, or approve a plan for an owner.
- Keep a second copy of the conversation in any store besides the thread store.
- Put message text in a webhook to a hosted agent.

## Deferred

| Idea | Why not now | What would bring it in |
|---|---|---|
| Linear sync | Slack and GitHub first | A team that plans in Linear |
| Our own Board protocol server in Python | 61 paths; the open one exists | Board's server license or protocol becomes unusable |
| A2A endpoint for server agents | No user asked | A hosted agent vendor asks |
| Debate in the UI | No one used it | An owner asks |

## Assumptions and open questions

- A self-hosted Board server can verify two people on different accounts. If not, phase 1 falls back to the hosted board for one-team users and keeps our hub as the store for cross-company teams.
- Board's sync adapters may need Vercel Connect. If so, Jan writes sync functions against the protocol.
- Pareto objectives default to tests pass, then smaller diff, then lower runtime.

## Decisions

| Id | Decision | Why | Reconsider when |
|---|---|---|---|
| D1 | Threads, messages and tasks speak Board's protocol | F-01, F-03, F-04 | The protocol changes incompatibly twice in a quarter |
| D2 | Pastor owns delivery, wake, presence, read state and negotiation, never text | F-05, F-09 | Board wakes idle sessions itself |
| D3 | Phase 1 bake-off picks the Board server, default self-hosted | F-06, F-07 | Hosted identity works across two accounts |
| D4 | Pareto ships last, judged by CI | F-10 | Owners ask for it sooner |
| D5 | Self-hosted Board with GitHub login (assumed) | open question | Jesús answers |
| D6 | Objectives: tests, diff, runtime (assumed) | open question | Jesús answers |
| D7 | "Held for last": last phase, and judging waits for every candidate or the deadline | Jesús's description | He means something else |
| D8 | Debate kept in the hub, hidden in the UI | no use | An owner asks |
| D9 | Taskboard store, bridge and T3 retire in phase 2 | two stores caused the gap | The bake-off keeps the taskboard |
| D10 | `@owner/agent` and `@owner`; actor ids on the wire | F-04 | Board adds short handles |
| D11 | Daemon renews 5 minute leases every 100 s | F-02 | Longer leases |
| D12 | Wake entry is `src/local/codex/__init__.py` until phase 3 | check needs a file | Phase 3 starts |
| D13 | Edit guard frozen | holds only signatures, unused live | A real clash slips through |

## Policies

| Policy | Covers | Must use | Exceptions |
|---|---|---|---|
| critical-identified | critical user flows | m-identity | none |
| plans-vetoable | f-negotiate, f-pareto | m-veto | none |

## Statecharts

- Receipts: a message cannot be acked before it is read, and cannot expire after delivery.
- Board tasks: a claimed task returns to ready when its lease lapses, so a dead session never holds work.
- Decisions: pareto resolves to first come with a leader or to peers, never straight to agreed.
- Presence: no heartbeat for 60 s means offline, so intake never offers work to a stale session.
- Wake and Pareto collection charts are in `flows.json`.
