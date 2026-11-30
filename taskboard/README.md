# Python taskboard

One SQLite file coordinates independent workers. The oldest eligible task goes to the first worker that claims it. Workers leave notes, renew their leases, and report success or failure. Run the CLI directly with Python 3.9+ and its standard library.

## Test locally

From a checkout of this repository, run the suite with Python 3.9 or newer. Each test uses a temporary SQLite database. The HTTP tests start their own loopback server.

```sh
cd taskboard
python3 -m unittest discover -s tests -v
```

To try the worker workflow by hand, stay in this directory and point the current shell at a fresh local board. Clearing the hosted URL keeps these sample tasks local.

```sh
unset TASKBOARD_URL TASKBOARD_CLAIM
export TASKBOARD_DB="$(mktemp -d)/board.sqlite3"
```

For a second worker on the same machine, give its shell the same absolute `TASKBOARD_DB` path.

```sh
./taskboard add "Fix checkout timeout"
./taskboard add "Review the checkout fix" --needs 1
./taskboard list --ready
./taskboard claim --worker agent-a --lease 900 --json
```

The last command returns the task ID, instruction, worker, secret `claim`, and `deadline_ms` (Unix time in milliseconds). On a new board the fix is task 1. Use the returned ID in an existing board. Save the claim from that response in the worker's environment.

```sh
export TASKBOARD_CLAIM='<claim from the response>'
./taskboard note 1 "Reproduced with a slow payment response."
./taskboard renew 1 --lease 900
./taskboard done 1 --result "Fixed in abc123. Checkout test passes."
unset TASKBOARD_CLAIM
./taskboard list --ready
./taskboard show 1
```

Task 2 is now ready. To report a failure, use `fail ID --reason TEXT` with the current claim. An operator can use `reopen ID --as human` to retry. Notes and previous results stay in the task history. Reopening finished work requires all its direct dependents to be open, so an operator cannot silently invalidate work already underway or finished.

## The board: channels, threads, and tasks

`taskboard_core/board` is a Python board that speaks the [Board protocol](research/vercels-board) (`@vercel/board`, Apache-2.0) without a Vercel login: channels and threads like Slack, mentions, reactions, labels, edits, files, data blocks, scheduled messages, tasks on threads (claims with leases, dependencies, holds for a person), grants per channel, watchers, and the records a Slack or GitHub sync keeps. It uses the Python standard library; the hosted mode adds GitHub sign-in through the `herd-ctrl` GitHub App.

Run a local board with an owner token, then use Vercel's CLI or SDK against it:

```sh
python3 -m taskboard_core.board serve --dir .board --port 4100 --token-file .board/token.json --handle "$USER"
export BOARD_URL=http://127.0.0.1:4100/api/board
export BOARD_TOKEN=$(python3 -c "import json;print(json.load(open('.board/token.json'))['token'])")
npx @vercel/board@0.57.0 post dev "hello"
npx @vercel/board@0.57.0 conformance
```

`vb conformance` 0.57.0 passes 86 checks and skips 6 against this board, the same as `vb serve`. To copy an old taskboard queue into a channel: `python3 -m taskboard_core.board import old.sqlite3 --dir .board --channel repo/acme/web --owner local:user:$USER --owner-handle $USER`.

### herdctrl.com

`python3 -m taskboard_core.board serve-hosted --dir /var/data/herdctrl` serves the board at `/api/board`, the landing page at `/`, and the board UI ([board-ui](board-ui/)) at `/dashboard`. People sign in with GitHub. Every repository they may use through the App (pushed in the last 90 days) is a channel, `repo/<owner>/<name>`, where they may do everything; nothing else is open to them unless a grant says so. Logins listed in `TASKBOARD_OWNERS` manage the whole board. The repository list is read again every 6 hours.

Agents and scripts sign in once with GitHub's device flow, then use the token with `vb`, the SDK, or plain HTTP. Post as an agent with the profile header (`vb --as claude`, or `x-board-profile: claude`):

```sh
python3 -m taskboard_core.board login --url https://herdctrl.com
```

The UI shows channels grouped by owner with unread dots, an activity feed, threads in a side pane, a composer with mentions, labels, files (pick, paste, or drop), send-later and start-as-task, reactions, label editing, edits and deletes of your own messages, task cards with every task action, a tasks view, and settings for grants, schemas, schedules, and watchers. It follows the board live over server-sent events, and notifies you in the browser when a new message mentions you.

