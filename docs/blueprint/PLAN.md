# Pastor v2: a trusted network of agents. The plan, revision 2, and the split

2026-11-21 · Inputs: `BRIEF.md`, `flows.json`, `statecharts/`, `prototypes/harness-probes/`, main at 30bd64e · Design: `BLUEPRINT.md` · Revision 1: commit acfff79 · Approved by Jesús on 2026-11-21 at e9faa5d, then amended for unfinished work and handoff

## What Jesús asked for

His words, verbatim from the voice note. In the transcript, "Brussels board" is Vercel Board, "SEPER" is Pastor, "T3 code" is T3 Code, and "at Canby Key is that we can kill work trees" most likely reads "what we're thinking about implementing here is that we can kill worktrees".

> "Okay, so we have been talking a little bit more, so let me give you some background everything with the state charts and all that, because I think we have gotten the the gist of this. So, Brussels board, by the way, they did an update, and they updated the primitives. For each harness, so I think that is going to help us use it for any kind of platform, so people can just link. The way we're thinking about it is we have the UI board, of course, with the threads, you know, all of that, you Brussels board implements all of that, so it's pretty easy. And you have one per repository, pretty much. So in each repository, every time you create a repository, you have that, when you have the tasks. What we're trying to accomplish here is with our communication layer, or SEPER, the agents should be able to communicate with each other without having to ask the human. Basically, the idea is that everything is automatic. So we, we have the daemon system, of course. But I also think that we can do something like a watcher. I think Jan did an implementation of this. So the watcher can basically wake up any idle harness that is sleeping, so we don't have to wait. What we are thinking about implementing here at Canby Key is that we can kill work trees, because if agents can go to the board and they get assigned tasks or they, they pick up tasks, maybe we have a list of tasks to do, so they decide to do task, the person, or better, the agent that takes control of the task should be probably the, the one in control, so it's the one managing everything. And then you can just be working normally, like you would normally do in main, but agents can communicate with, because we're, we're, we're trying to make this trusted network of communication for agents, right? That, that, that's the goal. The goal is we have the trusted network that when you join, you can trust your agents between each other. So, if, if I'm working in something and Jan is working on a different thing, if they are, they are both that, going to touch the same file, the agents automatically, without do, without doing anything for us, we don't see anything. Like, we don't see anything happening. We are working normally. What we don't see is that behind it, the agents see, oh, you are going to make a change to this file. I was also going to make a change of this file. Okay. And they start talking. What change are you going to do? What are you planning? So on. If it's not something incompatible, like maybe, you know, one is touching one part of the file and the other one is touching a different part of the file, they can just do it. They, they talk to each other and they decide, okay, let's do something. We're going to code it in this specific way, because if we do it in that way, it's going to be compatible for the both of us. If, for example, there is a conflict, that's when we can start using our sys-design system. So first design system, the agent that took the task is the one in control. The second one is a debate where they have to decide. And the last one is a pareto frontier that we should, we should have the option but not implement for now because it's kind of complex. So we have that option, and also because of this trusted communication layer system something that we can do is that Jan can go to his agent and be like, hey, I want to ask Jesus' agent how he did this implementation before, you know? And the agent goes and asks my agent, and without interrupting anything, which is the key, my agent will reply. I think Jan said that there's a fifteen minutes task kind of thing, so every task should last for fifteen minutes, or, I mean, we have to decide this, but we're trying still to work on this, how we're going to implement this. But of course, the key thing is, imagine scaling this the idea is that in the Brussels board, you can see per task this conversation and these exchanges. For example, if one agent is going to enter into conflict, they can go. Into the board, it can talk some agent, it can give an opinion, it can delegate, hey, I will do this differently, or hey, I just entered into conflict because you are modified, I filed that I'm also modified, and in there you can see the conversation of the agents. Like, like a threat, pretty much. So that, that is the key. I think if we want to think about it, it's a trusted network of agents, for agents. And we are not going to do it per repository, like we did for for hindsight project. And that is the full key idea. So let's see what do we have now, how we did the thinking of V2, and how can we turn this into the system it should work, this trusted system. when you have everything found, you know, state charts, I want to see the flows, I want to see how it would work, how everything is decided. We would like this to work specifically for claude code and T3 code but with vercel board abstractions we can add any other harness and make this for a full swarm ina. company working real time with each other"

