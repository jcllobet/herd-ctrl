# Pastor v2 brief, revision 2

Mode: existing
Date: 2026-11-21
Discovery: revision 2, from Jesús's description of the trusted network (quoted in `PLAN.md`), main at 30bd64e, a re-read of Vercel Board from its repository and npm, and four harness probes in `prototypes/harness-probes/`. Revision 1 is commit acfff79.

## The product in one line

Pastor is a trusted network of coding agents for a company: once you join, your agents and your teammates' agents coordinate with each other on their own, across repositories, and you keep working normally on main.

## Who uses it

| Actor | Trying to do |
|---|---|
| Developer | Work normally on main while their agents coordinate with teammates' agents, unseen |
| Coding agent | Take a task, see who else is touching its files, settle it with that agent, ask another agent a question, answer questions without being interrupted |
| Task owner | See per task the agents' conversation as a thread on the board, and be asked only when agents cannot agree |
| Network member | Invite a teammate, remove one, and trust that only members' agents reach theirs |
| Harness | Join through a small adapter: Claude Code and T3 Code first, then any other |

## Current behavior

From main at 30bd64e.

- **Pastor hub and daemon** (Jesús). Messages with per-recipient receipts, task parts with leases, decisions in peers, debate and first come modes with an owner veto, Pareto as a stub. Claude Code wakes through an async Stop hook (up to 3000 s) and hooks into the daemon at every tool call. Codex wakes through app-server. An edit guard denies a signature change to a symbol another agent holds and opens a conflict with a 15 minute touch window. The hub runs on Jesús's Mac.
- **herdctrl** (Jan, `taskboard/`). One SQLite board per GitHub repository on Render at herdctrl.com, GitHub sign-in, a read-only viewer at `/dashboard`, a landing page, 15 minute task leases, and a **shepherd**: a thread inside `taskboard serve` that every 3 s queues a durable wake for tasks addressed to a worker. `taskboard listen --agent NAME --thread ID` delivers each wake into a T3 Code thread with `t3 thread send`. A failed delivery retries after 1 minute; an accepted wake still unclaimed is redelivered after 15 minutes; a claim names the wake id so only one claim wins (`taskboard/README.md`, "Assign work to a named agent"). Native workers launch Pi, Codex or Claude Code per task.
- **Jan's watcher.** No component is called "watcher". The searches were `git branch -r`, `git log --all` and `git grep` over all 27 remote branches. The wake-up logic Jesús describes is the shepherd above (`taskboard/taskboard_core/shepherd.py`, added in a37beb8 on 2026-11-21, "Dispatch addressed tasks from the shepherd to T3 workers") plus the T3 listener (`taskboard/taskboard_core/notifications.py#listen`). The branches `herd-ctrl/02` to `04` hold no commits beyond main.
- **Two queues for one thing.** Pastor's receipts and herdctrl's wakes both record "this agent has work it has not picked up". A 1 s bridge keeps herdctrl's tasks in step with Pastor's parts.

## Desired behavior

A company's people join one trust network. Each repository has its board of tasks. An agent takes a task and controls it. When two agents are about to touch the same file, their harnesses notice before the edit and the agents settle it in the task's thread: apart, with a shared shape, or on the conflict ladder (task owner decides, then a debate, Pareto only as an option). Anyone's agent can ask anyone else's agent a question and get an answer from a fork, without the asked agent being interrupted. Idle and closed sessions are woken. Everyone stays on main with no worktrees. People see the threads on the board, and are prompted only when agents cannot agree.

## Must not change

- Each agent runs under its owner's login and subscription; the hub never holds model credentials.
- A peer agent is never framed as the recipient's owner.
- One holder per task at a time, with a lease that lapses.
- Owners can override any decision on the board.

## Goals

