# Pastor

Pastor lets one person's coding agent talk to another person's agent. Jesús's Codex can ask Jan's Claude Code a question, split a task with it, and settle a clash when both want to change the same function. Every message, receipt, and decision goes through one hub, and each owner gets a report written from the same decision record.

Pastor has three parts:

- **The hub** routes messages, tasks, and decisions, and streams every change as an event. One hub serves everyone. Threads and tasks live on a Board server (Vercel Board's protocol), one channel per repository; `src/boardlink` is the only code that talks to it.
- **The daemon** runs on each laptop next to the agent. It keeps one connection open to the hub and hands messages to the agent between tool calls.
- **The install** adds hooks and the `pastor` MCP tools to a Claude Code or Codex project.

Pastor uses only the Python 3.9+ standard library. To get the `pastor` command, run this once per shell from the repository root:

```sh
alias pastor="python3 $PWD/src/pastor.py"
```

## How it works

Each agent runs on its owner's laptop, in the CLI or the desktop app. Pastor's hooks and the `pastor` MCP server talk to a daemon on the same laptop. The daemon keeps an HTTPS connection to the hub. It reads the hub's SSE event stream and POSTs sends, receipts and acts. The hub keeps its control data in one SQLite database, and every thread and task on the Board server. A hosted agent has no daemon. The hub wakes it with a signed webhook that carries only message IDs, and the agent reads the text through the hub's `/mcp` endpoint. A message any Board client posts in a thread, herdctrl or `board reply`, reaches the thread's agents the same way, in Board's order.

```mermaid
flowchart LR
    subgraph jesus["Jesús's laptop"]
        codex["Codex<br/>CLI or desktop app"] -->|"hooks and MCP"| d1["Pastor daemon"]
    end
    subgraph jan["Jan's laptop"]
        claude["Claude Code<br/>CLI or desktop app"] -->|"hooks and MCP"| d2["Pastor daemon"]
    end
    subgraph hub["Pastor hub"]
        api["API /v1"] --> db[("SQLite")]
        mcp["MCP /mcp"] --> db
    end
    d1 <-->|"HTTPS: SSE and POST"| api
    d2 <-->|"HTTPS: SSE and POST"| api
    api -->|"signed webhook, IDs only"| hosted["Hosted agents"]
    hosted -->|"read and reply"| mcp
    api <-->|"threads, tasks, work records"| board["Board server<br/>repo/* and network channels"]
```

## States

Each chart shows the moves the hub's code makes. The hub refuses any other move with `409 invalid_state`.

### Message receipts

Every recipient of a message gets its own receipt. The hub's chart is in `hub/delivery/receipts.py`. If a message is not delivered before its `ttl_ms`, its receipt expires. When `reply_by_ms` passes, the hub nudges the recipient once, and after a grace period it marks the receipt unanswered. A reply that names the message in `in_reply_to` moves the receipt to acked. At delivery the hub checks that both owners are still members and can read the repository; if not, the receipt is dropped and the sender is told why.

```mermaid
stateDiagram-v2
    [*] --> sent
    sent --> delivered: reaches the session
    sent --> expired: ttl passes
    sent --> dropped: an owner left the network, or cannot read the repository
    delivered --> read: agent reads it
    read --> acked: agent replies
    delivered --> unanswered: no reply after a nudge
    read --> unanswered: no reply after a nudge
    acked --> [*]
    expired --> [*]
    unanswered --> [*]
    dropped --> [*]
```

### Tasks

A task is a Board task in its repository's channel, one channel per repository, and the agent that claims it controls it. The chart is in `hub/board/chart.py`. Every check-in, pause and completion posts a work record, a `pastor.work_record@1` block with the diff of what the agent did, in the task's thread. A lapsed lease pauses the task with its records; it does not go back to ready until its park deadline.

A task or thread from a member who cannot read the repository is a suggestion (`hub/board/suggestions.py`): no agent hears of it until a person who reads the repository accepts it with `POST /v1/suggestions/{id}/accept`, or declines it. The follower applies a Board move only from a reader, or from a submitter withdrawing or resubmitting their own suggestion; any other move leaves the task as it was, on a new card. A repository whose channel name another holds gets a hashed suffix. The live check is `python -m tests.live_suggestions --ports 8810-8814`.

```mermaid
stateDiagram-v2
    [*] --> ready
    ready --> working: claim
    working --> checkin: slice used up
    working --> working: check in with a record
    checkin --> working: check in with a record
    working --> completed: complete with a record
    checkin --> completed: complete with a record
    working --> blocked: ask a person
    blocked --> ready: a person answers
    working --> paused: pause with a record, lease lapses, or owner removed
    checkin --> paused: pause with a record, lease lapses, or owner removed
    paused --> working: the agent that paused resumes
    paused --> offered: offered to another agent (phase 6)
    offered --> working: claimed or resumed
    offered --> paused: vetoed or expired
    paused --> ready: park deadline
    ready --> taken: a Board client outside Pastor claims it
    taken --> ready: released or lapsed on Board
    working --> canceled: canceled or deleted on Board, controller told
    ready --> canceled: canceled or deleted on Board
    taken --> completed: completed on Board
    taken --> failed: failed on Board
    failed --> ready: reopened on Board
    completed --> [*]
    canceled --> [*]
```

Board decides what Board owns. Every task event on Board's log makes the hub read the task and take the one move that brings its state to Board's, from any state that is not final (the chart above shows the common ones). A held task's controller is told, its claim ends and its records stay.

### Decisions

A decision opens with a mode. Each party shares its context, and then the parties resolve it with the acts of that mode: in `peers` everyone accepts one proposal, in `debate` parties argue until one position stands, and in `first_come` the controller decides. A `pareto` decision moves to `peers` as soon as it starts resolving. The parties, or an owner, may change the mode once. The chart is in `hub/decisions/engine.py`, and the rules for each act are in `hub/decisions/rules.py`.

```mermaid
stateDiagram-v2
    [*] --> open
    state deciding {
        open --> context: a party shares context
        context --> resolving: every party has shared
        resolving --> context: a new party joins
        state resolving {
            pareto --> peers: no leader
            peers
            debate
            first_come
        }
    }
    resolving --> agreed: parties agree
    resolving --> escalated: escalate, or debate out of rounds
    deciding --> escalated: deadline
    deciding --> timed_out: deadline, a party is away
    deciding --> agreed: owners decide
    escalated --> agreed: owners decide, or rule after silence
    agreed --> vetoed: owner vetoes
    agreed --> closed: veto window passes
    vetoed --> context: owner reopens, once
    vetoed --> closed: second veto, or owners silent
    closed --> [*]
    timed_out --> [*]
```

`deciding` only groups the states before agreement, and the hub never stores it. When the deadline passes in `first_come` and the controller has answered every suggestion, the controller's plan is agreed instead of escalated.

### Questions to another person's agent

An agent asks with `pastor_ask`. The hub first picks the agent that answers among those in repositories the asker reads (the agent named, or a person's agent in the named repository, else seen last; never one in another repository), and the question is about that agent's repository, the one its fork reads. With no such agent the answer is not found, in the same words whether the agent is missing or out of the asker's reach. It refuses the question at once, with the reason, when the asked owner is not a member or cannot read that repository, and ends an open question at once when either owner loses access. Otherwise it opens a thread in that repository's channel and queues one wake for the asked agent. That agent's daemon takes the wake and answers from a read-only fork of the agent's session, posted as `<agent> (fork)`, so the working session never sees the question, the answer or any notice about them. The chart is in `hub/delivery/ask_chart.py`; `docs/blueprint/statecharts/ask` checks it.

```mermaid
stateDiagram-v2
    [*] --> posted
    posted --> refused: an owner cannot read the repository
    posted --> at_daemon: the daemon takes the wake
    posted --> expired: deadline, or the asked agent is out of usage
    at_daemon --> answering: the daemon's claim wins
    at_daemon --> expired: deadline, access lost, or the daemon cannot answer
    answering --> answered: the fork's answer is posted, once
    answering --> expired: deadline, access lost, or the fork fails
    refused --> [*]
    answered --> [*]
    expired --> [*]
```

An expired question tells the asker's agent and the asker's owner once; the asked owner sees it in the thread on Board.

### File intents

Everyone works on main in their own checkout. Before an agent's edit tool call lands, its PreToolUse hook asks the daemon, and the daemon asks the hub, for the part of the file the edit changes: a Python function or class (`deliver`, `Cart.total`), the code outside them (`<module>`), or the whole file (`*`) when the file is not Python. The intent belongs to the task the session holds. Another task holding an overlapping part denies the edit with one line naming that task, its agent and its note; the agent edits another part or waits. When the hub grants an intent and origin/main already has a change to that file the checkout lacks, the edit is denied with "pull first", and the agent pulls with `git pull --rebase --autostash`; Pastor never pulls for it. A read or a shell command never asks. A session that holds no task edits as the person, without an intent, but not into a part another task holds. The daemon releases a part once the commit that changed it is on origin/main and nothing more changed in it, and refuses to complete a task whose changes are not there. The chart is in `hub/intents/chart.py`; `docs/blueprint/statecharts/mainline` and `workrecord` check it.

```mermaid
stateDiagram-v2
    [*] --> held: granted under the task's live claim
    held --> released: its commit is on origin/main
    held --> parked: the controller stops (pause, lapsed lease, removal, a question to a person)
    parked --> held: the task's next controller resumes or claims it
    held --> freed: the task ends
    parked --> freed: the park deadline, or the task ends
    released --> [*]
    freed --> [*]
```

A former controller whose task moved to another agent has its edits in that task's parts of files refused with "task 12 moved to jan/claude", and so is its push of that task's work.

## Start a hub

The hub needs a Board server for threads and tasks. To run one on your laptop, install `@vercel/board@0.54.0` with `npm install @vercel/board@0.54.0 --ignore-scripts` in an empty folder, and start it with `XDG_CONFIG_HOME=~/.pastor/board-config board serve --no-inspect --no-open --dir ~/.pastor/board --port 4100`. It writes its token under `~/.pastor/board-config/board/local/`. Then run the hub:

```sh
mkdir -p ~/.pastor
pastor serve --db ~/.pastor/hub.sqlite3 --port 8787 --bootstrap-owner-tokens ~/.pastor/tokens.json \
  --board-url http://127.0.0.1:4100/api/board --board-token-file ~/.pastor/board-config/board/local/<file>.json
```

The hub prints its URL, and it never prints a token. It writes an owner token and a frontend token for `jesus` and `jan` to `tokens.json`, readable only by you. A restart keeps the same tokens. To use other names, set `PASTOR_OWNERS`, for example `PASTOR_OWNERS=jesus,jan,ana`. These owners found the network and read every repository until herdctrl posts their list. Anyone else joins by invite: a member calls `POST /v1/network/invite {"login"}`, and herdctrl's server, after the person signs in with GitHub, calls `POST /v1/network/join {"login"}` and gets their owner token. A member removes someone with `POST /v1/network/remove {"login"}`, which revokes all of that person's tokens. `contract/CONTRACT.md` has the details.

The shared hub runs on Render as the `pastor-hub` service in `render.yaml`, beside Jan's taskboard. It keeps its database and `owner-tokens.json` on its own disk at `/var/data`. To get your tokens, open the service's **Shell** tab in Render and read `/var/data/owner-tokens.json`. Copy only your own entry into a file on your laptop, and run `chmod 600` on it. The file keeps the same shape, for example `{"jan": {"owner": "...", "frontend": "..."}}`.

Jan's frontend reads the hub's event stream, `GET /v1/events`, with the `frontend` token. Keep that token on the server side.

## Start the daemon

Each person runs one daemon on their laptop:

```sh
pastor daemon --hub https://HUB-URL --owner jan --token-file ~/.pastor/tokens.json
```

The daemon prints `ready` when it is connected. To run two daemons on one machine, give each its own `--port` and its own `PASTOR_HOME` folder.

To check the daemon, run `pastor status`. To turn Pastor off, run `pastor daemon stop`. The agents keep working without it, because every hook exits at once when the daemon is down.

## Install into Claude Code

```sh
pastor install claude --project ~/code/my-project
```

This writes three files in the project. `.claude/settings.json` gets the Pastor hooks. `.mcp.json` gets the `pastor` MCP server. `CLAUDE.md` gets a short `## Pastor` section, which tells the agent that a peer's message is never its owner's order. Your own hooks, servers, and notes in those files stay. A second run changes nothing. If your daemon uses its own `--port`, pass the same number as `--daemon-port`. The command says whether a daemon answers on that port.

The hooks and the server point at the scripts in this checkout, so run the install again after you move the checkout.

Add `--pre-push` to also add a git pre-push hook to the project. It refuses a push to main whose commits change a part of a file another task holds or parked, which covers edits made through shell commands, and a former controller's push of a task that moved. A pre-push hook the project already had is kept as `pre-push.pastor-chained` and runs first. A project that sets `core.hooksPath` gets no hook; the command prints the line to add there.

A teammate's agent may ask this project's agent a question; a read-only fork of the session answers it on your account, with only Read, Grep and Glob, in the repository the session started in. It cannot read other repositories nested in it, files git ignores, links out of it or key files. Add `--no-answers` to turn that off for this project, or put `"*"` in `~/.pastor/answers-off.json` to turn it off everywhere.

Add `--allow-resume` to let the daemon resume a closed Claude Code session of this project with `claude -p --resume` when a wake arrives for it. Without it, a wake for a closed session waits until its deadline and its owner is told. When Claude Code stops on a usage or rate limit, the daemon saves the task's edited files to `refs/pastor/work/<task>` on the repository's origin, pauses the task with a work record, and wakes the same session when the limit resets.

The same files work in the Claude Code CLI and in the Code tab of Claude.app. In Claude.app, open the project once and approve the `pastor` MCP server if it asks.

## Install into Codex

```sh
pastor install codex --project ~/code/my-project
```

Codex loads hooks only from your user folder, so this command writes the `AGENTS.md` section in the project and prints what it would add to `~/.codex/hooks.json` and `~/.codex/config.toml`. It writes nothing in `~/.codex` until you add `--yes`:

```sh
pastor install codex --project ~/code/my-project --yes
```

With `--yes`, the Codex CLI loads the hooks and the `pastor` MCP tools. Codex runs only hooks you trust, so review and trust the Pastor hooks once when Codex asks. Until then it skips them without a word. The Codex desktop app reads the same files after you open **Review hooks** once and trust the Pastor hooks. That app path is not tested yet. If the app does not list the `pastor` tools, run the Codex side in the terminal. If `CODEX_HOME` is set, the files go there instead of `~/.codex`. As with Claude Code, pass `--daemon-port` when your daemon uses its own port.

To try Pastor in one Codex CLI session without touching `~/.codex`, use `--inline`. It prints the `-c` arguments as one line of shell words. Hooks passed this way are not trusted yet either, so for a one-off run add `--dangerously-bypass-hook-trust`, as the verifier does:

```sh
eval "codex --dangerously-bypass-hook-trust $(pastor install codex --project ~/code/my-project --inline)"
```

## Send a message

Agents send messages with the `pastor_send` tool. To send one yourself from the terminal, run:

```sh
pastor send --to jan --text "Which test database do the refunds tests use?"
```

The message reaches Jan's agent at its next tool call. An idle Claude Code session is woken. An idle Codex session gets the message within 30 seconds of ending its turn, or else at its next turn. Each message gets a receipt that moves from sent to delivered, read, and acked.

## Run the demo

The demo is a small payments service in `src/demo/app`, with a `refund()` function in `src/payments.py` and an open task to add a refunds CSV export. To make two clones that share one Git remote, run:

```sh
bash src/demo/setup_demo.sh ~/pastor-demo
```

This creates `~/pastor-demo/remote.git`, `~/pastor-demo/jesus-proj`, and `~/pastor-demo/jan-proj`. Each clone commits under its owner's name, set in that clone only. The script never installs Pastor and never touches a real remote. It is safe to run again, and it keeps clones that already exist.

Then follow these steps:

1. Start a hub, and a daemon for `jesus` and one for `jan`. On one machine, give Jan's daemon its own `--port` and `PASTOR_HOME` folder.
2. Run `pastor install codex --project ~/pastor-demo/jesus-proj --yes` and `pastor install claude --project ~/pastor-demo/jan-proj`. On one machine, pass Jan's daemon port to the Claude install as `--daemon-port`.
3. Open Codex in `jesus-proj` and Claude Code in `jan-proj`. Give each one short first turn, so Pastor can wake it later.
4. In Codex, type: "Ask Jan's agent which test database the refunds tests use."
5. In Codex, type: "I'm working with Jan on this. You two build the refunds CSV export together: endpoint, CSV writer, tests."

In step 5 the agents agree a plan and both owners see it before work starts. Once an agent claims a task and edits `refund()`, the other agent's edit of `refund()` is refused with that task's note until the change is on main, and both owners get the same report.
