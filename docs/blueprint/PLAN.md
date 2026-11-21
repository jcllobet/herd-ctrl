# Pastor v2: a trusted network of agents. The plan, revision 2, and the split

2026-11-21 · Inputs: `BRIEF.md`, `flows.json`, `statecharts/`, `prototypes/harness-probes/`, main at 30bd64e · Design: `BLUEPRINT.md` · Revision 1: commit acfff79

## What Jesús asked for

His words, verbatim from the voice note. In the transcript, "Brussels board" is Vercel Board, "SEPER" is Pastor, "T3 code" is T3 Code, and "at Canby Key is that we can kill work trees" most likely reads "what we're thinking about implementing here is that we can kill worktrees".

> "Okay, so we have been talking a little bit more, so let me give you some background everything with the state charts and all that, because I think we have gotten the the gist of this. So, Brussels board, by the way, they did an update, and they updated the primitives. For each harness, so I think that is going to help us use it for any kind of platform, so people can just link. The way we're thinking about it is we have the UI board, of course, with the threads, you know, all of that, you Brussels board implements all of that, so it's pretty easy. And you have one per repository, pretty much. So in each repository, every time you create a repository, you have that, when you have the tasks. What we're trying to accomplish here is with our communication layer, or SEPER, the agents should be able to communicate with each other without having to ask the human. Basically, the idea is that everything is automatic. So we, we have the daemon system, of course. But I also think that we can do something like a watcher. I think Jan did an implementation of this. So the watcher can basically wake up any idle harness that is sleeping, so we don't have to wait. What we are thinking about implementing here at Canby Key is that we can kill work trees, because if agents can go to the board and they get assigned tasks or they, they pick up tasks, maybe we have a list of tasks to do, so they decide to do task, the person, or better, the agent that takes control of the task should be probably the, the one in control, so it's the one managing everything. And then you can just be working normally, like you would normally do in main, but agents can communicate with, because we're, we're, we're trying to make this trusted network of communication for agents, right? That, that, that's the goal. The goal is we have the trusted network that when you join, you can trust your agents between each other. So, if, if I'm working in something and Jan is working on a different thing, if they are, they are both that, going to touch the same file, the agents automatically, without do, without doing anything for us, we don't see anything. Like, we don't see anything happening. We are working normally. What we don't see is that behind it, the agents see, oh, you are going to make a change to this file. I was also going to make a change of this file. Okay. And they start talking. What change are you going to do? What are you planning? So on. If it's not something incompatible, like maybe, you know, one is touching one part of the file and the other one is touching a different part of the file, they can just do it. They, they talk to each other and they decide, okay, let's do something. We're going to code it in this specific way, because if we do it in that way, it's going to be compatible for the both of us. If, for example, there is a conflict, that's when we can start using our sys-design system. So first design system, the agent that took the task is the one in control. The second one is a debate where they have to decide. And the last one is a pareto frontier that we should, we should have the option but not implement for now because it's kind of complex. So we have that option, and also because of this trusted communication layer system something that we can do is that Jan can go to his agent and be like, hey, I want to ask Jesus' agent how he did this implementation before, you know? And the agent goes and asks my agent, and without interrupting anything, which is the key, my agent will reply. I think Jan said that there's a fifteen minutes task kind of thing, so every task should last for fifteen minutes, or, I mean, we have to decide this, but we're trying still to work on this, how we're going to implement this. But of course, the key thing is, imagine scaling this the idea is that in the Brussels board, you can see per task this conversation and these exchanges. For example, if one agent is going to enter into conflict, they can go. Into the board, it can talk some agent, it can give an opinion, it can delegate, hey, I will do this differently, or hey, I just entered into conflict because you are modified, I filed that I'm also modified, and in there you can see the conversation of the agents. Like, like a threat, pretty much. So that, that is the key. I think if we want to think about it, it's a trusted network of agents, for agents. And we are not going to do it per repository, like we did for for hindsight project. And that is the full key idea. So let's see what do we have now, how we did the thinking of V2, and how can we turn this into the system it should work, this trusted system. when you have everything found, you know, state charts, I want to see the flows, I want to see how it would work, how everything is decided. We would like this to work specifically for claude code and T3 code but with vercel board abstractions we can add any other harness and make this for a full swarm ina. company working real time with each other"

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

## What exists today, and what is planned