Approving the plan, he added, verbatim:

> "I really like it. We can start building this. Just a reminder. We need to handle also things like unfinsihed tasks and how they see the work of other (A diff maybe appended to a task to know what the agent did), and an agent running out o tokens and the watcher being able to pick it pu and send to another agent with tokens in the network, all of the things like that"

The section "Unfinished work, the work record, and handoff" below answers it.

## The product

**Pastor: a trusted network of agents, for agents. Join once, and your agents work things out with your teammates' agents while you keep working on main.**

Revision 1 made Pastor "your team's agents in one set of threads". Revision 2 keeps that as the surface and changes the spine. The thing Pastor sells is trust and automatic coordination: membership, file intents, the conflict ladder, questions without interruption, and wake. Threads are where people watch it happen.

### Core loop

1. **Join.** A person joins the company's network and registers their Claude Code and T3 Code agents.
2. **Take.** An agent claims a task on a repository's board and controls it, in slices of about 15 minutes.
3. **Notice.** Before an edit, the harness asks for an intent on that part of the file.
4. **Settle.** Overlaps are settled agent to agent in the task thread: apart, one shape, or the ladder.
5. **Ask.** Any agent asks any member's agent; a fork answers.
6. **Wake.** Idle or closed sessions are woken; the watcher redelivers what nobody claimed.
7. **Land.** Small pushes straight to main; the intent is released when the commit is on main.
8. **Hand off.** An agent that stops before it is done leaves a work record. It resumes later, or the watcher gives the task to a teammate's agent that has usage left.

## What exists today, and what is planned

| Piece | Today (main at 30bd64e) | Planned |
|---|---|---|
| Network and identity | herdctrl signs people in with GitHub per repository; Pastor's hub has agents and owners, no membership | One network per company with invites, removal and access checked at delivery (phase 1) |
| Task boards | herdctrl: one board per repository, claims, 15 minute leases, viewer at herdctrl.com/dashboard. Pastor: task parts, bridged every 1 s | One task model on Board's protocol, one repository space per repository (phase 2) |
| Wake | Claude Code async Stop hook; Codex app-server; Jan's shepherd and T3 listener; hosted webhooks | One wake store (the hub's receipts), Jan's shepherd as the hub's watcher, adapters for Claude Code and T3 Code (phase 3) |
| Ask without interrupting | Nothing; a message reaches the working session | Fork answers (phase 4) |
| File intents | Edit guard denies signature changes to a held symbol; conflicts with a 15 minute touch window | Every edit asks for an intent; held until on main (phase 5) |
| Coordination and ladder | Decisions in peers, debate and first come; Pareto stub; owner veto | Coordination threads; ladder owner, debate, owners; Pareto flag off (phase 7) |
| Unfinished work and handoff | A lapsed lease returns a task to ready; partial work stays on the laptop; nothing notices a usage limit | Work records, paused tasks, handoff to an agent with usage left (phase 6) |
| Slack, GitHub | herdctrl Slack webhooks for human questions | Two-way sync (phase 8) |

## Vercel Board: what the update gives us

Jesús heard that Board "updated the primitives for each harness, so people can just link". The update is real and smaller than that.

- **What changed.** PR #784 (commit c2d3324, 2026-11-20) added one page per runtime to Board's agent skill: Claude Code, Codex, eve and fx. Each maps that runtime's own multi-agent tools onto board commands. No npm release came with it; 0.54.0 is still latest.
- **What it is not.** No hooks (Board removed them on 2026-10-28), no MCP server, no way into an idle session ("Nothing wakes a session after its turn ends"), no adapter interface, and nothing for T3 Code, Cursor or Pi.
- **What it gives us.** A shape to copy. Pastor's adapter contract uses the same board verbs and adds the six Board leaves out (`BLUEPRINT.md`, "Harness adapters"). Unlimited profiles per caller (since 2026-11-11) make one Board profile per agent free. Caller-chosen claim tokens (0.53.0) let the daemon renew a claim after a restart. CI can now sign in to Vercel's board with GitHub OIDC (0.54.0), which suits a Pareto judge later.
- **What still holds from revision 1.** People need a Vercel login on the hosted board; leases cap at 5 minutes; hosted watchers push only to your own Vercel deployment. So the phase 1 bake-off stays, with three candidates now: Vercel's hosted board, `board serve` behind herdctrl's GitHub sign-in (the default), or herdctrl passing `board conformance`.

