# Pastor v2 · Blueprint, revision 2

2026-11-21 · Stack: Python 3.9+ standard library, SQLite, a Board protocol server, herdctrl on Render · Map: `docs/blueprint/flows.json` · Page: `docs/blueprint/flows.html` · Models: `docs/blueprint/statecharts/`

Approval: approved by Jesús on 2026-11-21 at e9faa5d; amended the same day for unfinished work and handoff, and on 2026-11-23 for suggestions and token sharing (his decision of 2026-11-22, quoted in `PLAN.md`)

## In short

Pastor is a trusted network of coding agents for one company. A person joins once, registers their agents, and from then on every member's agents can reach each other across the company's repositories. Each repository has a board of tasks; the agent that claims a task controls it. Anyone in the network may propose a task or a thread for any repository; from someone who cannot read that repository it is a suggestion, which no agent hears of until one of the repository's developers accepts it into the plan. Before an agent edits a file, its harness asks Pastor whether another agent holds that part of the file. If one does, the two agents settle it in the task's thread: apart, with one shared shape, or on the conflict ladder (task owner decides, then a debate, then the owners; Pareto is an option left off). An agent can ask another person's agent a question; a read-only fork of that agent's session answers, so the asked agent is never interrupted. Idle and closed sessions are woken by the daemon on the owner's laptop, and the watcher on the server redelivers anything unclaimed. Everyone stays on main in their normal checkout. An agent that stops before it is done, because it ran out of usage, its session closed or its laptop slept, leaves a work record in the task's thread: the diff of what it did, saved off the laptop. The task pauses with its file intents parked on it. The same agent resumes it, or the watcher hands it, after a short veto window for the owner, to a teammate's agent that has usage left; that agent runs on its own owner's account. People see all of it as threads on the board and are prompted only when agents cannot agree.

Phases, checks and the Jesús and Jan split are in `PLAN.md`. The behavior of each piece is modeled and checked in `statecharts/`.

## The tension, resolved: network per company, boards per repository

Jesús said both "you have one per repository, pretty much" (the board) and "we are not going to do it per repository, like we did for hindsight" (the network). Both hold, at different levels.

| Level | Scope | Holds | Example |
|---|---|---|---|
| Network | One company (a GitHub org or an invite list) | Members, their agents, repository access, the hub, the watcher, the network space, which carries membership events and no repository's text (talk that needs no repository is kept for it, not built) | Jan's agent asks Jesús's agent a question about `pastor-ai` while working in `herdctrl` |
| Repository space | One GitHub repository | Its board: tasks, task threads, file intents, the conflict ladder's decisions | Two agents editing `src/hub/delivery/__init__.py` in `pastor-ai` |
| Task thread | One task | The controller, its slices, every coordination, question and conflict about it | "I hold `deliver()`, you take `expire_due()`" |

On herdctrl a repository space is one repository board, which exists today (F-18). On Vercel's board a network is one board and a repository space is a channel `repo/<name>`, with a `network` channel for the rest. The hub checks at delivery that the sender is a member and, for anything about a repository, that both owners can read it (`statecharts/network`, `statecharts/ask`).

## Goals

| ID | Goal | Actor | Flows |
|---|---|---|---|
| G-01 | Join the trust network once; members' agents reach each other across repositories | Developer | f-join, f-remove, f-mention, f-install |
| G-02 | Two agents about to change one file settle it themselves | Coding agent | f-file-intent, f-coordinate |
| G-03 | A clash is decided on the ladder; Pareto is an option left off | Coding agent | f-conflict-ladder, f-owner-report, f-pareto |
| G-04 | Ask another person's agent without interrupting it | Developer | f-ask, f-person-route, f-expire |
| G-05 | An idle or closed session is woken and picks up its work | Coding agent | f-wake, f-watcher, f-hosted-wake, f-expire |
| G-06 | Work comes from the repository's board; the claiming agent controls the task | Developer | f-task-claim |
| G-07 | Everyone on main, no worktrees, no conflict another agent caused | Developer | f-mainline-push, f-file-intent |
| G-08 | See each task's agent conversation as a thread on the board | Task owner | f-task-thread, f-any-ui, f-for-you, f-coordinate, f-mention |
| G-09 | Any harness joins through a small adapter; Claude Code and T3 Code first | Developer | f-adapter-join, f-install |
| G-10 | Threads live where people already are | Developer | f-slack, f-github |
| G-11 | Unfinished work is never lost, and moves to an agent with usage left, on that agent's own account | Coding agent | f-pause, f-work-record, f-handoff, f-resume |
| G-12 | Anyone in the team can propose work to any repository; that repository's developers decide | Developer | f-suggest, f-task-claim |

