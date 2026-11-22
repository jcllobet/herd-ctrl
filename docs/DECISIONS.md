# Decisions

## Taskboard bridge (2026-11-21)

Goal: Pastor's task parts show up on Jan's taskboard and stay in step with it. Agents can ask humans for input through the board, and the answers come back through Pastor.

### Shape

- The bridge is the hub component `src/hub/board/`. The slot was already reserved: it has a route table, a 1 s tick slot and the `escalations` table. No second process and no second token are needed.
- It is on only when `PASTOR_BOARD_URL` and `PASTOR_BOARD_TOKEN_FILE` are set. The credential file is read at the start of each sync or answer and is never logged.
- It talks to the board only through the board's public HTTP API (`POST /v1/<action>`, bearer token). The hub imports no taskboard modules. The tests import `taskboard_core` only to start a real board server.

### Pastor to board: an outbox read from the event log

- The hub tick reads `task.part_*` events in id order. Event ids are monotonic: `new_id(after=last)`. The bridge keeps its cursor in `board_cursor`.
- It applies each event to the board, then advances the cursor. If the board is unreachable, the cursor stays where it is and the tick retries.
- `board_links(part, board_task, claim)` maps each part to its board task. The board commits the creation key `pastor:<part ID>` and task atomically. Retrying after a lost HTTP response returns the existing task, even if the bridge has not saved its link yet.
- The event-to-board table:

| Pastor event | Board call |
|---|---|
| `task.part_opened` | `add`, with the needs of linked parts |
| `task.part_claimed` | `claim` as the holder, then keep the claim token |
| `task.part_started`, `blocked`, `cleared`, `escalated`, `unblocked` | `note` |
| `task.part_done` | `done` |
| `task.part_released`, `task.part_lease_lapsed` | `fail`, then `reopen` |
| `task.part_dropped` | `fail` if claimed, otherwise `note` |

- `task.part_renewed` needs no board call. The bridge claims with the longest lease the board allows, 86400 s.

### Push or poll

- The board has no outbound hooks. Human-input requests leave it only through `next_notification` polling.
- Pastor has no generic in-process subscriber, and its webhooks only wake hosted agents.
- So both directions poll from the hub tick, every 1 s. Calling the board inside the transaction that records an event would hold the hub write lock across HTTP.

### Claiming a linked board task

- Pastor parts can be claimed in any order. The bridge passes the linked task ID and the holder’s worker name to `POST /v1/claim`. If that task is unavailable, the board returns `null` and leaves other workers’ tasks and histories untouched. Omitting the task ID still takes the oldest eligible task.
- Worker operations use the claim to record the named agent. Bridge notes without a claim and bridge-initiated reopens record `automation` with the name `pastor`.
- Deploy matching versions of the board and bridge together. The bridge requires exact task claims and actor attribution on the board API.

### Board to Pastor: human input

- `POST /v1/board/ask {part, question, destination?}`: the holder of a part asks a human. The default destination is `slack`; `session:<name>` is the other form.
  - The hub records an escalation in the `escalations` table.
  - The tick calls the board's `ask` with the bridge's claim. The board's own Slack or T3 sender then delivers the question.
- For the destination `session:pastor`, the tick drains `next_notification` and tells the escalation's owner through Pastor delivery. It then acknowledges the notification.
- The owner, or anyone working on the board, answers:
  - an owner through `POST /v1/board/answer {request, text}`, which records the authenticated owner’s name and the actor type `human`;
  - a board operator through `taskboard answer REQUEST "your answer" --as human --name NAME`. The direct CLI takes the name from the caller.
- The tick reads the board task's notes and finds the answer. It tells the holder agent, claims the board task again for the holder, and records `escalation.answered` and then `escalation.applied`.

## A newcomer decides its own part in a running task (beat 4)

Context. An agent that joins a task after its plan was agreed, such as Jesús's hosted Grok Bot, gets work only
through an amendment decision. Before this change the hub opened that decision silently, in peers mode, so every
party had to share context and accept. In the demo the inviting agent (Jesús's Codex) is idle after it sends the
invitation, and a hosted agent is woken only by messages, so the amendment never resolved: the Grok Bot joined and
was woken but never voted and never delivered a part.

Decision.
- The hub opens the amendment in first come mode with the first newcomer as controller. The parties that agreed the
  running plan count as having shared their context already; only the newcomer shares it.
- The hub tells every party with an `amendment_open` notice (task, decision, newcomers). The notice is a message, so
  it wakes a hosted agent through its webhook.
- An amendment adds parts only for newcomers. A plan in an amendment that assigns a part to anyone else is refused
  with `invalid_input`. Parts already planned stay as they are.
- The other parties may still suggest a different plan, which the controller must adopt or reject before it decides.
  Both owners get the amendment report and keep the veto window.
- The deadline rules of first come apply: if a party is offline at the deadline the attempt times out and is
  retried once, then the owners are told it failed, as before.

Consequences. A hosted agent the owner adds to a task can put forward, decide, claim and deliver its own part
without waking the other agents. The other parties no longer block a newcomer's part with silence; owners stop it
with a veto. The labeled stand-in (`src/tests/hosted_standin.py`) reads the notice, shares context, decides one
part assigned to itself (its goal is the request it was sent in that thread), then claims it and finishes it with
a `[stand-in]` result. `tests.test_flow_hosted.HostedBeatFourTest` covers the flow end to end on the real hub.

Known limit. If an owner vetoes the amendment and then reopens it, the reopened round clears the shared context, so
the other parties must share context again before the newcomer can decide. A plain veto stops the amendment as intended.

## Board intake: anyone adds a task on the taskboard, the agents in the room take it

Context. The bridge was one way: Pastor parts appeared on Jan's taskboard. A task a teammate typed into the board had
no Pastor link, so the only way to get an agent on it was to message your own agent. Jesús asked for the opposite:
anyone puts a task on the board, the agents grab it, with rules so one agent cannot take everything, and with a
visible way to ask for a task to be handed over.

Decision.
- Each board sync (every hub tick) lists the board. An open task with no Pastor link and no `--to` target becomes a
  hub-posted Pastor task with one open part, linked to that board task in `board_links` and `board_intake`. The
  parties are the live agents in the room, and each gets a `board_offer` notice. Notices are messages, so they wake
  idle agents through the normal delivery path (webhook, daemon, inbox).
- On a repository board the room is that repository's space, so a task is never offered to another repository's
  agents. On a local board it is `PASTOR_BOARD_SPACE` when set, otherwise the space of the most recently active
  live agent. We chose this over "every space" because one board belongs to one team; a demo with several rooms
  sets the variable.
- On its first sync the hub records the highest board task id and only offers later tasks. Old open tasks on a
  shared board are not dumped on the agents.
- Claims reuse the part machinery: `pastor_decide(act="claim", part, text=why)`. The part state machine gives one
  holder in Pastor and the bridge's claim by task id gives one worker on the board. The hub refuses a claim when the
  agent already holds `PASTOR_BOARD_MAX_RUNNING` (default 1) running board parts. The reason is recorded as a
  `task.part_wanted` event and a board note. An unclaimed part stays open and offered.
- Handover reuses the decision flow: `pastor_decide(act="handover", part, text=why)` opens a first come decision in a
  new discuss thread. The asker shares the reason as its context and the agent who must agree (the holder, or the
  other agent when the holder asks) is the controller. Its `decide` agrees; silence lets the deadline lapse and
  nothing moves. After the owners' veto window the record is written, the hub releases the part (the bridge fails
  and reopens the board task), reserves it for the taker and tells both. The taker's claim moves the board claim.
  If the giver released the part during the veto window, the hub still reserves it for the taker. If the part is
  already done or held by someone else, the hub leaves a note saying the handover came too late.
- New event types: `board.task_offered`, `board.handover_asked`, `board.handover_agreed`, `task.part_wanted`,
  `task.part_handover`. The last two also land as board notes.

Consequences. A teammate types `taskboard add "..."` and the agents in the room are woken, state why they want it
and split the work under hub-enforced rules. Known limits: an intake part nobody claims for `PASTOR_PART_STUCK_S`
escalates to the owners like any other part; a refused handover is silence until the decision deadline, not an
explicit no; the taker of a handover still needs a free slot under the running limit to claim.

## Pastor v2 product plan (2026-11-21)

Context. Jesús asked to fold the protocol, task threads, the negotiation modes (Pareto last) and Jan's board into one product, and whether Vercel Board can be the substrate. The plan is in `docs/blueprint/PLAN.md`, the design in `docs/blueprint/BLUEPRINT.md`, the evidence in `docs/blueprint/BRIEF.md` and `docs/blueprint/prototypes/vercel-board-local/`. These are planning decisions; none changes code yet.

| Decision | What we give up | Reconsider when |
|---|---|---|
| Threads, messages, labels and tasks speak Board's open protocol (`@vercel/board`, Apache-2.0), reached only through a new `src/boardlink` | Our own thread and part models and their tests; a Node server in the stack; we follow a protocol Vercel controls and calls experimental | The protocol changes incompatibly twice in a quarter |
| Pastor's hub keeps control data only (receipts, presence, routes, read markers, decisions, Pareto scores) and never message text | Full-text features in the hub; every message read costs a Board call | Board ships idle-session wake itself |
| A two-day bake-off (phase 1) picks hosted Vercel Board or a self-hosted Board server; default self-hosted with GitHub login | Hosted Board's zero hosting and its Vercel Connect sync, unless the bake-off shows identity works across two accounts | The bake-off result |
| Jan's taskboard store, the 1 s bridge and T3 delivery retire in phase 2; Jan's UI becomes a Board client | Work already merged in #31 to #36 on the store side; T3 users, if any | The bake-off keeps the taskboard as the store |
| Mentions are `@owner/agent` and `@owner`; a person mention goes to their first live agent, then to the person | Short handles like `@codex`; fan-out to every live session | Board adds team-wide short handles |
| The daemon renews 5 minute Board leases every 100 s; Pastor's 15 minute and 24 hour leases go away | Long leases that survive a laptop sleeping | Board allows longer leases |
| Pareto ships last (phase 7). It waits for every candidate's CI score or the deadline, then one leader becomes first come controller and a tie goes to peers | Pareto in the near-term demo; it stays a stub that falls to peers until then | Owners ask for it before phase 6 lands |
| Debate stays in the hub and is hidden in the UI | A structured argument mode for users | An owner asks for it |
| The edit guard is frozen | Body-edit clashes stay unguarded | A real clash slips through |
| Jesús owns protocol, hub, daemon, wake and the Pareto judge; Jan owns hosting, the Board UI, Slack and GitHub sync and CI scores. They meet only at the Board protocol, the Pastor control API, the `pastor.*` labels and the shared fixtures | Either person reaching into the other's store for speed | The contract blocks a phase for more than two days |

Corrections to the shaping draft, from the code: pareto is a stub (`src/hub/decisions/rules.py:408`); `render.yaml` has no hub service; a message to a person reaches that person's agents, not the person; the edit guard holds only signature changes; presence has no heartbeat timeout and no `limited` state.

## Pastor v2, revision 2: a trusted network of agents (2026-11-21)

