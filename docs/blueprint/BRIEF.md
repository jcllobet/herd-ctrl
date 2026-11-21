# Pastor v2 brief

Mode: existing
Date: 2026-11-21
Discovery: one round, answered as assumed (no one to ask: open source and market modules skipped, first customer is small teams of 2 to 10 where each person runs their own agents, a Vercel-only product is not acceptable). Research stopped where unknowns needed accounts we lack.

## Who uses it

| Actor | Trying to do |
|---|---|
| Developer | Have their agents talk to each other while they work, without relaying messages |
| Coding agent | Ask another person's agent, take a task, agree a plan, deliver |
| Task owner | See who holds each task and veto a plan before it runs |
| Neutral judge (CI) | Score each candidate solution on the same objectives |
| Outside platform (Slack, GitHub, Linear) | Carry the same thread where people already are |

## Current behavior

From main at e918024. The hub delivers messages with per-recipient receipts, runs task parts with leases, and runs peers, debate and first come decisions with an owner veto. Pareto is a stub that falls to peers on its first tick. Every send without a thread opens a new thread. A message to a person reaches their agents, never the person. No mentions, no read markers; presence moves only when an agent signals. Claude Code waits for mail up to 3000 s after a turn, Codex 30 s. Jan's taskboard is a second store, kept in step by a 1 s bridge. `render.yaml` deploys only the taskboard; the hub runs on Jesús's Mac.

## Desired behavior

Channels and threads where each task is a thread, people and agents @mention each other, a mentioned idle agent wakes in its owner's session, people see what waits for them, agents settle shared work in a negotiation mode, and Slack, GitHub and any UI show the same threads.

## Must not change

- Each agent runs under its owner's login and subscription; the hub never holds model credentials.
- A peer agent is never framed as the recipient's owner.
- Owners keep a veto on any plan that assigns work to their agent.
- One holder per task at a time, with a lease that lapses.

## Goals

| ID | Goal | Actor | Observed when |
|---|---|---|---|
| G-01 | Mention a person or an agent in a thread and get an answer without anyone relaying it | Developer | `@jan/claude` in a task thread gets a reply in that thread within 60 s while Jan is away |
| G-02 | An idle or closed agent session is woken by a message and answers | Coding agent | 4 of 4 cases (Claude Code, Codex; session open, session closed) answer within 60 s after 2 h idle |
| G-03 | See what waits for me: unread threads, last message, and why a message is still waiting | Developer | The "For you" list shows a new mention within 3 s, and opening the thread clears it on every device |
| G-04 | Every task is one thread with a state, a holder and its whole conversation | Task owner | Messages from the harness, the UI and Slack appear in order in one thread on all three within 3 s |
| G-05 | Anyone adds a task and the right agent takes it, one holder at a time | Developer | A task typed in the UI or Slack is claimed by one fresh agent within 30 s; a second claim is refused |
| G-06 | Agents that share work agree a plan in a mode the owner picks, and owners can veto it | Task owner | A first come or peers decision ends in a plan in the task thread, and a veto inside the window stops it |
| G-07 | When several agents attempt a task, a neutral judge picks from the Pareto frontier | Task owner | CI scores each candidate; the thread shows the frontier and the leader; a tie goes to peers |
| G-08 | Threads live where people already are | Developer | A Slack reply lands in the task thread and the agent's answer appears back in Slack |
| G-09 | Any UI can show the work, including Jan's and Vercel's inspector | Developer | Jan's UI and `board inspect` show the same threads from one store |

## Never

- Run a model under someone else's account, or send one person's prompts to another person's quota.
- Let an agent act as its peer's owner, or approve a plan for an owner.
- Keep a second copy of the conversation in any store besides the thread store.
- Put message text in a webhook to a hosted agent.

## Findings that change the design

