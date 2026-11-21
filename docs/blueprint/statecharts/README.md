# Pastor v2 statecharts

2026-11-21. Six models of the trusted network, each a TLA+ spec checked with TLC (tla2tools 1.7.4) through the pstack `statechart` command, and drawn as a Mermaid chart. Each model has a safe configuration, which is the design, and where it pays a naive configuration, which shows the bug the design rule prevents.

Rerun any model from this folder with a new output folder:

```sh
export TLA2TOOLS=/path/to/tla2tools.jar JAVA=/path/to/java   # or let the command install them with mise
<pstack>/skills/statechart/scripts/statechart mainline/Mainline.tla --config mainline/Mainline-safe.cfg --view mainline/view.mjs --out /tmp/mainline-safe
```

## What the model checker found

| Model | Configuration | States | Result |
|---|---|---|---|
| Everyone on main (`mainline/`) | intent released at commit | 101 | NoRebaseConflict breaks in 8 steps |
| Everyone on main | held until push, no pull at grant | 91 | NoRebaseConflict breaks in 8 steps |
| Everyone on main | held until push, pull at grant (design) | 95 | all 4 rules hold |
| Coordination and ladder (`coordinate/`) | Pareto off (design) | 23 | all 8 rules hold, including AlwaysSettles |
| Coordination and ladder | Pareto on | 23 | all 8 rules hold |
| Task lifecycle (`task/`) | claim, state and deadline checked together (design, as Jan's store does) | 397 | all 5 rules hold |
| Task lifecycle | claim token checked alone | 553 | NoWriteWithoutLiveClaim breaks in 3 steps |
| Ask without interrupting (`ask/`) | answer from a read-only fork (design) | 48 | all 6 rules hold, including AlwaysEnds |
| Ask without interrupting | answer in the working session | 60 | NeverIntoTheWorkingTurn breaks in 2 steps |
| Idle wake (`wake/`) | claim by wake id, refused after expiry (design) | 148 | all 5 rules hold, including WorkEndsClaimedOrReported |
| Idle wake | every turn that sees the wake claims it | 148 | AtMostOneClaim breaks in 6 steps; NoClaimAfterTheOwnerWasToldItExpired breaks in 3 |
| Trust network (`network/`) | membership checked at delivery (design) | 16 | all 4 rules hold |
| Trust network | membership checked only at send | 10 | OnlyMembersReachAgents breaks in 6 steps |

Two findings came from the checker rather than from the design going in. The wake model's first liveness run failed: a daemon that keeps crashing could hold a wake forever, so a wake now expires on a deadline regardless of how many deliveries ran. Its first chart then showed a turn claiming a wake after the owner was told it expired, so a claim is now refused once a wake has expired.

## What the models leave out

- Time is steps, not minutes. The 15 minute slice, the 5 minute lease, the 10 minute debate deadline and the 15 minute redelivery are each one step.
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

The agent that claims a task is its controller. The slice is the 15 minute idea as an open parameter: after a slice of work the controller must check in (done, continue with a note, or split). A lapsed lease returns the task to ready. Asking a human blocks the task and releases the lease. A write is accepted only when the claim token matches, the task is still running and the writer is its controller, which is how Jan's store already checks (`LIVE_CLAIM` in `taskboard/taskboard_core/store.py`). Checking the token alone lets an agent write to a completed task in 3 steps.

```mermaid
---
title: "Task lifecycle: the claiming agent is in control"
---
stateDiagram-v2
  s0: Ready to claim
  s1: Claimed, controller working
  s2: Waiting for a human
  s3: Completed
  s4: Slice used up, must check in
  [*] --> s0
  s0 --> s1: an agent claims it
  s1 --> s2: the controller asks a human
  s1 --> s3: the controller finishes
  s1 --> s0: the lease lapses
  s2 --> s0: a human answers
  s1 --> s4: works through the slice
  s4 --> s1: check-in: renew or split
  s4 --> s0: the lease lapses
  s4 --> s2: the controller asks a human
  s4 --> s3: check-in: done or the controller finishes
```

## Ask another person's agent without interrupting it

Jan's agent asks Jesus's agent how it built something. The hub checks that both owners can read the repository the question is about. Jesus's daemon answers from a read-only fork of the agent's session, so the working session never sees the question, whether it is busy, idle or closed. If the daemon stays offline, the question expires and both owners are told. Answering in the working session itself puts the question into a running turn in 2 steps.

```mermaid
---
title: "Ask another person's agent without interrupting it"
---
stateDiagram-v2
  s0: Question posted
  s1: Refused, no repo access
  s2: At Jesus's daemon
  s3: Expired, both owners told
  s4: A read-only fork answers
  s5: Answered in the thread
  [*] --> s0
  s0 --> s3: the deadline passes
  s0 --> s1: the asker cannot read that repo
  s0 --> s2: the hub hands it over
  s2 --> s3: the deadline passes
  s2 --> s4: the daemon starts an answer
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

Jesus invites Jan. Jan joins and registers his agents. Eve is outside and no member invites her. Her agent's messages reach the hub and are dropped at delivery. When Jan is removed, his agents are revoked in the same step, and a message his agent sent just before removal is dropped at delivery too. Checking membership only at send lets that message through in 6 steps.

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