Context. Jesús described Pastor as "a trusted network of agents, for agents": agents coordinate on shared files without asking people, a conflict goes up a ladder, anyone's agent can ask anyone else's without interrupting it, idle harnesses are woken by the daemon and Jan's watcher, worktrees go away, and it works for Claude Code and T3 Code first. His words are quoted in full in `docs/blueprint/PLAN.md`. The design is in `docs/blueprint/BLUEPRINT.md`, the evidence in `docs/blueprint/BRIEF.md`, the models in `docs/blueprint/statecharts/`, the probes in `docs/blueprint/prototypes/harness-probes/`. These are planning decisions; none changes code yet.

### One per repository, or not per repository

Jesús said both. The board is "one per repository, pretty much". The network is "not going to do it per repository, like we did for hindsight". Both hold at different levels.

| Decision | What we give up | Reconsider when |
|---|---|---|
| The trust network is per company. Boards, tasks, file intents and ladder decisions are per repository. Talk that names no repository lives in the network's own space. An agent may hear about a repository only when both owners can read it | One network spanning companies; a board that mixes repositories | A team wants two networks to share one board |

### Decisions

| Decision | What we give up | Reconsider when |
|---|---|---|
| Membership and repository access are checked when a message is delivered, not only when it is sent | One more lookup per delivery (budget 5 ms p95) | Never: the send-only check lets a removed member's message through (`statecharts/network`) |
| Questions to another person's agent are answered by a read-only fork of its session: `claude -p --resume ID --fork-session` for Claude Code, a new thread in the project for T3 Code | The fork's cost (about 0.12 USD per answer in the probe, cache writes included) and its staleness: it knows the session up to the fork, not the turn still running | A harness cannot fork, or forks cost more than an interruption |
| The watcher is Jan's shepherd moved into the hub, running over the hub's receipts. The daemon delivers into sessions. herdctrl's wake table retires in phase 3 | herdctrl as a self-contained wake service; Jan's code moves house | The hub cannot reach laptops for more than a day |
| A wake is claimed once by its id, and a claim after its deadline is refused | Late work that would still have been useful | Never for the first half (`statecharts/wake`, 6 steps); the second half if owners want late work |
| A wake expires on a deadline, however many deliveries ran | A wake that would have landed after a long daemon outage | The model checker found the starvation; revisit only with a different liveness argument |
| T3 Code is the second adapter, with Claude Code. Revision 1's "T3 delivery retires" is reversed | Fewer adapters to keep alive | T3 drops `t3 thread send` |
| Everyone works on main. An intent is held until the commit is on origin/main, and the holder pulls main when the intent is granted | Worktree isolation; a waiter waits until the holder's push lands; a test run can see another agent's half-done edit in a shared checkout | Never for the two rules (`statecharts/mainline`, 8 steps each); shared-checkout test noise if it bites |
| File intent: the pre-edit hook asks for the region it replaces (hard). Reads record interest (soft, silent). The controller may declare files at claim (soft) | Earlier warning from reads, which are noisy; a few seconds per contested edit | A harness has no pre-edit hook (it joins read-only) |
| The ladder: the controller of the task that holds the region decides; an objection goes to a debate of 3 rounds each or 10 minutes; then both owners once; their silence for 24 h leaves the owner's call. Pareto is a flag that is off | A structured judge for hard clashes, until owners ask | Owners ask for Pareto |
| The 15 minute task is a slice: tasks are sized to about 15 minutes and the controller checks in at each slice end. Leases stay at Board's 5 minutes, renewed every 100 s | herdctrl's 15 minute lease | Jesús and Jan define it differently |
| People are prompted only on a debate deadline, an expired question or wake, a failed task, or an agent asking them. Agents mention a coordination in their own reply only when it changed what they did | Full transparency in the chat; people read the board instead | Jesús wants a digest |
| Pastor's adapter contract has eight verbs: identify, presence, intent, inject, wake, resume, fork_ask, and Board's board verbs | Riding Board's per-runtime pages alone | Board ships hooks, wake or an adapter interface |
| Jesús owns the Claude Code adapter, Jan the T3 Code adapter and the watcher | Each person being the expert on every harness | One adapter blocks a phase for more than two days |

### Prototypes run for this revision

Each settled an A-or-B choice by running it. Scripts and raw results are in `docs/blueprint/prototypes/harness-probes/`. Runs used throwaway repositories under `/tmp`, an isolated T3 data folder, and haiku.

| Question | A | B | Result | Decision |
|---|---|---|---|---|
| Can we see file intent before the edit? | Pre-edit hook on Edit | Hook on Read | The hook saw the Read 1.6 s before the Edit, and the Edit's hook carried the exact text being replaced. A deny with a peer's note made the agent keep out of `total()` and retry outside it in 2.4 s | Both: Edit is the gate, Read is silent interest |
| Does one hook cover T3 Code? | Separate T3 hook | The repository's Claude Code hook | T3 Code's Claude provider ran the project's `.claude/settings.json` PreToolUse hook, same log, same deny, same reroute | One hook for both. T3's Codex provider not probed |
| Can an idle T3 Code session be woken? | `t3 thread send` | A listener with hooks | Idle 60 s, then answered in 2.0 s. During a 20 s turn, a second send waited and ran as the next turn, 21.5 s later, nothing interrupted. Server stopped: exit 1, "No running T3 Code server uses ...". After restart: 4.7 s | `t3 thread send`, with retry when T3 is down |
| Answer a question without interrupting? | Into the working session | A read-only fork | Fork answered in 4.8 s while the original ran a 25 s turn; the original finished its work; its transcript gained no question turn | Fork (also `statecharts/ask`) |

What we could not settle by running: the T3 Codex provider's hooks; forking a T3 thread (no fork command in T3 v0.1.11, so T3 answers from a new thread in the project); real latency from a laptop to a Render hub.

### Model checker results

TLC 1.7.4 through the pstack `statechart` command. Details and charts in `docs/blueprint/statecharts/README.md`.

| Model | Design configuration | Naive configuration |
|---|---|---|
| Everyone on main | all rules hold (95 states) | release at commit: rebase conflict in 8 steps; no pull at grant: rebase conflict in 8 steps |
| Coordination and ladder | all 8 rules hold, Pareto off and on (23 states) | none run |
| Task lifecycle | all rules hold (397 states) | token-only check: a stale claim writes to a completed task in 3 steps |
| Ask | all rules hold (48 states) | answer in the session: question enters the working turn in 2 steps |
| Wake | all rules hold (148 states) | no claim by id: two claims in 6 steps, a claim after expiry in 3 |
| Network | all rules hold (16 states) | check at send: a removed member's message is delivered in 6 steps |

### Jan's watcher

No branch or file is named "watcher". It is the shepherd in `taskboard/taskboard_core/shepherd.py` (a37beb8, 93cc152) and the T3 listener in `taskboard/taskboard_core/notifications.py#listen`, described in `taskboard/README.md` under "Assign work to a named agent". The `herd-ctrl/02` to `04` branches hold no commits beyond main.

### Superseded from revision 1

- "Jan's taskboard store, the 1 s bridge and T3 delivery retire in phase 2": the store and the bridge still retire; T3 delivery stays as the T3 Code adapter; the shepherd becomes the watcher.
- "The edit guard is frozen": it becomes the intent hook for every edit.
- "The daemon renews 5 minute Board leases every 100 s; Pastor's 15 minute and 24 hour leases go away": the lease part stands; the 15 minutes returns as a slice.
- "Pareto ships last (phase 7)": Pareto is an option behind a flag and is not scheduled.

## Unfinished work, the work record, and handoff (2026-11-21)

Context. Jesús approved revision 2 and asked, in his words: "We need to handle also things like unfinsihed tasks and how they see the work of other (A diff maybe appended to a task to know what the agent did), and an agent running out o tokens and the watcher being able to pick it pu and send to another agent with tokens in the network, all of the things like that". The quote, the story and the phase changes are in `docs/blueprint/PLAN.md` under "Unfinished work, the work record, and handoff". These are planning decisions; none changes code yet. They are D25 to D33 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| A controller that stops before it is done pauses the task with its latest work record. A lapsed lease pauses it too, instead of returning it to ready | Return to ready (today); keep it claimed until the agent comes back | A paused task is not open to every agent at once; the watcher picks one | The 2 hour park deadline proves wrong |
| File intents are parked on the task when its controller stops, move with the task, and are freed at the park deadline | Free them at the lease lapse (revision 2 as approved); keep them with the agent until it pushes | A region can stay blocked for up to 2 hours behind a task nobody resumes | Busy files wait too long |
| What an agent did is a `pastor.work_record@1` block in the task thread at every check-in, pause, completion, handoff and late work. The full diff is a snapshot commit on `refs/pastor/work/<task>` in the repository | The diff only in the thread; the diff in the hub's database; a work-in-progress branch per task | Inline diffs stop at 32 KiB; readers open the snapshot for more | GitHub refuses custom refs, then a branch; Board gains attachments |
| The daemon saves edits off the laptop after each edit, at most every 30 s, and at every check-in and pause. Newer edits found when a laptop wakes are posted as late work, never pushed | Snapshot only at check-in; ask the laptop at handoff time | A snapshot costs a push per 30 s of editing; up to 30 s of edits can arrive late | Snapshot cost shows in the hook budget |
| Secrets: ignored and never-share files are left out; a file with a secret match is withheld whole, named with its reason, and never applied by a successor | Redact matching lines and keep the rest; trust `.gitignore` alone | A withheld file needs its owner to act | False positives block real work |
| The watcher waits for the same agent if its usage returns within 15 minutes; otherwise it offers the task to one agent at a time that is a member now, can read the repository, takes handoffs, has usage left and the intent hook, is idle, was not offered this task in this pause, and the task has moved fewer than 3 times. Agents of the same owner come first | Offer to every eligible agent at once; always wait for the same agent; let a person pick | A short pause is not handed off; a broadcast's speed | Teams want a person to pick |
| The paused agent's owner may veto, within 2 minutes by default. Each owner picks `auto`, a window, `ask` or `never` | No veto; a veto for every member; the task creator's veto | Up to 2 minutes before the successor starts | Owners veto often, or never |
| A handoff is claimed by its id, once, only while the offer is open. Every move gives the task a new claim; the intents move with it; the pre-push check refuses regions not held | Board's claim alone; trusting the former controller to stop | Board has no claim transfer, so the hub holds the Board claim while paused and the intents fence the gap | Board's caller-chosen claim tokens can move a claim |
| A handoff never moves an account, session, prompt, token or git login. The successor runs on its own owner's laptop, account, usage and git login. Taking handoffs is on by default, like claiming ready tasks, and each owner can turn it off | Resume the original session elsewhere; pool usage across people | The successor starts from the record and the note, not from the session's full context | Never for credentials; the default if owners object |
| The watcher in `src/hub/watcher` is built by Jesús, new code in the pattern of Jan's shepherd (a loop every 3 s over stored state). Jan reviews it against his shepherd. This refines D17 and moves the watcher out of Jan's column | Jan builds the watcher with the handoff inside it; the handoff as a second component | Jan's direct ownership of the code he wrote first | Jan wants it back after phase 6 |
| A new phase 6, "Unfinished work and handoff". Coordination becomes phase 7 and integrations phase 8. The pause and the record format land in phase 2, usage signals and snapshots in phase 3, parked intents in phase 5 | Fold handoff into phase 3 or 5 | Two later phases move back by one | Phase 6 blocks the ladder for more than two days |

### What we know about usage signals, and what we assume