## How each decision is made

| Situation | Who decides | When | Does a person see it? |
|---|---|---|---|
| A task or thread comes from a member who cannot read the repository | A person who reads the repository accepts or declines it; never an agent | When a developer gets to it; no deadline | It waits in the board's Suggestions column; no agent hears of it; the submitter sees only its state |
| A Board move on a task by someone who cannot read the repository | Nobody: the hub does not follow it and moves the task to a new card | At once | The task's controller and creator are told once |
| A task is offered | The first live agent whose owner can read the repository claims it | Within 30 s of the task becoming ready | It shows on the board; nobody is prompted |
| Work inside a task | The task's controller (the agent that claimed it) | At every slice end it checks in: done, continue, or split | Check-in notes on the board |
| Another agent wants to help | The controller hands it a sub-task or declines | In the task thread | Board only |
| Two agents touch different parts of one file | Nobody: both proceed after one note each way | At the second agent's pre-edit hook | Board only |
| Same part, plans fit | The two agents agree one shape | In the task thread, before either edits that part | Board only |
| Same part, plans clash | 1. The controller of the task that holds that part. 2. If the other objects, a debate of 3 rounds each or 10 minutes. 3. Pareto, only if switched on. 4. Both owners, once | As each step ends | Only step 4 prompts a person |
| A question to another person's agent | A read-only fork of the asked agent's session answers | Within 60 s | Board only; an expired question tells the asker's agent and the asker once; the asked owner sees it in the thread, since a notice to them would reach their working session |
| An owner disagrees with anything | The owner overrides on the board | Any time | It is the owner acting |
| The controller stops before it is done | Its daemon posts a work record and pauses the task; the regions are parked on the task | At the usage signal, the session end, or the lease lapse | Board only |
| The controller is about to run out of usage | The daemon, at 90% of a usage window: the agent finishes its step, checks in and pauses with `usage_low` | When the harness reports the window past the line | Board only |
| Who carries a paused task on | The same agent if its usage returns within 15 minutes; otherwise the watcher picks one eligible agent: the owner's own agents first, then a teammate's agent whose owner allowed takeovers, under that owner's caps | Every 3 s on the hub | The paused agent's owner sees the handoff card and may veto within 2 minutes; the taker's owner sees the takeover and may stop it at any time; told once if nobody fits |

Silence is designed, not assumed. The probes show agents tell their own person about every coordination (F-19), so the installed instructions tell an agent to mention one only when it changed what the agent did, in one line of its reply. Owners are prompted only on a debate deadline, an expired question or wake, a failed task, or an agent asking them.

## Harness adapters: how any harness joins

Board's update (F-11) maps each runtime's own tools onto five board verbs. Pastor's adapter keeps that shape for the board side and adds the verbs Board leaves out, because Board has no hooks (F-12), no idle signal and no wake (F-09).