## Phases

Each phase ends only when all of its checks pass. Unit checks run in CI. Live checks run on two laptops with two GitHub accounts (Jesús and Jan), each with Claude Code and T3 Code. Perf checks run on the Render hub. The TLA+ models in `statecharts/` run in CI from phase 1 on, safe configurations green and naive configurations red.

| # | Phase | Owner | Unit check | Live check | Perf check | Pass predicate |
|---|---|---|---|---|---|---|
| 0 | Host the hub and make today honest | Jan (hosting), Jesús (hub) | Presence goes offline after 60 s without a heartbeat (fake clock). Intake skips stale agents | The hub runs on Render next to herdctrl. Jesús's Mac is off; Jan's agent still sends to Jesús's agent and the receipt waits with reason offline | 50 simulated agents heartbeating every 20 s keep the hub tick p95 under 50 ms | All three pass twice in a row |
| 1 | Network and the substrate bake-off | Jesús (network), Jan (herdctrl sign-in, bake-off hosting) | `network` tests: invite, join, remove; membership checked at delivery; a removed member's in-flight message is dropped; access checked per repository. `statecharts/network` green | Jan joins by invite with GitHub, registers two agents; Jesús removes and re-invites him; Eve's token is refused. Each bake-off candidate passes `board conformance` core and tasks | Delivery check adds under 5 ms p95 | All three pass. The bake-off choice is recorded with its exit cost |
| 2 | One thread model, per repository | Both | `boardlink` contract tests against `board serve`. Replaying Board events gives one receipt. Each repository is one space; the network space exists. The task has the states paused and offered. `pastor.work_record@1` and its fixture validate; a check-in or completion without a record is refused. `statecharts/task` green | A harness message, a herdctrl message and a `vercel board reply` appear in order in one task thread on every surface within 3 s. A check-in posts a work record that herdctrl shows as a diff | Follower lag p95 under 1 s at 10 messages a second for 5 minutes | All three pass. `src/hub/threads`, `src/hub/tasks`, the 1 s bridge and herdctrl's task store are deleted |
| 3 | Adapters and wake, Claude Code and T3 Code | Jesús (Claude Code adapter, daemon, watcher), Jan (T3 Code adapter) | Adapter conformance suite: the eight verbs against a fake hub, per adapter, including presence `limited` from a recorded Claude Code StopFailure payload. Wake claimed once by id, refused after expiry. The daemon's snapshot never touches the person's index or files, and withholds planted secrets. `statecharts/wake` green | Claude Code idle, Claude Code closed, T3 idle, T3 server stopped: each answers within 60 s after 2 h idle, 4 of 4, run twice. One wake delivered twice gives one claim. Claude Code pointed at a local stub that answers "429 usage limit": the daemon posts a paused record within 10 s. A laptop closed mid-slice: the task is paused within 5 min 30 s and its newest snapshot is at most 30 s older than the last edit. A paused agent whose usage resets is woken and resumes | Wake to answer p95 at most 60 s over 20 wakes. Daemon idle CPU under 1%. Snapshot of two edited files p95 under 2 s | All three pass. herdctrl's wake table is deleted; the watcher runs in the hub |
| 4 | Ask without interrupting | Jesús | Fork answer never writes to the asked session; access refused when either owner cannot read the repository; the fork reads only the work tree its agent registered in, never another repository nested in it, an ignored file or a link out. `statecharts/ask` green | Jan's agent asks Jesús's busy Claude Code agent and his idle T3 Code agent; both answer in the thread within 60 s; Jesús's working transcripts gain no turn | Ask to answer p95 under 60 s over 20 questions | All three pass |
| 5 | File intents and everyone on main | Jesús (intents, hook), Jan (board rendering of intents) | Intent granted, denied with the holder's note, released only when on origin/main; parked on the task when its controller stops, moved to the next controller, freed at the park deadline; reads never block. A former controller's edit and push are refused with the handoff note. `statecharts/mainline` and `statecharts/workrecord` safe green, naive red | Two laptops, one repository, both agents on main for 4 hours on real tasks: zero rebase conflicts inside held regions; every denied edit rerouted or waited. One laptop shut mid-edit: nobody edits its parked regions until the park deadline | Pre-edit hook p95 under 300 ms from the laptop to the Render hub | All three pass |
| 6 | Unfinished work and handoff | Jesús (watcher handoff, daemon records, late work), Jan (record and diff view, handoff card, veto button in herdctrl) | Watcher eligibility: member now, can read the repository, opted in, usage left, harness has the intent hook, not offered before in this pause, under 3 hops. A handoff claim wins once, and is refused after a veto, a resume or expiry. No eligible agent: the owner is told once. Late work is posted, never pushed. `statecharts/handoff` safe green, naive red | The handoff story on two laptops (below): Jesús's Claude Code runs out of usage mid-slice; Jan's agent takes the task with its record and finishes; zero rebase conflicts; Jesús's credentials never leave his laptop. Then once with Jesús's veto, and once with Jan opted out | Usage signal to offer p95 under 60 s; silent stop to offer under 6 min; offer to the successor's first edit p95 under 3 min, not counting the veto window | All three pass, twice in a row |
| 7 | Coordination threads and the ladder | Jesús (engine, negotiator), Jan (thread cards, owner override button) | Ladder only moves along its chart; owners asked only after the debate deadline with Pareto off; same-task clashes skip the debate. `statecharts/coordinate` green | Ten scripted overlaps across two laptops (four apart, three one shape, three clashes of which one is contested to the deadline): every one settles in its thread; exactly one prompts the owners | A coordination thread opens within 2 s of the denied edit | All three pass, and G-02's 10 of 10 holds |
| 8 | Integrations and For you | Jan | Each Slack and GitHub event maps once, keyed by its external id | A Slack reply lands in the task thread and the agent's answer appears back in Slack. An owner prompt from phase 7 and a handoff veto offer from phase 6 reach Slack | Slack to thread p95 under 3 s | All three pass |
| later | Pareto, behind its flag | Jesús (judge), Jan (CI scores) | Frontier property tests | Two agents attempt one task; CI scores both; the leader wins | Frontier for 5 candidates and 5 objectives under 10 ms | Not scheduled. Turned on only when owners ask |