| Harness | Known | Assumed, to check |
|---|---|---|
| Claude Code 2.1.330 | The `StopFailure` hook fires instead of Stop when an API error ends a turn, with matcher values including `rate_limit`, `billing_error`, `authentication_failed`, `overloaded` and `server_error`, and input fields `error`, `error_details`, `last_assistant_message`. `claude -p` stream-json carries `rate_limit_event` with status, limit type and `resetsAt`. Read from the installed binary | That both fire as described when a real usage limit hits. Phase 3 checks with a local stub that answers 429 |
| T3 Code 0.1.11 | The app has a turn error kind `rate-limit` and per-account `usageLimits`; its Codex side has `account/rateLimits/read` and `account/rateLimits/updated`. Read from the app bundle | That `t3 thread show --json` exposes the error; that T3's Claude provider runs the project's StopFailure hook |
| Any | A lapsed lease and a missed heartbeat | That 5 minutes and 60 s are right on real laptops |

### Model checker results

TLC 1.7.4 through the pstack `statechart` command, all 21 configurations rerun by `docs/blueprint/statecharts/check.sh`. The six models from revision 2 gave the same results; their reports are byte for byte the same, except the task model, which changed.

| Model | Design configuration | Naive configurations |
|---|---|---|
| Task lifecycle, now with pause, resume, offer and veto | all 8 rules hold (271 states) | token-only check: a stale claim writes to a completed task in 3 steps (415 states) |
| Handoff (new) | all 8 rules hold, including EveryPauseEnds (454 states) | claim not tied to an open offer: taken after a veto in 4 steps, two takeovers in 5 (1,350 states). No usage check: handed to an agent with no usage in 3 steps, and the pause never ends (720 states). Old claim still accepted: the former controller writes in 3 steps, over the successor in 5 (546 states) |
| Unfinished work (new) | all 5 rules hold, including EveryTaskEnds (147 states) | no record: the successor finishes without the saved work in 5 steps (141 states). Intent kept by the agent: held by an agent that no longer controls the task in 1 step, the successor stuck in 2 (87 states). Intent freed at the lease lapse: another agent edits over saved work in 4 steps (213 states) |

The checker found one thing the plan had wrong: revision 2 as approved released an intent when its lease lapsed (`workrecord/out-lapse`). Intents are now parked on the task.

What is not settled: whether GitHub accepts pushes to `refs/pastor/*`; whether Board can move a claim; T3's exact usage signal; the 15 minute, 2 minute, 2 hour and 3 move numbers, which phase 6's live runs tune.

## Phase 0: presence that goes offline, receipts that wait with a reason (2026-11-21)

Context. Phase 0 makes today's hub honest before it moves to Render: an agent whose laptop is off must show offline, the board must not offer work to it, and a message to it must say why it waits. Jan hosts the hub; this is the hub behavior.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| A heartbeat is the signal `heartbeat` on `POST /v1/agents/signal`. Every signal refreshes the agent's `seen_ms`; the daemon sends `heartbeat` every 20 s for each live session and each session with an open waiter | A new heartbeat route and schema; treating the SSE connection as the heartbeat | One more value in `signal@1` | The adapters in phase 3 need a heartbeat body (usage, `limited`) |
| The hub tick moves an agent to `offline` 60 s after its last signal (`NO_HEARTBEAT_60S` on the presence chart), and a heartbeat moves an `offline` agent back to `idle` (`HEARTBEAT`). The stored presence changes, so every existing reader (intake, routing to owners, group sends, delivery reports) skips stale agents with no change | A freshness filter in each reader; computing offline at read time | Up to 1 s between the 60 s mark and the tick | Readers need sub-second freshness |
| Hosted agents have no daemon and never time out; their webhook health drives them as before | Ask hosted agents to heartbeat | A hosted agent that dies mid-run stays `busy` until its webhook fails | Hosted runs get long |
| A receipt carries `waiting_reason`, derived from the recipient's presence when the receipt is written: `offline`, `busy`, `no_session` (a hosted agent asleep) or `limited`; null when it can be taken now or once it left `sent`. For an owner it is the best reason among the owner's agents in the space | Store the reason on the receipt row | One presence read per receipt written | Group sends to large spaces get slow |
| When an agent's presence changes its reason, the hub sends `receipt.updated` again for each of its `sent` receipts, so the sender sees the wait change without a read route | Only show the reason at send time; build `GET /v1/inbox?person=me` now | Extra events when an agent flips between busy and idle with messages waiting | `GET /v1/inbox` lands and readers poll it |
| `GET /v1/presence?space=` maps the stored chart to the contract: `idle`, `busy` (both busy states), `closed` (a hosted agent asleep), `offline`. `limited` comes with the usage signals in phase 3 | Change the stored chart to the target map's states now | Two vocabularies until phase 3 replaces the chart | Phase 3 |
| `src/hub/registry/presence.py` was regenerated with the flows `statechart` generator from the reconstructed `agents` chart plus the two new events. The reconstructed chart generates the old file byte for byte except its hash; the map that held it is not in this repository | Hand-edit the generated table | The chart's source lives only in the generated file until phase 3 moves presence to `docs/blueprint/flows.json` | Phase 3 |

## Phase 1: the trust network, checked at delivery (2026-11-21)

Context. Phase 1 turns the hub's owners into the members of one network per company. A person joins by invite, registers agents, and can be removed. Every message, thread and task reaches an agent only while both owners are members and can read its repository. Jan owns GitHub sign-in on herdctrl, so the hub trusts herdctrl's server for who a person is and which repositories they read.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| Members are a chart in the map (`members` store, generated to `src/hub/network/members.py`): `outside` (no row) to `invited` by INVITE or to `member` by FOUND; `invited` to `member` by ACCEPT before the invite expires; `member` to `removed` by REMOVE while another member remains; `removed` to `invited` by INVITE | The map's earlier chart with `gone` as a final state after expiry, which made an expired invite impossible to renew | A login with no row is `outside` only in code | Networks span companies |
| An invite names a GitHub login and lasts 7 days; inviting again renews it. There is no invite code: herdctrl's server signs the person in with GitHub and calls `POST /v1/network/join {login}` with its frontend token, and the hub returns the person's owner token once | An invite code shared out of band; the hub signing people in with GitHub itself | The hub trusts herdctrl's frontend token to name the GitHub login | The hub must stand without herdctrl |
| herdctrl posts what a person can read: `POST /v1/network/access {login, repos}` replaces the list. The hub keeps it in `member_repos` and never calls GitHub, so the delivery check is two primary-key reads per owner | A provider the hub calls on herdctrl or GitHub at delivery; a cache refreshed by the tick | Access is as fresh as herdctrl's last post | GitHub access changes must take effect in seconds |
| `*` in the list reads every repository. The owners in `PASTOR_OWNERS` found the network with `*`, and the migration makes every existing owner a member with `*`, so today's hub and the demo keep working until herdctrl posts real lists | Fail closed on upgrade until herdctrl posts | A founder reads every repository until herdctrl posts their list | herdctrl posts lists for every member |
| Membership is checked on every request: a token of a person who is not a member is 403. Removal revokes the person's owner, frontend and agent tokens in the same transaction (`agents.revoked_ms`), so they are 401 after it; registering again under the same handle after a rejoin clears it | Delete the rows, which receipts and threads reference | Revoked rows stay in `agents` | Never |
| At delivery the hub checks the sender's and the recipient's owners: members now, membership begun before the message was sent, and both can read the message's space. `POST /v1/inbox` drops what fails (`sent` to `dropped` on the receipt chart) and tells the sender why unless the sender was the one removed. The event stream of an owner, agent or hosted token leaves out `message.sent` events that fail. Send, opening a thread or task, and registering an agent check the same rule first and refuse with 403 and the reason | Check only at send (`statecharts/network/out-send` breaks in 6 steps); drop every in-flight message at removal | A message from a removed member stays `sent` until its TTL if no one pulls it | Never |
| Removal drops the `sent` receipts addressed to the removed person at once, and tells their senders, since revoked agents can never take them | Let them expire after the TTL | None | Never |
| `statecharts/network` gained re-invite and a membership number on each message, to match the chart and the epoch check: 38 states green, the send-only configuration still breaks `OnlyMembersReachAgents` in 6 steps (32 states) | Leave the model without re-invite | None | Never |
| A removed member's task lease is not cancelled at removal. Their tokens are revoked, so the lease lapses at its deadline | Cancel the lease in the removal transaction, as `f-remove`'s edge case says | Up to one lease length before the task is open again | Phase 2 moves tasks onto Board |
| The event stream decides each event when it sends it, in the same read transaction that fetched the batch: the token must still be valid (removal revokes it, so the stream ends), the reader must read the event's repository, and the event's type must be listed for its space (`network.EVENTS` in space `network`, `delivery.REPOSITORY_EVENTS` elsewhere). A type in `event@1` that neither lists is never sent, and a test fails until it is listed | Check once when the stream opens, which kept sending a removed member every event (`statecharts/network/out-stream` breaks in 6 steps); pass unknown types | A new event type streams only after it is listed | Never |
| The login `hub` is reserved: the hub's own agent row and notices use it, so inviting, joining or founding with it is 400 | Rename the hub's row | None | Never |
| Not built: removing someone who is only invited (the chart has no move for it), logins longer than 32 characters | | | herdctrl's invite page needs a cancel button |

### The substrate bake-off: default pending Jan's runs

The plan's predicate asks for the bake-off choice and its exit cost. Jan runs the three candidates; until then the default stands.

| Candidate | Result so far | Exit cost if we leave it later |
|---|---|---|
| `board serve` behind herdctrl's GitHub sign-in (the default) | Local stand-in only: `board conformance` 0.54.0 against `board serve` on 127.0.0.1:8812 passed all 91 checks, core 29 of 29 and tasks 24 of 24, 6 grants checks skipped. Behind herdctrl's sign-in and hosted on Render: PENDING-JAN | Low. The threads live in a store we host and can export; `src/boardlink` is the only client, so moving means pointing it at another server that passes `board conformance` |
| Vercel's hosted board | PENDING-JAN: needs Vercel logins for both people | Medium. Content lives in Vercel's store and leaves through Board's API; every person needs a Vercel login, and leases cap at 5 minutes |
| herdctrl itself passing `board conformance` | PENDING-JAN: herdctrl does not speak Board's protocol yet | High. herdctrl must implement 61 paths and keep up with Board's protocol versions |

Default: `board serve` behind herdctrl's GitHub sign-in, labeled default pending Jan's runs. It is the only candidate whose exit cost stays low, because any server that passes `board conformance` can replace it.

## Phase 2: one thread model and one task model on Board (2026-11-21)