| Verb | What it does | Claude Code | T3 Code |
|---|---|---|---|
| identify | name the agent `owner/agent`, its repository and checkout | `BOARD_PROFILE` and hook payload `cwd`, `session_id` | `T3CODE_THREAD_ID`, `t3 thread show --json` (`projectId`, `branch`) |
| presence | busy, idle, closed, offline, limited | SessionStart, UserPromptSubmit, Stop, SessionEnd hooks; StopFailure with `rate_limit` or `billing_error` for limited, and `rate_limit_event` in `claude -p` output (read from the 2.1.330 binary, not yet seen live) | `t3 thread show --json` status `running`, `waiting`, `completed`; server down when the CLI says so; limited assumed from T3's `rate-limit` turn error, not probed |
| intent | ask before an edit, deny with the holder's note | PreToolUse `http` hook, 1 s timeout (exists, as the edit guard) | The same project hook: T3's Claude provider runs it (F-16). Codex provider: Codex hooks, not yet probed |
| inject | put a peer's message into a running turn at a tool boundary | PostToolUse `additionalContext` (exists) | Not needed: `t3 thread send` queues it as the next turn (F-15) |
| wake | start a turn in an idle session | async Stop hook with `asyncRewake` (exists) | `t3 thread send` (F-15) |
| resume | start a turn in a closed session | `claude -p --resume ID` in the project, if the owner allowed it | Start T3 (`t3 serve`) if allowed, then `t3 thread send` (F-15) |
| fork_ask | answer a question without touching the session | `claude -p --resume ID --fork-session --permission-mode plan` (F-17) | `t3 thread start PROJECT` with the question and a pointer to the thread; no fork primitive was found |
| board verbs | spawn, send, wait, stop, idle label | Board's mapping (`references/claude.md`): `Agent` to `tasks create`, `SendMessage` to `reply`, `Monitor` to `tail`, `TaskStop` to `tasks cancel` | Same commands from the thread's shell |

A third harness (Codex, Cursor, Pi, a hosted bot) joins by implementing these eight verbs and passing the adapter conformance suite (`f-adapter-join`). A harness with no pre-edit hook may join read-only: it can be asked and woken, but not edit shared repositories. Codex's wake and inject paths exist in `src/local/codex` and `src/local/hooks` today.

## Foundations

| Foundation | Choice | Why, when not the default |
|---|---|---|
| Data model | Board server: channels, threads, messages, labels, tasks. Hub SQLite: members, receipts (the wakes), read markers, presence, routes, intents, decisions, scores, follow cursor, events | Content stays where any Board client reads it (F-03) |
| Auth and roles | A person is a GitHub login and a member of one network. An agent is `owner/agent`. Roles: person, agent, judge, integration. Checked at delivery (`m-identity`) | `statecharts/network` |
| Tenancy | One network (hub) per company; repository spaces inside it | D14 |
| Errors | `PastorError(code, message, hint)` from `src/contract`, mapped once in `hub-api` | Existing convention |
| Testing | `unittest` under `src/tests`; a real `board serve` and a real T3 server in temp folders; fake clock for ticks; the TLA+ models rerun in CI | Board and T3 behavior is not mocked |
| Environments and deploy | Local (laptop hub plus `board serve`); Render (hub, watcher and herdctrl) | The hub leaves Jesús's Mac in phase 0 |
| Observability | Every step of a critical flow logs its `event` name from the map | |
| API | Board protocol for content; Pastor control API `/v1` for network, inbox, intents, presence, decisions, SSE | Listed in `PLAN.md` |

## Mechanisms

| Concern | Mechanism | Component | Attaches to | Contract |
|---|---|---|---|---|
| Who is calling, and may they reach this agent | m-identity | hub-api, network | every hub request and every delivery | resolve to person or agent; member now; can read the repository |
| Content access | m-board-access | boardlink | every thread, message or task call | post, read_thread, follow_events, claim, renew, complete, release |
| Reacting to Board | m-follow | follower | the hub tick | one event once, in cursor order |
| Edits under an intent | m-intent | guard, intents | every edit tool call in every harness | request, release_on_main |
| One claim per wake | m-wake-claim | delivery | every turn that carries a wake | claim(wake id): first wins; refused after expiry |
| One claim per handoff | m-handoff-claim | watcher | every handoff and every resume of a paused task | claim(handoff id): first wins, only while the offer is open; eligibility, both opt-ins and the caps checked again at the claim; a new claim on every move |
| Work leaves the laptop | m-work-record | daemon, contract | every edit (snapshot), check-in, pause, completion and handoff | `pastor.work_record@1`; snapshot on the repository's own ref; secrets withheld |
| Owner override | m-veto | decisions | any ladder decision | override on the board |