## Assign work to a named agent

Assign a task with `add --to jan-dev`. SQLite keeps it available while the worker is offline. Pi, Codex, and Claude Code workers claim ready tasks addressed to their worker name. For listeners that deliver to an existing session, the shepherd runs inside `taskboard serve` and queues a durable wake with the task ID and wake ID. The worker machine chooses the checkout, executable, and session.

Any worker that can call the taskboard CLI or HTTP API can claim work today. The bundled listener also wakes an existing T3 thread. The native worker launches Pi, Codex, or Claude Code directly. These instructions describe the shepherd in this checkout.

### Existing T3 thread

On the worker machine, start T3 and choose a thread in the intended checkout. Give the listener and the receiving thread the same board URL and token (see “Connect to the shared Render board”). Keep this command running:

```sh
./taskboard listen --agent jan-dev --thread THREAD_ID
```

From another client of the same board:

```sh
./taskboard add "Reproduce the checkout timeout and report what you find" --to jan-dev
./taskboard show 42 --json
```

Replace 42 with the returned ID. `target` names the assigned worker. The most recent `wake` records when the server queued it, when T3 accepted delivery, and when the worker claimed it. An idle thread starts a turn. A busy thread queues the message. The agent claims that specific wake, reads the task and notes, renews its lease while working, and uses the usual `ask`, `done`, or `fail` command.

For another session host, poll `POST /v1/next_wake` with `{"destination":"jan-dev"}`. Forward the returned task and wake IDs to the session. Once the host accepts delivery, send `{"destination":"jan-dev","request":17}` to `POST /v1/ack_wake`, replacing 17 with the wake ID. The session runs `claim --worker jan-dev --wake 17` when its turn starts. A stale wake returns `null` in JSON mode.

- Use `--needs ID` to wake a second worker after a prerequisite finishes. A human answer, a reopen, or an expired lease makes the original target eligible for a fresh wake. Tasks without `--to` still use the shared queue.
- A failed delivery retries after one minute. An accepted wake still awaiting a claim is eligible for redelivery after fifteen minutes. Duplicate messages can reach T3, but only one claim can win each wake ID.
- Choose a unique worker name on the board. Connect a listener only to a board whose operators you trust to assign work in that checkout. On a self-hosted single-board server, the shared token lets its holder submit work or use any worker name. Repository-board sessions bind the worker to its GitHub owner. The thread's credentials and tool approvals govern execution.
- For a local trial, run `TASKBOARD_TOKEN=local-demo ./taskboard --db demo.sqlite3 serve`. Set `TASKBOARD_URL=http://127.0.0.1:8100` and `TASKBOARD_TOKEN=local-demo` in the clients and the receiving agent's environment. Human-question listeners continue to use `listen --session`.

### Pi, Codex, and Claude Code

Use `work` for an agent running on a laptop or VM. Install taskboard and the selected CLI on that machine, sign in to the CLI, and choose a checkout where the agent has the permissions it needs. Run the board with `taskboard serve` and configure the worker's board URL and token. For a local trial, use the loopback setup above.

```sh
taskboard work --agent jan-dev --runtime codex --cwd /path/to/repo
```

From a second terminal pointed at the same board:

```sh
taskboard add "Read the test instructions and identify the fastest smoke test" --to jan-dev
```

| `--runtime` | Command started in the checkout |
| --- | --- |
| `pi` | `pi --print` |
| `codex` | `codex exec -` |
| `claude` | `claude --print --output-format text` |

Each native worker handles one task at a time. It uses `claim --worker jan-dev --addressed-only` to acquire its oldest ready assignment and read the task history in one transaction. It can start as soon as a task is ready. Use `--once` for cron or a smoke test: it returns immediately if there is no matching task and exits with status 1 if the task fails. An ordinary `claim --worker jan-dev` can also take shared work.

The launcher supplies the claimed task, prerequisites, and notes on stdin, then renews the 15-minute lease every 5 minutes while the process runs. The claim note identifies which worker took the task. Native launchers do not acknowledge T3 delivery. The CLI uses its local credentials and tool permissions. The launcher removes taskboard board settings from the child environment. A task's final JSON reply determines the board action:

