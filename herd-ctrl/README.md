# herd-ctrl

One SQLite file coordinates independent workers. The oldest eligible task goes to the first worker that claims it. Workers leave notes, renew their leases, and report success or failure. Run the CLI directly with Python 3.9+ and its standard library.

Previously named `taskboard`. Use `herd-ctrl` as the command and `HERD_CTRL_*` for configuration. Existing `TASKBOARD_*` settings work when the corresponding new variable is unset. New local boards default to `.herd-ctrl.sqlite3`; the CLI reuses `.taskboard.sqlite3` in the current directory if only the old file exists.

## Test locally

From a checkout of this repository, run the suite with Python 3.9 or newer. Each test uses a temporary SQLite database. The HTTP tests start their own loopback server.

```sh
cd herd-ctrl
python3 -m unittest discover -s tests -v
```

To try the worker workflow by hand, stay in this directory and point the current shell at a fresh local board. Clearing the hosted URL keeps these sample tasks local.

```sh
unset HERD_CTRL_URL TASKBOARD_URL HERD_CTRL_CLAIM TASKBOARD_CLAIM
export HERD_CTRL_DB="$(mktemp -d)/board.sqlite3"
```

For a second worker on the same machine, give its shell the same absolute `HERD_CTRL_DB` path.

```sh
./herd-ctrl add "Fix checkout timeout"
./herd-ctrl add "Review the checkout fix" --needs 1
./herd-ctrl list --ready
./herd-ctrl claim --worker agent-a --lease 300 --json
```

The last command returns the task ID, instruction, worker, secret `claim`, and `deadline_ms` (Unix time in milliseconds). On a new board the fix is task 1. Use the returned ID in an existing board. Save the claim from that response in the worker's environment.

```sh
export HERD_CTRL_CLAIM='<claim from the response>'
./herd-ctrl note 1 "Reproduced with a slow payment response."
./herd-ctrl renew 1 --lease 300
./herd-ctrl done 1 --result "Fixed in abc123. Checkout test passes."
unset HERD_CTRL_CLAIM
./herd-ctrl list --ready
./herd-ctrl show 1
```

Task 2 is now ready. To report a failure, use `fail ID --reason TEXT` with the current claim. An operator can use `reopen ID` to retry. Notes and previous results stay in the task history. Reopening finished work requires all its direct dependents to be open, so an operator cannot silently invalidate work already underway or finished.

## Ask a human

A worker with a live claim can pause a task for a decision. Choose one of these routes.

| Destination | Worker command | Setup |
| --- | --- | --- |
| Slack | `./herd-ctrl ask 1 "Local date or UTC?"` | Set `HERD_CTRL_SLACK_WEBHOOK_URL` on the server (a Render environment secret) and restart it. The webhook posts the question and a CLI reply command. |
| T3 | `./herd-ctrl ask 1 "Local date or UTC?" --session maya` | On Maya's machine, run `./herd-ctrl listen --session maya --thread THREAD_ID` in a separate terminal. Inside a thread's environment, you can omit `--thread` to use `T3CODE_THREAD_ID`. |

Use one session name per thread. The T3 listener queues the request in the existing thread. Its agent reads the question from the board, asks the human, and submits their reply. Give both the listener and the receiving agent access to the same board, including `HERD_CTRL_TOKEN` for a hosted board.

To answer manually, use the **request ID** printed by `ask` or `list --waiting`. For example, to answer request 7:

```sh
./herd-ctrl list --waiting
./herd-ctrl answer 7 "Use the customer's local date." --author Maya
```

An unanswered request makes the task `waiting_for_human` and releases its lease. Answering that request makes the task claimable again. The next worker reads the decision with `show ID --json`. The question and answer notes carry the same `request_id`. Ordinary notes have no effect on readiness.

The board stores outstanding requests in SQLite, including when their destination is offline. A sender retries failed deliveries. A crash after sending can cause a duplicate notification. Only the first answer to a request takes effect. While waiting, `show` exposes the destination, attempt count and delivery time in `request`.

Other session hosts can use the authenticated JSON API. Poll `POST /v1/next_notification` with `{"destination":"session:maya"}`. A result of `null` means there is nothing to deliver. Present the question, then send its ID as `request` and the same `destination` to `POST /v1/ack_notification`. Submit the human's `text`, `author` and `request` to `POST /v1/answer`.

## Agent CLI

Run `./herd-ctrl commands --json` to discover global options, subcommands, arguments, and required alternatives. The catalog comes from the CLI parser and works offline. For example, the `done` entry exposes the choice between `--result` and `--result-file` and the `HERD_CTRL_CLAIM` fallback for `--claim`.

For multiline text, choose one input per command. These examples assume the worker has claimed task 41 and set `HERD_CTRL_CLAIM`. Use the completion or failure command that matches the outcome.

```sh
./herd-ctrl note 41 --file - < handoff.md
./herd-ctrl done 41 --result-file summary.md
./herd-ctrl fail 41 --reason-file failure.txt
```

All three file options accept a path on the calling machine or `-` for stdin. The CLI preserves UTF-8 text, including indentation and trailing newlines. HTTP workers send the text in the request body, which has a 1 MiB limit including JSON encoding.

Board errors can include a `hint` on stderr. A lost lease yields the same recovery guidance locally and over HTTP.

```json
{"error":"claim_lost","message":"claim on task 41 is invalid or expired","hint":"Stop this attempt. Run herd-ctrl show 41 --json on the same board."}
```

## Worker contract