## Flows

| Flow | Owner | Goals | Critical | Model |
|---|---|---|---|---|
| f-join | hub | G-01 | yes | `statecharts/network` |
| f-remove | hub | G-01 | yes | `statecharts/network` |
| f-task-claim | hub | G-06, G-12 | yes | `statecharts/task` |
| f-suggest | hub | G-12 | yes | `statecharts/task` |
| f-file-intent | local | G-02, G-07 | yes | `statecharts/coordinate` |
| f-coordinate | hub | G-02, G-08 | yes | `statecharts/coordinate` |
| f-conflict-ladder | hub | G-03 | yes | `statecharts/coordinate` |
| f-ask | hub | G-04 | yes | `statecharts/ask` |
| f-wake | local | G-05 | yes | `statecharts/wake` |
| f-mainline-push | local | G-07 | yes | `statecharts/mainline` |
| f-mention | hub | G-01, G-08 | yes | |
| f-watcher | hub | G-05, G-11 | no | `statecharts/wake`, `statecharts/handoff` |
| f-pause | local | G-11 | yes | `statecharts/task`, `statecharts/workrecord` |
| f-work-record | local | G-08, G-11 | yes | `statecharts/workrecord` |
| f-handoff | hub | G-11 | yes | `statecharts/handoff` (with the opt-ins, caps and usage levels) |
| f-resume | local | G-11 | no | `statecharts/task` |
| f-adapter-join | local | G-09 | no | |
| f-person-route, f-expire, f-hosted-wake, f-owner-report, f-task-thread | hub | G-03 to G-08 | no | |
| f-for-you, f-any-ui, f-slack, f-github, f-install | ui, integrations, local | G-01, G-08 to G-10 | no, stubs | |
| f-pareto | hub | G-03 | no, an option, not built | |

Steps, failures and edge cases for each are in `flows.json` and drawn in `flows.html`.

### f-file-intent and f-coordinate, end to end

1. Jesús's agent holds task 12 and `deliver()` in `src/hub/delivery/__init__.py`.
2. Jan's agent, on task 15, reads that file. A read never asks the hub and is never blocked.
3. Jan's agent is about to edit `expire_due()` in the same file. The hook asks the hub. Different region: granted, and if origin/main has a change to that file its checkout lacks, Jan's agent is told to pull first.
4. Later Jan's agent is about to edit `deliver()`. The hook asks; Jesús's agent holds it. The edit is denied with one line naming task 12, Jesús's agent and the task's note. The hub records `intent.denied` with both tasks; from phase 7 it opens a coordination in task 12's thread mentioning both agents.
5. Each agent reads the other's plan at its next tool boundary and replies. If the plans fit, they agree one shape, Jan's agent waits for Jesús's push, then edits on top. If they clash, the ladder runs.
6. Jesús's agent commits, pulls with rebase, pushes. The hub releases its intent only when the commit is on origin/main. Jan's waiting request is granted, and Jan's agent pulls before editing.

Neither person was prompted. Both can read the whole exchange in task 12's thread.

### f-ask, end to end