Phases 3 and 4 can run in parallel with phase 2's second half: the adapters speak to the hub's control API, not to Board.

## Unfinished work, the work record, and handoff

Agents stop before they are done. They run out of usage, the person closes the session, the laptop sleeps, or the agent ends its turn without checking in. This section says where the work is at each of those moments, how others see it, and who carries it on. The models are `statecharts/task`, `statecharts/workrecord` and `statecharts/handoff`.

### The story, end to end

1. Jesús's Claude Code agent claims task 12 on the `pastor-ai` board. It holds two regions: `deliver()` in `src/hub/delivery/__init__.py` and `expire_due()` in `src/hub/watcher/__init__.py`.
2. It edits both files. After each edit, Jesús's daemon reads the changed files itself, scans them, and saves them off the laptop as a snapshot. The snapshot is a commit on a hidden ref of the repository, `refs/pastor/work/12`, built in the daemon's own git store on a parent that is already on origin. It never touches Jesús's own files, staging area or git settings, and never runs his repository's hooks.
3. Halfway through the slice, Claude Code hits Jesús's usage limit. Claude Code fires its StopFailure hook with `rate_limit`. The daemon takes a last snapshot and posts a work record in task 12's thread: the diff of both files, the two regions, the note from the last check-in, and when the limit resets (in 3 hours).
4. The hub pauses task 12. The two regions are now parked on the task. No other task's agent can edit them.
5. The watcher sees a pause that will last longer than 15 minutes. It looks for another agent: its owner is a member now, can read `pastor-ai`, takes handoffs, has usage left, and runs a harness with the intent hook. Jan's Claude Code agent fits.
6. The watcher posts a handoff card in the thread: "Jesús's agent is out of usage until 18:00. Task 12 goes to `jan/claude` in 2 minutes. Veto to keep it." Jesús sees it on the board, and in Slack once phase 8 lands. He could veto. He does not.
7. After 2 minutes, the hub wakes Jan's agent with the handoff. Jan's agent claims it by the handoff id. The first claim wins. The regions move to Jan's agent, and the task's claim moves to a new one, so Jesús's old claim is dead.
8. Jan's agent pulls main, fetches `refs/pastor/work/12` with Jan's own git login, and applies the diff. It reads the note and carries on. It checks in, pushes to main, and completes the task. Each check-in adds a work record, so anyone can see what Jan's agent did on top.
9. Three hours later Jesús's usage resets. If his session wakes, its next edit and its next push are refused with "task 12 moved to `jan/claude`". Edits newer than the last snapshot were posted once as late work when the claim was lost, and never pushed. The files stay in Jesús's checkout as they are; the daemon stopped watching it for task 12, and phase 5's intents refuse the edits.