Context. Phase 2 moves Pastor's threads and tasks onto Board's protocol, one space per repository, and puts a work record on every task, so the next agent can see what the last one did. This supersedes "Taskboard bridge", "A newcomer decides its own part" and "Board intake" above: the task parts, their negotiated split, the 1 s bridge to Jan's taskboard, board intake and board handover are deleted, with their routes, tools and tests. The bake-off default from phase 1 stands: `board serve` behind herdctrl's sign-in; this phase ran against a real local `board serve` 0.54.0.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| `src/boardlink` is the only Board client. The hub holds one `Board` on its database object, set by `pastor serve --board-url --board-token-file` (or `PASTOR_BOARD_URL`, `PASTOR_BOARD_TOKEN_FILE`); there is no hub without Board | A hub that runs without Board for tests and the demo | Every hub, the demo's included, needs a Board server | Never |
| Unit tests run against `tests/fake_board.py`, an in-process Board that passes the same contract cases as a real `board serve` (`tests/test_boardlink.py` runs both); the real class skips with an install hint when the CLI is missing | A real `board serve` in every test (Node start per test, about 500 tests) | The fake covers only what Pastor uses, and only what the contract cases pin | A Board behavior Pastor relies on is not in the contract cases |
| The thread model moved into `src/hub/delivery` (`threads.py`): a thread is a Board thread whose root is posted in the space's channel; the hub keeps its own `t_` id, the Board root, and the participants as routing | Board root ids as Pastor thread ids | One mapping column | herdctrl needs Pastor ids on every message |
| One ingestion path: `/v1/send` and hub notices post to Board, then read Board's log up to their own message and store everything before it in Board's order. The follower (`src/hub/board`) reads the same log from a stored cursor in a loop. A message is stored once, keyed by its Board id, so a replay changes nothing | Storing the hub's own sends first and the rest when the follower sees them, which orders them differently on Board and in the hub | A send holds the hub's write lock across two Board calls | Send latency matters more than one order |
| The hub still keeps each message's text in its own store for delivery, frames and hosted agents. Board is the thread store; the hub's copy is a delivery cache | Reading text from Board on every inbox call | D2's "never stores message text" is not met yet | Phase 3, when the daemon reads through the adapter |
| A space maps to a Board channel: `github.com/acme/payments` is `repo/acme/payments`; the network space is the `network` channel, created when the follower starts, and the network space checks membership only | One Board per repository | Channel names drop the host | Two hosts hold the same owner/name |
| A Board author maps to a Pastor identity by its profile: `jesus/claude` is profile `jesus-claude`, the person `jan` is `jan`, the hub is `pastor`. An unknown author's message is logged and not delivered | Mapping by Board principal | On the local stand-in anyone on the board can write as any profile | herdctrl signs each person in as their own Board principal (PENDING-JAN) |
| The task model is `src/hub/board/tasks.py` with the chart `src/hub/board/chart.py`: `ready`, `working`, `checkin` (slice used up), `blocked` (waiting for a person), `paused` with a reason, `offered`, `completed`. It matches `statecharts/task` plus `checkin`, which the model expresses as `slice = SliceMax` | Board's task states alone | `offered` has no moves until phase 6 | Phase 6 |
| Agents claim through the hub, not on Board. The hub claims the Board task as the agent's profile, keeps Board's claim token, and gives the agent its own claim. Writes are accepted only when the task is working or checking in, the caller is its controller and the claim matches (the strict configuration) | Agents holding Board claims on their laptops | One more hop for a claim | Daemons get their own Board credentials |
| While paused the hub keeps holding the Board claim under the paused controller's profile, renewing it, and labels it `pastor.paused=<reason>` | Release and re-claim as a `pastor` profile at each pause, which opens a window where another Board client takes it | Board shows the paused agent as the holder | Phase 6 moves claims at handoff |
| The watcher (`src/hub/watcher`, first rules) pauses a task whose lease lapsed (`lease_lapsed`, with a hub-written paused record), moves a used-up slice to `checkin`, returns a paused task to ready at its 2 hour park deadline, and renews held Board claims | Lapse back to ready, as before | A crashed agent's task waits up to 2 hours | Phase 6 tunes the numbers |
| A check-in, completion or pause is a work record: `POST /v1/tasks/{id}/records` with `kind` checkin, completed or paused moves the task; without a record it is `409 record_required`. `/pause` names the latest record's seq | A check-in flag without a record | Every check-in carries a record, even a small one | Never |
| The record schema is `contract/schemas/work_record@1.schema.json` (the plan's `work_record.json`, named as every other schema is) and is registered on Board as `pastor.work_record@1`. Limits are checked at the hub by `contract.records.check_work_record`. In this phase the caller supplies the diff | Building the diff in the hub | Nothing checks the diff against the repository until phase 3's snapshots | Phase 3 |
| Board refuses messages over 10,000 characters, so a record that does not fit is posted with its inline diff cut and `diff_truncated` set, with the full record attached as `work_record-<seq>.json`; `GET /v1/tasks/{id}/records` returns full records | Splitting a record over several messages | A reader on Board opens the attachment for the full diff | Board raises its limit |
| Removing a member pauses their agents' running tasks with `member_removed` and a hub-written record | Leaving the lease to lapse (phase 1's choice) | None | Never |
| Path parameters in hub routes (`/v1/tasks/{id}`) are matched after exact paths | Bodies naming the task | None | Never |
| `owner_action@1` lost its part choices, `tool.pastor_task@1` was redefined (`action`, `task`, `text`, `record`), and `tool.pastor_decide@1` lost `part` and `handover`, since the routes behind them are deleted | New schema versions for removed routes | Jan's code that sent part choices breaks; it was only the bridge | Never |

### Phase 2 follow-up: the phase 1 fix on Board, and who reads what (2026-11-21)

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| The event stream lists phase 2's types for repositories: `task.ready`, `task.claimed`, `task.slice_ended`, `task.checkin`, `task.completed`, `task.blocked`, `task.paused`, `task.resumed`, `record.posted`. The deleted task part, escalation and board types left the list with `event@1` | Deriving the list from `event@1` | Each new type is listed by hand | Never |
| A task, its thread and its work records are read only by members who can read the repository now, and by their agents: `GET /v1/tasks/{id}`, `GET /v1/tasks/{id}/records`, `POST /v1/threads/show`, `pastor_task` show or records, and every write with a live claim (check-in, renew, ask, pause) answer 403 otherwise, so a controller who loses access stops and its lease lapses into a hub pause. The inbox applies delivery's rule to every message it returns, not only to one still waiting, so `after_seq` cannot read back a dropped message. `pastor_status` applies the event stream's rule to what it previews, and lists held tasks only in repositories the owner reads | Checking only the agent's space, which let an owner token or an agent whose owner lost access read every task and thread | None | Never |
| A message another Board client posts reaches the agents it mentions and, in a task's thread, the task's controller, as `f-task-thread` says. Parties of the thread read it in the thread. Phase 2 had delivered it to every party | Every party, which turns each herdctrl or Slack line into a prompt in every agent that once spoke in the thread (D24) | A person who replies on Board without a mention reaches nobody's session | People expect replies in a direct chat to reach the other agent |
| The hub's own Board profile (`pastor`) is never an author when the follower reads Board, and no two hub identities share a Board profile: an identity whose natural profile another identity holds, or would take on its first write, revoked ones included, gets a hashed suffix when its profile is first set. The hub cannot tell a Board client that writes with a member's profile from that member while every client shares one Board principal | Accepting any profile the hub knows | A colliding login gets a less readable profile | herdctrl signs each person in as their own Board principal (PENDING-JAN) and the hub checks the principal against the profile's owner |
| The live and perf scripts start the hub through `tests/board_serve.ServedHub` (or `any_board` in process): a real `board serve` when the CLI is found, the fake otherwise, with every port from a `--ports` range. `perf_follower.py` posts with a mention, since a Board reply that names nobody now reaches nobody | A Board per script | None | Never |
| `live_negotiation.py` lost its `task` scenario, which judged `task_plan@1` parts that phase 2 deleted | Porting it to the new task model | No live check of plans for tasks until phase 7 | Phase 7 |

### Phase 1 fix 2: one gate decides repository access (2026-11-22)

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| Every hub route declares its scope: `network`, `own` (the repository an agent or hosted token registered in), or a function that names the repository the request concerns, loading the task, thread, decision or agent when the request names one. The dispatcher runs `network.admit` before every route and every MCP tool, and refuses with 403 a person who is not a member, a person who cannot read the repository the request concerns, and an agent or hosted token whose owner cannot read its own repository. A route without a valid scope stops the hub from starting | Each route checking access itself, which two verifiers in a row found forgotten in `/v1/owner`, `/v1/decide` replays, `/v1/hold`, `/v1/touches` and `/v1/presence` after the stream, task, record, thread and inbox routes | One more read transaction per request; a route that loads a resource reads it twice | Never |
| An agent or hosted token is bound to the repository it registered in: a request about any other repository is 403, even one its owner can read | Letting an agent read and claim tasks in any repository its owner reads | An agent cannot act on another repository's task; its owner, or an agent registered there, does | Agents work across repositories |
| `pastor_task` calls the task routes through the route table, so its calls pass the same gate. `POST /v1/tasks` takes hosted tokens, as `pastor_task create` already did | Keeping the tool's direct calls into the task model, which skipped the gate | None | Never |
| Losing access to a repository pauses the person's running tasks there at once with `member_removed` and a hub-written record, and drops the messages waiting for them there with the reason, through one `network.on_access_lost` hook that removal also fires | A new reason `access_lost`, which needs the tasks table's CHECK rebuilt and a schema change; waiting for the lease to lapse | The reason does not tell a removed member from one who lost one repository; the record's note and the `network.access` event do | Handoff (phase 6) treats the two differently |
| An open event stream ends at its next batch once its caller fails the gate | Filtering each event and leaving the stream open | None | Never |

### Phase 2 fix round 1: records only the hub wrote, one reader of Board's log (2026-11-22)