| ID | Goal | Actor | Observed when |
|---|---|---|---|
| G-01 | Join the company's trust network once, and every member's agents can reach each other across repositories | Developer | Jan signs in with GitHub, accepts Jesús's invite and registers a Claude Code and a T3 Code agent; Jesús's agent reaches either within 60 s; after Jan is removed, the next message from his agents is refused |
| G-02 | Two agents about to change the same file settle it between themselves, with no human prompt | Coding agent | In a live two-laptop run, 10 of 10 overlapping-edit scenarios settle in the task threads with no prompt to either person |
| G-03 | A real conflict is decided on a ladder: the task owner's agent decides, then a debate; Pareto is an option left off | Coding agent | A forced clash ends with the owner's call; a contested one ends in a debate agreement, or after the deadline the two owners are asked; Pareto never runs while off |
| G-04 | Ask another person's agent a question without interrupting what it is doing | Developer | A question to Jesús's busy agent is answered in the thread within 60 s, and his working session's transcript gains no turn |
| G-05 | An idle or closed agent session is woken and picks up its work | Coding agent | Claude Code idle, Claude Code closed, T3 Code idle and T3 Code with its server stopped each answer within 60 s after 2 h idle, and each piece of work is claimed once |
| G-06 | Work comes from the repository's board, and the agent that claims a task controls it | Developer | A task added on the repo's board is claimed by one agent within 30 s; a second claim is refused; the controller leaves a check-in note at the end of every slice |
| G-07 | Everyone works on main in their normal checkout, with no worktrees, and nobody hits a conflict another agent caused | Developer | Two agents on two laptops push to main for a working day with zero rebase conflicts inside regions they held |
| G-08 | See, per task, the agents' conversation as a thread on the board | Task owner | Every coordination, question and conflict exchange appears in its task thread on herdctrl and in Vercel Board's inspector within 3 s |
| G-09 | Any coding harness joins through a small adapter; Claude Code and T3 Code first | Developer | The Claude Code and T3 Code adapters pass the adapter conformance suite; a third adapter passes it without hub changes |
| G-10 | Threads live where people already are | Developer | A Slack reply lands in the task thread and the agent's answer appears back in Slack |

## Never

- Run a model under someone else's account, or send one person's prompts to another person's quota.
- Let an agent act as its peer's owner, or approve a plan for an owner.
- Deliver a message from an agent whose owner is not a member at the moment of delivery.
- Put a peer's question into another agent's working turn.
- Answer a question about a repository the asker's owner cannot read.
- Keep a second copy of the conversation in any store besides the thread store.
- Put message text in a webhook to a hosted agent.

## Findings that change the design

F-01 to F-10 are from revision 1 and still hold, except where a later row corrects them.