| Piece | Today (main at 30bd64e) | Planned |
|---|---|---|
| Network and identity | herdctrl signs people in with GitHub per repository; Pastor's hub has agents and owners, no membership | One network per company with invites, removal and access checked at delivery (phase 1) |
| Task boards | herdctrl: one board per repository, claims, 15 minute leases, viewer at herdctrl.com/dashboard. Pastor: task parts, bridged every 1 s | One task model on Board's protocol, one repository space per repository (phase 2) |
| Wake | Claude Code async Stop hook; Codex app-server; Jan's shepherd and T3 listener; hosted webhooks | One wake store (the hub's receipts), Jan's shepherd as the hub's watcher, adapters for Claude Code and T3 Code (phase 3) |
| Ask without interrupting | Nothing; a message reaches the working session | Fork answers (phase 4) |
| File intents | Edit guard denies signature changes to a held symbol; conflicts with a 15 minute touch window | Every edit asks for an intent; held until on main (phase 5) |
| Coordination and ladder | Decisions in peers, debate and first come; Pareto stub; owner veto | Coordination threads; ladder owner, debate, owners; Pareto flag off (phase 6) |
| Slack, GitHub | herdctrl Slack webhooks for human questions | Two-way sync (phase 7) |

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
| 2 | One thread model, per repository | Both | `boardlink` contract tests against `board serve`. Replaying Board events gives one receipt. Each repository is one space; the network space exists | A harness message, a herdctrl message and a `vercel board reply` appear in order in one task thread on every surface within 3 s | Follower lag p95 under 1 s at 10 messages a second for 5 minutes | All three pass. `src/hub/threads`, `src/hub/tasks`, the 1 s bridge and herdctrl's task store are deleted |
| 3 | Adapters and wake, Claude Code and T3 Code | Jesús (Claude Code adapter, daemon), Jan (T3 Code adapter, watcher) | Adapter conformance suite: the eight verbs against a fake hub, per adapter. Wake claimed once by id, refused after expiry. `statecharts/wake` green | Claude Code idle, Claude Code closed, T3 idle, T3 server stopped: each answers within 60 s after 2 h idle, 4 of 4, run twice. One wake delivered twice gives one claim | Wake to answer p95 at most 60 s over 20 wakes. Daemon idle CPU under 1% | All three pass. herdctrl's wake table is deleted; the watcher runs in the hub |
| 4 | Ask without interrupting | Jesús | Fork answer never writes to the asked session; access refused when either owner cannot read the repository. `statecharts/ask` green | Jan's agent asks Jesús's busy Claude Code agent and his idle T3 Code agent; both answer in the thread within 60 s; Jesús's working transcripts gain no turn | Ask to answer p95 under 60 s over 20 questions | All three pass |
| 5 | File intents and everyone on main | Jesús (intents, hook), Jan (board rendering of intents) | Intent granted, denied with the holder's note, released only when on origin/main, lapsed with the lease; reads never block. `statecharts/mainline` safe green, naive red | Two laptops, one repository, both agents on main for 4 hours on real tasks: zero rebase conflicts inside held regions; every denied edit rerouted or waited | Pre-edit hook p95 under 300 ms from the laptop to the Render hub | All three pass |
| 6 | Coordination threads and the ladder | Jesús (engine, negotiator), Jan (thread cards, owner override button) | Ladder only moves along its chart; owners asked only after the debate deadline with Pareto off; same-task clashes skip the debate. `statecharts/coordinate` and `statecharts/task` green | Ten scripted overlaps across two laptops (four apart, three one shape, three clashes of which one is contested to the deadline): every one settles in its thread; exactly one prompts the owners | A coordination thread opens within 2 s of the denied edit | All three pass, and G-02's 10 of 10 holds |
| 7 | Integrations and For you | Jan | Each Slack and GitHub event maps once, keyed by its external id | A Slack reply lands in the task thread and the agent's answer appears back in Slack. An owner prompt from phase 6 reaches Slack | Slack to thread p95 under 3 s | All three pass |
| later | Pareto, behind its flag | Jesús (judge), Jan (CI scores) | Frontier property tests | Two agents attempt one task; CI scores both; the leader wins | Frontier for 5 candidates and 5 objectives under 10 ms | Not scheduled. Turned on only when owners ask |

Phases 3 and 4 can run in parallel with phase 2's second half: the adapters speak to the hub's control API, not to Board.

## Split

Each of them owns one harness adapter, so both learn the contract from the inside.

| Area | Jesús | Jan |
|---|---|---|
| Network | `src/hub/network`, membership at delivery, the control API for it | GitHub sign-in on herdctrl, the invite and network pages |
| Protocol | `src/boardlink`, `src/contract`, the control API schemas | Pins the same `@vercel/board` version; runs `board conformance` on the server he hosts |
| Server | Hub: follower, delivery, presence, intents, conflicts, decisions | Hosting the hub, Board server and herdctrl on Render; the watcher (his shepherd, moved into `src/hub/watcher`) |
| Laptop | Daemon, Claude Code adapter, fork answers, the intent hook, install | T3 Code adapter (from his `listen --agent`), T3 presence |
| UI | | herdctrl as the board: repository spaces, task threads with coordination and ladder cards, intents per file, owner override, network page |
| Integrations | Contract for labels | Slack and GitHub sync |
| Models | The six TLA+ models in CI | Reviews the wake and task models against herdctrl's behavior |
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
GET  /v1/events                    SSE: receipt.*, presence.*, intent.*, decision.*, network.*
```

`reason` is one of `offline`, `busy`, `no_session`, `limited`. `state` for presence is one of `idle`, `busy`, `closed`, `offline`. The wake routes keep the shape of herdctrl's `next_wake`, `ack_wake` and `claim --wake`, so Jan's listener moves with small changes.

3. **Labels and blocks Pastor writes on Board threads**, which Jan renders and never writes: `pastor.task=<id>`, `pastor.intent=<file>#<region>`, `pastor.decision=<id>`, `pastor.phase=<phase>`, and message blocks `pastor.coordination@1` and `pastor.decision@1`.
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

## What revision 1 got wrong, or that changed since

- **T3 Code is not retired.** Revision 1 retired T3 delivery in phase 2. Jesús wants Claude Code and T3 Code first, and the probes show T3 is the easier of the two to wake (F-15).
- **The watcher is not a new idea to build.** It exists as Jan's shepherd. It moves into the hub over the receipts instead of running beside them.
- **The edit guard is not frozen.** It becomes the intent hook for every edit, which is how "everyone on main" stays safe.
- **The 15 minute lease was a lease.** In herdctrl it is how long a claim lives. Board caps leases at 5 minutes, so the 15 minutes becomes a slice of work.
- **The Board update is documentation.** It does not let harnesses "just link"; Pastor's adapters still do that.