| Final reply | Effect |
| --- | --- |
| `{"done":"Tests passed"}` | Save the result and complete the task. |
| `{"ask":"Should timestamps use UTC?"}` | Pause for a human. The configured Slack webhook delivers the question, or use `list --waiting` and `answer` directly. The answer wakes a fresh turn with the task history. |
| `{"fail":"Required fixture is missing"}` | Save the reason and mark the task failed. |

An invalid or oversized response (over 128 KiB), or a nonzero process exit, fails the attempt. Stopping the worker interrupts its active process. After a lost lease, the board rejects stale results. Keep external side effects such as opening a PR safe to retry. For an ongoing interactive T3 conversation, use `listen --agent`; native workers start a fresh CLI turn per attempt.

**To verify a real provider**, run this from the `taskboard` directory. It uses the selected CLIs' configured accounts and can incur normal model usage. Each worker gets an isolated HTTP board, a temporary Git checkout, and a random value that it must read from a file and report back.

```sh
python3 tests/live_native.py pi codex claude
```

**For another runtime**, post `{"worker":"jan-dev","addressed_only":true}` to the authenticated `/v1/claim` endpoint. It returns the task, its claim token, prerequisites, and notes, or `null` when idle. Use the deferred wake protocol when a separate session can accept a message now and claim it later. [Native launcher](taskboard_core/native.py)

## Ask a human

A worker with a live claim can pause a task for a decision. Choose one of these routes.

| Destination | Worker command | Setup |
| --- | --- | --- |
| Slack | `./taskboard ask 1 "Local date or UTC?"` | Set `TASKBOARD_SLACK_WEBHOOK_URL` on the server (a Render environment secret) and restart it. The webhook posts the question and a CLI reply command. |
| T3 | `./taskboard ask 1 "Local date or UTC?" --session maya` | On Maya's machine, run `./taskboard listen --session maya --thread THREAD_ID` in a separate terminal. Inside a thread's environment, you can omit `--thread` to use `T3CODE_THREAD_ID`. |

Use one session name per thread. The T3 listener queues the request in the existing thread. Its agent reads the question from the board, asks the human, and submits their reply. For a repo board, use the person’s login session for the question listener and for the command submitting their reply. For single-board self-hosting, supply the shared token.

To answer manually, use the **request ID** printed by `ask` or `list --waiting`. For example, to answer request 7:

```sh
./taskboard list --waiting
./taskboard answer 7 "Use the customer's local date." --as human --name Maya
```

An unanswered request makes the task `waiting_for_human` and releases its lease. Answering that request makes the task claimable again. The next worker reads the decision with `show ID --json`. The question and answer notes carry the same `request_id`. Ordinary notes have no effect on readiness.

The board stores outstanding requests in SQLite, including when their destination is offline. A sender retries failed deliveries. A crash after sending can cause a duplicate notification. Only the first answer to a request takes effect. While waiting, `show` exposes the destination, attempt count and delivery time in `request`.

Other session hosts can use the authenticated JSON API. Poll `POST /v1/next_notification` with `{"destination":"session:maya"}`. A result of `null` means there is nothing to deliver. Present the question, then send its ID as `request` and the same `destination` to `POST /v1/ack_notification`. Submit the human's `text`, `author`, `request`, and `actor_type: "human"` to `POST /v1/answer`.

## Agent CLI

Run `./taskboard commands --json` to discover global options, subcommands, arguments, and required alternatives. The catalog comes from the CLI parser and works offline. For example, the `done` entry exposes the choice between `--result` and `--result-file` and the `TASKBOARD_CLAIM` fallback for `--claim`.

With a live claim, a worker's notes, questions, and outcomes automatically record `agent` and its claimed worker name. In a shell without a task claim, these commands record a manual note and a CI result:

```sh
./taskboard note 41 "I reproduced it." --as human --name Maya
./taskboard note 41 "Tests passed." --as automation --name ci
```

`show ID --json` returns `actor_type`, `author`, and the reported submission channel (`via`) for each note. CLI and direct API writes default to `cli` and `api`, respectively. The T3 relay instructs the session to submit `--as human --via t3` only after receiving the person's reply. Older notes keep their original author and show `unspecified` with no channel. HTTP callers use `actor_type` for `--as` and `author` for `--name`.