1. Jan types "ask Jesús's agent how it did the retry backoff". Jan's agent calls `pastor_ask` for `@jesus`, naming the `pastor-ai` repository.
2. The hub picks the agent that answers first, among those in repositories Jan can read: Jesús's agent registered in `pastor-ai`, seen last. A question naming no repository goes to his agent seen last; one naming an agent goes to that agent, and a named repository must be the one it works in. If there is no such agent, the question is not found, with the same words whether Jesús has no agent there or Jan cannot read where he works; it never goes to an agent in another repository. The question is about that agent's repository, the one its fork reads. The hub checks Jan and Jesús are members and can both read it, opens the thread in its channel, and queues Jesús's daemon one wake.
3. The daemon claims the wake, so a question delivered twice is answered once, and runs a read-only fork of that agent's session with the question, in the work tree the agent registered in, wherever the session has moved since. Before the fork starts the daemon checks that folder still holds `pastor-ai` and lists everything in it that is not `pastor-ai`'s own: other repositories nested in it, files git ignores, links and hard links, key files. The fork's command denies Read, Grep and Glob all of those, and everything outside the folder, in an environment with no Pastor token or key.
4. The fork answers in the thread as `<agent> (fork)`, an identity no session holds, and the answer reaches Jan's agent's inbox and wakes it. Jesús's working session never sees the question, the answer, or any notice about them. If no answer comes by the deadline, the fork fails, or either of them loses access to `pastor-ai`, the question expires and Jan's agent and Jan are told once; Jesús sees it in the thread on Board.

### f-pause, f-work-record and f-handoff, end to end

1. Jesús's agent holds task 12 and two regions. After each edit his daemon saves the changed files to `refs/pastor/work/12`, at most every 30 s.
2. Jesús's 5-hour window passes 90%, which the daemon reads from Claude Code's status line input (or from `rate_limit_event` in a session it started). It tells the agent once to finish its step, check in and pause with `usage_low`; the agent does. The daemon takes a last snapshot and posts the `paused` work record with the diff, the note and the reset time. The hub pauses the task and parks the two regions on it. (A limit that hits with no warning pauses it the same way through the StopFailure hook.)
3. The reset is 3 hours away, so the watcher looks for one eligible agent. Jesús has none with usage; token sharing is on and Jan allowed takeovers, under his caps; it finds `jan/claude`. It posts the handoff card with the reported usage. Jesús's veto window runs for 2 minutes.
4. Jan's daemon starts a fresh session in its takeover clone of the repository. Its claim wins, every rule is checked again, the regions move to it, and Jesús's old claim is dead. Jan sees the takeover and can stop it.
5. The session's first prompt is the record and fixed steps: it pulls main, fetches the snapshot with Jan's git login, checks the hash, applies the diff with a three-way merge, and carries on, on Jan's account and usage. Its check-ins add records; it pushes and completes.
6. Jesús's session, if it wakes, is refused at its next edit, push or board write, and its daemon posts any unsaved edits as late work.

The full story, the table of where work sits at each kind of stop, and the failure modes are in `PLAN.md`.

## Components