- `claim --json` returns one object or `null` when the queue has no eligible work. An idle worker can sleep briefly before polling again. Each live worker should renew before its deadline and use the returned deadline for its next renewal. The default lease is 300 seconds. Accepted durations are 1–86,400 seconds.
- A process that dies leaves its task available for takeover after the deadline. A new claim gets a fresh token. Renewing, settling, or posting a worker note with an invalid or expired token returns `claim_lost`. Stop processing that attempt. External work that can run twice, such as opening a pull request, needs its own idempotency check.
- `show ID --json` includes the instruction, state, current lease, result or failure reason, each prerequisite and its state, and chronological notes. Workers can read the previous attempt's notes after takeover. Only the winning claim response contains the token.
- `list --ready` uses the same eligibility rule as `claim`. The board reports `open`, `running`, `waiting_for_human`, `done`, and `failed`. An expired task can still have state `running` and `ready: true` until a new worker takes it. Every prerequisite must be `done`. Failed prerequisites hold dependent work until retried successfully.
- `--claim TOKEN` overrides `HERD_CTRL_CLAIM`. Worker notes with a claim are attributed to its holder. Operators can append a note without a claim using `--author NAME`. Names identify participants for the log. Access to the local file or shared server token grants board-wide operator access.
- Add `--json` to any task command for one JSON result on stdout. Board errors exit with status 1 and write a JSON object containing `error` and `message` to stderr. To install the command on PATH, use `pip install .` in a virtual environment.


## Connect to the shared Render board

The server is `https://pastor-taskboard.onrender.com`. Ask a board operator for the shared **board token** through a private channel. It grants board-wide access, including creating and changing tasks. Workers can use the HTTP API with just the URL and token. The optional CLI also requires a copy of the herd-ctrl code.

In Bash or Zsh, run this once per shell. Paste the token at the hidden prompt. For unattended workers, supply the same two environment variables through the worker's secret store.

```sh
export HERD_CTRL_URL=https://pastor-taskboard.onrender.com
export HERD_CTRL_TOKEN="$(python3 -c 'from getpass import getpass; print(getpass("Board token: "))')"
```

From `herd-ctrl`, check the connection without claiming any work.

```sh
./herd-ctrl list --ready --json
```

Or run this from any directory with curl. The API accepts JSON via POST. An authenticated request returns HTTP 200 and a JSON array. An empty array means there are no ready tasks. HTTP 401 means the board token is missing or incorrect.

```sh
printf 'Authorization: Bearer %s\n' "$HERD_CTRL_TOKEN" | curl --silent --show-error --fail-with-body \
  --user-agent 'OpenAI File Downloader, XaiImageApiFetch/1.0' \
  --header @- --header 'Content-Type: application/json' \
  --data '{"ready":true}' "$HERD_CTRL_URL/v1/list"
```

When ready to take real work, run `./herd-ctrl claim --worker colleague-laptop --json`. Save the returned `claim` in `HERD_CTRL_CLAIM` for updates to that task. A response of `null` means the queue is idle.

## Manage the Render deployment

The existing service follows the `main` branch of `jcllobet/pastor-ai`. Push herd-ctrl changes to `origin/main` to deploy them. Render runs one Python instance in Frankfurt and stores SQLite at `/var/data/board.sqlite3` on a 1 GB persistent disk. Check deployment status in the [service dashboard](https://dashboard.render.com/web/srv-dc0f3lm1egvs73fnvj80).

The existing Blueprint stores the board token as `TASKBOARD_TOKEN`. Operators can retrieve it under [Environment](https://dashboard.render.com/web/srv-dc0f3lm1egvs73fnvj80/env). Give colleagues this board token. Keep the Render account API key private. To revoke a shared token, change that secret in Render, deploy the change, and update every authorized worker.

To host a separate instance, use the [Blueprint deployment form](https://render.com/deploy?repo=https://github.com/jcllobet/pastor-ai), select a workspace with billing enabled, grant Render access to this private GitHub repository, and apply the [Blueprint](../render.yaml). Render generates a token for the new service. Use its assigned HTTPS URL and token when configuring its workers.

## Workers on other machines

One machine owns the SQLite file. Run the optional HTTP server on that machine and connect workers to it over an SSH tunnel or HTTPS reverse proxy. The server binds to loopback by default.

```sh
export HERD_CTRL_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
./herd-ctrl --db /absolute/path/board.sqlite3 serve --port 8100
```

Give each trusted worker the same `HERD_CTRL_TOKEN` through its environment. With the tunnel or proxy in place, set `HERD_CTRL_URL` to its base URL. The CLI then sends the same commands over HTTP. An explicit global `--db PATH` selects a local file. Direct HTTP clients can POST a JSON object to `/v1/<command>` with `Authorization: Bearer <board token>`. For example, POST `{"worker":"agent-b","lease":300}` to `/v1/claim`. The returned task claim authorizes later worker operations on that task. HTTP 409 with `claim_lost` signals an expired or replaced claim.

## Implementation and verification

[store.py](herd_ctrl/store.py) contains the schema and all state transitions. Claim selection and assignment use a short SQLite write transaction. Claimed operations validate ownership and expiry under the same write lock as the change. The database owner's clock determines expiry. Prerequisites can only reference existing tasks when a new task is created, so cycles cannot form. The HTTP server and CLI call the same operations.

The suite races twenty CLI processes, kills a worker, waits for real lease expiry, rejects its stale writes after takeover, and verifies dependent readiness. It also exercises failure and retry, rollback of invalid dependencies, and authenticated HTTP workers sharing a queue with local workers.