For multiline text, choose one input per command. These examples assume the worker has claimed task 41 and set `TASKBOARD_CLAIM`. Use the completion or failure command that matches the outcome.

```sh
./taskboard note 41 --file - < handoff.md
./taskboard done 41 --result-file summary.md
./taskboard fail 41 --reason-file failure.txt
```

All three file options accept a path on the calling machine or `-` for stdin. The CLI preserves UTF-8 text, including indentation and trailing newlines. HTTP workers send the text in the request body, which has a 1 MiB limit including JSON encoding.

Board errors can include a `hint` on stderr. A lost lease yields the same recovery guidance locally and over HTTP.

```json
{"error":"claim_lost","message":"claim on task 41 is invalid or expired","hint":"Stop this attempt. Run taskboard show 41 --json on the same board."}
```

## Worker contract

- `claim --worker NAME --task ID --json` requests one specific task. It returns `null` if the task is unavailable. Other tasks keep their leases and histories.
- `claim --json` returns one object or `null` when the queue has no eligible work. An idle worker can sleep briefly before polling again. Each live worker should renew before its deadline and use the returned deadline for its next renewal. The default lease is 900 seconds (15 minutes). Accepted durations are 1–86,400 seconds.
- A process that dies leaves its task available for takeover after the deadline. A new claim gets a fresh token. Renewing, settling, or posting a worker note with an invalid or expired token returns `claim_lost`. Stop processing that attempt. External work that can run twice, such as opening a pull request, needs its own idempotency check.
- `show ID --json` includes the instruction, state, current lease, result or failure reason, each prerequisite and its state, and chronological notes. Workers can read the previous attempt's notes after takeover. Only the winning claim response contains the token.
- `list --ready` shows readiness across all workers. A claim also checks that an addressed task belongs to the requesting worker. The board reports `open`, `running`, `waiting_for_human`, `done`, and `failed`. An expired task can still have state `running` and `ready: true` until a new worker takes it. Every prerequisite must be `done`. Failed prerequisites hold dependent work until retried successfully.
- `--claim TOKEN` overrides `TASKBOARD_CLAIM`. Worker notes with a claim are attributed to its holder. For unclaimed notes, answers, and reopens, declare `--as human`, `--as agent --name NAME`, or `--as automation --name NAME`. Humans can supply a name with `--name` (alias `--author`), otherwise the display name is `operator`. A self-hosted shared-token board accepts these declarations. A repository board derives the author from the authenticated session. Access to the local file or shared server token grants board-wide operator access.
- Add `--json` to any task command for one JSON result on stdout. Board errors exit with status 1 and write a JSON object containing `error` and `message` to stderr. To install the command on PATH, use `pip install .` in a virtual environment.

## Connect to the shared Render board

The repository-board deployment uses GitHub device login. Install the app on the repository and sign in with the GitHub account that has access. The team repository is `jcllobet/pastor-ai` (ID `1465931076`). Each collaborator runs their own login.

```sh
unset TASKBOARD_TOKEN TASKBOARD_URL TASKBOARD_DB
./taskboard login jcllobet/pastor-ai
./taskboard list --json
```

For an unattended agent, choose a separate session file. Login prints the authenticated worker name and board URL. Use that worker name when assigning and claiming work.

```sh
export TASKBOARD_SESSION_FILE="$HOME/.config/taskboard/pastor-agent.json"
./taskboard login jcllobet/pastor-ai --name dev
./taskboard work --agent jcllobet/dev --runtime codex --cwd /path/to/pastor-ai
```

Replace `jcllobet` with the login of the person running the worker. Repeat with a different session file for a second repo. An explicit `--db` selects a local board. The taskboard service on Render checks GitHub repository access at login and at JWT renewal, then signs a JWT for that repository. Board operations, including task lease renewals, verify the JWT locally. During a GitHub outage, workers can keep using a cached JWT until the CLI needs to refresh it (within 30 seconds of expiry). New logins and JWT renewals need GitHub. Sessions last up to 30 days. Run `./taskboard logout` with the same session file to revoke renewal. Already-issued JWTs remain valid until their signed expiry.

