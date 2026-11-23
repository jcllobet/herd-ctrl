# Pastor v2 statecharts

2026-11-21. Eight models of the trusted network, each a TLA+ spec checked with TLC (tla2tools 1.7.4) through the pstack `statechart` command, and drawn as a Mermaid chart. Each model has a safe configuration, which is the design, and where it pays a naive configuration, which shows the bug the design rule prevents.

Rerun any model from this folder with a new output folder:

```sh
export TLA2TOOLS=/path/to/tla2tools.jar JAVA=/path/to/java   # or let the command install them with mise
<pstack>/skills/statechart/scripts/statechart mainline/Mainline.tla --config mainline/Mainline-safe.cfg --view mainline/view.mjs --out /tmp/mainline-safe
```

Or rerun all 26 configurations at once. `check.sh` exits non-zero unless every safe configuration passes and every naive one breaks the rule it names:

```sh
STATECHART=<pstack>/skills/statechart/scripts/statechart ./check.sh /tmp/statecharts
```

The committed `out-*` folders hold each run's `report.md` and `chart.mmd`. TLC's own `tlc*.out` logs stay out, because they carry local paths.

## What the model checker found

| Model | Configuration | States | Result |
|---|---|---|---|
| Everyone on main (`mainline/`) | intent released at commit | 101 | NoRebaseConflict breaks in 8 steps |
| Everyone on main | held until push, no pull at grant | 91 | NoRebaseConflict breaks in 8 steps |
| Everyone on main | held until push, pull at grant (design) | 95 | all 4 rules hold |
| Coordination and ladder (`coordinate/`) | Pareto off (design) | 23 | all 8 rules hold, including AlwaysSettles |
| Coordination and ladder | Pareto on | 23 | all 8 rules hold |
| Task lifecycle (`task/`) | claim, state and deadline checked together (design, as Jan's store does), with pause, resume, offer and veto, and the hub following Board | 1,448 | all 9 rules hold |
| Task lifecycle | claim token checked alone | 3,276 | NoWriteWithoutLiveClaim breaks in 3 steps |
| Task lifecycle | the hub does not follow Board, and writes do not check Board's claim | 1,625 | NoWriteOnceBoardEndsTheClaim breaks in 3 steps; Board cancels a ready task and the hub's task stays ready (deadlock in 1 step) |
| Ask without interrupting (`ask/`) | answer from a read-only fork in the registered folder, checked when the fork starts, nothing nested readable, gate on the fork's repository, answer sent as the fork (design) | 1,472 | all 6 rules hold, including AlwaysEnds |
| Ask without interrupting | answer in the working session | 2,176 | NeverIntoTheWorkingTurn breaks in 2 steps; NoAnswerWithoutRepoAccess breaks too, since the session reads its current folder |
| Ask without interrupting | gate on the repository the asker names | 2,272 | NoAnswerWithoutRepoAccess breaks in 3 steps |
| Ask without interrupting | answer sent as the working agent | 1,536 | NeverIntoTheWorkingTurn breaks in 4 steps |
| Ask without interrupting | the fork runs in the session's current folder | 1,792 | NoAnswerWithoutRepoAccess breaks in 4 steps |
| Ask without interrupting | the registered folder is not checked when the fork starts | 1,792 | NoAnswerWithoutRepoAccess breaks in 4 steps |
| Ask without interrupting | the fork reads a repository nested in its folder | 1,472 | NoAnswerWithoutRepoAccess breaks in 3 steps |
| Idle wake (`wake/`) | claim by wake id, refused after expiry (design) | 148 | all 5 rules hold, including WorkEndsClaimedOrReported |
| Idle wake | every turn that sees the wake claims it | 148 | AtMostOneClaim breaks in 6 steps; NoClaimAfterTheOwnerWasToldItExpired breaks in 3 |
| Trust network (`network/`) | sender and recipient checked at delivery, an open event stream checked at every event, every agent call checked at the hub's one gate, every lookup by id of an agent's route filtered on its repository (design) | 108 | all 7 rules hold |
| Trust network | membership checked only at send | 126 | OnlyMembersReachAgents breaks in 7 steps |
| Trust network | an event stream checked only when it opens | 160 | OnlyReadersSeeRepositoryEvents breaks in 6 steps: Jan opens a stream, is removed, and the stream still sends him the repository's events |
| Trust network | each route checks access itself, and one forgets | 204 | BoundAgentsReachNothingUnread breaks in 6 steps: Jan registers an agent, loses the repository, and the agent still reaches a route |
| Trust network | a route bound to the agent's repository looks a resource up by its id alone | 216 | OwnRoutesStayInTheirRepository breaks in 1 step: an agent bound to alpha names a thread, act or message of beta by id and gets it, with no access change |
| Handoff (`handoff/`) | one claim per open offer, usage checked, new claim on every move (design) | 454 | all 8 rules hold, including EveryPauseEnds |
| Handoff | a claim checks only that it was offered once | 1,350 | NoTakeoverAfterVeto breaks in 4 steps; AtMostOneTakeoverPerPause breaks in 5 |
| Handoff | offered without checking usage | 720 | NoHandoffToAnAgentOutOfUsage breaks in 3 steps; EveryPauseEnds fails |
| Handoff | a former controller's old claim still accepted | 546 | NoWriteFromAFormerController breaks in 3 steps; NoWriteOverTheSuccessor breaks in 5 |
| Unfinished work (`workrecord/`) | snapshot off the laptop only under a live claim, record carried, intents parked on the task (design) | 147 | all 6 rules hold, including EveryTaskEnds and NoPushWithoutALiveClaim |
| Unfinished work | successor starts from main, without the record | 141 | NoSavedWorkLost breaks in 4 steps |
| Unfinished work | intent stays with the agent that stopped | 87 | IntentFollowsTheTask breaks in 1 step; the successor deadlocks in 2; EveryTaskEnds fails |
| Unfinished work | intent freed when the lease lapses (revision 2 as approved) | 213 | NoEditOverSavedWork breaks in 3 steps |
| Unfinished work | the daemon pushes without asking the hub whether its claim is live | 224 | NoPushWithoutALiveClaim breaks in 4 steps: the agent finishes and its daemon still pushes a snapshot; NoSavedWorkLost breaks in 6 |

The unfinished-work amendment changed the task configurations: MaxSplits is now 0. A split has the same effect on the task as a renew, and the extra counter pushed the design run past the 500 state chart budget. Every other configuration from before reran with the same state counts and the same results.

The phase 3 fix (2026-11-22) added `PushCheck` and `NoPushWithoutALiveClaim` to `workrecord`: the daemon pushes only right after the hub says the claim is live, and a pause it posts takes its snapshot under that claim, so `AStops` saves the edits when the laptop stays awake. The safe and naive configurations reach the same states as before; the shortest breaks of `out-norecord` and `out-lapse` are one step shorter.

The amendment's main finding came from the checker: the approved revision 2 released an intent when the lease lapsed, and `workrecord/out-lapse` shows another task's agent editing over saved, unapplied work in 4 steps. Intents are now parked on the task.

Two findings came from the checker rather than from the design going in. The wake model's first liveness run failed: a daemon that keeps crashing could hold a wake forever, so a wake now expires on a deadline regardless of how many deliveries ran. Its first chart then showed a turn claiming a wake after the owner was told it expired, so a claim is now refused once a wake has expired.

## What the models leave out

- Time is steps, not minutes. The 15 minute slice, the 5 minute lease, the 10 minute debate deadline, the 15 minute redelivery, the 2 minute veto window and the 2 hour park deadline are each one step.
- Usage is one flag per agent. Limits that reset at a time, and partial limits, are a flag that flips.
- Accounts and credentials are not modeled. Each agent acts only as itself; nothing in the models can move a login, so "nobody's credentials moved" is a design rule, not a checked one.
- Repository access and membership at handoff are guards in `handoff/`, checked as such in `network/` and `ask/`.
- The work record's content (diff size, secrets) is not modeled; only whether saved work reaches main.
- Two agents, one or two regions, one task, one question. Three agents in one thread are not modeled.
- Message text and trust in its content. A peer's message is untrusted input in the code (Board says the same); the models check who may deliver, not what the text asks.
- Two agents sharing one checkout on one laptop. The mainline model gives each agent its own checkout. The shared case relies on committing only held hunks, which is a code rule, not a modeled one.
- Charts hide steps the reader does not need: the daemon going up and down, a debate round, an agent working inside a slice, and the end-state stutter.

## Everyone on main, no worktrees

Two agents on two laptops each change one region and push to main. The rule that makes this safe has two halves, and the checker needed both. An agent keeps its file intent until its commit is on origin/main, not only committed. An agent pulls main at the moment it is granted the intent. Without the first, A commits and releases, B edits the same region on an old base, and B's rebase conflicts. Without the second, A pushes and releases, B takes the region without pulling, and B's rebase conflicts. Each path is 8 steps (`mainline/out-naive/report.md`, `mainline/out-hold/report.md`).

```mermaid
---
title: "Everyone on main, no worktrees"
---
stateDiagram-v2
  direction LR
  state "At the same time" as all {
    state "Agent A" as r0 {
      s0: Planning
      s1: Holds the region
      s2: Edited
      s3: Waiting for the region
      s4: Committed, not on main
      s5: On main
      [*] --> s0
      s0 --> s1: plans an edit
      s0 --> s3: plans an edit [unless On main or Planning]
      s1 --> s2: edits
      s2 --> s4: commits
      s4 --> s5: pushes to main
      s3 --> s1: the region frees up [when On main]
    }
    --
    state "Agent B" as r1 {
      s6: Planning
      s7: Holds the region
      s8: Edited
      s9: Waiting for the region
      s10: Committed, not on main
      s11: On main
      [*] --> s6
      s6 --> s7: plans an edit
      s7 --> s8: edits
      s6 --> s9: plans an edit [unless On main or Planning]
      s8 --> s10: commits
      s10 --> s11: pushes to main
      s9 --> s7: the region frees up [when On main]
    }
  }
```

## Two agents, one file: silent coordination and the conflict ladder

B's pre-edit hook finds that A holds the file. Different regions: the agents swap one note each and both proceed. Same region with plans that fit: they agree one shape and both code to it. Plans that cannot both land: the ladder. First the controller of the task that holds the region decides. If the other agent objects, a debate runs for a bounded number of rounds. At the deadline, with Pareto off, both owners are asked once. That orange state is the only place a person is prompted. With Pareto on, the judge replaces the owners' step (`coordinate/out-on`). Rules that hold: no edit before the matter is settled, settled once, humans only after the deadline, Pareto only when on, compatible edits never escalate, and every case settles.

```mermaid
---
title: "Two agents, one file: silent coordination and the conflict ladder"
---
stateDiagram-v2
  state "Legend" as legend {
    lg0: agents
    lg1: human
  }
  class lg0 blue
  class lg1 orange
  s0: A holds the file
  s1: Agents swap one note
  s2: Agents compare plans
  s3: Settled: proceed apart
  s4: Settled: proceed with shared shape
  s5: Task owner decides
  s6: Debate
  s7: Settled: owner's call stands
  s8: Settled: debate agreed
  s9: Owners asked
  s10: Settled: owners decided
  [*] --> s0
  s0 --> s1: B's edit is in another part
  s0 --> s2: B's edit overlaps, plans fit or B's edit overlaps, plans clash
  s1 --> s3: notes swapped
  s2 --> s4: they agree one shape
  s2 --> s5: the plans cannot both land
  s5 --> s6: the other agent objects
  s5 --> s7: the other agent accepts
  s6 --> s8: they agree
  s6 --> s9: no agreement by the deadline
  s9 --> s10: the owners decide
  class s0 blue
  class s1 blue
  class s2 blue
  class s3 blue
  class s4 blue
  class s5 blue
  class s6 blue
  class s7 blue
  class s8 blue
  class s9 orange
  class s10 orange
```

## Task lifecycle: the claiming agent is in control

The agent that claims a task is its controller. The slice is the 15 minute idea as an open parameter: after a slice of work the controller must check in (done, continue with a note, or split). A controller that stops before it is done (out of usage, session closed, laptop asleep, or a lapsed lease) pauses the task with its work record. The same agent may resume it. Otherwise the watcher offers it to another agent, the owner may veto, and the park deadline returns it to the board. Asking a human blocks the task and releases the lease. A write is accepted only when the claim token matches, the task is still running and the writer is its controller, which is how Jan's store already checks (`LIVE_CLAIM` in `taskboard/taskboard_core/store.py`). Checking the token alone lets an agent write to a completed task in 3 steps. Board is where the task lives: Board clients outside Pastor claim, release, complete, fail, reopen and cancel it there, and the hub's own Board claim can lapse. The hub follows each of those to a state of its own (`taken`, `failed`, `canceled`, or back to ready), and a write checks Board's claim first, so nothing is written once Board ended the claim, and nothing ends in the hub before it ends on Board. Without following Board (`task/out-nofollow`), a write lands after Board ended the hub's claim in 3 steps, and a task Board canceled stays ready in the hub for good.

```mermaid
---
title: "Task lifecycle: the claiming agent is in control, and unfinished work pauses"
---
stateDiagram-v2
  state "Legend" as legend {
    lg0: agents
    lg1: human
  }
  class lg0 blue
  class lg1 orange
  s0: Ready to claim
  s1: Claimed, controller working
  s2: Waiting for a human
  s3: Completed
  s4: Paused, work record posted
  s5: Offered to another agent, owner may veto
  s6: Slice used up, must check in
  s7: Paused, owner vetoed the handoff
  [*] --> s0
  s0 --> s1: an agent claims it
  s1 --> s2: the controller asks a human
  s1 --> s3: the controller finishes
  s1 --> s4: the controller stops: out of usage, closed, asleep or lease lapsed
  s2 --> s0: a human answers
  s4 --> s5: the watcher offers it to an agent with usage left
  s4 --> s0: the park deadline passes, owner told
  s4 --> s1: the same agent resumes
  s1 --> s6: works through the slice
  s5 --> s4: nobody takes it in time
  s5 --> s1: the same agent resumes or the other agent claims it with the record
  s5 --> s7: the owner vetoes
  s6 --> s1: check-in: renew or split
  s6 --> s4: the controller stops: out of usage, closed, asleep or lease lapsed
  s6 --> s2: the controller asks a human
  s6 --> s3: check-in: done or the controller finishes
  s7 --> s0: the park deadline passes, owner told
  s7 --> s1: the same agent resumes
  class s0 blue
  class s1 blue
  class s2 orange
  class s3 blue
  class s4 blue
  class s5 blue
  class s6 blue
  class s7 orange
```

## Ask another person's agent without interrupting it

Jan's agent asks Jesus's agent how it built something. There are two repositories, and the question may name one or none. The hub routes it to a session whose fork reads one of them (`ForkRepo`; which one does not matter, so the model fixes it). The design (`Gate = "fork"`) checks that both owners read the repository the fork reads and that a named repository is that one; the naive gate (`Gate = "named"`) checks only the named repository, and the fork answers from a repository the asker cannot read, or into the network channel, in 3 steps (`ask/out-named`). Jesus's daemon answers from a read-only fork of the agent's session, so the working session never sees the question, whether it is busy, idle or closed. The answer is sent as the fork (`AnswerFrom = "fork"`); sent as the working agent, removing the asker with the answer unread sends that agent a notice in 4 steps (`ask/out-asagent`). If the daemon stays offline, or the fork fails or runs out of usage or time, the question expires and the asker is told once. Answering in the working session itself puts the question into a running turn in 2 steps.

The session registered in `ForkRepo`, but its current folder can move to another repository (`SessionChangesFolder`), its registered folder can come to hold another repository (`RegisteredFolderChanges`), and another repository can be nested inside it. What the fork reads is fixed when it starts. The design (`Folder = "checked root"`, `Nested = "denied"`) runs the fork in the registered folder, checks at that moment that it still holds `ForkRepo` (otherwise the question expires with the reason), and lets it read nothing nested. Running the fork in the session's current folder (`Folder = "current"`, `ask/out-current`) answers from a repository the asker cannot read in 4 steps, as the second verifier's `cd` did; so does skipping the check on the registered folder (`ask/out-unchecked`, 4 steps), and reading the nested repository (`Nested = "read"`, `ask/out-nested`, 3 steps), as the clone in `vendor/secretlib` did. The design run reaches 1,472 states, above the 500 state chart budget, so `check.sh` draws no chart for it; the chart below is from the run before these variables, and its states and arrows are unchanged except that the daemon's arrow to Expired now also stands for a registered folder that no longer holds the repository.

```mermaid
---
title: "Ask another person's agent without interrupting it"
---
stateDiagram-v2
  s0: Question posted
  s1: At Jesus's daemon
  s2: Expired, the asker told
  s3: Refused, an owner cannot read the fork's repository
  s4: A read-only fork answers
  s5: Answered in the thread
  [*] --> s0
  s0 --> s2: the deadline passes
  s0 --> s3: an owner cannot read the repository the fork reads
  s0 --> s1: the hub hands it over
  s1 --> s2: the deadline passes
  s1 --> s4: the daemon starts an answer
  s4 --> s2: the fork fails or the deadline passes
  s4 --> s5: the answer is posted
```

## Idle wake: daemon on the laptop, watcher on the server

The watcher (Jan's shepherd, moved into the hub) keeps the wake durable and redelivers it while unclaimed. The daemon delivers it through the harness: Claude Code's armed Stop hook or a resume when closed, T3 Code's `t3 thread send`, which queues behind a running turn. A stopped T3 server refuses the send, so the daemon starts T3 and retries. The turn that starts claims the wake by its id. Only the first claim wins, and a claim after the deadline is refused. The arrow from queued to claimed is a turn from an earlier delivery claiming late, which is allowed because it is still the only claim.

```mermaid
---
title: "Idle wake: daemon on the laptop, watcher on the server"
---
stateDiagram-v2
  direction LR
  state "At the same time" as all {
    state "Wake" as r0 {
      s0: Wake queued on the server
      s1: Expired, owner told
      s2: Handed to the session
      s3: Claimed by one turn
      [*] --> s0
      s0 --> s1: the deadline passes
      s0 --> s2: the daemon delivers [unless T3 server stopped]
      s2 --> s1: the deadline passes
      s2 --> s0: the watcher redelivers
      s2 --> s3: the turn claims the wake
      s0 --> s3: the turn claims the wake [when Idle or Turn running]
    }
    --
    state "Session" as r1 {
      s4: Turn running
      s5: Session closed
      s6: Idle
      s7: T3 server stopped
      [*] --> s4
      [*] --> s5
      [*] --> s6
      [*] --> s7
      s4 --> s6: the turn ends
      s5 --> s4: the daemon delivers [when Wake queued on the server]
      s6 --> s4: the daemon delivers [when Wake queued on the server]
      s7 --> s6: T3 refuses, daemon starts T3 and retries [when Wake queued on the server]
    }
  }
```

## Joining the trust network

Jesus invites Jan. Jan joins and registers his agents. Eve is outside and no member invites her. Her agent's messages reach the hub and are dropped at delivery. When Jan is removed, his agents are revoked in the same step, and a message his agent sent just before removal is dropped at delivery too. A removed member can be invited again. Each message carries the sender's membership number, so a message sent before a removal is still dropped after the sender joins again. Checking membership only at send lets that message through in 6 steps.

```mermaid
---
title: "Joining the trust network"
---
stateDiagram-v2
  direction LR
  state "At the same time" as all {
    state "Jan" as r0 {
      s0: outside
      s1: invited
      s2: member
      s3: removed
      s4: member with an agent
      [*] --> s0
      s0 --> s1: Jesus invites Jan
      s1 --> s2: Jan joins
      s2 --> s3: Jan is removed
      s2 --> s4: registers an agent
      s3 --> s1: Jesus invites Jan
      s4 --> s3: Jan is removed
    }
    --
    state "Message" as r1 {
      s5: none in flight
      s6: from eve in flight
      s7: from jan in flight
      s8: from jesus in flight
      [*] --> s5
      s5 --> s6: Eve's agent sends
      s6 --> s5: the hub delivers it
      s5 --> s7: an agent sends [when member with an agent]
      s5 --> s8: an agent sends [when member with an agent]
      s7 --> s5: the hub delivers it
      s8 --> s5: the hub delivers it
    }
  }
```

## Handoff: the watcher moves a paused task to an agent with usage left

Jesus's agent runs out of usage and its task pauses. The watcher offers it to Jan's agent, which has usage left and can read the repository. Jesus, the paused agent's owner, may veto. The offer closes on a veto, on Jesus's agent resuming after its usage resets, or at its deadline. Jan's agent claims by the offer's id, and only while it is open. Every move gives the task a new claim, so the former controller's writes are refused. If Jan's agent runs out too, the task can come back to Jesus's agent, but only once its usage has reset. After the park deadline the task goes back on the board and the owner is told. Rules that hold: one takeover per pause, never to an agent out of usage, no write from a former controller, no takeover after a veto, one controller while working, and every pause ends. Without the single claim, Jan's agent takes the task after Jesus vetoed (4 steps) and both agents take it when Jesus's agent resumes during the offer (5 steps, `handoff/out-noclaim`). Without the usage check, the task goes to an agent that cannot work on it, which is how a handoff loop starts (3 steps, `handoff/out-nousage`). Without a new claim on every move, Jesus's agent comes back and writes over Jan's (5 steps, `handoff/out-nofence`). The chart hides the steps where usage resets or other work uses it up, and refused writes, because none of them moves the task.

```mermaid
---
title: "Handoff: the watcher moves a paused task to an agent with usage left"
---
stateDiagram-v2
  state "Legend" as legend {
    lg0: agents
    lg1: owner
  }
  class lg0 blue
  class lg1 orange
  s0: Jesus's agent working
  s1: Paused, Jesus's agent out of usage
  s2: Finished
  s3: Offered to Jan's agent, Jesus may veto
  s4: Back on the board, owner told
  s5: Paused, Jesus vetoed the handoff
  s6: Jan's agent working
  s7: Paused, Jan's agent out of usage
  s8: Offered to Jesus's agent, Jan may veto
  s9: Paused, Jan vetoed the handoff
  [*] --> s0
  s0 --> s1: the controller runs out of usage
  s0 --> s2: the controller finishes
  s1 --> s4: the park deadline passes
  s1 --> s3: the watcher offers it
  s3 --> s1: nobody takes it in time
  s3 --> s5: the paused agent's owner vetoes
  s3 --> s6: the offered agent claims it
  s1 --> s0: the paused agent resumes, usage back
  s3 --> s0: the paused agent resumes, usage back
  s5 --> s4: the park deadline passes
  s6 --> s7: the controller runs out of usage
  s6 --> s2: the controller finishes
  s5 --> s0: the paused agent resumes, usage back
  s7 --> s4: the park deadline passes
  s7 --> s6: the paused agent resumes, usage back
  s7 --> s8: the watcher offers it
  s8 --> s7: nobody takes it in time
  s8 --> s9: the paused agent's owner vetoes
  s8 --> s0: the offered agent claims it
  s8 --> s6: the paused agent resumes, usage back
  s9 --> s4: the park deadline passes
  s9 --> s6: the paused agent resumes, usage back
  class s1 blue
  class s3 blue
  class s4 orange
  class s5 orange
  class s7 blue
  class s8 blue
  class s9 orange
```

## Unfinished work: saved off the laptop, region parked on the task

Jesus's agent edits files in regions it holds. The daemon saves the edits off the laptop after each edit. The agent can stop at any point: out of usage with the laptop on, or with the laptop asleep or crashed. The region is then parked on the task, so no other task's agent can edit it. Jan's agent takes the task and starts from the latest work record. Edits newer than the last snapshot are posted as late work when the laptop wakes. Rules that hold: saved work is on main when the task finishes, an intent is held only by the task's current controller or parked on the task, nobody edits over saved work, and every task ends. Starting the successor from main loses the saved work in 5 steps (`workrecord/out-norecord`). Keeping the intent with the agent that stopped blocks the successor forever (`workrecord/out-agentintent`). Freeing the intent at the lease lapse, as approved revision 2 did, lets another task's agent edit over the saved work in 4 steps (`workrecord/out-lapse`). The chart hides the laptop waking and the end-state stutter.

```mermaid
---
title: "Unfinished work: saved off the laptop, region parked on the task"
---
stateDiagram-v2
  direction LR
  state "Legend" as legend {
    lg0: agents
    lg1: owner
  }
  class lg0 blue
  class lg1 orange
  state "At the same time" as all {
    state "Work" as r0 {
      s0: Jesus's agent working, nothing edited
      s1: Jesus's agent edited, not yet saved
      s2: Paused, nothing edited
      s3: Jesus's agent edited, saved in the record
      s4: Jan's agent works from the record
      s5: Back on the board with its record
      s6: Paused, newest edits only on the laptop
      s7: Finished, on main
      s8: Paused, edits saved in the record
      [*] --> s0
      s0 --> s1: the agent edits a file
      s0 --> s2: the agent stops: out of usage, closed or asleep
      s1 --> s3: the daemon saves the edits off the laptop
      s1 --> s6: the agent stops: out of usage, closed or asleep
      s2 --> s4: Jan's agent takes the task
      s2 --> s5: the park deadline passes
      s2 --> s0: Jesus's agent resumes
      s1 --> s7: the agent pushes and finishes
      s3 --> s1: the agent edits a file
      s3 --> s8: the agent stops: out of usage, closed or asleep
      s4 --> s7: Jan's agent pushes and finishes
      s6 --> s4: Jan's agent takes the task
      s6 --> s5: the park deadline passes
      s6 --> s1: Jesus's agent resumes
      s6 --> s8: the daemon saves the edits off the laptop
      s3 --> s7: the agent pushes and finishes
      s8 --> s4: Jan's agent takes the task
      s8 --> s5: the park deadline passes
      s8 --> s3: Jesus's agent resumes
    }
    --
    state "Region" as r1 {
      s9: Held by Jesus's agent
      s10: Parked on the task
      s11: Held by Jan's agent
      s12: Free
      [*] --> s9
      s9 --> s10: the agent stops: out of usage, closed or asleep
      s10 --> s11: Jan's agent takes the task
      s10 --> s12: the park deadline passes
      s10 --> s9: Jesus's agent resumes
      s9 --> s12: the agent pushes and finishes [unless Jesus's agent working, nothing edited]
      s11 --> s12: Jan's agent pushes and finishes
    }
  }
  class s0 blue
  class s1 blue
  class s2 blue
  class s3 blue
  class s4 blue
  class s5 orange
  class s6 blue
  class s7 blue
  class s8 blue
  class s9 blue
  class s10 blue
  class s11 blue
```