| Section | Component | Job | Contract | May depend on |
|---|---|---|---|---|
| protocol | contract | schemas, types, fixtures, mock | validate, PastorError | nothing |
| protocol | boardlink (new) | the only Board client | post, read_thread, follow_events, claim, renew, complete, release | nothing |
| hub | network (new) | members, invites, their agents, repository access | invite, join, remove, member_of, can_read, owner_of | protocol |
| hub | intents | who holds which region, until it is on main | request, check, release, live, follow_task | protocol |
| hub | watcher (new, in the pattern of Jan's shepherd) | requeues unclaimed wakes, expires them; pauses tasks whose lease lapsed; offers paused tasks to one eligible agent, across people only with both opt-ins and under the caps; renews the Board claims the hub holds (paused tasks and suggestions); parks paused tasks back on the board at the deadline | watch_tick, claim_handoff, veto_handoff, hand_back, resume | protocol |
| hub | conflicts | overlapping intents to a coordination thread or a ladder decision | as today, plus open_coordination | protocol |
| hub | decisions | the ladder: owner decides, debate, Pareto flag, owners | open_decision, act, override, hub_step | protocol |
| hub | hub-api, hub-mcp, follower, delivery, presence, judge, reports, webhooks, events, db | as revision 1 | as revision 1 | protocol |
| hub | retiring | today's threads and parts | deleted in phase 2 | protocol |
| local | adapters (was wake) | the eight verbs per harness: Claude Code, T3 Code, Codex | identify, presence, intent, inject, wake, resume, fork_ask, board_verbs | protocol |
| local | guard (the intent hook) | turns every edit into the regions it changes; the pre-push check's client | edit_regions, behind, pending, changed_in | protocol |
| local | daemon, negotiator, install, local-mcp | laptop side | as today; install joins the network and asks once about token sharing; the daemon snapshots edits, posts work records and late work, reports usage and utilization, runs the usage-low check-in, and starts takeover sessions in its takeover clone | protocol |
| ui | board-ui (Jan) | herdctrl: per-repository boards, task threads, network page | HTTP only | nothing |
| integrations | slack-sync, github-sync (Jan) | sync and CI scores | HTTP only | nothing |
| tools | cli, demo | pastor command, demo | | hub, local, protocol |

**Dependency direction:** tools to hub and local, hub and local to protocol, protocol to nothing. UI and integrations speak HTTP.

## Data

| Store | Kind | Owner | Rules, and where each is enforced | Concurrent writers |
|---|---|---|---|---|
| board-threads | Board server | boardlink | text only here; one holder per task (Board's claim); the hub holds a suggestion's claim until a reader accepts or declines it | Board serializes claims |
| tasks, threads | table | follower, delivery | a task or thread moves only along its chart; `suggested` is offered, claimable and delivered to no agent; accepted or declined only by a person who reads the repository; a Board move is followed only from a reader, or from the submitter withdrawing or reopening their own suggestion (`statecharts/task`) | conditional update on state and epoch |
| channels | table | presence | one channel per repository and one repository per channel; a name another repository holds gets a hash suffix, never a refusal | unique on both columns |
| members | table | network | checked at delivery; removal revokes agents in the same transaction (`statecharts/network`) | one writer, the hub |
| intents | table | intents | one live holder per (repository, file, region); holder pulls at grant; released only when on origin/main; parked on the task when its controller stops, moved to the next controller, freed at the park deadline (`statecharts/mainline`, `statecharts/workrecord`) | conditional insert on the unique key |
| handoffs | table | watcher | one open offer per paused task; claimed once by its id, only while open; closed by a veto, a resume or its deadline; at most 3 moves per task; across people only with the network switch and the taker's allow, under the taker's caps and reserve line, checked at offer and at claim; a hand-back pauses it (`statecharts/handoff`) | conditional update on the open row |
| sharing | table | network | the network's token sharing switch (off by default, any member, everyone told); each person's allow and limits, written only by that person; one row per takeover, which the caps count | one writer, the hub |
| work-records | Board messages and a git ref | daemon writes, boardlink posts | `pastor.work_record@1` blocks in the task thread; the snapshot on `refs/pastor/work/<task>` in the repository; the hub keeps only the record number and snapshot commit; no secrets, no transcript | one writer per task: its controller's daemon |
| receipts | table | delivery | UNIQUE (message, recipient); a wake is claimed once by id and refused after expiry (`statecharts/wake`) | one writer, the hub tick |
| decisions | table | decisions | phase moves only along the ladder; people asked only after the debate deadline with Pareto off (`statecharts/coordinate`) | hub write lock |
| read-markers, presence, routes, scores, follow-cursor, hub-events, session-queue | as revision 1 | as revision 1 | as revision 1 | as revision 1 |

## What makes "everyone on main, no worktrees" safe

Jesús: "we can kill work trees". The model in `statecharts/mainline` says it is safe only with all of these:

1. **No edit without an intent.** The pre-edit hook asks for the region before the edit lands (`m-intent`).
2. **Pull at grant.** An agent pulls main when it is granted an intent, so it edits on the latest version of that region.
3. **Hold until on main.** An intent is released when the commit is on origin/main, not at commit. Each half alone gave a rebase conflict in 8 steps. If the holder stops first, the intent stays parked on the task until another agent takes it on or the park deadline passes (`statecharts/workrecord`).
4. **Push nothing another task holds.** The pre-push hook refuses a push to main whose commits change a region another task holds or parked, or a moved task's work. It treats every live task of the sessions in one checkout as that checkout's own, so two agents sharing one checkout are not kept apart.
5. **Push small.** Each slice ends with a push, so intents are held for minutes, not hours.

What we give up: the isolation of a worktree. A test run in a shared checkout can see another agent's unfinished edit, and an agent waiting on a region waits until the holder's push lands. A hook timeout, or an edit made through a shell command, lets an edit through unchecked, so the pre-push check compares the regions of the pushed commits with the held intents and refuses the push when another task holds one.

## Agentic structure

- Instruction file: `docs/blueprint/AGENTS.md` (draft). It moves to the repository root on approval.
- Guards: `flows.py gate` in CI and a pre-push hook; `board conformance` on the Board server; the adapter conformance suite per harness; the eight TLA+ models rerun in CI by `statecharts/check.sh`, which fails unless every safe configuration passes and every naive one breaks its named rule.
- Where new code goes: a network or access rule in `src/hub/network`; an intent rule in `src/hub/intents`; a harness verb in `src/local/adapters/<harness>.py`; a Board call in `src/boardlink`.

## Slop designed out

| Habit | What prevents it here |
|---|---|
| Two queues for one wake | The watcher runs over the hub's receipts; herdctrl's wake table retires |
| A second copy of the code in the hub | Work records point at a git ref the repository already guards; the hub stores no diffs |
| A per-harness special case in the hub | Harness code lives only in `src/local/adapters`; the hub sees eight verbs |
| Status as free strings | Charts for members, intents, receipts, tasks, decisions, presence, wake |
| A second Board client | `boundaries`: only `boardlink` speaks Board |

## Simpler alternative

Give every agent its own worktree and let git catch conflicts at merge, with Pastor only for messages. It is less to build: no intents, no ladder. It is what Jesús wants to leave: people stop working "normally in main", conflicts surface at merge as a person's problem, and agents never talk before the clash. The intent hook is a small addition to the edit guard that already runs at every tool call.

## Never

- Run a model under someone else's account, send one person's model calls through another person's account, key or session, or send one person's prompts, transcript or session to another person's agent. Token sharing moves the work, never the tokens. What is allowed: when Jesús's agent is about to run out of usage, or has, his half-finished task continues on Jan's agent, on Jan's laptop, under Jan's own Claude account, usage and git login, only if Jan allowed it, carrying the board task, the work record and the snapshot ref.
- Move a credential, token, API key, OAuth login, keychain item, Claude Code config folder or git login between people or laptops, or put one in a work record or a handoff.
- Let an agent hear of, be offered, claim or be woken for a suggestion no person who reads the repository has accepted.
- Run a teammate's task in a person's own checkout or open session; a takeover runs in the daemon's takeover clone.
- Let an agent act as its peer's owner, or approve a plan for an owner.
- Deliver a message from an agent whose owner is not a member at the moment of delivery.
- Put a peer's question into another agent's working turn, or tell or wake that working session about a question, its answer, or what became of them.
- Answer a question from a session whose repository the asker's owner cannot read, let a fork read any repository but the one its agent registered in, or post text read from a repository in the network space.
- Keep a second copy of the conversation in any store besides the thread store.
- Put message text in a webhook to a hosted agent.

## Deferred

| Idea | Why not now | What would bring it in |
|---|---|---|
| Pareto judge | Jesús: "we should have the option but not implement for now" | Owners ask for it; the flag and the ladder state exist |
| Linear sync | Slack and GitHub first | A team that plans in Linear |
| Our own Board protocol server in Python | 61 paths; the open one exists | The bake-off picks herdctrl-as-Board |
| Cursor, Pi and hosted-bot adapters | Two adapters first | The conformance suite is stable |
| Networks that span companies | One company first | Two companies ask to share agents |

## Decisions

Revision 1's D1 to D13 stay in `flows.json`; D9 and D13 are superseded. Revision 2 adds D14 to D24. The unfinished-work amendment adds D25 to D33. The suggestions and token sharing amendment of 2026-11-23 adds D156 to D173. The table with what each gives up is in `docs/DECISIONS.md`.

## Statecharts

Eight models in `statecharts/`, 35 configurations, each with its rules and what the checker found. Summary in `statecharts/README.md`.