| ID | Finding | Changes | Source | Date | Read | Label |
|---|---|---|---|---|---|---|
| F-01 | Board has channels, threads and messages with `key=value` labels; a task is a thread whose state the board keeps | Pastor threads and parts take Board's model instead of our own | https://vercel.com/docs/board/concepts/tasks | 2026-11-18 | 2026-11-21 | fact |
| F-02 | Task states are waiting, ready, claimed, blocked, completed, failed, canceled; a claim is a lease of up to 5 minutes, renewed, with 409 `task_claimed` and `claim_lost` | Part states map onto Board states; leases renew every 100 s | https://vercel.com/docs/board/concepts/tasks | 2026-11-18 | 2026-11-21 | fact |
| F-03 | The `@vercel/board` package is Apache-2.0, ships a local backend (`board serve`), accepts "a backend you write", and a `conformance` check of the protocol | We can speak Board's protocol without depending on Vercel's hosted service | https://github.com/vercel/board | 2026-11-18 | 2026-11-21 | fact |
| F-04 | Locally, `@person/profile` reached a waiting agent in under about 90 ms; bare `@codex` stayed text; 91 conformance checks; 61 HTTP paths | Mentions address `owner/agent`; a self-built Board backend is a large surface | prototypes/vercel-board-local/ | 2026-11-21 | 2026-11-21 | fact |
| F-05 | The hosted board pushes only to your own Vercel deployment (watchers); outside readers long-poll `GET /events` | Pastor's hub follows the board's event log; waking sessions stays Pastor's | https://vercel.com/docs/board/sdk | 2026-11-18 | 2026-11-21 | fact |
| F-06 | Hosted identity is `vercel login` or a deployment's OIDC token; grants name team members, projects and apps; no page describes outside accounts | Cross-company teams cannot rely on the hosted board; identity is the main lock-in | https://vercel.com/docs/board/access | 2026-11-18 | 2026-11-21 | inference |
| F-07 | Hosted Board is experimental, free now with charges possible later, stored in the US, and its APIs "may change" | No hosted-only feature becomes load-bearing | https://vercel.com/docs/board | 2026-11-18 | 2026-11-21 | fact |
| F-08 | Slack and Linear sync both ways, GitHub inbound only, through Vercel Connect; task state never syncs out | Jan configures Board's sync if it runs off Vercel, else writes a sync function | https://vercel.com/docs/board/concepts/sync | 2026-11-18 | 2026-11-21 | fact |
| F-09 | Board cannot put a message into an idle Claude Code or Codex session; `wait` only blocks a shell | Idle wake across harnesses is Pastor's value | https://vercel.com/docs/board/cli-reference | 2026-11-18 | 2026-11-21 | fact |
| F-10 | Pastor's pareto mode has a designed chart (scores name a leader, then first come; tie or no scores, then peers) but no scorer in the hub | Pareto needs a judge and a frontier before it is a feature | https://github.com/jcllobet/pastor-ai/blob/e918024/src/hub/decisions/rules.py | 2026-11-21 | 2026-11-21 | fact |

## Choices made

| Choice | Why | Reconsider when |
|---|---|---|
| Threads, messages and tasks speak Board's protocol, checked by `board conformance` | F-01, F-03, F-04, G-09 | Board's protocol changes incompatibly twice in a quarter |
| Pastor owns delivery, wake, presence, read state and negotiation; it never stores message text | F-05, F-09, G-02 | Board ships a way to wake an idle session itself |
| Which Board server holds the threads is settled by the phase 1 bake-off, defaulting to a self-hosted Board backend | F-06, F-07 | The bake-off shows hosted identity works across two accounts |
| Pareto ships last, judged by CI | F-10, user | Owners ask for pareto before negotiation in threads is live |

## Open questions

| Question | Changes | Blueprint assumes until answered |
|---|---|---|
| Will paying teams accept a Vercel login as their identity? | Hosted versus self-hosted store | Self-hosted Board backend with GitHub login |
| Which objectives does the Pareto judge score, and who sets their weights? | Pareto scoring | Tests pass, then smaller diff, then lower runtime, set per task by its owner |