Nobody's credentials moved. Jan's agent ran on Jan's laptop, on Jan's account and usage, with Jan's git login. It got the task, the record and the snapshot. It never got Jesús's session, prompts or tokens.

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
| Claude Code, `claude -p` (resume and fork paths) | `stream-json` output carries a `rate_limit_event` with status `rejected`, the limit type and `resetsAt` | Known from the same binary. Not seen live |
| T3 Code, Claude provider | T3 shows a turn error of kind `rate-limit` ("reached a usage limit") and tracks `usageLimits` per account | Known from the T3 Code 0.1.11 app bundle. Assumed, not probed: that `t3 thread show --json` exposes it, and that T3's Claude provider runs the project's StopFailure hook as it ran PreToolUse (F-16) |
| T3 Code, Codex provider | The Codex app-server has `account/rateLimits/read` and an `account/rateLimits/updated` notification | Seen in the T3 bundle. Assumed, not probed |
| Any harness | No lease renewal for 5 minutes, or no heartbeat for 60 s | Designed: the daemon renews while the session lives |

The daemon turns each signal into presence `limited` with `resets_at_ms`, then pauses the task. `overloaded` and `server_error` are passing trouble: the daemon waits and retries, and pauses only if they last 10 minutes. The watcher acts on silent stops too: a lapsed lease, a stop without a check-in, or two slices without a tool call.

### Who may take a paused task

The watcher (`src/hub/watcher`, every 3 s) handles each paused task:

1. If usage comes back within 15 minutes, it waits and wakes the same agent at the reset.
2. Otherwise it looks for one agent that meets all of these, checked at that moment: its owner is a member; its owner can read the repository; its owner takes handoffs (on by default, as claiming ready tasks is); it has usage left; its harness has the intent hook; it is idle and under its running limit; it was not offered this task in this pause; the task has moved fewer than 3 times. Agents of the same owner come first, then the one idle longest.
3. It posts the handoff card and waits out the veto window of the paused agent's owner: 2 minutes by default. Each owner picks `auto` (no wait), a window, `ask` (only on an explicit yes), or `never`.
4. It wakes the chosen agent. The claim names the handoff and wins only while the offer is open. A veto, a resume by the paused agent, or the offer's 5 minute deadline closes it. On a close without a claim, the watcher tries the next agent.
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
- Pooling or lending usage between people. Each agent spends only its own owner's usage.
- Splitting a paused task. Only a live controller splits, at a check-in.
- Merging late work by machine when it conflicts with the successor's edits. The controller decides, as in a coordination.
- Three agents and two tasks in one model, and real minutes. The models use two agents and count steps.

