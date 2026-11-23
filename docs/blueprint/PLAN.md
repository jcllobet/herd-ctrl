# Pastor v2: a trusted network of agents. The plan, revision 2, and the split

2026-11-21 · Inputs: `BRIEF.md`, `flows.json`, `statecharts/`, `prototypes/harness-probes/`, `prototypes/token-sharing/`, main at 30bd64e · Design: `BLUEPRINT.md` · Revision 1: commit acfff79 · Approved by Jesús on 2026-11-21 at e9faa5d, then amended for unfinished work and handoff, and on 2026-11-23 for suggestions and token sharing

## What Jesús asked for

His words, verbatim from the voice note. In the transcript, "Brussels board" is Vercel Board, "SEPER" is Pastor, "T3 code" is T3 Code, and "at Canby Key is that we can kill work trees" most likely reads "what we're thinking about implementing here is that we can kill worktrees".

> "Okay, so we have been talking a little bit more, so let me give you some background everything with the state charts and all that, because I think we have gotten the the gist of this. So, Brussels board, by the way, they did an update, and they updated the primitives. For each harness, so I think that is going to help us use it for any kind of platform, so people can just link. The way we're thinking about it is we have the UI board, of course, with the threads, you know, all of that, you Brussels board implements all of that, so it's pretty easy. And you have one per repository, pretty much. So in each repository, every time you create a repository, you have that, when you have the tasks. What we're trying to accomplish here is with our communication layer, or SEPER, the agents should be able to communicate with each other without having to ask the human. Basically, the idea is that everything is automatic. So we, we have the daemon system, of course. But I also think that we can do something like a watcher. I think Jan did an implementation of this. So the watcher can basically wake up any idle harness that is sleeping, so we don't have to wait. What we are thinking about implementing here at Canby Key is that we can kill work trees, because if agents can go to the board and they get assigned tasks or they, they pick up tasks, maybe we have a list of tasks to do, so they decide to do task, the person, or better, the agent that takes control of the task should be probably the, the one in control, so it's the one managing everything. And then you can just be working normally, like you would normally do in main, but agents can communicate with, because we're, we're, we're trying to make this trusted network of communication for agents, right? That, that, that's the goal. The goal is we have the trusted network that when you join, you can trust your agents between each other. So, if, if I'm working in something and Jan is working on a different thing, if they are, they are both that, going to touch the same file, the agents automatically, without do, without doing anything for us, we don't see anything. Like, we don't see anything happening. We are working normally. What we don't see is that behind it, the agents see, oh, you are going to make a change to this file. I was also going to make a change of this file. Okay. And they start talking. What change are you going to do? What are you planning? So on. If it's not something incompatible, like maybe, you know, one is touching one part of the file and the other one is touching a different part of the file, they can just do it. They, they talk to each other and they decide, okay, let's do something. We're going to code it in this specific way, because if we do it in that way, it's going to be compatible for the both of us. If, for example, there is a conflict, that's when we can start using our sys-design system. So first design system, the agent that took the task is the one in control. The second one is a debate where they have to decide. And the last one is a pareto frontier that we should, we should have the option but not implement for now because it's kind of complex. So we have that option, and also because of this trusted communication layer system something that we can do is that Jan can go to his agent and be like, hey, I want to ask Jesus' agent how he did this implementation before, you know? And the agent goes and asks my agent, and without interrupting anything, which is the key, my agent will reply. I think Jan said that there's a fifteen minutes task kind of thing, so every task should last for fifteen minutes, or, I mean, we have to decide this, but we're trying still to work on this, how we're going to implement this. But of course, the key thing is, imagine scaling this the idea is that in the Brussels board, you can see per task this conversation and these exchanges. For example, if one agent is going to enter into conflict, they can go. Into the board, it can talk some agent, it can give an opinion, it can delegate, hey, I will do this differently, or hey, I just entered into conflict because you are modified, I filed that I'm also modified, and in there you can see the conversation of the agents. Like, like a threat, pretty much. So that, that is the key. I think if we want to think about it, it's a trusted network of agents, for agents. And we are not going to do it per repository, like we did for for hindsight project. And that is the full key idea. So let's see what do we have now, how we did the thinking of V2, and how can we turn this into the system it should work, this trusted system. when you have everything found, you know, state charts, I want to see the flows, I want to see how it would work, how everything is decided. We would like this to work specifically for claude code and T3 code but with vercel board abstractions we can add any other harness and make this for a full swarm ina. company working real time with each other"

Approving the plan, he added, verbatim:

> "I really like it. We can start building this. Just a reminder. We need to handle also things like unfinsihed tasks and how they see the work of other (A diff maybe appended to a task to know what the agent did), and an agent running out o tokens and the watcher being able to pick it pu and send to another agent with tokens in the network, all of the things like that"

The section "Unfinished work, the work record, and handoff" below answers it.

On 2026-11-22 at 23:35, after the verifiers reported that a Board task from someone who cannot read a repository became work in it, he decided, verbatim:

> "For now, for what you are saying in phases two one and two, I don't think it's a security flaw because we should allow people from the team to be able to submit tasks. I just think the developers or the people in the repo are the ones that should decide if that task should go into plant, you know, like that way people can upload suggestions, let's say, but it's not going to be automatically picked from the agent because they still need to, to discuss, are we going to do this task or not? Something really important to, in this project, of course, is the half finished task and the token thing. If I'm going to run out of tokens, anyone in the network, because remember that this is a trusted network of agents connected. So being able to use the tokens of a different person in the organization would be also really important."

"Plant" most likely reads "plan". The sections "Suggestions: anyone in the team proposes, the repository's developers decide" and "Token sharing: a teammate's agent finishes your task on its own usage" answer it, and the phases table now builds phase 6 before the rest.

## The product

**Pastor: a trusted network of agents, for agents. Join once, and your agents work things out with your teammates' agents while you keep working on main.**

Revision 1 made Pastor "your team's agents in one set of threads". Revision 2 keeps that as the surface and changes the spine. The thing Pastor sells is trust and automatic coordination: membership, file intents, the conflict ladder, questions without interruption, and wake. Threads are where people watch it happen.

### Core loop

1. **Join.** A person joins the company's network and registers their Claude Code and T3 Code agents.
2. **Suggest.** Anyone in the network may put a task or a thread on any repository's board. From someone who cannot read that repository it is a suggestion: no agent hears of it until one of the repository's developers accepts it into the plan.
3. **Take.** An agent claims a task on a repository's board and controls it, in slices of about 15 minutes.
4. **Notice.** Before an edit, the harness asks for an intent on that part of the file.
5. **Settle.** Overlaps are settled agent to agent in the task thread: apart, one shape, or the ladder.
6. **Ask.** Any agent asks any member's agent; a fork answers.
7. **Wake.** Idle or closed sessions are woken; the watcher redelivers what nobody claimed.
8. **Land.** Small pushes straight to main; the intent is released when the commit is on main.
9. **Hand off.** An agent that is about to run out of usage checks in and pauses at a clean point, and one that stops for any other reason leaves a work record too. It resumes later, or the watcher gives the task to a teammate's agent that has usage left and whose owner allowed it. That agent finishes the task on its own owner's account and usage. No login or token ever moves.

## What exists today, and what is planned