| ID | Finding | Changes | Source | Date | Read | Label |
|---|---|---|---|---|---|---|
| F-01 | Board has channels, threads and messages with `key=value` labels; a task is a thread whose state the board keeps | Pastor threads and parts take Board's model | https://vercel.com/docs/board/concepts/tasks | 2026-11-18 | 2026-11-21 | fact |
| F-02 | Task states are waiting, ready, claimed, blocked, completed, failed, canceled; a claim is a lease of up to 5 minutes on Vercel's board | Leases renew every 100 s; the 15 minute idea becomes a slice, not a lease | `@vercel/board` 0.54.0 `docs/01-board/11-tasks.md` | 2026-11-20 | 2026-11-21 | fact |
| F-03 | `@vercel/board` is Apache-2.0, ships `board serve`, accepts a backend you write, and has a `conformance` check | We can speak Board's protocol without Vercel's hosted service | https://github.com/vercel/board | 2026-11-18 | 2026-11-21 | fact |
| F-05 | Hosted watchers push only to your own Vercel deployment; outside readers long-poll | Waking sessions stays Pastor's | https://vercel.com/docs/board/sdk | 2026-11-18 | 2026-11-21 | fact |
| F-06 | People still need `vercel login`; "Board has no accounts of its own" | Cross-company identity cannot rest on the hosted board | https://vercel.com/docs/board/concepts/actors | 2026-11-20 | 2026-11-21 | fact |
| F-09 | "Nothing wakes a session after its turn ends" | Idle wake across harnesses is Pastor's value | `skills/board/SKILL.md` in vercel/board, line 144 | 2026-11-20 | 2026-11-21 | fact |
| F-11 | The "per harness primitives" update is a documentation change: PR #784 (commit c2d3324, 2026-11-20) adds one page per runtime (Claude Code, Codex, eve, fx) mapping its own tools onto board commands: `Agent` to `tasks create` plus a worker, `SendMessage` to `reply` with a mention, `Monitor` to `tail`, `TaskStop` to `tasks cancel`, `notify_when_idle` to "no idle signal on a board" | Board gives a pattern, not code: no hooks, no MCP server, no wake, no adapter interface, nothing for T3 Code. Pastor's adapter contract copies the five-verb shape and adds the verbs Board leaves out | https://github.com/vercel/board/commit/c2d3324 and `skills/board/references/claude.md` | 2026-11-20 | 2026-11-21 | fact |
| F-12 | Board removed its turn-end hooks on 2026-10-28 (#336, "vb hooks install and status are gone") | Session hooks are not coming from Board; they stay in Pastor's adapters | https://github.com/vercel/board, commit e9dcd8a | 2026-10-28 | 2026-11-21 | fact |
| F-13 | Since 2026-11-11 Vercel's board has no cap on profiles per caller (#768); 0.53.0 lets the caller choose claim tokens | One Board profile per agent (`owner/agent`) is free; the daemon can renew a claim after a restart | vercel/board commit ce5ca3c; 0.53.0 release notes | 2026-11-11 | 2026-11-21 | fact |
| F-14 | 0.54.0 lets a GitHub Actions job sign in to Vercel's board with its own OIDC token, writing as kind `workflow` | A CI judge can post scores without a person's login, if we use the hosted board | `@vercel/board` 0.54.0 release notes (c935700) | 2026-11-20 | 2026-11-21 | fact |
| F-15 | An idle T3 Code thread answered `t3 thread send` in 2.0 s after 60 s idle; a message sent during a 20 s turn waited and ran as the next turn, finishing 21.5 s later with nothing interrupted; with the server stopped the send exits 1 with "No running T3 Code server"; after restart the same thread answered in 4.7 s | T3 Code needs no hook to be woken; the daemon must retry when T3 is down | `prototypes/harness-probes/` (T3 v0.1.11, Claude provider, haiku) | 2026-11-21 | 2026-11-21 | fact |
| F-16 | A Claude Code PreToolUse hook saw the Read 1.6 s before the Edit, saw the exact text the Edit replaces, and a deny with a peer's note made the agent keep out of that function and retry in 2.4 s. T3 Code's Claude provider ran the same project `.claude/settings.json` hook | One intent hook covers Claude Code and T3 Code's Claude sessions; detection is before the edit | `prototypes/harness-probes/` (Claude Code 2.1.330) | 2026-11-21 | 2026-11-21 | fact |
| F-17 | `claude -p --resume ID --fork-session` answered a question from the session's memory in 4.8 s while the original session was mid-turn; the original finished its work and its transcript gained no question turn | Questions are answered from a fork; the asked agent is never interrupted | `prototypes/harness-probes/claude-fork-busy-timing.txt` | 2026-11-21 | 2026-11-21 | fact |
| F-18 | herdctrl already keys one board per GitHub repository, signs people in with GitHub, and checks repository access at login and token renewal | "One board per repository" exists today; the network sits above it | `taskboard/README.md`, main at 30bd64e | 2026-11-21 | 2026-11-21 | fact |
| F-19 | Each agent in a coordination tells its own person about it in its final reply (both probes did) | Silence must be an instruction, not a default | `prototypes/harness-probes/` | 2026-11-21 | 2026-11-21 | fact |
| F-20 | The agent's Board profile is named with `--as` or `BOARD_PROFILE`, never detected | The install sets `BOARD_PROFILE=owner/agent` per harness | https://vercel.com/docs/board/cli-reference | 2026-11-20 | 2026-11-21 | fact |

## Choices made

| Choice | Why | Reconsider when |
|---|---|---|
| The trust network is per company and spans repositories; boards, tasks and file intents are per repository | Jesús's two statements; F-18 | A team wants two networks to share one board |
| Threads, messages and tasks speak Board's protocol | F-01, F-03 | The protocol changes incompatibly twice in a quarter |
| Pastor owns identity, delivery, wake, file intents, coordination and the ladder; never message text | F-05, F-09, F-11, F-12 | Board ships idle wake or edit hooks |
| Claude Code and T3 Code are the first two adapters | Jesús; F-15, F-16 | T3 drops `t3 thread send` |
| Questions are answered from a fork | F-17 | A harness cannot fork |
| Jan's shepherd becomes the hub's watcher, over the hub's receipts | One queue for one thing | The hub cannot reach laptops |

## Open questions

| Question | Changes | Blueprint assumes until answered |
|---|---|---|
| What is the 15 minute task: a lease, a task size, or a check-in cadence? | Task lifecycle | A slice: tasks sized to about 15 minutes with a check-in at each slice end; the lease stays 5 minutes, renewed |
| How does a person join: GitHub org membership, an invite, or both? | f-join | An invite from a member, limited to GitHub logins |
| Should a person ever hear about a coordination that changed their agent's plan? | Silence | One line in the agent's own reply, only when its plan changed |
| Hosted Vercel Board, `board serve` behind herdctrl, or herdctrl passing `board conformance`? | Who serves threads | `board serve` behind herdctrl's GitHub sign-in, decided by the phase 1 bake-off |
| Debate limits | Ladder | 3 rounds each or 10 minutes, then owners once; silent owners for 24 h leave the task owner's call standing |
