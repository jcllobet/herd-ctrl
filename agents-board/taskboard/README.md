# Python taskboard

One SQLite file coordinates independent workers. The oldest eligible task goes to the first worker that claims it. Workers leave notes, renew their leases, and report success or failure. Run the CLI directly with Python 3.9+ and its standard library.

## Try it

From this directory, the following commands create a board in `.taskboard.sqlite3`. For workers launched from different directories, export the same absolute `TASKBOARD_DB` path in each process.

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

Task 2 is now ready. To report a failure, use `fail ID --reason TEXT` with the current claim. An operator can use `reopen ID` to retry. Notes and previous results stay in the task history. Reopening finished work requires all its direct dependents to be open, so an operator cannot silently invalidate work already underway or finished.

## Agent CLI

Run `./taskboard commands --json` to discover global options, subcommands, arguments, and required alternatives. The catalog comes from the CLI parser and works offline. For example, the `done` entry exposes the choice between `--result` and `--result-file` and the `TASKBOARD_CLAIM` fallback for `--claim`.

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

- `claim --json` returns one object or `null` when the queue has no eligible work. An idle worker can sleep briefly before polling again. Each live worker should renew before its deadline and use the returned deadline for its next renewal. The default lease is 300 seconds. Accepted durations are 1–86,400 seconds.
- A process that dies leaves its task available for takeover after the deadline. A new claim gets a fresh token. Renewing, settling, or posting a worker note with an invalid or expired token returns `claim_lost`. Stop processing that attempt. External work that can run twice, such as opening a pull request, needs its own idempotency check.
- `show ID --json` includes the instruction, state, current lease, result or failure reason, each prerequisite and its state, and chronological notes. Workers can read the previous attempt's notes after takeover. Only the winning claim response contains the token.
- `list --ready` uses the same eligibility rule as `claim`. Stored states are `open`, `running`, `done`, and `failed`. An expired task can still have stored state `running` and `ready: true` until a new worker takes it. Every prerequisite must be `done`. Failed prerequisites hold dependent work until retried successfully.
- `--claim TOKEN` overrides `TASKBOARD_CLAIM`. Worker notes with a claim are attributed to its holder. Operators can append a note without a claim using `--author NAME`. Names identify participants for the log. Access to the local file or shared server token grants board-wide operator access.
- Add `--json` to any task command for one JSON result on stdout. Board errors exit with status 1 and write a JSON object containing `error` and `message` to stderr. To install the command on PATH, use `pip install .` in a virtual environment.

## Host on Render

[Deploy the taskboard Blueprint](https://render.com/deploy?repo=https://github.com/jcllobet/pastor-ai/tree/render-taskboard). Select the workspace that should own the service. For this private repository, grant Render's GitHub integration access to `jcllobet/pastor-ai` if prompted.

The [Blueprint](../../render.yaml) runs one paid Python instance in Frankfurt with a 1 GB persistent disk. SQLite lives at `/var/data/board.sqlite3`. Render generates `TASKBOARD_TOKEN` when it creates the service.

Once the deploy is live, copy its HTTPS URL into the worker's `TASKBOARD_URL` and supply the service's `TASKBOARD_TOKEN` from Render's Environment tab via the worker's secret store. Run `./taskboard list --ready --json` on the worker. An empty new board returns `[]`.

## Workers on other machines

One machine owns the SQLite file. Run the optional HTTP server on that machine and connect workers to it over an SSH tunnel or HTTPS reverse proxy. The server binds to loopback by default.

```sh
export TASKBOARD_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
./taskboard --db /absolute/path/board.sqlite3 serve --port 8100
```

Give each trusted worker the same `TASKBOARD_TOKEN` through its environment. With the tunnel or proxy in place, set `TASKBOARD_URL` to its base URL. The CLI then sends the same commands over HTTP. An explicit global `--db PATH` selects a local file. Direct HTTP clients can POST a JSON object to `/v1/<command>` with `Authorization: Bearer <board token>`. For example, POST `{"worker":"agent-b","lease":300}` to `/v1/claim`. The returned task claim authorizes later worker operations on that task. HTTP 409 with `claim_lost` signals an expired or replaced claim.

## Implementation and verification

[store.py](taskboard_core/store.py) contains the schema and all state transitions. Claim selection and assignment use a short SQLite write transaction. Renewal and settlement check task ID, running state, token hash, and deadline inside the write. The database owner's clock determines expiry. Prerequisites can only reference existing tasks when a new task is created, so cycles cannot form. The HTTP server and CLI call the same operations.

```sh
python3 -m unittest discover -s tests -v
```

The suite races twenty CLI processes, kills a worker, waits for real lease expiry, rejects its stale writes after takeover, and verifies dependent readiness. It also exercises failure and retry, rollback of invalid dependencies, and authenticated HTTP workers sharing a queue with local workers.