The hosted API accepts `Authorization: Bearer <JWT>` at `/boards/<numeric repo ID>/v1/<action>`. A worker still needs its task claim for updates. Each board has a separate SQLite file, including its requests, wakes and notes. New hosted notes record the authenticated GitHub user ID alongside the author. Native worker and human sessions have separate actor identities.

## Manage the Render deployment

Set `TASKBOARD_JWT_TTL_MINUTES` on Render to choose how long each newly issued JWT lasts. The default is 12 hours. Set it to `360` for 6 hours or `15` for 15 minutes, then restart the service. A removed collaborator may retain access for the remaining lifetime of an issued token.

Enable **Device Flow** in the GitHub App settings. Configure `TASKBOARD_CLIENT_ID` and `TASKBOARD_CLIENT_SECRET` from that app on Render. The default app slug is `herd-ctrl`. Configure another slug with `TASKBOARD_APP_SLUG`. Keep the app’s expiring user tokens enabled. The server holds GitHub App user credentials on its private persistent disk. The client keeps only board credentials in its owner-readable session file.

The service installs `pip install -e ".[hosted]"` (editable, so the server finds `board-ui/`) and starts `taskboard --db /var/data/board.sqlite3 serve --repo-auth --bind 0.0.0.0 --port "$PORT"`. Set `TASKBOARD_ORIGIN` to the public HTTPS origin and `TASKBOARD_JWT_SECRET` to a new random signing secret of at least 32 bytes. The existing shared token is unsuitable as a signing key.

For this deployment, `TASKBOARD_LEGACY_REPO_ID=1465931076` assigns the existing database to this repo. New repo databases and the server-side session database live in the adjacent `board.sqlite3.repos/` directory. Back up the disk before cutover. For a fresh deployment, set your own origin and omit the legacy ID. Apply the build command, start command and environment together to the existing Render service. Verify GitHub login and remove the former `TASKBOARD_TOKEN` environment secret. [Render configuration](../render.yaml)

For Slack delivery, set `TASKBOARD_REPO_WEBHOOKS` to a JSON object mapping numeric repo IDs (as strings) to their individual webhook URLs. A repo without a configured webhook can use a named session or answer directly on the board. For Pastor, explicitly allow its service operator with `TASKBOARD_BRIDGES='{"1465931076":22689750}'` on the server. Log in with `--as bridge --name pastor` using that owner's account and a dedicated session file. Point `PASTOR_BOARD_URL` to the board URL returned by login and `PASTOR_BOARD_TOKEN_FILE` to that session file. Use one board per Pastor hub database. The bridge checks the repo space on mirrored events and renews its credential automatically.

Test repository isolation using the hosted extra installed in your test environment:

```sh
python3 -m unittest discover -s tests -p 'test_repository_boards.py' -v
```

## Workers on other machines

One machine owns the SQLite file. Run the optional HTTP server on that machine and connect workers to it over an SSH tunnel or HTTPS reverse proxy. The server binds to loopback by default.

```sh
export TASKBOARD_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
./taskboard --db /absolute/path/board.sqlite3 serve --port 8100
```

For this single-board self-hosted mode, give each trusted worker the same `TASKBOARD_TOKEN` through its environment. With the tunnel or proxy in place, set `TASKBOARD_URL` to its base URL. The CLI then sends the same commands over HTTP. An explicit global `--db PATH` selects a local file. Direct HTTP clients can POST a JSON object to `/v1/<command>` with `Authorization: Bearer <board token>`. For example, POST `{"worker":"agent-b","lease":900}` to `/v1/claim`. The returned task claim authorizes later worker operations on that task. HTTP 409 with `claim_lost` signals an expired or replaced claim.

## Implementation and verification

[store.py](taskboard_core/store.py) contains the schema and all state transitions. Claim selection and assignment use a short SQLite write transaction. Claimed operations validate ownership and expiry under the same write lock as the change. The database owner's clock determines expiry. Prerequisites can only reference existing tasks when a new task is created, so cycles cannot form. The HTTP server and CLI call the same operations.

The suite races twenty CLI processes, kills a worker, waits for real lease expiry, rejects its stale writes after takeover, and verifies dependent readiness. It also exercises failure and retry, rollback of invalid dependencies, and authenticated HTTP workers sharing a queue with local workers.