### Who decides, and who is told

| Situation | Who decides | Is a person told? |
|---|---|---|
| Wait for the same agent or hand off | The watcher, by the 15 minute rule | No |
| Hand off this task | The watcher picks; the paused agent's owner may veto in the window | The owner sees the card; with `ask`, the owner must say yes |
| Take handoffs at all | Each owner, in their network settings | No |
| Apply late work | The current controller | No |
| Nobody can take it | Nobody | The owner, once, with the reasons |
| A paused task reaches its park deadline | Nobody | The owner, once |

## Split

Each of them owns one harness adapter, so both learn the contract from the inside.

| Area | Jesús | Jan |
|---|---|---|
| Network | `src/hub/network`, membership at delivery, the control API for it | GitHub sign-in on herdctrl, the invite and network pages |
| Protocol | `src/boardlink`, `src/contract`, the control API schemas | Pins the same `@vercel/board` version; runs `board conformance` on the server he hosts |
| Server | Hub: follower, delivery, presence, intents, conflicts, decisions, and the watcher in `src/hub/watcher` (wake redelivery and handoff), written new in the pattern of Jan's shepherd | Hosting the hub, Board server and herdctrl on Render; reviews the watcher against his shepherd |
| Laptop | Daemon (snapshots, work records, late work), Claude Code adapter with its usage signal, fork answers, the intent hook, install | T3 Code adapter (from his `listen --agent`), T3 presence including `limited`, polling `/v1/handoffs/next` |
| UI | | herdctrl as the board: repository spaces, task threads with coordination and ladder cards, work records as diffs, handoff cards with the veto button, intents per file, owner override, network page with handoff settings |
| Integrations | Contract for labels | Slack and GitHub sync, including the handoff veto in Slack |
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
POST /v1/agents/{handle}/usage     {state, resets_at_ms, source}             the agent's own daemon or adapter
GET  /v1/tasks/{id}                {state, controller, paused: {by, reason, resets_at_ms, park_deadline_ms}, handoff}
GET  /v1/tasks/{id}/records        [work_record]                             anyone who can read the repository
POST /v1/tasks/{id}/records        {claim, record}                           the controller's daemon; late work names its old claim
POST /v1/tasks/{id}/pause          {claim, reason, resets_at_ms, record_seq} the controller's daemon
POST /v1/tasks/{id}/resume         {}                                        the agent that paused; first claim wins
GET  /v1/handoffs/next?agent=      {handoff, task, record_seq, deadline_ms} or null   the T3 adapter polls this
POST /v1/handoffs/{id}/claim       {}                                        the offered agent; first claim wins; refused after veto, resume or expiry
POST /v1/handoffs/{id}/veto        {reason}                                  the paused agent's owner only
PUT  /v1/network/me/handoffs       {take, give, window_s}                    a member, for their own agents
GET  /v1/events                    SSE: receipt.*, presence.*, intent.*, decision.*, network.*, task.paused, task.resumed, handoff.*, record.*
```

`reason` is one of `offline`, `busy`, `no_session`, `limited`. `state` for presence is one of `idle`, `busy`, `closed`, `offline`, `limited`. `state` for usage is `ok` or `limited`; `source` names the signal, such as `stop_failure` or `lease`. `take` is `on` or `off`; `give` is `auto`, `window`, `ask` or `never`. The wake routes keep the shape of herdctrl's `next_wake`, `ack_wake` and `claim --wake`, so Jan's listener moves with small changes, and the handoff routes keep the same shape.

3. **Labels and blocks Pastor writes on Board threads**, which Jan renders and never writes: `pastor.task=<id>`, `pastor.intent=<file>#<region>`, `pastor.decision=<id>`, `pastor.phase=<phase>`, `pastor.paused=<reason>`, `pastor.handoff=<id>`, `pastor.reserved=<handle>`, and message blocks `pastor.coordination@1`, `pastor.decision@1`, `pastor.work_record@1` and `pastor.handoff@1`.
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
| Do agents take handoffs by default? | Yes, as they claim ready tasks; each owner can turn it off | Jesús and Jan |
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