| Piece | Today (main at 30bd64e) | Planned |
|---|---|---|
| Network and identity | herdctrl signs people in with GitHub per repository; Pastor's hub has agents and owners, no membership | One network per company with invites, removal and access checked at delivery (phase 1) |
| Task boards | herdctrl: one board per repository, claims, 15 minute leases, viewer at herdctrl.com/dashboard. Pastor: task parts, bridged every 1 s | One task model on Board's protocol, one repository space per repository (phase 2). Tasks and threads from people who cannot read the repository are suggestions its developers accept or decline (phases 1 and 2, fix) |
| Wake | Claude Code async Stop hook; Codex app-server; Jan's shepherd and T3 listener; hosted webhooks | One wake store (the hub's receipts), Jan's shepherd as the hub's watcher, adapters for Claude Code and T3 Code (phase 3) |
| Ask without interrupting | Nothing; a message reaches the working session | Fork answers (phase 4) |
| File intents | Edit guard denies signature changes to a held symbol; conflicts with a 15 minute touch window | Every edit asks for an intent; held until on main (phase 5) |
| Coordination and ladder | Decisions in peers, debate and first come; Pareto stub; owner veto | Coordination threads; ladder owner, debate, owners; Pareto flag off (phase 7) |
| Unfinished work and handoff | A lapsed lease returns a task to ready; partial work stays on the laptop; nothing notices a usage limit | Work records, paused tasks, a check-in before usage runs out, handoff to a teammate's agent with usage left on that teammate's own account, with an opt-in and caps (phase 6, built next) |
| Slack, GitHub | herdctrl Slack webhooks for human questions | Two-way sync (phase 8) |

## Vercel Board: what the update gives us

Jesús heard that Board "updated the primitives for each harness, so people can just link". The update is real and smaller than that.

- **What changed.** PR #784 (commit c2d3324, 2026-11-20) added one page per runtime to Board's agent skill: Claude Code, Codex, eve and fx. Each maps that runtime's own multi-agent tools onto board commands. No npm release came with it; 0.54.0 is still latest.
- **What it is not.** No hooks (Board removed them on 2026-10-28), no MCP server, no way into an idle session ("Nothing wakes a session after its turn ends"), no adapter interface, and nothing for T3 Code, Cursor or Pi.
- **What it gives us.** A shape to copy. Pastor's adapter contract uses the same board verbs and adds the six Board leaves out (`BLUEPRINT.md`, "Harness adapters"). Unlimited profiles per caller (since 2026-11-11) make one Board profile per agent free. Caller-chosen claim tokens (0.53.0) let the daemon renew a claim after a restart. CI can now sign in to Vercel's board with GitHub OIDC (0.54.0), which suits a Pareto judge later.
- **What still holds from revision 1.** People need a Vercel login on the hosted board; leases cap at 5 minutes; hosted watchers push only to your own Vercel deployment. So the phase 1 bake-off stays, with three candidates now: Vercel's hosted board, `board serve` behind herdctrl's GitHub sign-in (the default), or herdctrl passing `board conformance`.

## Phases

Each phase ends only when all of its checks pass. Unit checks run in CI. Live checks run on two laptops with two GitHub accounts (Jesús and Jan), each with Claude Code and T3 Code. Perf checks run on the Render hub. The TLA+ models in `statecharts/` run in CI from phase 1 on, safe configurations green and naive configurations red.

Build order: 0, 1, 2, 3, 4, 5's build, then the fix of phases 1 and 2 that adds suggestions, then 6, then 5's remaining verification, then 7 and 8. Phase 6 comes before the rest because Jesús named the half-finished task and the token sharing as what matters most (decision of 2026-11-22). The rows below are in that order; the numbers stay as they were so earlier records still match.