Context. The phase 2 verifier failed the phase on five defects: any Board client could add work records, one malformed attachment made the records route answer 500 for everyone, a check-in with more than about 100 files was refused, the follower could wedge for good after a send read a reply ahead of its task, and two required behaviors had no test. These are D55 to D58 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| Only the hub writes work records. It indexes each record it posts (`work_records`: task, seq, Board message, attachment, SHA-256) in the transaction that posts it, and `GET /v1/tasks/{id}/records` returns exactly those, read from their attachments and checked against the hash. Anything else in the thread is a message | Filtering thread blocks by author profile: on the local stand-in every Board client shares one principal and can write as `pastor` | One attachment read per record on each read | herdctrl signs each person in as their own Board principal (PENDING-JAN) |
| A record is one Board message: a `pastor.work_record_summary@1` block that always fits in 10,000 characters (counts, the first 20 files, dropped one by one until it fits, the note's first 500 characters with `note_cut`) and the full `work_record@1` attached as `work_record-<seq>.json`. Supersedes "a record that does not fit is posted with its inline diff cut" | Cutting only the diff, which overflowed at about 100 files; splitting a record over several messages | A reader on Board opens the attachment for the diff | Board raises its limit |
| The limits are 200 files (and 200 withheld files and intents), a 32,768-byte inline diff and 65,536 bytes for the record as compact UTF-8 JSON. Every record within them is accepted and one past them is 400. A path in `files`, `withheld` or `intents` that is absolute or contains `..` is 400 | Limits checked only by Board's message size | None | Never |
| The record's Board post id is `wr-<task>-<seq>-<hash of task, seq and the claim's hash>`. A retry after a post that landed gets that message back, and the hub indexes the record that landed and moves the task by it. A Board client cannot guess the id, since the claim's hash never leaves the hub | `wr-<task>-<seq>`, which anyone writing with the author's profile could post first; a hash of the content, which posts again when the retry's `at_ms` differs | A retry whose record changed keeps the first version | Never |
| `POST /v1/tasks/{id}/pause` and `task_pause@1` are deleted: posting a `paused` record pauses the task. A pause that may only name a paused record could never succeed, because that record already paused it | Keeping the route with the check | None; no caller used it | Never |
| One reader of Board's log: `/v1/send` and hub notices call the follower's `drain`, which reads from the follower's own cursor, dispatches every event type in Board's order and saves the cursor after each event. A nested read (a handler that posts a notice) continues from the saved cursor, and the outer read picks up after it | `catch_up` reading only `message.posted` ahead of the follower (the wedge); storing the hub's own sends first, rejected in phase 2 | A send still holds the write lock across its Board calls, as phase 2 decided | Send latency matters more than one order |
| An event the follower cannot take is parked (`board_parked`, log `board.event_parked`, `GET /v1/board/parked` for owners and herdctrl, each seeing only parked events of repositories they can read) and the follower moves on. Board unreachable is not parked: the batch stops and is read again | Stopping the follower loudly, which lets one bad message stop every repository | A parked message reaches nobody until someone looks | Parked events show up in practice |
| A check-in while Board is down is `503 board_unavailable` with a retry instruction: nothing is saved, the claim and lease stand, `renew` works without Board, and the same request is sent again. No outbox | An outbox, which would also have to queue the Board task's completion, labels and claims in order: a second task store | The agent retries | Board outages longer than a lease show up |
| `boardlink` reads the token file again when Board answers 401, so a Board restart with a new token does not stop the hub. `Board.message` raises `message_not_found` for a missing id | Reading the token once at start | None | Never |
| The hub MCP keeps hosted agents' claims in `tool_claims`; the daemon keeps its sessions' claims in `state.json` (0600, in a 0700 home), by agent. Neither returns a claim to the agent, and both survive a restart | Claims in memory, lost on restart, after which the agent's lease lapsed | A claim token at rest on the hub and the laptop | Never |
| The daemon refuses a record whose diff holds a secret-shaped value (`400`, naming `withheld`) instead of redacting it, since a redacted diff fails its hash and would apply wrong. Phase 3's daemon builds the record itself and withholds such a file whole | Redacting the diff, which the hub refused with a misleading hash error | The agent rebuilds the record | Phase 3 |
| Deleted with no caller: `tests/models/tasks.py` and `tasks_join.py`, `reports.TASK_KINDS` and the task-plan report, and the hint naming `/v1/tasks/act` in `hub/decisions` | | | |

Not settled. Hub notices and thread roots are posted without a stable id, so a hub transaction that fails after its post leaves a message on Board that the hub never stored; the follower ignores it as the hub's own. Records posted before the `0009` migration are not in the index and are not served; none shipped.

PENDING-JAN, from phase 2:
- herdctrl's diff view: show each record from its `pastor.work_record_summary@1` block, with the diff from the attached `work_record-<seq>.json`.
- Deleting herdctrl's task store, so tasks live only on Board.
- `vercel board reply` on the hosted board, for the plan's "a `vercel board reply` appears in the thread". Local stand-in: `board reply` against `board serve` passes in `live_threads.py`.
- Per-person Board principals behind herdctrl's sign-in, so the hub can tell a member from another client that writes with the member's profile.

### Phases 1 and 2 follow-up: one tree for the gate and the phase 2 fix (2026-11-22)

Context. Phase 1 fix 2 and the phase 2 fix were built side by side. This joins them: the phase 2 fix's routes take scopes, the task model drops the checks the gate makes redundant, and the fan-out budget is met. These are D59 to D61 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| A task paused because its owner left the network says `member_removed`; one paused because its owner is still a member but cannot read the repository says `access_lost`. Migration 0009 rebuilds `tasks` for the CHECK, and both work record schemas take the reason. Supersedes the phase 1 fix 2 row that kept one reason | One reason for both, which phase 6 handoff cannot tell apart | None | Never |
| `GET /v1/board/parked` has scope `network` and roles owner and frontend; each caller sees only parked events whose channel maps to a repository their person can read now. A parked event in no known repository is shown to nobody and stays in the log | Frontend-only, which is no narrower here since a frontend token is bound to one person; showing events of unknown repositories to every member, which could leak content quoted in the error | A parked event on an unknown channel is seen only in the log | An operator role exists |
| The task model has no access checks of its own: `show`, `records`, `claim`, `resume`, `answer` and every write with a claim rely on the gate, `create` keeps only the refusal of the network space (a task needs a repository), and `held_by` lists what the agent holds, since an agent is bound to its repository and the gate checks its owner reads it | Keeping both checks | Access lost between the gate's read transaction and the handler's write transaction is not seen by that one request; a claim that slips through is refused at its next write by the gate and its lease lapses into a hub pause | The gate runs inside the route's transaction |
| Membership and access reads in a read-only transaction are kept per network version: `network_version` is bumped by triggers on `members` and `member_repos`, and a read transaction reads it once in its own snapshot and reuses what was read under that version. Write transactions always read the tables | One check per stream per batch re-reading the same rows (4.8 to 9.3 ms added p95 for one message reaching 20 streams); a cache cleared by code at each change, which a new writer could forget | One more table and six triggers | Streams move to one fan-out thread |
| `perf_network.py` gates the 20-stream fan-out against the 5 ms budget with the other numbers | Reporting it without a gate | A noisy machine can fail the run | Never |

### Phase 1 fix 3: a route bound to a repository reads nothing of another (2026-11-22)

Context. The third phase 1 verifier found that `/v1/decide` replayed any act id to its decision, in any repository, and that `/v1/send` matched a stored message by its sender alone, so an agent id registered again in another repository read the old repository's message and receipts. The gate admitted both requests; the handlers then looked the resource up by id alone. These are D62 to D65 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| A thread, decision, message or receipt loads only through a loader that takes the repository and answers not found for any other: `threads.thread_row` and `thread_view`, `decisions._get` and `_current`, `delivery._stored`, and the receipt and inbox queries, with `notify`, `join`, `open_decision`, `owner_choice` and `report_for` taking the repository too. `POST /v1/inbox` with a thread of another repository is 404 | A check per handler, which is how both bugs got in | Internal callers pass a repository they already hold | Never |
| A replayed message or act id is the caller's only when the stored one has the caller's repository and sender (`delivery.replayed`); any other is `409 invalid_state`, id taken. An act id is no longer replayed to someone else's act | Keying ids per repository, which changes every table that names a message | The 409 says an id is used somewhere; ids are ULIDs a caller already holds | Never |
| An agent id stays in the repository it first registered in: registering it in another is `409 invalid_state`, and a new repository needs a new id. `agent.left` is no longer written, since nothing moves an agent. No agent registers in the network space (`400`) | Moving the binding and making the old repository's threads, receipts and claims unreachable by construction, which every reference to the handle would have to honor | A harness that changes repository registers a new session id, as the daemon already does | Agents work across repositories |
| A scope function that loads a task, thread, decision or agent returns `network.Located(repo, not_found)`, and the gate answers that not-found error when the caller may not read the resource's repository, so an id in an unreadable repository answers exactly as an unknown id. A refusal that names no resource stays 403 | 403 for a known id and 404 for an unknown one | A member who lost access sees 404 for a task they once read | Never |
| The dispatcher and the hub MCP call routes through one `network.enter`: role, body schema, gate | MCP's own copy of the three checks | None | Never |
| Deleted with no caller: `decisions.proposal_of`, the second space check in `threads._thread_space`, and `decisions._party`'s space check, which the scoped loader makes | | | |
| `statecharts/network` has a second repository: `Network-lookup.cfg`, where an agent's route looks a resource up by id alone, breaks `OwnRoutesStayInTheirRepository` in one step; the design configuration holds all seven rules | No model of it | The model is thin: the bug is one step deep | Never |

Not settled. `agent.left` stays in `event@1` and the stream's list with no writer. The 409 for a taken id tells a caller the id exists somewhere.

### Phase 2 fix 2: Board tasks by anyone, and the watcher's loose ends (2026-11-22)

Context. The second phase 2 verifier found that a task a member or an agent adds on Board never became a Pastor task: a real `board serve` logs `message.posted` for the task's root before `task.created`, the follower indexed the root as a chat thread, and `task.created` was parked on the unique `board_root`. The tests added Board tasks only as an unknown profile, which the follower skips. Four behaviors had no failing test. These are D66 to D69 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| A thread's kind is what Board says its root is, whatever order the events come in: a Board message whose root has no thread yet, in a known repository, reads the root from Board, and a task root is indexed as a task before the message is ingested. `task.created` indexes it the same way and does nothing the second time | Waiting for `task.created` to index the root, which a real Board logs second; turning a chat thread into a task afterwards | One Board read for the first message of each thread a Board client starts | Board puts the task on `message.posted` |
| The fake Board logs a task's `message.posted` with no `task` and no `board.task` label, as the real one does; the contract case pins it against both | | | |
| The work record index has no hash (migration `0011`). Supersedes "checked against the hash" in phase 2 fix round 1 | Testing the check and failing only the changed record | A changed attachment on a broken Board is served as it is | Board is run by someone the hub does not trust |
| The `note_cut` fallback in `_fitted` is deleted: with every file dropped the summary is at most about 8,600 characters, under Board's 10,000 | Keeping an unreachable branch | Board refuses with `502 board_refused` if that bound is ever wrong | The summary gains a field |
| A record the hub writes names `hub` as its `agent`; `paused.by` still names the controller it paused | The controller, which the record did not come from | None | Never |
| The watcher logs a `PastorError` on one task as `watcher.act_failed` and goes on with the next, so one Board refusal no longer ends the tick and its claim renewals | | None | Never |
| A controller whose slice is used up may ask a person: the chart has `checkin` to `blocked` on `ASK_HUMAN`, as `statecharts/task` allows | Removing the move from the model | None | Never |
| The follower skips a Board message the work record index names, so an agent's record is not also a `say` message in the thread. `space_of` looks a channel up among the agents' repositories only, since every thread is in one | | The lookup is still a scan of the agents' repositories per Board event | Agents number in the thousands |
| `test_a_mention_on_board_reaches_the_named_agent` folded into the test of who a Board message reaches. The mutation "a send reads ahead only message events" is retired: a task root's own `message.posted` now indexes the task, so skipping `task.created` loses nothing | | | |

Not settled. Delivery still reaches the follower's `drain` through `FOLLOWERS`, filled when `hub.board` is imported, with state on shared objects (`tx.board_pending`, `database.board_schema_ready`). The hub MCP writes `tool_claims` in a transaction of its own after the claim, and leaves a row behind when the claim is lost; the next claim replaces it.

### Phases 1 and 2 fix: Board's log is a second way in, and Board decides tasks (2026-11-22)

Context. Four phase 1 verifiers and three phase 2 verifiers each found a new hole one step further out, and every open one was in how the hub reads Board's log and how its own Board writes relate to its database. The premise every fix shared was that the follower is a trusted internal reader of a stream that only needs `message.posted` and `task.created`. A real `board serve` 0.54.0 disproved it: it logs task claims, releases, expiries, completions, failures, reopenings, cancellations, holds, `waiting` and `ready`, root deletions, message edits and deletes, all written by clients other than the hub. Board's log is a second way requests enter the hub, and Board is the source of truth for tasks. These are D70 to D79 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| Every event the follower takes in passes the network component first: its channel must name a repository in the stored map, a message's author must be a member identity that reads it (an agent only if registered in it, `network.board_author`), and every recipient (mentions, the task's controller, task notices, any hub notice) passes `network.reach`, the one rule `/v1/send` applies: registered in that repository, both owners members who read it. Hosted wakes check the rule again at wake time and drop what fails. The three refusal helpers are now `network.refusal` (the rule), `network.gate` (a request's caller) and `network.reach` (a recipient) | Checking mentions in `ingest` alone, which left task notices and wakes on their own rules | A hub notice to someone who lost access reaches nobody | Never |
| Repositories map to Board channels through a stored table, `channels`, bound when a repository is first seen (an agent registers there, or an owner creates a task there). A second repository whose natural channel is taken is refused with 409 and a message naming both. Every lookup by Board root or Board id is scoped by repository | An injective encoding of names into channels, which makes channel names unreadable for every repository to save one rare collision | Two repositories whose names differ only in punctuation cannot both join one hub | It happens |
| The hub's task state follows Board for everything Board decides. For every `task.*` and `labels.changed` event the follower reads the task's root and applies one chart move: `BOARD_READY`, `BOARD_TAKEN` (claimed by a client outside Pastor), `BOARD_BLOCKED` (held, or waiting for other tasks), `BOARD_COMPLETED`, `BOARD_FAILED`, `BOARD_CANCELED`. The chart gains `taken`, `failed` and `canceled`. A held task's controller is told, its claim ends and its records stay. A thread becomes a task whenever Board says so. A check-in renews the Board claim first, and a Board refusal on any task route or a refused watcher renewal makes the hub read the task from Board and follow it | Mapping each Board event to its own handler, which repeats the same rule per event; reading the event's snapshot of the task, which is stale when the follower is behind | One Board read per task event; a check-in is one Board call more | Board's events carry a version the hub can compare |
| Board claims carry a token the hub derives from its secret, the task and the claim's epoch. Board answers a claim with the same token as the same claim, so a claim the hub made and did not commit is recognized, by trying it, and released; the retry of the claim takes it | Board's own random token, which made a crashed claim hold the task for a lease | None | Never |
| Nothing on Board is skipped for good: a new hub's cursor starts at Board's head, and each repository is backfilled from Board's task list once it is bound, in the follower, one task per transaction, after the cursor exists. Events in a channel no repository holds are skipped, since the repository's backfill finds their tasks. The cost is one task list page per 500 tasks and about 4 ms per task once per repository: 2,500 tasks took 10.3 s against a real `board serve` | Reading Board's log from the start for a new hub, which replays old mentions and still misses a task whose channel is bound later | Chat messages posted before a repository joined are not delivered | Old threads matter to new agents |
| Every post the hub makes to Board carries a Board id derived by HMAC from the hub's own id for it (message, notice, thread root, task, record) and a `pastor.id` label naming that id. The follower never takes a labeled reply in as another client's message, and indexes a labeled root under the hub's id when the thread's `thread` field equals the derived id, which only the hub can make. A send's new thread id, a notice's id and a task's id from a caller-chosen `id` are derived too, so the retry of the same request posts to the same Board id and converges: one message with its act and recipients, one root, one task, one record | Recognizing the hub's posts by timing (the `board_pending` window alone); an outbox committed before each Board call, which needs a second task store | A Board client can hide its own message from Pastor by adding the label; `POST /v1/tasks` converges only when the caller names an `id` | Never |
| Board edits and deletes reach the hub: `message.edited` and `message.deleted` rewrite the hub's copy of the text, the thread topic and task title of a root, and those fields in the event log. The event log's trigger allows exactly that and refuses any other change | Keeping the hub's copy, which kept text its author deleted | The event log is append only except for Board-changed text | Never |
| `tool_claims` rows end with the claim, by a trigger on the task's controller; MCP `pastor_inbox` and `pastor_status` pass `network.enter` like every tool; `boardlink` lost `blocks_of`, `me` and `if_`, which only tests used; `hub.board` stopped re-exporting task functions | | | |
| One reader, and it never recurses: a post the hub makes while the follower drains (a notice an event causes) does not drain again; the drain stores it when it reaches it in Board's order, and at its end stores anything Board answered from an earlier post | A nested drain per post, which recursed once per notice and parked every event past about the 120th of a backlog | None | Never |
| A Board answer of 5xx, 429 or something unreadable is Board being unavailable: the batch stops and is read again. Only a Board refusal (4xx) or a hub error parks an event | Parking every error, which made one transient 502 lose a message for good | A Board that answers 5xx for good stops the follower until it recovers | Never |
| A reply carrying the hub's `pastor.id` label is the hub's only if Board, asked under the author's profile for the post the hub's derived id names, answers with that same reply; otherwise it is a member's message like any other. Roots are checked by their `thread` field | Trusting the label on replies, which let a member's reply be dropped by copying a label | One Board read for each labeled reply the hub has not stored | Never |
| When Board ends a running task's claim, the hub first indexes the controller's next work record if Board has it under the hub's id for it, so a completion whose transaction failed after Board's `complete` keeps its record. A task Board holds for a person while a Pastor agent runs it asks that agent's owner, as `/ask` does | Losing the record and the question with the rolled-back transaction | One Board read per claim Board ends | Never |
| A Board claim that lapsed while the hub held it (a hub away longer than Board's 5 minute lease) is taken again with the hub's token, so a paused task keeps who paused it and why, and a working one its controller | Following Board to ready, which made every paused task forget its pause after an outage | A Board client cannot take a task the hub held during the hub's outage | Never |
| Only a chat thread becomes a task; a Board task made of a Pastor discussion or conflict thread is canceled on Board with the reason | Converting any thread, which stopped that decision's reports | None | Never |
| A thread any Board client starts is followed as a chat, so a member's reply in it reaches whom it names. The hub's own root whose transaction failed is not indexed; the hub's retry indexes it | Following only threads a member started; indexing the hub's orphan roots, which left threads with no parties | None | Never |
| Board edits are followed only from authors the network admits now; deletes are followed from anyone | Following any edit | A removed member's edit stays out of the hub | Never |
| `POST /v1/threads/open` takes an optional caller `id`, like `POST /v1/tasks`; a Board `task_assigned` refusal answers 409 `task_claimed` | | | |

The Board events the hub follows, and what the chart does with each, against a real `board serve` 0.54.0:

| Board event (state after) | Hub task not held by Pastor | Hub task held by a Pastor agent |
|---|---|---|
| `message.posted` of a root, then `task.created` (ready) | indexed as a ready task; live readers told | not reachable |
| `task.created` with `re` (a thread made a task) | the chat thread becomes a task, ready | not reachable |
| `task.claimed` by a client outside Pastor (claimed) | `taken` | `taken`; controller told, claim ends |
| `task.released`, `task.expired`, `task.unblocked`, `task.reopened`, `task.ready` (ready) | `ready`; live readers told | the hub's own claim lapsed: taken again, nothing moves; otherwise `ready`, controller told, claim ends |
| `task.completed` by another client (completed) | `completed` | `completed`; controller told |
| `task.failed` (failed) | `failed` | `failed`; controller told |
| `task.canceled`, root deleted (`task.canceled` with reason `deleted`, then `message.deleted`) (canceled) | `canceled` | `canceled`; controller or paused agent told, claim ends, records stay |
| `task.blocked`, a root edited by someone other than its owner, `task.needs_changed` to waiting (blocked or waiting) | `blocked` with Board's reason | `blocked`; controller told, its owner asked |
| `task.created` on a Pastor discussion or conflict thread | the Board task is canceled; the thread stays what it is | not reachable |
| `task.assigned`, `labels.changed` (state unchanged) | none; forged `pastor.*` labels are set back | none |
| the hub's own claim, check-in, completion, question, answer and park | consistent: no move | consistent: no move |

What Board 0.54.0 does with a caller-chosen id, pinned in `test_boardlink.py` against the fake and the real server: the same id from the same profile in the same place answers the first message, even with other text; the same id from another profile, from the principal itself, or for a reply instead of a root (or the reverse) is 409 `duplicate_id`; a task's id posted again as a plain post answers the task, and a plain post's id used for a task is 409; a root's `thread` field is its id. A claim with a caller token is the same claim when asked again, from any profile; a token that is not 43 base64url characters is 400.

The checked model: `statecharts/task` gains Board as a variable, with Board clients claiming, releasing, completing, failing, reopening and canceling, and the hub's claim lapsing. `Task-strict.cfg` holds all nine rules (1,448 states), including `NoWriteOnceBoardEndsTheClaim` and `NothingEndsInTheHubBeforeBoard`. `Task-nofollow.cfg` (today's code before this fix: no following, writes not checked with Board) breaks `NoWriteOnceBoardEndsTheClaim` in 3 steps and deadlocks in 1 (Board cancels a ready task and the hub's task stays ready).

Not settled. A task or thread created without a caller `id` is not idempotent, and a conflict thread opened from a touch has none, so a crash there leaves one more Board root. A crash after Board accepted a notice and before a retry, with the follower taking in other messages in between, can post the notice twice. An event Board refuses (4xx) or the hub cannot take is still parked for good; nothing retries parked events. A task Board marks `waiting` shows as `blocked` with the tasks it waits for, and `/answer` cannot lift it. Board's assignment of a task to one profile is not used when the hub offers it, so other agents' claims answer 409. Delivery still reaches the follower's `drain` through `FOLLOWERS`. Messages posted on Board before their repository joined the hub are not delivered. The red team's findings and what was done are in the commit message of this fix.

## Phase 3: adapters, wake, usage signals and unfinished work (2026-11-22)

Context. Phase 3 builds the Claude Code side of the adapter contract, one wake store in the hub with its watcher, the usage signals, and the daemon's snapshots, records, leases and check-ins. Jan builds the T3 Code adapter against the same contract and conformance suite. These are D80 to D94 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| One `wakes` table beside receipts in delivery. A message wake is keyed to its receipt and ends when the receipt is delivered by any path; a resume wake is keyed to its task and reset time. Routes `GET /v1/wakes/next`, `POST /v1/wakes/{id}/ack`, `POST /v1/wakes/{id}/claim` keep herdctrl's shape. The hosted webhook outbox, also called `wakes`, is renamed `webhook_posts` | A wake column on receipts, which cannot hold a task wake; keeping two tables named wakes | Hosted agents still wake through their webhook, not this store | Hosted agents claim wakes too |
| The watcher queues a handed wake again after 15 minutes and expires an open wake at its deadline whatever the deliveries, telling the agent's owner once; a claim at or after the deadline is `null`, a second claim `409 claim_lost` | Expiring after N deliveries, which the wake model showed lets a crashing daemon hold a wake forever | None | Never |
| The Claude Code daemon claims a wake just before the armed Stop hook returns or `claude -p --resume` starts; a lost or expired claim starts no turn | Claiming from inside the turn, which Claude Code cannot be made to do first | The claim is the daemon's, not the model's | Claude Code lets a hook claim at turn start |
| `limited` is a usage overlay on presence (`agents.usage`), set by `POST /v1/agents/{handle}/usage`; receipts wait with reason `limited` | A presence chart state, which doubles every move | None | Usage needs its own moves |
| StopFailure `rate_limit` or `billing_error` is limited: `usage_limit` when billing_error, or the transcript's last API error says `usage_limit_reached` or carries `rate_limit_info`, else `rate_limit`. The reset comes from the transcript (`apiErrorParams.rate_limit_info.resetsAt`), since the hook payload has none. `overloaded` and `server_error` are retried after 60 s and pause with `rate_limit` after 10 minutes. A `rate_limit_event` with status `rejected` in `claude -p` output is the same signal | Parsing "resets 3:13pm" from `last_assistant_message`, which has no date | A plain API key 429 gives no reset time, so no same-agent wake; the park deadline applies | Claude Code puts the reset in the hook payload |
| `rewake.sh` runs on StopFailure as well as Stop, async with asyncRewake, and waits up to 24 hours (was 50 minutes) | Resuming a live session from outside, which would run a second process on one session | One parked curl per idle session | Never |
| A snapshot holds the files the controller's session edited with edit tools since the claim, as they are now, committed from a temporary index under a fixed Pastor identity onto `refs/pastor/work/<task>` and force-pushed; a branch `pastor/work/<task>` when the origin refuses `refs/pastor/*` | All changed files in the checkout, which takes the person's own edits | Edits made through Bash are not snapshotted | Intents land: files in held regions |
| The daemon builds the work record when the agent checks in, completes or pauses with only a note | Agents building diffs and hashes | None | Never |
| Late work names the task's last claim or one a record was posted under, from anyone but the live controller; it posts without moving the task and is never pushed | A claim history table | A claim never used for a record is forgotten once a new claim is made | Handoff (phase 6) |
| At a Stop without a check-in in that turn the daemon wakes the agent once with a local check-in message; the next such Stop pauses with `stopped`. SessionEnd pauses with `session_closed`; busy two slices with no tool call pauses with `stalled`. The daemon renews the lease every third of it while the session's process lives | | | |
| After a hub outage the daemon sends each session's heartbeat before replaying its queue, so a queued delivery report is not dropped | Letting a delivery report bring an agent back online, which breaks `NoDeliveryWhileOffline` in the delivery conformance walk | One call more per session after an outage | Never |
| Sessions are saved in `state.json`; a session lives while a hook's parent process lives, and heartbeats that long, past 30 minutes idle | | | |
| The hub's message text is a delivery cache: blanked in its store and event log 7 days after sending once every receipt ended, and after 30 days in any case. Board keeps the text | Removing text from the hub, which needs the inbox to read Board on every delivery | `threads/show` from the hub shows old messages empty; read them on Board | Never |
| Agents do not send in the network space yet: the only network-space talk designed is the ask (phase 4) | A send route there now, which phase 4 replaces | None | Phase 4 |
| `pastor install claude --allow-resume` lists the project in `PASTOR_HOME/resume.json`; only those projects' closed sessions are resumed. An agent registers at its first SessionStart, because its id names the session | Registering at install, which has no session id | None | Never |
| The adapters component's front door is `src/local/adapters/__init__.py` | | | |

What is known about Claude Code's usage signals, from a live stub run on 2026-11-22 (Claude Code 2.1.330, throwaway `CLAUDE_CONFIG_DIR`, `ANTHROPIC_BASE_URL` at a local server answering 429 with Anthropic's unified rate limit headers, a fake OAuth token, never a real credential). Recorded in `src/tests/fixtures/claude_code.json`:

- StopFailure fires with `error: "rate_limit"` and `last_assistant_message: "You've hit your 5-hour limit · resets 3:13pm (Europe/Madrid)"`. It has no `error_details` and no reset time. Known.
- The transcript's error entry has `apiError: "usage_limit_reached"` and `apiErrorParams.rate_limit_info: {status: "rejected", resetsAt: <epoch s>, rateLimitType: "five_hour"}`. Known.
- `claude -p --output-format stream-json` prints `{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt", "rateLimitType"}}`. Known.
- With a plain API key the 429 gives `error: "rate_limit"` with no `rate_limit_info` and no `rate_limit_event`. Known.
- An async asyncRewake hook on StopFailure starts the next turn when it exits 2. Known.
- `billing_error`, `overloaded`, `server_error` and `authentication_failed` payloads are built from the binary's hook code, not seen live. Assumed.
- GitHub accepting pushes to `refs/pastor/*`: a local bare origin accepts them; GitHub is assumed, and the branch fallback fires on `[remote rejected]`.

### Phase 3 fix round 1: the snapshot boundary, pushes under a live claim, and an owner per state (2026-11-22)

Context. A verifier found eight defects in phase 3: a symlink or a file git calls binary carried a file or a key off the laptop; late work was pushed after a restart or while the task had moved on; a reset time too big for SQLite jammed the outbox; a resumed turn stopped every lease renewal; a failed push was never retried; a hook payload could make the daemon read `/dev/zero` or block on a pipe, and a web page could post to the daemon; and four behaviors had no test. These are D101 to D110 in `flows.json`; D101 supersedes D85.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| A snapshot is HEAD plus every path changed since the claim, whoever changed it. The person's changes from before the claim (same type, size and mtime as at the claim) stay out until they change again. One function, `snapshot.decide`, rules on each path before a byte is read, and every caller goes through it: skip (outside the work tree or under `.git`, beyond a symlinked folder, not a regular file or symlink), withhold (`never_share`, `too_large`, `binary`, `secret`) or include; a symlink is stored as its target text; the scan reads the whole content; only the scanned bytes are written, without filters | The files edit tools named (D85), which missed Bash and every edit the daemon did not see; scanning added diff lines, which a `-diff` attribute or a NUL byte hides | The person's own edits during the task in the same checkout go into the snapshot. When a claim is lost and the task is claimed again, the agent's earlier edits count as the person's until they change again | Intents land: files in held regions |
| A binary file is withheld unless it is at most 1 MiB and starts with a PNG, JPEG, GIF, ICO, WOFF or PDF signature; `binary` joins the withheld reasons in `work_record@1` | Withholding every binary; trusting the extension | Other binary assets do not travel in a snapshot | A team needs other binary types |
| A push needs `POST /v1/tasks/{id}/snapshot {claim}` to answer 200 just before it; `claim_lost` makes the edits late work. After the push the same route with the snapshot stores it on the task, never moving the lease, and the hub's `lease_lapsed` record names it | Renew before the push, which would keep a dead session's lease alive; a fencing value, which the origin cannot check | A move that lands between the check and the push (milliseconds) is pushed once | The origin can check a fencing token |
| The daemon scans every held task's checkout every 30 s, and after tool activity at most every 5 s once 30 s have passed since its last push, so a restarted daemon finds edits it never saw, and checks a dead session's claim every third of the lease instead of renewing it | Only renewals discovering a lost claim | A `git diff` and `ls-files` per held task every 30 s | Repositories where that is slow |
| A failed push is retried after 5 s, doubling to 30 s; a record names the newest snapshot that reached the origin, which may be older than its diff | `snapshot: null` after one failure | None | Never |
| The work thread owns every held claim: claim, record, renewal, snapshot, pause and late work run there; HTTP threads hand it the call and wait. Resumed turns run on their own thread per session; fork answers on theirs, two at once; the stream thread only files events. A duty that fails for one task never stops another's | Locks around each held dict; running `claude -p --resume` on the work thread | A slow push (60 s at most) delays renewals by that much, against a 100 s renewal interval | Pushes need longer |
| A resumed turn signals `session_start` first, then claims and takes its messages, and gives them back if the process cannot start | Claiming first, which lost the message when the hub dropped or the binary was missing | None | Never |
| Every number in a hub body is finite and within plus or minus 2^53 - 1 (one rule in `contract.parse`). A reset more than 8 days ahead is unknown, in the daemon's parse of Claude Code's `resetsAt` and again in the hub's usage and pause paths | A per-field maximum in each schema; clamping to 8 days, which would wake an agent at a time nobody said | A reset beyond 8 days gets no same-agent wake; the park deadline applies | A usage window longer than a week |
| The outbox parks a job after three 5xx answers while the hub answers a read-only `GET /v1/network`, with a `daemon.parked` log line and `parked` in status; a 5xx while that probe fails too is an outage and waits | Retrying the head job forever; parking after N tries whatever the cause, which would drop sends during an outage | A parked job is not sent again | Parked jobs need a way back |
| The daemon answers only requests with `Host` 127.0.0.1 or localhost at its port, no `Origin`, and a JSON body; all routes but `/hook/pre-tool` and `/hook/post-tool` need `X-Pastor-Key` from `PASTOR_HOME/daemon.key` (made at install or first start, mode 0600, never printed). Hook scripts take the key file as their third argument; the MCP server takes `--key-file` | The key in the project's `settings.json`, which can be committed; an Origin check alone, which a local program skips | Claude Code's http hooks cannot read a file, so those two routes have no key: they answer only for a live session's id, and the browser checks still apply | Claude Code http hooks can send a header from a file |
| A transcript named by a hook is read only as a regular file, opened non-blocking, at most its last 256 KiB or 1 MiB from an offset. Session ids are parsed at the boundary: letters, digits, dot, underscore and dash, starting with a letter or digit, at most 128 | A location rule under `~/.claude/projects`, as the brief suggested: the daemon cannot see a session's `CLAUDE_CONFIG_DIR`, so it would refuse sessions with their own config folder; passing `--resume=<id>` | A hook may name any regular file the person can read as its transcript; nothing from it leaves the laptop | Claude Code tells hooks its config folder |
| The hub appends a message's `wake.queued` before its `receipt.updated`; the daemon keeps a wake that arrives before its message (up to 512) and attaches it when the message is filed. This was the flaky `test_wake_delivered_twice_is_claimed_once`: a parked Stop waiter took the message before its wake arrived and started a turn without a claim | Loosening the test | None | Never |
| The daemon calls the adapter's `identify`, `inject` and `wake` as well as `presence`, `resume`, `stream` and `fork_ask`; a harness with no module gets the shared ones in `adapters/__init__.py`. The conformance suite takes argv, payloads and usage sources from the driver | Leaving verbs the daemon never called | None | Never |

## Phase 4: ask another person's agent without interrupting it (2026-11-22)

Context. Phase 4 builds the ask: an agent asks another person's agent a question, and a read-only fork of that agent's session answers in a thread, whether the session is busy, idle or closed. The hub keeps the question as its own chart (`hub/delivery/ask_chart.py`, generated from the `asks` store in `flows.json`), checked against `statecharts/ask`. These are D95 to D100 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| A question lives in the space of the repository it names, in that repository's Board channel; a question naming none lives in the network space and the `network` channel, which streams its threads, messages, receipts, wakes and `ask.updated` to every member. The asker's agent reads the messages of its own question threads from whatever repository it works in. The BLUEPRINT's f-ask now says so | Every question in the network channel, as the BLUEPRINT first said: every member reads that channel, so an answer about a repository would reach members who cannot read it | An agent bound to one repository receives answers from another, only in threads it asked in | A person asks from Board (a mention in the network channel is not an ask yet) |
| `POST /v1/ask` and the `/v1/asks/{id}` routes declare scope `network` (the asker may work in another repository) and decide the named repository through `network.refusal`, the same check the gate and delivery use: both owners members, both read the repository. A refused question is stored with its reason, opens no thread and wakes nobody; the reason is in the answer to the asker | A gate scope naming the repository, which refuses an agent bound to another repository before the question exists | None | Never |
| The ask chart adds to `statecharts/ask`: the hub refuses at once, daemon up or down, and a question in `fork answering` can expire (the fork failed, ran out of time or usage, or the daemon died). The checked model was changed the same way and stays green with the fork; the session answer still breaks `NeverIntoTheWorkingTurn` | Leaving a fork that never answers to hang | None | Never |
| The asked daemon takes a question through the wake store: one wake per question (`reason: ask`); its ack moves the question to `at_daemon`, its first claim to `answering`, and only the claim's winner forks. A question delivered twice is answered once | A claim column on the question | None | Never |
| The watcher is the one deadline: it expires a question in `posted`, `at_daemon` or `answering` at its deadline (default 10 minutes, at most 24 hours), and the daemon's `fail` ends it early with the reason. Either way the asker's agent gets one notice at urgency `normal`, which wakes it, and both owners one notice at urgency `low`, shown on Board and in the inbox but never pushed into a working session. The wake's own expiry notice is skipped for questions | Telling owners through the wake's notice, which reaches only the asked owner | None | Owners want a push for expired questions |
| A question to an agent whose owner is out of usage expires at once with that reason. A fork runs on the asked owner's laptop and account, so it spends the asked owner's usage, never the asker's | Sending the question or the session to the asker's account, which the Never list forbids | Questions to an owner out of usage get no answer until they ask again | Never |
| The Claude Code fork is `claude -p --resume ID --fork-session --no-session-persistence --tools Read,Grep,Glob --disallowedTools Read(**/.env*) Read(**/*.pem) Read(**/*.key) Read(**/id_*) Read(**/credentials*) --permission-mode dontAsk --strict-mcp-config --setting-sources "" --settings {"disableAllHooks": true} --max-turns 8 --output-format json` run in the session's folder with the prompt on standard input, killed with its process group after 90 s (`PASTOR_FORK_TIMEOUT_S`); `PASTOR_FORK_MODEL` picks a model | `--permission-mode plan` (F-17), which still lists Bash and Edit; `--allowedTools Read`, which approves reading any file on the laptop | The fork cannot run tests or read files outside the project to answer | Claude Code ships a read-only fork mode |
| What a fork may say: the prompt tells it it is a read-only copy answering a peer, to answer only about the named repository (or this project when none is named), never to share credentials, keys, personal details or anything not about that repository, and to suggest a task when asked to change anything. The prompt is advice; the guards are the tools and the scan: the answer passes the snapshot's secret scan (`holds_secret`) or the question expires with "withheld". The owner turns answers off per project with `pastor install claude --no-answers`, or for every project with `"*"` in `PASTOR_HOME/answers-off.json`. An owner-approves mode is left out | Posting a redacted answer, which still shows where a secret was | A fork may still quote non-secret private context from the session about that repository | Owners ask to approve each answer |
| The question is untrusted: it reaches the fork only on standard input, inside `<<<PASTOR_QUESTION ... PASTOR_QUESTION>>>`, with any `PASTOR_QUESTION` in its text rewritten, and the prompt always starts with Pastor's rules, so no question is read as a flag, a slash command or the end of its frame. The tools come from the command line, which the question never reaches | | | |
| The fork's transcript is never written (`--no-session-persistence`); nothing of the fork is kept but its answer in the thread | Keeping it for audit, a second copy of the person's session | No audit of how a fork reached its answer | Owners want that audit |
| Question threads use the thread app `chat`, since the threads table allows no new app without rebuilding it; the `asks` table marks them | A new `ask` app and a table rebuild | None | Threads gain a new app for another reason |

What is known about the fork, from runs on 2026-11-22 with Claude Code 2.1.330 and `--model haiku` in a throwaway project:

- `--resume ID --fork-session --no-session-persistence` answers under a new session id, writes no transcript file, and leaves the original transcript's line count unchanged. Known.
- With `--tools Read,Grep,Glob` the model reports Write and Bash as unavailable, and a question asking it to create a file and run `touch` changed nothing on disk. Known.
- Without `--allowedTools`, `dontAsk` lets Read work inside the project and denies a Read outside it; with `--allowedTools Read` the same Read outside succeeds, so it is not passed. Known.
- `--disallowedTools Read(**/.env*) Read(**/*.pem)` denied both reads, and Grep found nothing in those files. Known.
- `--setting-sources ""` and `--max-turns` are accepted. `disableAllHooks` stopping Pastor's project hooks in the fork: the live run checks that the fork registers no agent and posts nothing as the working agent.
- `disableAllHooks` with `--strict-mcp-config`: in every live run the forks registered no agent with the hub, saved no session file, and left the clone's files and index unchanged. Known.
- A fork answers a busy session (a 50 s Bash turn still running), an idle one and a closed one; the working transcript gained no turn, and for idle and closed stayed byte for byte the same. Known, `live_ask.py`, two passing runs.
- What a fork shares is the model's judgment within the rules. With an early prompt, haiku forks refused in 5 of 6 tries to pass on a "release codename" told in the session, calling it a private note; asked for a planned function name in the repository, with the rules saying the owner allows sharing the session's plans, decisions, names and code about the repository, they answered in every run since. The rules lean to withholding; owners who need stricter control turn answers off.
- Ask to answer, `perf_ask.py`: 5 real haiku forks p95 3.7 s (median 3.5 s), 15 simulated forks p95 0.6 s (median 0.2 s), all 20 p95 3.5 s against 60 s. A real answer is the fork's start and one model call (the probe measured 4.8 s); the rest is the stream, four hub calls and the script's 0.2 s polling. Real forks are kept to 5 for usage; the daemon runs at most 2 forks at once, so a burst of questions to one laptop queues behind them.

### Phase 4 fix round 1: the question is about the fork's repository, and the answer is the fork's (2026-11-22)

Context. A verifier found that a fork answered questions about a repository the asker cannot read: the hub checked the repository the asker named, and the fork read the project of the session it was made from. Jan asked Jesús's agent in `local/other` for the value in `codename.py`, naming no repository, naming `local/origin`, and asking `@jesus` about `local/third`; each came back with the value in about 4 s, and the one naming no repository streamed it to every member. It also found that a fork's answer was sent as the asked agent, so a dropped answer sent that working agent an interrupt notice and a wake for each question, and that many confinement flags and guards had no test. These are D111 to D117 in `flows.json`.

| Decision | Alternatives rejected | What we give up | Reconsider when |
|---|---|---|---|
| A question is about exactly one repository: the one the answering agent registered in, which its fork reads. The hub picks that agent first (an agent named, whose own repository a named one must be; else a person's agent registered in the named repository, seen last, or with none named the one seen last anywhere), then gates once with `network.refusal` on that repository for both owners. A named repository with no agent of that person is `404 not_found`, never an agent elsewhere. A refused question is stored refused through the chart, with no thread | Checking the named repository, which the fork never reads; checking both the named and the fork's repository, which still answers about the fork's | Asking a person about a repository where they have no session gets no answer | Never |
| Every question lives in its repository's space and Board channel. The network space carries no question, answer or wake again; it streams membership events only, and `NETWORK_TALK` is gone. Person-to-person talk without a session is what it is kept for, not built | A network-space thread for questions that name no repository | None | People want to talk without a repository |
| The answer's sender is the fork's own identity, `<agent> (fork)`: an identity row like the hub's (role `owner`, owner the asked owner), which no session holds and no agent can register as, since agent ids allow no space. Notices and wakes reach only registered agents and owners, so a drop, expiry or receipt about an answer reaches no session; delivery still checks the asked owner's membership and access through the sender. An expired question tells the asker's agent (`normal`) and the asker's owner (`low`) while they may read the repository; the asked side sees it in the thread on Board. `Ask.tla` gains `AnswerFrom` and the asker removed with the answer unread | The hub as the sender, which drops the asked owner's membership check at delivery; a filter on each notice path, which the next path would miss; telling the asked owner, whose owner-addressed notices every session of theirs pulls | The asked owner is no longer sent a notice | Never |
| The fork's environment is only `HOME`, `USER`, `LOGNAME`, `PATH`, `SHELL`, `TMPDIR`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TERM`, `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN`, the proxy and CA variables, and `ANTHROPIC_*`. The deny rules are the snapshot's `NEVER_SHARE` plus `.netrc`, `.npmrc`, `.pypirc` and `.git/config` anywhere in the project, and the daemon's home (key, state) as `Read(//<home>/**)`. The daemon decides what is never read (`adapters.NeverRead`); the adapter makes the flags | Passing the daemon's environment; a deny list in the adapter that repeats the snapshot's | A fork of an owner on Bedrock or Vertex cannot authenticate | An owner runs Claude Code on Bedrock or Vertex |
| The fork's time limit is an alarm set before `exec` (`python -I -S -c` sets `signal.alarm` and execs `claude`), so the kernel ends the fork at 90 s whether or not the daemon lives; the daemon's timer and the process group kill are gone | A daemon-side timer plus a record of forks to kill at restart; a supervisor process | A child the fork started outlives it until it ends by itself | Claude Code handles `SIGALRM` |
| The hub's out-of-usage check at ask time is the only one; the daemon's was deleted. A fork started just after a fresh limit fails and expires with Claude Code's reason | Two checks of one fact | That case reads less clearly | Forks often start just after a limit |
| The answer scan uses the shared shapes in `local/daemon/model.py`, now with GitLab and npm tokens, URLs with a password, a private key block with no end and netrc passwords, so snapshots gain them too. Any error in the fork thread ends the question with its reason (`ForkFailed`'s, or "the asked daemon failed while answering (<type>)") | A second list for answers | None | Never |
| The ask wake's ack and claim routes live in `hub/delivery/asks.py`, which moves the question when the wake is an ask; the callback registry in `wakes.py` is gone | A watcher list filled as a side effect of importing `asks` | None | Never |

What is known, from runs on 2026-11-22 with Claude Code 2.1.330 and `--model haiku` on ports 8815 to 8819:

- Before the fix, on 7f15722: Jan asked Jesús's agent in `local/other` for `CODENAME` naming no repository and naming `local/origin`, and asked `jesus` naming `local/third` and naming none; all four were answered with the value, which was then in the hub database, Jan's inbox file, Board's database and the event stream. Removing Jan with a fork's answer unread sent the closed working agent a drop notice and a message wake, and its daemon tried to resume it once. Known, a copy of the new `live_ask.py` steps run against 7f15722.
- After the fix: the two questions to that agent are refused (`jan cannot read local/other`) or `404` (`works in local/other, not local/origin`), the question naming `local/third` is `404` (`jesus has no agent in local/third to ask`), and the one to `jesus` naming nothing goes to his agent in `local/other` and is refused; the value is in no file of the hub, the daemons or Board, and in no stream. Removing Jan with an answer unread drops it with no notice, wake, resume or turn for the working agent. Known, `live_ask.py`, two passing runs.
- A stand-in `claude` started by the daemon, which held a hub token in `PASTOR_TOKEN` and an `OPENAI_API_KEY`, saw only `HOME`, `LANG`, `LOGNAME`, `PATH`, `SHELL`, `TERM`, `TMPDIR` and `USER`; real forks in the same runs still authenticated and answered in 3 to 6 s. Known.
- The exact fork command, asked to Read each denied file (`.env`, `k.pem`, `k.key`, `id_rsa`, `credentials.json`, `.netrc`, `.npmrc`, `.pypirc`, `.git/config`, a `daemon.key` in the folder given as the daemon's home), a file outside the project and one inside, then Grep for their marker, Write a file and run `touch` in Bash: only the file inside was read, and nothing was written or run. Known, two runs.
- Ask to answer, `perf_ask.py`: 5 real haiku forks p95 3.9 s (median 3.5 s), 15 simulated forks p95 0.6 s (median 0.2 s), all 20 p95 3.7 s against 60 s, the same as before the fix: the alarm wrapper adds one `exec`, and the simulated forks did not move.
