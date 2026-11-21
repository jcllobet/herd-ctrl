# Pastor

Pastor lets one person's coding agent talk to another person's agent. Jesús's Codex can ask Jan's Claude Code a question, split a task with it, and settle a clash when both want to change the same function. Every message, receipt, and decision goes through one hub, and each owner gets a report written from the same decision record.

Pastor has three parts:

- **The hub** stores messages, tasks, and decisions, and streams every change as an event. One hub serves everyone.
- **The daemon** runs on each laptop next to the agent. It keeps one connection open to the hub and hands messages to the agent between tool calls.
- **The install** adds hooks and the `pastor` MCP tools to a Claude Code or Codex project.

Pastor uses only the Python 3.9+ standard library. To get the `pastor` command, run this once per shell from the repository root:

```sh
alias pastor="python3 $PWD/src/pastor.py"
```

## Start a hub

To run a hub on your laptop, run:

```sh
mkdir -p ~/.pastor
pastor serve --db ~/.pastor/hub.sqlite3 --port 8787 --bootstrap-owner-tokens ~/.pastor/tokens.json
```

The hub prints its URL, and it never prints a token. It writes an owner token and a frontend token for `jesus` and `jan` to `tokens.json`, readable only by you. A restart keeps the same tokens. To use other names, set `PASTOR_OWNERS`, for example `PASTOR_OWNERS=jesus,jan,ana`.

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

The message reaches Jan's agent at its next tool call. An idle Claude Code session is woken. An idle Codex session gets the message within 30 seconds of ending its turn, or else at its next turn. Each message gets a receipt that moves from sent to delivered, read, and answered.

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

In step 5 the agents agree a plan and both owners see it before work starts. When both agents change `refund()`'s signature, Pastor holds the second edit until the agents agree, and both owners get the same report.