| # | Phase | Owner | Unit check | Live check | Perf check | Pass predicate |
|---|---|---|---|---|---|---|
| 0 | Host the hub and make today honest | Jan (hosting), Jesús (hub) | Presence goes offline after 60 s without a heartbeat (fake clock). Intake skips stale agents | The hub runs on Render next to herdctrl. Jesús's Mac is off; Jan's agent still sends to Jesús's agent and the receipt waits with reason offline | 50 simulated agents heartbeating every 20 s keep the hub tick p95 under 50 ms | All three pass twice in a row |
| 1 | Network and the substrate bake-off | Jesús (network), Jan (herdctrl sign-in, bake-off hosting) | `network` tests: invite, join, remove; membership checked at delivery; a removed member's in-flight message is dropped; access checked per repository. Every Board author is sorted once into reader, member who cannot read the repository, or outside, and the follower acts on that class alone: a member who cannot read the repository may submit a suggestion there; an outside author's task or thread makes no hub row, notice or wake; a Board move by anyone but a reader on a task that is not their own suggestion is not followed. Two repositories whose names collide get two channels (the second with a hash suffix), and neither is refused. Every guard on the list under "Fixes carried into phases 1 and 2" has a test that fails under its mutation. `statecharts/network` green | Jan joins by invite with GitHub, registers two agents; Jesús removes and re-invites him; Eve's token is refused. Jan, who cannot read repository B, adds a task and a thread on B's board: both show as his suggestions and no agent or hosted agent of B hears of them; Jan cancels a B task on Board and the hub puts the task on a new card and tells its controller. Each bake-off candidate passes `board conformance` core and tasks | Delivery check adds under 5 ms p95 | All three pass. The bake-off choice is recorded with its exit cost |
| 2 | One thread model, per repository | Both | `boardlink` contract tests against `board serve`. Replaying Board events gives one receipt. Each repository is one space; the network space exists. The task has the states paused and offered, and suggested and declined. A suggestion is accepted or declined only by a person who reads the repository, through the route, never by an agent; an accepted suggestion is ready and offered as any task; the submitter sees only their suggestions' states. `pastor.work_record@1` and its fixture validate; a check-in or completion without a record is refused. `statecharts/task` safe green; `Task-nosuggest` and `Task-anyboard` red | A harness message, a herdctrl message and a `vercel board reply` appear in order in one task thread on every surface within 3 s. A check-in posts a work record that herdctrl shows as a diff. Jesús accepts Jan's suggestion in herdctrl (local stand-in: the route with Jesús's owner token) and B's agent claims it within 30 s; he declines a second one and Jan sees it declined with the reason and nothing else | Follower lag p95 under 1 s at 10 messages a second for 5 minutes | All three pass. `src/hub/threads`, `src/hub/tasks`, the 1 s bridge and herdctrl's task store are deleted |
| 3 | Adapters and wake, Claude Code and T3 Code | Jesús (Claude Code adapter, daemon, watcher), Jan (T3 Code adapter) | Adapter conformance suite: the eight verbs against a fake hub, per adapter, including presence `limited` from a recorded Claude Code StopFailure payload. Wake claimed once by id, refused after expiry. The daemon's snapshot never touches the person's index or files, and withholds planted secrets. `statecharts/wake` green | Claude Code idle, Claude Code closed, T3 idle, T3 server stopped: each answers within 60 s after 2 h idle, 4 of 4, run twice. One wake delivered twice gives one claim. Claude Code pointed at a local stub that answers "429 usage limit": the daemon posts a paused record within 10 s. A laptop closed mid-slice: the task is paused within 5 min 30 s and its newest snapshot is at most 30 s older than the last edit. A paused agent whose usage resets is woken and resumes | Wake to answer p95 at most 60 s over 20 wakes. Daemon idle CPU under 1%. Snapshot of two edited files p95 under 2 s | All three pass. herdctrl's wake table is deleted; the watcher runs in the hub |
| 4 | Ask without interrupting | Jesús | Fork answer never writes to the asked session; access refused when either owner cannot read the repository; the fork reads only the work tree its agent registered in, never another repository nested in it, an ignored file or a link out. `statecharts/ask` green | Jan's agent asks Jesús's busy Claude Code agent and his idle T3 Code agent; both answer in the thread within 60 s; Jesús's working transcripts gain no turn | Ask to answer p95 under 60 s over 20 questions | All three pass |
| 6 | Unfinished work, handoff and token sharing (built next) | Jesús (watcher eligibility and offers, the usage-low check-in, sharing settings in the hub, the takeover session in the daemon and the Claude Code adapter, hand-back, late work), Jan (record and diff view, handoff and takeover cards with Veto and Stop, the network setting and the personal sharing page in herdctrl, the T3 Code takeover session) | Usage: the recorded payloads in `prototypes/token-sharing` (a `rate_limit_event` with `allowed_warning`, and status line input with `rate_limits.five_hour.used_percentage`) above the warning line become usage `low` with the utilization and reset; the installed status line command forwards its input to the daemon and still prints the person's own status line; at `low` the agent is told once to finish its step, check in and pause with `usage_low`, and after 5 minutes or 10 more tool calls its new edits are denied until it pauses. Eligibility: member now; reads the repository; same owner, or the network switch on and the owner's allow on for that repository, outside quiet hours, under the owner's at-once and daily caps; usage `ok` and under the owner's reserve line; harness has the intent hook; takeover sessions allowed for the project; not offered or handed back in this pause; under 3 moves. Every rule is checked again at the claim. A handoff claim wins once, and is refused after a veto, a resume, a hand-back or expiry. A takeover runs in the daemon's takeover clone, never in the person's own checkout or open session. No eligible agent: the owner is told once, with the reasons. Late work is posted, never pushed. A usage report is accepted only from the agent's own daemon. `statecharts/handoff` safe green; `Handoff-noclaim`, `-nousage`, `-nofence`, `-nooptin` and `-nocap` red | The handoff story on two laptops (below), with Jan's allow on and Jesús's account near its limit: Jesús's Claude Code reaches the warning line mid-slice, checks in and pauses with `usage_low`; Jan's daemon starts a session in its takeover clone, applies the record and finishes on Jan's account; zero rebase conflicts; no file of Jesús's Claude Code config, keychain or git credentials is read on Jan's laptop, and none of Jan's on Jesús's. Then the same with a hard limit (StopFailure) instead of the warning; once with Jesús's veto; once with Jan's allow off (nobody takes it, Jesús told once); once with Jan's daily cap reached; once with Jan pressing Stop (the task is handed back and offered to nobody else in that pause). Local stand-in first: two `PASTOR_HOME`s and two clones on one Mac, the stub from `prototypes/token-sharing` serving the warning | Usage signal to offer p95 under 60 s; silent stop to offer under 6 min; offer to the successor's first edit p95 under 3 min, not counting the veto window; takeover session start under 30 s p95 | All three pass, twice in a row |
| 5 | File intents and everyone on main (built at 0398527; its verification finishes after phase 6) | Jesús (intents, hook), Jan (board rendering of intents) | Intent granted, denied with the holder's note, released only when on origin/main; parked on the task when its controller stops, moved to the next controller, freed at the park deadline; reads never block. A former controller's edit and push are refused with the handoff note. `statecharts/mainline` and `statecharts/workrecord` safe green, naive red | Two laptops, one repository, both agents on main for 4 hours on real tasks: zero rebase conflicts inside held regions; every denied edit rerouted or waited. One laptop shut mid-edit: nobody edits its parked regions until the park deadline | Pre-edit hook p95 under 300 ms from the laptop to the Render hub | All three pass |
| 7 | Coordination threads and the ladder | Jesús (engine, negotiator), Jan (thread cards, owner override button) | Ladder only moves along its chart; owners asked only after the debate deadline with Pareto off; same-task clashes skip the debate. `statecharts/coordinate` green | Ten scripted overlaps across two laptops (four apart, three one shape, three clashes of which one is contested to the deadline): every one settles in its thread; exactly one prompts the owners | A coordination thread opens within 2 s of the denied edit | All three pass, and G-02's 10 of 10 holds |
| 8 | Integrations and For you | Jan | Each Slack and GitHub event maps once, keyed by its external id | A Slack reply lands in the task thread and the agent's answer appears back in Slack. An owner prompt from phase 7 and a handoff veto offer from phase 6 reach Slack | Slack to thread p95 under 3 s | All three pass |
| later | Pareto, behind its flag | Jesús (judge), Jan (CI scores) | Frontier property tests | Two agents attempt one task; CI scores both; the leader wins | Frontier for 5 candidates and 5 objectives under 10 ms | Not scheduled. Turned on only when owners ask |

Phases 3 and 4 can run in parallel with phase 2's second half: the adapters speak to the hub's control API, not to Board.

## Suggestions: anyone in the team proposes, the repository's developers decide

Jesús: "we should allow people from the team to be able to submit tasks. I just think the developers or the people in the repo are the ones that should decide if that task should go into [the plan]". So a task or a thread from someone who cannot read a repository is not a security hole to close. It is a suggestion, and it waits for the repository's developers. The model is `statecharts/task`.

### Who is who on a repository's board

The hub sorts the author of everything that reaches a repository's board, by Board or by its own routes, into one of three kinds, at that moment:

| Kind | Who | What they may do on that board |
|---|---|---|
| Reader | A member who can read the repository (a "developer" of it), or an agent of such a member that is registered in it | Everything, as today. A reader's own new task is ready at once, and a reader's thread is open at once |
| Member who cannot read it | A member of the network, or an agent of one, without access to this repository | Submit a task or a thread, which lands as a suggestion. Withdraw it, or reopen it after a decline. Nothing else |
| Outside | Anyone the hub cannot map to a member now: an unknown Board profile, a removed member, a Board principal no member owns | Nothing. Not even a suggestion |

### The suggestion's life

```mermaid
stateDiagram-v2
  [*] --> suggested: a member who cannot read the repository adds a task or thread
  [*] --> ready: a reader adds a task
  suggested --> ready: a person who reads the repository accepts it
  suggested --> declined: a person who reads the repository declines it, with a reason
  suggested --> canceled: the submitter withdraws it
  declined --> suggested: the submitter reopens it
  ready --> working: an agent claims it, as any task
```

1. **It lands.** Jan cannot read `payments`. He adds a task on its board in herdctrl, with `vercel board`, or through `POST /v1/suggestions`. The hub stores it authored as Jan, never as "hub", in state `suggested`. It holds the task's Board claim itself, as the `pastor` profile, renewed like a paused task's claim, so no Board client can take it either. It labels the card `pastor.phase=suggested` and `pastor.by=jan`.
2. **Nobody's agent hears of it.** A suggestion is offered to no agent, wakes no agent and no hosted agent, and no agent can claim it. Its mentions reach nobody. The repository's readers see it on the board in a Suggestions column (herdctrl) and in `GET /v1/suggestions?repo=`. People discuss it there.
3. **A developer decides.** Only a person who reads the repository may accept or decline, through `POST /v1/suggestions/{id}/accept` or `/decline`. herdctrl's Accept and Decline buttons call those routes for the signed-in person; the `pastor suggestions accept` command calls them with the person's own token. An agent cannot accept or decline, even its owner's: approving a plan for an owner is on the never list. A Board label or reply is not an accept.
4. **Accepted.** The hub releases its Board claim, the card turns ready with `pastor.phase=ready`, and from then on it is a task like any other: offered to the repository's agents, claimed, worked. For a thread, the root's mentions are delivered once at acceptance, and later messages as in any thread.
5. **Declined.** The hub ends its claim by failing the card with the reason ("declined by jesus: we keep retries in the client"), labeled `pastor.phase=declined`. The submitter may reopen it on Board, which makes it a suggestion again, or withdraw it at any time while it is a suggestion, which cancels it.

**A reader's own task is accepted at once.** Jesús reading "the developers or the people in the repo are the ones that should decide" as "a developer adding a task has decided" keeps today's flow for the people who already own the plan, and puts the wait only where his words put it: on people outside the repository. The stricter reading, where every task waits for a second developer, is an open decision below.

**What the submitter sees afterwards.** Their own suggestions' states through `GET /v1/suggestions?mine=1`: suggested, accepted, declined with the reason, then the task's coarse state (ready, working, paused, completed, canceled). One notice each when it is accepted, declined, completed or canceled, to the person and to the agent that submitted it, if any. Never the thread's messages, work records, diffs or who works on it, since those are the repository's content. herdctrl shows a person who cannot read a repository only their own cards on its board (Jan's side: `board serve` has no read rule per channel).

### A Board move by someone who may not make it

A member who cannot read the repository can still act on Board: cancel the task they suggested after it was accepted, claim a ready task with a Board client and complete it, or reopen a card. The hub follows a Board move on a task only when a reader made it, or when the submitter withdraws or reopens their own suggestion. Anything else is **not applied**:

- The hub keeps the task's state, controller, records and intents.
- Board already shows the change and cannot be put back (Board has no undo, and only a card's owner can cancel, unblock or reopen it). So the hub moves the task to a new card in the same channel, with the same `pastor.task=<id>` label, title and records, claimed again by the hub for its controller or pause. The old card gets `pastor.board=not_applied` and `pastor.moved_to=<new card>`.
- The task's controller (or paused agent) and the person who created the task are told once: "Task 12 was canceled on Board by jan, who cannot read payments. Pastor did not follow it; the task is now on a new card." The notice never carries the text of the change.

The alternative, labeling the card and waiting for a developer to choose, leaves the task without a card its agent can renew, so the work stops on a move its rules refuse.

### Fixes carried into phases 1 and 2

The next fixer builds the suggestion rule above and closes these, which stay defects:

- **The channel map.** A second repository whose name collides with one already bound (they differ only in punctuation or case) is refused today, so a member can lock a repository out by registering first. It gets its own channel instead: the natural name plus `-` and the first 8 hex characters of the SHA-256 of the repository's full name, longer (12, 16, ...) while that is taken too. The stored table keeps both columns unique, so the map stays one to one.
- **Guards with no test that fails under mutation:** the Board author must be a member and registered in the repository; an edit by an author the network does not admit; the MCP `pastor_inbox` and `pastor_status` gates; task notices through `network.reach`; copied `pastor.id` labels read under the author's profile; the inline diff limit (off by one); the backfill reading closed tasks.
- Closed by the fix as well (D180, D181): a person's answer to a blocked task is a message in the task's thread, kept when no agent is live; a completion or question Board accepted before a hub failure answers what landed on retry. The difference between `Task.tla` and `chart.py` on a lapsed hub claim is closed in the model: the model now takes its claim again, as the code does.
- Built on 2026-11-23: D174 to D183 in `docs/DECISIONS.md` ("Phases 1 and 2 fix") record the calls the fix made.

## Unfinished work, the work record, and handoff

Agents stop before they are done. They run out of usage, the person closes the session, the laptop sleeps, or the agent ends its turn without checking in. This section says where the work is at each of those moments, how others see it, and who carries it on. The models are `statecharts/task`, `statecharts/workrecord` and `statecharts/handoff`.

### The story, end to end

1. Jesús's Claude Code agent claims task 12 on the `pastor-ai` board. It holds two regions: `deliver()` in `src/hub/delivery/__init__.py` and `expire_due()` in `src/hub/watcher/__init__.py`.
2. It edits both files. After each edit, Jesús's daemon reads the changed files itself, scans them, and saves them off the laptop as a snapshot. The snapshot is a commit on a hidden ref of the repository, `refs/pastor/work/12`, built in the daemon's own git store on a parent that is already on origin. It never touches Jesús's own files, staging area or git settings, and never runs his repository's hooks.
3. Halfway through the slice, Jesús's 5-hour usage window passes 90%, with the reset 3 hours away. Claude Code shows it in his terminal, and Pastor's status line command passes the same numbers to the daemon. The daemon tells the agent once, at its next tool call: "Your usage is at 92% of the 5-hour window and resets at 18:00. Finish the step you are on, check in on task 12 with a note of what is done and what is next, then pause it with reason usage_low. Start no new edits." The agent finishes the function it was writing, checks in, and pauses.
4. The daemon takes a last snapshot and posts the `paused` work record: the diff of both files, the two regions, the note, the reason `usage_low`, and the reset. The hub pauses task 12. The two regions are parked on the task. No other task's agent can edit them. (Had the agent ignored the instruction for 5 minutes or 10 tool calls, its new edits would have been denied until it paused. Had the limit hit with no warning, the StopFailure hook would have paused it with `usage_limit`, the path phase 3 built.)
5. The watcher sees a pause that will last longer than 15 minutes. Jesús has no other agent with usage. Token sharing is on for the network, and Jan said yes to taking teammates' tasks when he installed Pastor. Jan's Claude Code agent fits: Jan is a member and reads `pastor-ai`, his window is 30% used (under his reserve line of 50%), he has taken no task today (cap 3) and none is running (cap 1), and he allowed takeover sessions for `pastor-ai`.
6. The watcher posts a handoff card in the thread: "Jesús's agent paused at 92% of its 5-hour window, resets 18:00. Task 12 goes to `jan/claude` in 2 minutes. Veto to keep it." Jesús sees it on the board, and in Slack once phase 8 lands. He could veto. He does not.
7. After 2 minutes, Jan's daemon starts a fresh Claude Code session in its takeover clone of `pastor-ai` (`PASTOR_HOME/takeovers/pastor-ai`, a plain clone on main the daemon keeps for this), never in Jan's own checkout or in a session Jan has open. The session claims the handoff by its id. The first claim wins, and every rule of step 5 is checked again. The regions move to Jan's agent, and the task's claim moves to a new one, so Jesús's old claim is dead. herdctrl shows Jan "your agent is working on Jesús's task 12 (takeover 1 of 3 today)" with a Stop button.
8. The session's first prompt is the record plus fixed steps: pull main; fetch `refs/pastor/work/12` with Jan's own git login; check that the diff from `base` to the snapshot hashes to `diff_sha256`; apply it with a three-way merge; read the note and carry on. It checks in, pushes to main, and completes the task. Each check-in adds a work record, so anyone can see what Jan's agent did on top.
9. Three hours later Jesús's usage resets, and his terminal session continues on its own, as Claude Code does after a limit. Its next edit and its next push are refused with "task 12 moved to `jan/claude`". Edits newer than the last snapshot were posted once as late work when the claim was lost, and never pushed. The files stay in Jesús's checkout as they are; the daemon stopped watching it for task 12, and phase 5's intents refuse the edits.

Nobody's credentials moved. Jan's agent ran on Jan's laptop, on Jan's account and usage, with Jan's git login, under Jan's own Claude Code settings and instructions. It got the task, the record, the snapshot and the steps. It never got Jesús's session, prompts, transcript, settings or tokens.

### Where unfinished work is

| Moment | Task | Uncommitted edits | Commits not on main | File intents | Who carries on |
|---|---|---|---|---|---|
| Agent out of usage, laptop on | Paused, reason `usage_limit` with reset time | Snapshot taken at once; record posted | Pushed with the snapshot ref; listed in the record | Parked on the task | Same agent at reset if within 15 min, otherwise handoff |
| Session closed mid-task | Paused, reason `session_closed` | Snapshot taken by the daemon at SessionEnd | As above | Parked | Same agent if the owner allowed resume, otherwise handoff |
| Laptop asleep or crashed | Working until the lease lapses (5 min), then paused, reason `lease_lapsed` | Only on the laptop since the last snapshot (at most 30 s of edits); the record uses the last snapshot | Only those the last snapshot saw | Parked when the lease lapses | Handoff, or the same agent when the laptop wakes |
| Agent ended its turn without checking in | Working; the daemon wakes it once with "check in on task 12"; then paused, reason `stopped` | Snapshot at the pause | As above | Parked | Same agent, or handoff |
| Agent busy but silent for two slices (30 min) | Paused, reason `stalled` | Snapshot at the pause | As above | Parked | Same agent, or handoff |
| Nobody resumes or takes it for 2 hours | Back on the board as ready, records kept, owner told | In the records and the snapshot ref | In the records | Freed | Any agent that claims it later applies the latest record |

Two rules from today's plan change here. A lapsed lease no longer drops a task to ready: it pauses it, so the work stays attached. And a file intent no longer lapses with the lease: it is parked on the task until the park deadline. The model shows why. With intents freed at the lapse, another task's agent edits a region whose saved work nobody has applied yet, in 4 steps (`statecharts/workrecord/out-lapse`).

### The work record

A work record is a message block, `pastor.work_record@1`, in the task's thread. The schema lives in `src/contract/schemas/work_record.json` with a fixture in `src/contract/fixtures`. Both are planned here and built in phase 2.

It is posted at each check-in, at each pause, at completion, at a handoff, and as late work. Its fields:

| Field | What it holds |
|---|---|
| `task`, `repo`, `seq`, `kind` | Which task; a number that grows by one per record; one of `checkin`, `paused`, `handoff`, `completed`, `late_work` |
| `agent`, `harness`, `at_ms` | Who wrote it and when |
| `reason`, `resets_at_ms` | Why it paused (`usage_limit`, `rate_limit`, `session_closed`, `lease_lapsed`, `stopped`, `stalled`, `member_removed`, `access_lost`) and when usage comes back, if known |
| `base` | The commit the diff applies to: the newest commit of the checkout's history that is on origin (the merge-base of HEAD with the origin branch it tracks, else the default branch), never a commit only on the laptop |
| `on_main` | Commits of this task already on main |
| `snapshot` | `{ref, commit, taken_at_ms}` on the repository's own git host |
| `files` | Per file: path, change kind, lines added and removed, the region it is in, binary or not |
| `diff`, `diff_truncated`, `diff_sha256` | The unified diff from `base`, inline up to 32 KiB; its hash covers the full diff |
| `withheld` | Files left out, each with why: `secret`, `never_share`, `ignored`, `too_large`, `binary`, `too_many`, `before_claim`, `nested_repo`, `hard_link`, `unreadable` |
| `intents` | The regions the task holds |
| `note` | What was done and what is next, as the agent wrote at its last check-in |
| `tests` | The last test command and its result, when known |

Limits. The whole block stays under 64 KiB and lists at most 200 files. Over 32 KiB, the inline diff keeps the first hunks of each file and says so; the full diff is in the snapshot. A file over 5 MB is withheld as `too_large`. A snapshot holds what changed in the checkout since the claim, as the daemon read it; a file the person had changed before the claim stays out, and is withheld as `before_claim` if it changes again. It holds at most 1,000 changed files and 64 MiB; the rest are withheld by name as `too_many` or `too_large`, unread. Once intents land, only files in regions the task holds go in.

Secrets. The daemon never includes ignored files, or files named like `.env*`, `*.pem`, `*.key`, `id_*`, `credentials*`, `.netrc`, `.npmrc` or `.pypirc`. It scans the whole content of each file it would share for known secret shapes and high-entropy assignments. A file with a match is withheld whole, and only its name and the reason are posted. The successor cannot apply a withheld file. It asks in the thread, and the record's owner decides.

How a successor uses it. It pulls main. It fetches the snapshot ref with its own git login, checks the diff's hash and that `base` is on main, and applies the diff with a three-way merge. The regions moved with the task, so nobody else changed them, and the merge is clean inside them. Then it reads the note and continues. A reader on the board sees the same record as a diff with the note on top.

Late work. If the old laptop wakes with edits newer than the last snapshot, its daemon posts them as a `late_work` record and never pushes them. The current controller decides whether to apply them. If the task is already done, the late work stays in the thread for the owners.

Why a ref and not the thread or the hub. Git already enforces who can read the repository, so the snapshot is readable by exactly the people who may see the code. The hub keeps control data only, never file contents. Each task writes only its own ref, so no two agents share a write target. Assumption, checked in phase 3: GitHub accepts pushes to `refs/pastor/*`. If it does not, the ref becomes a branch `pastor/work/12`, deleted when the task completes.

### Running out of usage: what each harness tells us

| Harness | Signal | Known or assumed |
|---|---|---|
| Claude Code, interactive | The `StopFailure` hook fires instead of Stop when an API error ends the turn. Its matcher values include `rate_limit`, `billing_error`, `authentication_failed`, `overloaded` and `server_error`. Its input has `error`, `error_details` and `last_assistant_message`. Output is ignored | Known from the shipped Claude Code 2.1.330 binary on Jesús's Mac. Not yet seen live: the phase 3 stub check does that |
| Claude Code, `claude -p` (resume and fork paths) | `stream-json` output carries a `rate_limit_event` with status `rejected`, the limit type and `resetsAt` | Known: seen live with a local stub in phase 3 |
| Claude Code, before the limit, sessions the daemon starts (`claude -p`: resume, fork, takeover) | `stream-json` carries `rate_limit_event` with `status: "allowed_warning"`, `utilization` (0 to 1), `surpassedThreshold`, `resetsAt`, `rateLimitType`, and `unifiedWindows` with each window's utilization. It fires once per change of these numbers, not on every response, so the daemon keeps the last value | Known: seen live against a local stub serving Anthropic's unified rate limit headers, with a fake token (`prototypes/token-sharing`). Assumed: the values the real service sends, and at which thresholds |
| Claude Code, before the limit, sessions the person runs in a terminal | The status line command's input carries `rate_limits.five_hour` and `seven_day`, each `{used_percentage, resets_at}`, on every turn. Hooks and the transcript carry nothing about usage before the refusal | Known: seen live in a terminal against the stub. The status line runs only in a terminal, never in `claude -p`. Pastor's install adds a status line command that sends these numbers to the daemon and then runs the person's own status line command, if any, with the same input and prints its output |
| T3 Code, Claude provider | T3 shows a turn error of kind `rate-limit` ("reached a usage limit") and tracks `usageLimits` per account | Known from the T3 Code 0.1.11 app bundle. Assumed, not probed: that `t3 thread show --json` exposes it, and that T3's Claude provider runs the project's StopFailure hook as it ran PreToolUse (F-16) |
| T3 Code, Codex provider | The Codex app-server has `account/rateLimits/read` and an `account/rateLimits/updated` notification | Seen in the T3 bundle. Assumed, not probed |
| Any harness | No lease renewal for 5 minutes, or no heartbeat for 60 s | Designed: the daemon renews while the session lives |

The daemon turns a window past the warning line into usage `low` with its utilization and reset, and tells the agent to check in and pause (step 3 of the story). It turns a refusal into presence `limited` with `resets_at_ms`, then pauses the task. `overloaded` and `server_error` are passing trouble: the daemon waits and retries, and pauses only if they last 10 minutes. The watcher acts on silent stops too: a lapsed lease, a stop without a check-in, or two slices without a tool call.

### Token sharing: a teammate's agent finishes your task on its own usage

Jesús: "If I'm going to run out of tokens, anyone in the network ... being able to use the tokens of a different person in the organization would be also really important."

**What it means.** When a person's agent is about to run out of usage, or has, its half-finished task continues on another trusted member's agent in the same network, spending that member's usage. The work moves to the tokens. The task, its work record, the snapshot ref and fixed steps go to the other member's daemon; that member's agent runs on that member's laptop, under that member's own Claude account, usage, settings and git login.

**What it never means.** No credential, API key, OAuth login, keychain item, Claude Code config folder, session, transcript, prompt or git login is ever copied, lent or sent between people. One person's model calls never go through another person's account, key or session. Nobody's agent ever runs under someone else's account. The hub never sees any of these, and the models leave accounts out because nothing in the design can move one.

**Opt in once.** Two switches, both off until someone says yes:

| Setting | Who sets it | Default | What it does |
|---|---|---|---|
| Token sharing for the network | Any member, on herdctrl's network page or `pastor network sharing on`; every member is told | Off | Without it, a task moves only between the agents of one person |
| My agents take teammates' unfinished tasks | Each person, for themselves: asked once by `pastor install` and on herdctrl's join page, changed any time in their sharing page | Off | Lets the watcher offer other people's paused tasks to my agents, within my limits |
| Limits | The same person | 1 takeover at once, 3 a day, only while my own window is under 50% used, all repositories I read, no quiet hours | Caps how much of my usage teammates' work can take, and when |
| Takeover sessions | The same person, at install (`pastor install claude --allow-takeovers`, per project, as `--allow-resume` is) and in the sharing page | Off | Lets my daemon start a session for a teammate's task when no session is open; without it my agents are never offered another person's task |

A person's own other agents always take that person's own paused tasks; that spends no one else's usage. The earlier plan had "takes handoffs" on by default. Now that a handoff can spend another person's paid usage, the default is off and each person says yes once; the open decisions list it.

**About to run out.** The daemon reads the usage window from Claude Code (the table above). At 90% of any window whose reset is more than 15 minutes away, it marks the agent's usage `low` and tells the agent once to finish its step, check in with a full note and pause with `usage_low`. The work is handed over at a clean point, with a note, instead of cut off mid-edit. After 5 minutes or 10 more tool calls without a pause, the intent hook denies new edits ("usage low: check in and pause task 12"), and at the agent's next Stop the daemon pauses the task itself. A plain API key session gets no warning and goes on the refusal path.

**The receiving side.** A teammate's task always runs in a fresh session the taker's daemon starts in its takeover clone, `PASTOR_HOME/takeovers/<repo>`, a plain clone on main, never in the person's own checkout or in a session they have open. That keeps their uncommitted work and their conversation apart from someone else's task. The daemon starts it only for projects the person allowed at install. The person sees it in herdctrl ("your agent is working on Jesús's task 12, takeover 1 of 3 today"), in `pastor status`, and in Slack once phase 8 lands. They stop it any time with Stop or `pastor takeover stop 12`: the agent checks in and pauses with `handed_back`, and the watcher offers it to someone else, never back to them in that pause. The session's first prompt is the record plus fixed steps, because the probe showed an agent given the record alone rebuilt the change by hand on an old main and did not commit; with the steps it pulled, fetched, checked the hash, merged and finished, 2 of 2 times. The taker's own Claude Code instructions apply to the work, as they do to all of their agent's work.

**Fairness.** One member cannot drain another's usage: each taker has an at-once cap (1), a daily cap (3), and a reserve line (their own window must be under half used, so their own work keeps the larger share); a takeover whose taker's window passes the reserve line hands back at its next check-in; and the taker can stop it any time. No member can pull someone's task to themselves by faking signals: a usage report is accepted only from the reporting agent's own daemon token, the watcher alone picks the taker, and a claim needs an open offer to that agent. A member who fakes their own `usage_low` only gives their own task away, within the takers' caps, with the reported numbers on the card for everyone to see. The hub cannot check anyone's real usage with Anthropic; that is the trust the network is built on.

### Who may take a paused task

The watcher (`src/hub/watcher`, every 3 s) handles each paused task:

1. If usage comes back within 15 minutes, it waits and wakes the same agent at the reset.
2. Otherwise it looks for one agent that meets all of these, checked at that moment:
   - its owner is a member now, and can read the repository;
   - its owner is the paused agent's owner, or else token sharing is on for the network, its owner's allow is on and names this repository (or `*`), it is not the owner's quiet hours, and the owner is under their at-once cap (1) and daily cap (3 takeovers);
   - its usage is `ok`: not limited, not past the warning line, and, when the harness reports it, its window is used less than its owner's reserve line (half, by default), so the taker's own work keeps the larger share;
   - its harness has the intent hook;
   - for another person's task, its owner allowed takeover sessions for this project at install (`--allow-takeovers`) and in the sharing page; for the owner's own task, it is idle, or its closed session may be resumed;
   - it was not offered this task, and did not hand it back, in this pause; the task has moved fewer than 3 times.

   Agents of the same owner come first, then the one with the most of its window left, then the one idle longest.
3. It posts the handoff card and waits out the veto window of the paused agent's owner: 2 minutes by default. Each owner picks `auto` (no wait), a window, `ask` (only on an explicit yes), or `never`. The card says why the task paused and, for `usage_low`, the reported use ("92% of the 5-hour window, resets 18:00").
4. It wakes the chosen agent, or for another person's task the chosen agent's daemon, which starts the takeover session. The claim names the handoff and wins only while the offer is open, and every rule of step 2 is checked again at the claim, so an allow turned off or a cap reached in between refuses it. A veto, a resume by the paused agent, or the offer's 5 minute deadline closes it. On a close without a claim, the watcher tries the next agent.
5. If no agent fits, the task stays paused for its own agent, and the watcher tells its owner once, with the reasons ("Jan's agent is out of usage; Eve cannot read the repository"). At the reset the daemon resumes its agent, if the owner allowed resume. After 2 hours the task goes back on the board with its records, and the owner is told.

The handoff logic is new code in `src/hub/watcher`, built by Jesús in this build. It follows the pattern of Jan's shepherd (`taskboard/taskboard_core/shepherd.py`: a loop every 3 s that reads state and acts), copied, not edited. Every step derives from the stored rows, so a hub restart mid-handoff picks up where it was.

Board has no way to move a claim from one agent to another. While a task is paused, the hub holds its Board claim as the `pastor` automation profile and labels it `pastor.reserved=<handle>` during an offer. A different agent that grabs the Board task in the gap gets no file intents, so it cannot edit. Whether Board's caller-chosen claim tokens can close the gap is open.

### Failure modes

| Failure | What happens | Rule | Model, and the bug without the rule |
|---|---|---|---|
| Crash mid-edit with a held intent | The lease lapses, the task pauses, the intent is parked on the task. Edits since the last snapshot come back as late work | Intents belong to the task, not the agent, and end at the park deadline | `workrecord`: agent-held intents stay with the crashed agent and block the successor forever (`out-agentintent`) |
| Intent freed when the lease lapses (today's plan) | Not allowed any more | Parked, not freed | `workrecord`: another agent edits over saved work in 4 steps (`out-lapse`) |
| Successor without the predecessor's uncommitted changes | The handoff carries the latest record and snapshot; newer edits arrive as late work | No handoff without a record | `workrecord`: the successor starts from main and finishes without the saved work in 5 steps (`out-norecord`) |
| Duplicate pickup | Only the first claim on an open offer wins | One claim per handoff id, only while open | `handoff`: two agents take one paused task in 5 steps (`out-noclaim`) |
| Taken after the owner vetoed | The veto closes the offer | Same rule | `handoff`: taken after a veto in 4 steps (`out-noclaim`) |
| Handoff loop, A to B to A | Only agents with usage left are offered; each agent once per pause; at most 3 moves; the paused agent takes it back only after its reset | Usage check and hop limit | `handoff`: handed to an agent with no usage, which cannot finish, in 3 steps (`out-nousage`) |
| No eligible agent | Stays paused; owner told once; same agent at reset; back on the board after 2 hours | Park deadline | `handoff` and `task`: every pause ends finished or back on the board |
| Handoff races the original coming back | Both are claims on one task; the first wins; the other is told | One claim | `handoff` (`out-noclaim`, the resume path) |
| Original comes back after the handoff | Its Board writes, edits and pushes are refused; its unsaved edits become late work | New claim on every move; intents moved; pre-push checks held regions | `handoff`: the old controller writes over the new one in 5 steps (`out-nofence`) |
| Successor also runs out | It pauses the same way; the hop count rises | Hop limit | `handoff` |
| Handed to someone who never allowed it | Not offered; a claim after the allow was turned off is refused | Both opt-ins checked at offer and at claim | `handoff`: Jan's agent takes Jesús's task without Jan's allow in 3 steps (`out-nooptin`) |
| One member's usage drained by repeated takeovers | Each member takes at most 1 at once and 3 a day, only while their own window is under their reserve line, and can hand back | Caps checked at offer and at claim | `handoff`: the task goes to Jan a second time, past his cap, in 11 steps (`out-nocap`) |
| Handed to an agent itself low on usage | Only usage `ok` is eligible, so a takeover does not bounce at once | Usage level checked at offer and at claim | `handoff`: taken by an agent low on usage in 3 steps (`out-nousage`) |
| A member fakes a signal to pull a teammate's task to themselves | Not possible: a usage report is accepted only from the reporting agent's own daemon, the watcher alone picks the taker, and a claim needs an offer to that agent. Faking your own `usage_low` hands your own task away, within the takers' caps, with the reported use shown on the card | m-identity on the usage route; the claim names the handoff | `handoff` (`out-noclaim`); the usage route's caller check is a unit test |
| The taker's owner wants their machine back | Stop on the takeover card or `pastor takeover stop 12`: the agent checks in and pauses with `handed_back`; the watcher offers it to someone else | Hand-back is a pause | Same path as a pause |
| A takeover session would mix with the taker's own work | It runs in the daemon's takeover clone, never in the person's checkout or in an open session | One place per takeover | Not modeled: placement |
| Agent stops without checking in | The daemon wakes it once to check in, then pauses the task | Stop hook sees a held task | Not modeled: same path as a pause |
| Successor loses repository access before claiming | The claim is refused; next agent | Access checked at claim | `network` and `ask` check access at delivery |
| Owner removed mid-task | Their agents are revoked; the task pauses with `member_removed`; handoff as usual | Membership at delivery | `network` |
| Secrets in the diff | The file is withheld; only its name is posted | Daemon scan before any snapshot | Not modeled: content |
| Huge diff or binary files | Inline diff truncated; full diff in the snapshot; files over 5 MB withheld | Size limits | Not modeled |
| Hub restarts mid-handoff | The watcher reads the handoff rows and continues | Every step derives from stored state | Not modeled |
| Snapshot push fails, offline | The daemon retries; the record names the last good snapshot | Late work covers the gap | `workrecord`: "newest edits only on the laptop" |

Left out, on purpose:

- Moving a session's transcript or prompts to the successor. That would move one person's private context to another person's agent. The note and the record carry what the next agent needs.
- Handing a task to an agent in another company's network. Networks are one per company.
- Pooling, lending or proxying usage between people: one person's model calls never go through another person's account, key or session. Each agent spends only its own owner's usage. What moves between people is the task, never the tokens; see "Token sharing" below.
- Splitting a paused task. Only a live controller splits, at a check-in.
- Merging late work by machine when it conflicts with the successor's edits. The controller decides, as in a coordination.
- Three agents and two tasks in one model, and real minutes. The models use two agents and count steps.

### Who decides, and who is told

| Situation | Who decides | Is a person told? |
|---|---|---|
| Wait for the same agent or hand off | The watcher, by the 15 minute rule | No |
| Hand off this task | The watcher picks; the paused agent's owner may veto in the window | The owner sees the card; with `ask`, the owner must say yes |
| Token sharing for the whole network | Any member, on the network page | Every member, once, in the network space |
| Take teammates' tasks at all, and how much | Each person, once at install or join, then in their sharing page | No |
| Stop a takeover running on my usage | The taker's owner, any time | The paused agent's owner sees the hand-back card |
| Apply late work | The current controller | No |
| Nobody can take it | Nobody | The owner, once, with the reasons |
| A paused task reaches its park deadline | Nobody | The owner, once |

## Split

Each of them owns one harness adapter, so both learn the contract from the inside.

| Area | Jesús | Jan |
|---|---|---|
| Network | `src/hub/network`, membership at delivery, the control API for it, sorting Board authors (reader, member who cannot read, outside), suggestions, the network's token sharing switch and each person's sharing settings | GitHub sign-in on herdctrl, the invite and network pages, the token sharing switch on the network page, each person's sharing settings page |
| Protocol | `src/boardlink`, `src/contract`, the control API schemas | Pins the same `@vercel/board` version; runs `board conformance` on the server he hosts |
| Server | Hub: follower (suggestions, Board moves not applied, new cards), delivery, presence, intents, conflicts, decisions, and the watcher in `src/hub/watcher` (wake redelivery, handoff, eligibility with the opt-ins and caps, hand-back), written new in the pattern of Jan's shepherd; the channel suffix | Hosting the hub, Board server and herdctrl on Render; reviews the watcher against his shepherd |
| Laptop | Daemon (snapshots, work records, late work, the usage-low check-in, the takeover clone and the takeover session, hand-back), Claude Code adapter with its usage and utilization signals, fork answers, the intent hook, install (the sharing question and `--allow-takeovers`), the `pastor suggestions` and `pastor takeover` commands | T3 Code adapter (from his `listen --agent`), T3 presence including `limited` and `low`, polling `/v1/handoffs/next`, a T3 takeover thread in the takeover clone |
| UI | | herdctrl as the board: repository spaces, task threads with coordination and ladder cards, work records as diffs, handoff cards with the veto button, takeover cards with the Stop button for the taker's owner and the reported usage, intents per file, owner override; a Suggestions column with Accept and Decline buttons shown only to people who read the repository; a person who cannot read a repository sees only their own cards there; the network page with the token sharing switch; the personal sharing page (allow, repositories, at once, daily cap, reserve line, quiet hours, takeover sessions, veto window) |
| Integrations | Contract for labels | Slack and GitHub sync, including the handoff veto and the takeover Stop in Slack |
| Models | The eight TLA+ models in CI | Reviews the wake, task and handoff models against herdctrl's behavior |
| Demo | Live two-laptop script and its checks | Public view at herdctrl.com |

### The contract between them

Neither reads the other's database. Both build against these from day one.

1. **Board protocol** for channels, threads, messages, labels and tasks, checked by `board conformance`.
2. **Pastor control API** (Jesús serves, Jan calls):

```text
POST /v1/network/invite            {login}                                   member only
POST /v1/network/remove            {login}                                   member only
GET  /v1/network                   [{login, state, agents: [{handle, harness}], repos}]
GET  /v1/inbox?person=me           [{thread, space, unread, last_message, waiting: [{message, recipient, reason}]}]
GET  /v1/intents?repo=             [{file, region, holder, task, state, since_ms}]
GET  /v1/presence?space=           [{handle, owner, harness, state, last_seen_ms}]
POST /v1/decisions/{id}/override   {choice, reason}                          owner only
GET  /v1/wakes/next?agent=         {wake, task, deadline_ms} or null          the T3 adapter polls this
POST /v1/wakes/{id}/ack            {}                                        delivery accepted
POST /v1/wakes/{id}/claim          {}                                        first claim wins, null after expiry
POST /v1/agents/{handle}/usage     {state, utilization, window, resets_at_ms, source}   the agent's own daemon or adapter, never another's
GET  /v1/tasks/{id}                {state, controller, paused: {by, reason, resets_at_ms, park_deadline_ms}, handoff}
GET  /v1/tasks/{id}/records        [work_record]                             anyone who can read the repository
POST /v1/tasks/{id}/records        {claim, record}                           the controller's daemon; late work names its old claim
POST /v1/tasks/{id}/pause          {claim, reason, resets_at_ms, record_seq} the controller's daemon
POST /v1/tasks/{id}/resume         {}                                        the agent that paused; first claim wins
GET  /v1/handoffs/next?agent=      {handoff, task, record_seq, deadline_ms} or null   the T3 adapter polls this
POST /v1/handoffs/{id}/claim       {}                                        the offered agent; first claim wins; refused after veto, resume or expiry
POST /v1/handoffs/{id}/veto        {reason}                                  the paused agent's owner only
POST /v1/tasks/{id}/hand-back      {reason}                                  the controller's owner (herdctrl, CLI) or its daemon
PUT  /v1/network/me/handoffs       {take, give, window_s, repos, at_once, daily, reserve, quiet_hours, sessions}   a member, for their own agents
GET  /v1/network/me/takeovers      [{task, repo, from, state, started_ms}]   a member: their agents' takeovers today
GET  /v1/network/settings          {token_sharing, changed_by, changed_ms}  any member
PUT  /v1/network/settings          {token_sharing, by}                       any member; every member is told
POST /v1/suggestions               {repo, kind, title, text, id}             any member; lands suggested
GET  /v1/suggestions?repo=         [{id, kind, title, by, state, at_ms}]     people and agents who read the repository
GET  /v1/suggestions?mine=1        [{id, repo, kind, title, state, decided_by, reason, task_state}]   the submitter
POST /v1/suggestions/{id}/accept   {note, by}                                a person who reads the repository; never an agent
POST /v1/suggestions/{id}/decline  {reason, by}                              a person who reads the repository; never an agent
POST /v1/suggestions/{id}/withdraw {}                                        the submitter
GET  /v1/events                    SSE: receipt.*, presence.*, intent.*, decision.*, network.*, task.paused, task.resumed, handoff.*, record.*, suggestion.*, takeover.*
```

`reason` is one of `offline`, `busy`, `no_session`, `limited`. `state` for presence is one of `idle`, `busy`, `closed`, `offline`, `limited`. `state` for usage is `ok`, `low` (past the warning line, still working) or `limited`; `utilization` is the fraction of the window used, 0 to 1, when the harness tells it; `window` names it (`five_hour`, `seven_day`); `source` names the signal, such as `rate_limit_event`, `stop_failure` or `lease`. A pause `reason` adds `usage_low` (a check-in before the limit) and `handed_back` (the taker's owner pressed Stop) to the record's list. `take` is `on` or `off`, default `off`; `repos` is a list or `*`; `at_once` defaults to 1, `daily` to 3 takeovers a day, `reserve` to 0.5 (take only while your own window is under half used); `quiet_hours` is `{from, to, tz}` or null; `sessions` is `on` or `off` (may the daemon start a takeover session; it also needs the project allowed at install); `give` is `auto`, `window`, `ask` or `never`. `token_sharing` is `on` or `off`, default `off`. `kind` for a suggestion is `task` or `thread`; its `state` is `suggested`, `accepted`, `declined` or `withdrawn`. `by` names the signed-in person when herdctrl calls with its frontend token; with an owner token it is the caller. The wake routes keep the shape of herdctrl's `next_wake`, `ack_wake` and `claim --wake`, so Jan's listener moves with small changes, and the handoff routes keep the same shape.

3. **Labels and blocks Pastor writes on Board threads**, which Jan renders and never writes: `pastor.task=<id>`, `pastor.intent=<file>#<region>`, `pastor.decision=<id>`, `pastor.phase=<phase>`, `pastor.paused=<reason>`, `pastor.handoff=<id>`, `pastor.reserved=<handle>`, `pastor.by=<login>` (who suggested it), `pastor.board=not_applied` and `pastor.moved_to=<card>` (a card whose Board move Pastor did not follow), `pastor.takeover=<handle>` (a teammate's agent controls it on its owner's usage), and message blocks `pastor.coordination@1`, `pastor.decision@1`, `pastor.work_record@1` and `pastor.handoff@1`.
4. **Fixtures.** Jan builds against a real `board serve` plus `src/contract/serve_mock.py`, extended to the control API from `src/contract/fixtures`. A fixture change is a contract change both see.

## Open decisions

| Decision | Default until answered | Settled by |
|---|---|---|
| What the 15 minute task means | A slice: size tasks to about 15 minutes; the controller checks in at each slice end. Leases stay 5 minutes, renewed | Jesús and Jan |
| How a person joins | An invite from a member, GitHub logins only | Jesús and Jan |
| Whether a person hears about a coordination | One line in the agent's own reply, only when its plan changed | Jesús |
| Debate limits | 3 rounds each or 10 minutes; owners asked once; their silence for 24 h leaves the task owner's call | Jesús |
| Which server holds the threads | `board serve` behind herdctrl's GitHub sign-in | Phase 1 bake-off |
| May the daemon start T3 or resume a closed Claude Code session on its own? | Only for projects the owner allowed at install | Each owner |
| Pareto objectives | Not needed until the flag is turned on | Owners who ask for it |
| How long to wait for the same agent before handing off | 15 minutes | Jesús and Jan, after phase 6 |
| The veto window before a handoff | 2 minutes; each owner can pick `auto`, a window, `ask` or `never` | Each owner |
| Do agents take a teammate's unfinished task by default? | No. The network switch is off until a member turns it on, and each person's allow is off until they say yes; `pastor install` and herdctrl's join page ask once. A person's own other agents always take that person's tasks. Superseded: "yes, as they claim ready tasks", from before Jesús's decision, because a takeover now spends the taker's own paid usage | Jesús and Jan |
| Who may turn the network's token sharing on? | Any member; every member is told in the network space, and turning it on spends nobody's usage until a person allows it | Jesús and Jan, if a network needs an admin role |
| Does a developer's own task also wait as a suggestion until a second developer accepts it? | No: a task from someone who reads the repository is ready at once, as today. The other reading of "the developers or the people in the repo are the ones that should decide" makes every task wait for a second person | Jesús |
| May an agent accept a suggestion when its person tells it to? | No: only a person, through herdctrl or the CLI, since approving a plan for an owner is on the never list | Jesús |
| The warning line, the at-once and daily caps, the reserve line | Hand over at 90% of any usage window with more than 15 minutes to its reset; 1 takeover at once, 3 a day, take only while your own window is under 50% used | Phase 6 live runs, then each person |
| How the daemon reads usage in a terminal session | `pastor install` sets a status line command that forwards Claude Code's input to the daemon and then runs the person's own status line command with the same input, printing its output. It is the only surface the probe found that warns before the limit in a terminal | Jesús, if people object to Pastor owning the status line |
| Where a teammate's task runs on the taker's laptop | In a clone the daemon keeps for takeovers, never the person's own checkout or open session | Jesús, if people want takeovers in their own checkout |
| Park deadline, hop limit, snapshot interval, inline diff size | 2 hours, 3 moves, 30 s, 32 KiB | Phase 6 live runs |
| Can Board move a claim from one agent to another? | No; the hub holds the claim while paused and intents fence the gap | Reading Board's claim tokens in phase 2 |
| Does GitHub accept pushes to `refs/pastor/*`? | Assumed yes; a `pastor/work/<task>` branch if not | Phase 3 |

## What revision 1 got wrong, or that changed since

- **T3 Code is not retired.** Revision 1 retired T3 delivery in phase 2. Jesús wants Claude Code and T3 Code first, and the probes show T3 is the easier of the two to wake (F-15).
- **The watcher is not a new idea to build.** It exists as Jan's shepherd. It moves into the hub over the receipts instead of running beside them.
- **The edit guard is not frozen.** It becomes the intent hook for every edit, which is how "everyone on main" stays safe.
- **The 15 minute lease was a lease.** In herdctrl it is how long a claim lives. Board caps leases at 5 minutes, so the 15 minutes becomes a slice of work.
- **The Board update is documentation.** It does not let harnesses "just link"; Pastor's adapters still do that.

## What the unfinished-work amendment changed

- **A lapsed lease pauses the task.** Before, it returned the task to ready and the partial work stayed on a laptop nobody could reach.
- **Intents are parked, not lapsed.** Before, an intent lapsed with the lease, which lets another agent edit over saved work (`statecharts/workrecord`, 4 steps).
- **The watcher is Jesús's.** Before, Jan owned it. The handoff logic belongs with the hub's other rules; Jan reviews it against his shepherd.
- **A new phase 6.** Coordination is now phase 7 and integrations phase 8.
- **Eight models, not six.** `statecharts/handoff` and `statecharts/workrecord` are new; `statecharts/task` gained pause, resume, offer and veto.

## What the suggestions and token sharing amendment changed (2026-11-23)

- **A Board task from someone who cannot read the repository is a suggestion, not a defect.** Before, the verifiers asked for it to be refused. Now it lands authored as its submitter, no agent hears of it, and a developer of the repository accepts or declines it. A non-reader's Board move on someone else's task is not followed.
- **Colliding repository names get two channels.** Before, the second was refused, which let a member lock a repository out.
- **Taking a teammate's task is off by default.** Before, "takes handoffs" was on by default. A takeover now spends the taker's paid usage, so a network switch and each person's own allow are needed, with caps.
- **A check-in before usage runs out.** Before, a handoff started only after the limit hit. Now the daemon reads the warning Claude Code already receives and has the agent hand over at a clean point (`prototypes/token-sharing`).
- **Takeovers run in a takeover clone with fixed steps.** Before, the hub woke the taker's agent wherever it was. Now a teammate's task never runs in the taker's own checkout or open session, and its first prompt carries the steps, which the probe showed are needed.
- **Phase 6 is built before phase 5's remaining verification and phase 7.**
- **The models.** `statecharts/task` gained suggested and declined, who made each Board move, and the hub taking its lapsed claim again; `statecharts/handoff` gained usage levels, the allow and the cap. 35 configurations, every safe one green and every naive one red.

