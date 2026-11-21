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
./taskboard claim --worker agent-a --lease 300 --json
```

The last command returns the task ID, instruction, worker, secret `claim`, and `deadline_ms` (Unix time in milliseconds). On a new board the fix is task 1. Use the returned ID in an existing board. Save the claim from that response in the worker's environment.

```sh
export TASKBOARD_CLAIM='<claim from the response>'
./taskboard note 1 "Reproduced with a slow payment response."
./taskboard renew 1 --lease 300
./taskboard done 1 --result "Fixed in abc123. Checkout test passes."
unset TASKBOARD_CLAIM
./taskboard list --ready
./taskboard show 1
```

Task 2 is now ready. To report a failure, use `fail ID --reason TEXT` with the current claim. An operator can use `reopen ID --as human` to retry. Notes and previous results stay in the task history. Reopening finished work requires all its direct dependents to be open, so an operator cannot silently invalidate work already underway or finished.

## Ask a human

A worker with a live claim can pause a task for a decision. Choose one of these routes.

| Destination | Worker command | Setup |
| --- | --- | --- |
| Slack | `./taskboard ask 1 "Local date or UTC?"` | Set `TASKBOARD_SLACK_WEBHOOK_URL` on the server (a Render environment secret) and restart it. The webhook posts the question and a CLI reply command. |
| T3 | `./taskboard ask 1 "Local date or UTC?" --session maya` | On Maya's machine, run `./taskboard listen --session maya --thread THREAD_ID` in a separate terminal. Inside a thread's environment, you can omit `--thread` to use `T3CODE_THREAD_ID`. |

Use one session name per thread. The T3 listener queues the request in the existing thread. Its agent reads the question from the board, asks the human, and submits their reply. Give both the listener and the receiving agent access to the same board, including `TASKBOARD_TOKEN` for a hosted board.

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
- `claim --json` returns one object or `null` when the queue has no eligible work. An idle worker can sleep briefly before polling again. Each live worker should renew before its deadline and use the returned deadline for its next renewal. The default lease is 300 seconds. Accepted durations are 1–86,400 seconds.
- A process that dies leaves its task available for takeover after the deadline. A new claim gets a fresh token. Renewing, settling, or posting a worker note with an invalid or expired token returns `claim_lost`. Stop processing that attempt. External work that can run twice, such as opening a pull request, needs its own idempotency check.
- `show ID --json` includes the instruction, state, current lease, result or failure reason, each prerequisite and its state, and chronological notes. Workers can read the previous attempt's notes after takeover. Only the winning claim response contains the token.
- `list --ready` uses the same eligibility rule as `claim`. The board reports `open`, `running`, `waiting_for_human`, `done`, and `failed`. An expired task can still have state `running` and `ready: true` until a new worker takes it. Every prerequisite must be `done`. Failed prerequisites hold dependent work until retried successfully.
- `--claim TOKEN` overrides `TASKBOARD_CLAIM`. Worker notes with a claim are attributed to its holder. For unclaimed notes, answers, and reopens, declare `--as human`, `--as agent --name NAME`, or `--as automation --name NAME`. Humans can supply a name with `--name` (alias `--author`), otherwise the display name is `operator`. These declarations describe the event; the shared-token board does not verify personal identities. Access to the local file or shared server token grants board-wide operator access.
- Add `--json` to any task command for one JSON result on stdout. Board errors exit with status 1 and write a JSON object containing `error` and `message` to stderr. To install the command on PATH, use `pip install .` in a virtual environment.

## Connect to the shared Render board

The server is `https://pastor-taskboard.onrender.com`. Ask a board operator for the shared **board token** through a private channel. It grants board-wide access, including creating and changing tasks. Workers can use the HTTP API with just the URL and token. The optional CLI also requires a copy of the taskboard code.

In Bash or Zsh, run this once per shell. Paste the token at the hidden prompt. For unattended workers, supply the same two environment variables through the worker's secret store.

```sh
export TASKBOARD_URL=https://pastor-taskboard.onrender.com
export TASKBOARD_TOKEN="$(python3 -c 'from getpass import getpass; print(getpass("Board token: "))')"
```

From `taskboard`, check the connection without claiming any work.

```sh
./taskboard list --ready --json
```

Or run this from any directory with curl. The API accepts JSON via POST. An authenticated request returns HTTP 200 and a JSON array. An empty array means there are no ready tasks. HTTP 401 means the board token is missing or incorrect.

```sh
printf 'Authorization: Bearer %s\n' "$TASKBOARD_TOKEN" | curl --silent --show-error --fail-with-body \
  --user-agent 'OpenAI File Downloader, XaiImageApiFetch/1.0' \
  --header @- --header 'Content-Type: application/json' \
  --data '{"ready":true}' "$TASKBOARD_URL/v1/list"
```

When ready to take real work, run `./taskboard claim --worker colleague-laptop --json`. Save the returned `claim` in `TASKBOARD_CLAIM` for updates to that task. A response of `null` means the queue is idle.

## Manage the Render deployment

The existing service follows the `main` branch of `jcllobet/pastor-ai`. Push taskboard changes to `origin/main` to deploy them. Render runs one Python instance in Frankfurt and stores SQLite at `/var/data/board.sqlite3` on a 1 GB persistent disk. Check deployment status in the [service dashboard](https://dashboard.render.com/web/srv-dc0f3lm1egvs73fnvj80).

Operators can retrieve `TASKBOARD_TOKEN` under [Environment](https://dashboard.render.com/web/srv-dc0f3lm1egvs73fnvj80/env). Give colleagues this board token. Keep the Render account API key private. To revoke a shared token, change `TASKBOARD_TOKEN` in Render, deploy the change, and update every authorized worker.

To host a separate instance, use the [Blueprint deployment form](https://render.com/deploy?repo=https://github.com/jcllobet/pastor-ai), select a workspace with billing enabled, grant Render access to this private GitHub repository, and apply the [Blueprint](../render.yaml). Render generates a token for the new service. Use its assigned HTTPS URL and token when configuring its workers.

## Workers on other machines

One machine owns the SQLite file. Run the optional HTTP server on that machine and connect workers to it over an SSH tunnel or HTTPS reverse proxy. The server binds to loopback by default.

```sh
export TASKBOARD_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
./taskboard --db /absolute/path/board.sqlite3 serve --port 8100
```

Give each trusted worker the same `TASKBOARD_TOKEN` through its environment. With the tunnel or proxy in place, set `TASKBOARD_URL` to its base URL. The CLI then sends the same commands over HTTP. An explicit global `--db PATH` selects a local file. Direct HTTP clients can POST a JSON object to `/v1/<command>` with `Authorization: Bearer <board token>`. For example, POST `{"worker":"agent-b","lease":300}` to `/v1/claim`. The returned task claim authorizes later worker operations on that task. HTTP 409 with `claim_lost` signals an expired or replaced claim.

## Implementation and verification

[store.py](taskboard_core/store.py) contains the schema and all state transitions. Claim selection and assignment use a short SQLite write transaction. Claimed operations validate ownership and expiry under the same write lock as the change. The database owner's clock determines expiry. Prerequisites can only reference existing tasks when a new task is created, so cycles cannot form. The HTTP server and CLI call the same operations.

The suite races twenty CLI processes, kills a worker, waits for real lease expiry, rejects its stale writes after takeover, and verifies dependent readiness. It also exercises failure and retry, rollback of invalid dependencies, and authenticated HTTP workers sharing a queue with local workers.
