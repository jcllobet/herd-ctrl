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
