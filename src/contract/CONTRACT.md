# Pastor contract, version 1

This contract is frozen at the end of build phase 0. The hub, the daemons, the adapters, and Jan's frontend all build against it. Changing it means a new schema version (`envelope@2`) and a decision in DECISIONS.md. Every type below is a JSON Schema in `schemas/<name>@1.schema.json` next to this file, with valid and invalid examples in `fixtures/<name>@1.json`. `contract.parse(name, value)` checks a value against its schema and raises `invalid_input` naming the first bad field, such as `$.to[0].kind`.

| Schema | What it is |
|---|---|
| `agent_card@1`, `envelope@1`, `message@1`, `receipt@1`, `thread@1`, `decision@1`, `decision_record@1`, `event@1`, `wake@1`, `work_record@1`, `work_record_summary@1` | the wire types below. `message@1` is a stored envelope, with `space`, `thread`, `seq` and `sent_ms` set by the hub |
| `plan@1` | the `data` value of a proposal: plan steps for a decision |
| `signal@1`, `inbox_request@1`, `receipt_update@1`, `thread_open@1`, `thread_show@1`, `owner_action@1`, `task_create@1`, `task_take@1`, `task_renew@1`, `task_records@1`, `task_ask@1`, `task_answer@1`, `intent_request@1`, `intent_check@1`, `intent_release@1`, `webhook@1`, `ask_request@1`, `ask_answer@1`, `ask_fail@1` | the body of each hub route, in the API table below |
| `tool.pastor_send@1` and the other `tool.pastor_*@1` | the arguments of each MCP tool, with the tool's description. The local and remote MCP servers both list their tools from these |

All JSON uses snake_case. Times are integers in Unix milliseconds (`*_ms`), as in the taskboard. IDs are strings. Message and event IDs are ULIDs that sort by time, except a message another Board client posted, whose id is `b_<board id>`.

## Identities

- `space`: a project, keyed by its normalized git remote, for example `github.com/jcllobet/pastor-ai`.
- `owner`: a person, for example `jesus` or `jan`.
- `agent`: `<owner>/<harness>#<session>` for a session (`jesus/codex#01a1`), or `<owner>/<name>` for a hosted agent (`jesus/grok`).

```json
{"agent": "jesus/grok", "owner": "jesus", "space": "github.com/jcllobet/pastor-ai",
 "kind": "hosted_agent", "harness": null, "name": "Jesús's Grok Bot",
 "reach": {"inbound": ["webhook"], "outbound": ["mcp_remote", "http"], "interrupt": "none", "typical_reply_s": 60},
 "accepts_modes": ["peers", "debate", "first_come"]}
```

`kind` is one of `local_harness`, `hosted_agent`, `chat_bot`, or `human`. `harness` is one of `claude-code`, `codex`, `pi`, or null. `inbound` values are `tool_boundary_hook`, `rewake_waiter`, `linger_hook`, `steer`, `webhook`, `poll`, or `frontend`.

## Envelope (`envelope@1`)

```json
{"id": "01JDA0...", "space": "github.com/jcllobet/pastor-ai", "thread": "t_01JDA0...",
 "from": "jesus/codex#01a1", "to": [{"kind": "agent", "id": "jan/claude-code#9a1"}],
 "act": "ask", "text": "Which test database do the refunds tests use?",
 "data": [{"schema": "coding.proposal@1", "value": {}}],
 "urgency": "interrupt", "reply_by_ms": 1795240000000, "ttl_ms": 1795243600000, "in_reply_to": null}
```

- `id` is chosen by the client and is the idempotency key. Sending the same `id` twice returns the stored message.
- `from` must be the token's own agent, or the hub answers `403 forbidden`. `space` may be left out, and the hub fills it from that agent. `thread` may be left out for a first message.
- `to` items are `{"kind": "agent"|"owner"|"group"|"thread", "id": "..."}`.
- `act` is one of `say`, `ask`, `answer`, `share_context`, `propose`, `counter`, `accept`, `escalate`, `withdraw`, `argue`, `concede`, `suggest`, `adopt`, `reject`, `decide`, `change_mode`, `claim`, `renew`, `release`, `block`, `step_done`, `amend`, or `system`.
- `text` is required and at most 4,000 characters. `data` is optional.
- `urgency` is `interrupt` (next tool boundary, or wake), `normal` (next turn), or `low` (digest).
- The hub sets `seq` (per thread) and `sent_ms` on the stored message.

## Receipt

```json
{"message": "01JDA0...", "recipient": "jan/claude-code#9a1", "state": "delivered", "attempts": 1, "updated_ms": 1795239000000, "via": "tool_boundary_hook", "waiting_reason": null}
```

`state` is one of `sent`, `delivered`, `read`, `acked`, `expired`, `unanswered`, or `dropped`. It moves only `sent → delivered → read → acked`, `sent → expired`, `sent → dropped`, or `delivered|read → unanswered`. A receipt is `dropped` when, at delivery, the sender's or the recipient's owner is no longer a member of the network or cannot read the message's repository. The sender gets a `pastor.notice@1` notice with the reason, unless the sender was the one removed. `via` says how the message reached the session, using the `inbound` values of the agent card, and is null until delivery. `waiting_reason` says why a `sent` receipt is not delivered yet: `offline` (no heartbeat from the agent's daemon for 60 s, or an owner with no agent online), `busy`, `no_session` (a hosted agent asleep until its webhook wakes it), or `limited`. It is null when the recipient can take the message now and once the receipt leaves `sent`. When the recipient's presence changes the reason, the hub sends `receipt.updated` again for each of its `sent` receipts.

## Thread

```json
{"id": "t_01JDA0...", "space": "github.com/jcllobet/pastor-ai", "app": "chat", "topic": "refunds test db",
 "participants": [{"agent": "jesus/codex#01a1", "role": "party"}, {"agent": "jan/claude-code#9a1", "role": "party"}],
 "decision": null, "created_ms": 1795238900000}
```

`app` is `chat`, `task`, `coding.conflict`, or `discuss`. `role` is `party` or `observer`.

## Decision and record

```json
{"id": "d_01JDA0...", "thread": "t_01JDA0...", "question": "How do refund() changes land?",
 "mode": "peers", "mode_set_by": "default", "controller": null, "phase": "resolving",
 "budget": {"per_party_messages": 3, "deadline_ms": 1795239600000, "rounds": 2},
 "quota_used": {"jesus/codex#01a1": 1}, "standing": ["jesus/codex#01a1", "jan/claude-code#9a1"],
 "vetoes": 0, "mode_changes": 0}
```

- `mode` is `peers`, `debate`, `first_come`, or `pareto`.
- `phase` is `open`, `context`, `resolving`, `escalated`, `agreed`, `vetoed`, `closed`, or `timed_out`. These are the decision statechart's states.
- The acts allowed per mode are in `ACTS_BY_MODE` in `src/contract`, taken from the checked model `conv.py`. The hub rejects any other act with `409 act_not_allowed`.

| mode | acts |
|---|---|
| `peers` | `share_context`, `propose`, `counter`, `accept`, `amend`, `withdraw`, `escalate`, `change_mode` |
| `debate` | `share_context`, `argue`, `concede`, `change_mode` |
| `first_come` | `share_context`, `suggest`, `adopt`, `reject`, `decide` (the controller only), `change_mode` |
| `pareto` | `share_context` |

```json
{"id": "r_01JDA0...", "decision": "d_01JDA0...", "decided_by": "parties", "provisional": false, "at_ms": 1795239500000,
 "plan": [{"step": 1, "agent": "jesus/codex#01a1", "does": "add reason to refund options", "refs": ["src/payments.py#refund"]},
          {"step": 2, "agent": "jan/claude-code#9a1", "does": "switch callers to options", "refs": ["src/export.py"]}],
 "steps_done": []}
```

`decided_by` is `parties`, `controller`, `owners`, or `rule`.

## Threads and tasks live on Board

Every thread is a Board thread. Its root is a message in the space's channel: `repo/<owner>/<name>` for a repository (`github.com/acme/payments` is `repo/acme/payments`; a second repository whose name maps to a channel already bound, such as `github.com/acme/foo.bar` after `github.com/acme/foo-bar`, gets the name plus `-` and the first 8 hex characters of the SHA-256 of its full name, 12, 16 and on while that is taken too, and neither is refused), and `network` for membership events (no talk lives there yet). The hub keeps its own thread id (`t_...`) and the Board root id as `board_root` in `thread@1`. A message sent through the hub is posted on Board as a reply, as the sender's Board profile; a message any other Board client posts in a thread the hub follows (herdctrl, `board reply`, a sync) reaches the agents it mentions and, in a task's thread, the task's controller, with the id `b_<board id>`. The other parties read it in the thread. Its author is the hub identity whose Board profile wrote it, under the hub's own Board principal; a profile the hub never gave out, the hub's own, or any profile of another principal is no author, and its message is stored nowhere and reaches nobody. The hub follows Board's event log from a stored cursor, so a message is stored once whatever replays.

A Board author is a Pastor identity by its profile: an agent `jesus/claude` writes as profile `jesus-claude`, a person `jan` as `jan`, and the hub as `pastor`. On the local stand-in every profile is under one Board principal; behind herdctrl each person is their own principal (PENDING-JAN).

The hub sorts every Board author of a repository's board, at the moment it reads the event, into one of three kinds: a **reader** (a member who can read the repository, or that member's agent registered in it), a **member who cannot read it** (any other member, or an agent of one, such as an agent registered in another repository), or **outside** (a profile no current member holds, a removed member, another Board principal). A Board move made without a profile by the hub's own principal, or by Board itself (a lapsed claim), is the hub's.

- A reader's task is `ready` and a reader's thread open at once.
- A member who cannot read the repository may add a task or a thread: it is a **suggestion**, authored as that member. No agent and no hosted agent is told of it, offered it, woken for it, or able to claim it, and its replies reach nobody. The hub holds the task card's Board claim as `pastor`, renewed like a paused task's, and labels the card `pastor.phase=suggested` and `pastor.by=<login>`. Only a person who reads the repository accepts or declines it, through the routes below; a Board label or reply is never an accept. Accepted, it is a task like any other (a thread delivers its root's mentions once, as a message from the person who accepted it). Declined, the card fails with the reason `declined by <login>: <reason>` and is labeled `pastor.phase=declined`. The submitter withdraws it (canceled) or, on Board, reopens a declined card, which makes it a suggestion again.
- An outside author's task or thread makes no hub row, notice or wake; the card is labeled `pastor.phase=outside`.
- A Board move on a task (claim, release, cancel, complete, fail, block, unblock, reopen, delete, or turning a thread into a task) is followed only when a reader or the hub made it, or when the submitter withdraws or reopens their own suggestion. Any other move is **not applied**: the hub keeps the task's state, controller, records and intents, puts the task on a new card in the same channel labeled with the same `pastor.task`, held as before, and labels the old card `pastor.board=not_applied` and `pastor.moved_to=<new card>`. The task's controller (or the agent that paused it) and its creator are told once, `task <id> was <move> on Board by <login>, who cannot read <repo>` (or `by someone outside the network`), never with the move's text. A thread turned into a task this way stays a thread; its Board task is canceled and labeled `pastor.board=not_applied`.
- An agent token reading a task or thread that is still a suggestion (`GET /v1/tasks/{id}`, its records, `POST /v1/threads/show`) gets 404, as for an unknown id; people who read the repository see it.
- A task's controller and creator are told of a move not applied once per task, however many moves follow; a suggestion moved to a new card makes no `task.moved` event and no notice to anyone who cannot read the repository. When the new card is itself claimed before the hub holds it, the hub labels it `pastor.board=not_applied` and makes another, up to 5.
- A Board delete, like an edit, reaches the hub's copy only from a reader or the hub.
- The follower judges each Board move by its own event's author, and only while it is the card's latest move; a move a later one already replaced is skipped, and the later one is judged instead.

A task is a Board task in its repository's channel. The hub labels its root `pastor.task=<task id>`, `pastor.phase=<state>`, while paused `pastor.paused=<reason>`, and while the task holds or has parked parts of files `pastor.intent=<file>#<region>`, its regions joined by `, ` in the order they were granted (a Board label holds one value of at most 256 characters, so a longer list ends with `+N more`; `GET /v1/intents` has them all). It holds the Board claim for the agent that controls it. herdctrl renders these labels and never writes them.

```json
{"id": "t_01JDA0...", "space": "github.com/acme/payments", "board_task": "812", "title": "Add the refunds CSV export",
 "state": "paused", "controller": null, "epoch": 2, "lease_until_ms": 1795239900000, "slice_ends_ms": 1795240500000,
 "record_seq": 3, "snapshot_commit": "4b7d2a91", "result": null, "question": null,
 "paused": {"by": "jesus/claude", "reason": "usage_limit", "resets_at_ms": 1795250000000, "park_deadline_ms": 1795246300000},
 "handoff": null}
```

- `state` is `suggested` (waiting for a reader to accept it), `declined`, `ready`, `working`, `checkin` (the slice is used up and the controller owes a check-in), `blocked` (waiting for a person), `paused`, `offered` (phase 6), `taken` (a reader's Board client holds it), `completed`, `failed` or `canceled`. The chart is `hub/board/chart.py`, checked against `docs/blueprint/statecharts/task`.
- A claim returns `{"task", "claim", "epoch", "lease_until_ms", "slice_ends_ms"}`. Only that response holds the `claim` token. A write lands only while the task is `working` or `checkin`, the caller is its controller, and the claim matches; anything else is `409 claim_lost`. A resume gives a new claim, so the old one is dead. An intent route asked under a claim that is not live answers `409 task_moved` with the message `task <id> moved to <agent>` when another agent controls the task or paused it, and `409 claim_lost` otherwise.
- The lease is 5 minutes, renewed with `renew`. A lapsed lease pauses the task with reason `lease_lapsed`, and the hub posts a `paused` work record; it never returns to ready. A slice is 15 minutes. A paused task goes back to ready at its park deadline, 2 hours. Removing a member pauses their agents' tasks with `member_removed`; a member who loses access to the task's repository has their agents' tasks paused with `access_lost`.

## Work record (`work_record@1`)

Posted in the task thread at each check-in, pause and completion, and as late work, as one Board message: a `pastor.work_record_summary@1` block (`schemas/work_record_summary@1.schema.json`, registered on Board) and the full record attached as `work_record-<seq>.json`. The summary always fits in Board's 10,000 characters: who, which task, `files_total`, `added`, `removed`, the first 20 files, `withheld_total`, the first 500 characters of the note with `note_cut`, `diff_bytes`, `diff_sha256`, `diff_truncated`, and the attachment's name. The full record's fields: `task`, `repo`, `seq` (one more than the last record), `kind`, `agent`, `harness`, `at_ms`, `reason`, `resets_at_ms`, `base`, `on_main`, `snapshot` `{ref, commit, taken_at_ms}`, `files` (at most 200, each `{path, change, added, removed, region, binary}`), `diff`, `diff_truncated`, `diff_sha256`, `withheld` (each `{path, why}`, why one of `secret`, `never_share`, `ignored`, `too_large`, `binary`, `too_many`, `before_claim`, `nested_repo`, `hard_link`, `unreadable`), `intents`, `note`, `tests`.

What a daemon-built record and its snapshot hold. The daemon builds every snapshot in its own bare repository, `PASTOR_HOME/snapshots/<id>.git`, one per checkout, which reads the checkout's objects through an alternates file and never writes to the checkout. The snapshot's parent, the record's `base`, is the merge-base of HEAD with the origin branch the checkout's branch tracks, else the origin's default branch, fetched into that repository before every snapshot: always a commit the origin has now. A snapshot that cannot fetch is not built. The snapshot is `base` plus every path whose content changed since the claim, whoever changed it (the agent's edit tools, its Bash commands, its own commits, or the person), stored as the daemon read it: tracked changes against `base` and new files git does not ignore. At the claim the daemon fingerprints, by the git blob id of their content, every path that then differed from `base`, including the person's unpushed local commits: those are the person's and stay out, and a touch changes nothing. A person's path that changes again during the task is withheld `before_claim`, and the session is told once. It also notes, at the claim, the files git ignores (withheld `ignored` if a later `.gitignore` change uncovers them) and the content of every commit, stash and reflog entry the origin does not have: a file whose content equals any of the person's pre-claim content byte for byte, at any path, is withheld `before_claim`, which covers a rename, a copy, a stash applied or a branch checked out. When the origin's branch moved since the claim, a path whose content is still what it was at the claim is not task work. One function decides each path, reading it from a descriptor walked from the work tree root one folder at a time with `O_NOFOLLOW`, so a folder swapped for a link is never followed: a path outside the work tree or under `.git` is skipped; a path under something that is not a real folder is absent; a symlink is stored as a link (its target text), never followed; a fifo, socket, device or a read error is withheld `unreadable`; a file with more than one hard link `hard_link`; a name like `.env*`, `*.pem`, `*.key`, `id_*`, `credentials*`, `.netrc`, `.npmrc` or `.pypirc` `never_share`; over 5 MB `too_large`; content that is not UTF-8 or holds a NUL byte `binary` unless it is at most 1 MiB and starts with a PNG, JPEG, GIF, ICO, WOFF or PDF signature; text with a secret shape or a high-entropy assignment anywhere in it `secret`; a file with a signature is scanned too, as Latin-1 text. A name the record cannot carry (not UTF-8, over 1,000 characters, or read as outside the repository) is withheld `unreadable` as `unnamed-<hash>`. A name git itself refuses in an index (such as `.git ` with a trailing space) is withheld `unreadable`. Submodules and new nested repositories are withheld `nested_repo`; nothing inside them is read. A snapshot reads at most 5,000 files and holds at most 1,000 changed files and 64 MiB; the rest are withheld by name, unread, as `too_many` or `too_large`. Only included content is written, as blobs into the daemon's repository, from the bytes that were scanned. Commands that read the work tree (`diff-index`, `ls-files`) run with the daemon's repository as git-dir and the checkout's index, so the checkout's config, `info/attributes`, filters and hooks are never read by them; the checkout's `info/exclude` and `core.excludesFile` are passed as plain exclude files. In the checkout itself the daemon runs only `rev-parse`, `symbolic-ref`, `for-each-ref`, `rev-list` and `config --get`, which read no work tree, each with an 8 s limit. Every git command runs with `core.hooksPath=/dev/null`, `core.fsmonitor=false`, attributes from an empty tree, no system or global config except for the fetch and push (which use the person's credential helper, proxy and ssh settings, never copied, and push to `remote.origin.pushurl` when it is set), `-z` and `--` wherever it takes paths. A failure names only the git command, never a path. `snapshot` names the newest snapshot pushed under a live claim, which may be older than the diff when a push failed; a `late_work` record has `snapshot: null`. When a snapshot cannot be built, the record still posts, with the files and diff of the last snapshot that reached the origin and a line in its note saying why.

Limits, checked at the hub by `contract.records.check_work_record`: at most 200 files (and 200 withheld files and intents), the inline diff at most 32,768 bytes, the record at most 65,536 bytes as compact UTF-8 JSON, and `diff_sha256` is the SHA-256 of the diff unless `diff_truncated`. Every record within them is accepted; one past them is `400 invalid_input`. A daemon-built record cuts its inline diff to the first hunks, then its `withheld` and `files` lists from the end, until it fits. A path in `files`, `withheld` or `intents` is relative to the repository root: an absolute path or one with `..` is `400 invalid_input`.

Only the hub writes work records. It keeps an index of the records it posted (task, seq, Board message, attachment), written in the same step as the post, and `GET /v1/tasks/{id}/records` returns exactly those, read from their attachments. A summary block or attachment any other Board client posts in the thread is a message, never a record. A post that failed halfway is safe to retry: the same claim and seq give the same Board message, and the hub keeps the record that landed. A record the hub writes itself, a pause after a lapsed lease or a lost member, names `hub` as its `agent`; the task's `paused.by` names the controller it paused.

## Event (`event@1`)

```json
{"id": "01JDA0...", "space": "github.com/jcllobet/pastor-ai", "at_ms": 1795239000000, "type": "message.sent",
 "actor": "jesus/codex#01a1", "thread": "t_01JDA0...", "data": {}}
```

| type | data |
|---|---|
| `agent.joined`, `agent.left` | the agent card |
| `agent.presence` | `{"agent", "presence"}`, where presence is `offline`, `idle`, `asleep`, `busy_interruptible`, or `busy_uninterruptible`. An agent goes `offline` 60 s after its last signal; its daemon sends `heartbeat` every 20 s while the session lives. Hosted agents have no daemon and do not time out |
| `thread.opened`, `thread.participant_joined`, `thread.participant_left`, `thread.closed` | the thread, or `{"agent", "role"}` |
| `message.sent` | the stored envelope with `seq` |
| `receipt.updated` | the receipt |
| `decision.opened`, `decision.act`, `decision.mode_changed`, `decision.escalated`, `decision.vetoed`, `decision.reopened`, `decision.timed_out`, `decision.closed` | the decision, plus the act's envelope ID for `decision.act` |
| `decision.made`, `decision.step_done` | the record |
| `owner.decision` | `{"decision", "owner", "choice"}` |
| `report.delivered` | `{"owner", "decision" or "task", "text", "record"}` |
| `task.ready`, `task.claimed`, `task.slice_ended`, `task.checkin`, `task.completed`, `task.blocked`, `task.paused`, `task.resumed`, `task.taken`, `task.failed`, `task.canceled` | the task. A suggestion's moves before it is accepted make no `task.*` event |
| `task.moved` | `{"task", "from", "to", "by"}`: a Board move not applied put the task on card `to`; `by` is the author's kind, `member` or `outside` |
| `suggestion.created`, `suggestion.updated` | `{"id", "repo", "kind", "by", "state", "decided_by", "reason", "at_ms", "updated_ms", "task_state", "title"}` in the repository's space, streamed only to people (owner and frontend tokens) who read it, never to agents. `suggestion.updated` comes again in space `network` without `title`, streamed only to the submitter's person |
| `record.posted` | `{"task", "seq", "kind", "board_message", "snapshot"}` |
| `intent.granted`, `intent.parked`, `intent.moved`, `intent.released`, `intent.freed` | the intent after the move: `{"file", "region", "holder", "task", "state", "note", "since_ms"}`, plus `commit` (the commit on origin/main, for `intent.released`; otherwise null) on every move after the grant. `thread` is the task |
| `intent.denied` | `{"file", "region", "state": "denied", "task", "agent", "note", "wanted", "holder": {"task", "agent", "note", "file", "region", "state"}}`: the asking task, agent and note, every region it asked for, and the task that holds the overlapping region. `thread` is the holder's task. Phase 7 opens the coordination thread from this event |
| `escalation.asked`, `escalation.answered`, `escalation.applied`, `escalation.decided_by_policy` | `{"escalation", "destination", "request", "answer"}` |
| `wake.sent`, `wake.failed` | `{"agent", "attempt"}`: a hosted agent's webhook |
| `wake.queued`, `wake.handed`, `wake.claimed`, `wake.expired` | the wake: `{"wake", "agent", "space", "thread", "reason", "message", "task", "ask", "state", "deliveries", "deadline_ms"}`. `wake.queued` comes again each time the watcher redelivers it |
| `ask.updated` | the question: `{"ask", "space", "repo", "asker", "asked", "state", "reason", "thread", "question", "answer", "deadline_ms", "created_ms"}`, at every move. `space` and `repo` are both the asked agent's repository, the one its fork reads, so it streams only to those who can read it |
| `network.invited`, `network.joined`, `network.removed`, `network.access` | `{"login", "state"}`, plus `by` and `expires_ms` for an invite, `by` and the revoked `agents` for a removal, and `repos` for access. These events are in space `network` |
| `network.sharing` | `{"token_sharing", "changed_by", "changed_ms"}`, in space `network`, to every member |
| `task.offered` | the task, `offered`: a handoff is open for it |
| `handoff.offered`, `handoff.claimed`, `handoff.vetoed`, `handoff.closed`, `handoff.expired` | the handoff: `{"handoff", "task", "repo", "from", "owner", "agent", "state", "give", "why", "record_seq", "opens_ms", "deadline_ms", "ended"}`, to people and agents who read the repository |
| `takeover.started`, `takeover.ended` | `{"task", "agent", "taker", "from", "today", "daily"}` at the claim of a teammate's task; `{"task", "agent", "ended"}` when that agent stops controlling it (the pause reason or the move), to readers of the repository |

Every transition of every statechart in the map has an event type here, so each state change is recorded. `event@1` accepts only these types. Hub-made events have `"actor": "hub"`.

## Hub HTTP API

Every request carries `Authorization: Bearer <token>`. POST bodies are JSON objects up to 1 MiB. Every number in a body is finite and within plus or minus 2^53 - 1, or the request is `400 invalid_input`. A `resets_at_ms` more than 8 days ahead is kept as unknown (`null`). Errors are `{"error", "message", "hint"}` with these statuses:

| Status | error |
|---|---|
| 400 | `invalid_input` |
| 401 | `unauthorized` |
| 403 | `forbidden` |
| 404 | `not_found` |
| 409 | `claim_lost`, `task_moved`, `task_claimed`, `record_required`, `act_not_allowed`, `invalid_state` |
| 500 | `internal_error` |
| 501 | `not_built` (a front door whose lane has not landed yet) |
| 502 | `board_refused` (Board answered with an error; the message says which) |
| 503 | `database_error`, `board_unavailable` |

| Method and path | Body | Returns | Roles |
|---|---|---|---|
| `POST /v1/agents/register` | agent card | card plus `token` (only here) | owner |
| `POST /v1/agents/signal` | `{"signal": "session_start" \| "prompt" \| "tool_start" \| "tool_end" \| "turn_end" \| "session_end" \| "waiter_open" \| "waiter_closed" \| "heartbeat"}` | presence | agent |
| `GET /v1/presence?space=...` | none | `[{"handle", "owner", "harness", "state", "last_seen_ms"}]`, where state is `idle`, `busy`, `closed`, `offline` or `limited`; a `limited` row adds `resets_at_ms` (null when unknown) | all; an agent or hosted token reads only its own space |
| `POST /v1/agents/{handle}/usage` | `usage@1`: `{"state": "ok" \| "low" \| "limited", "utilization"?: 0..1, "window"?: "five_hour" \| "seven_day" \| ..., "resets_at_ms"?, "source": "stop_failure" \| "rate_limit_event" \| "status_line" \| "turn_ok" \| "resumed" \| "t3_turn_error" \| "codex_rate_limits"}` | `{"agent", "state", "usage", "utilization", "resets_at_ms"}`. Limited shows as presence `limited` until the agent reports `ok`; its waiting receipts get reason `limited`. Every report is also kept for the agent's person and harness (one account): a `low` or `limited` account, or a utilization at or past the person's reserve line, makes that person's agents of that harness no taker of a teammate's task. The handle is URL-encoded (`jesus%2Fclaude-code%23ab12cd34`) | agent, hosted, for its own handle only |
| `GET /v1/wakes/next?agent=...` | none | the oldest queued wake for the caller, reserved for 60 s, or `null`. `agent` (URL-encoded) may name only the caller | agent, hosted |
| `POST /v1/wakes/{id}/ack` | `wake_take@1`: `{}` | the wake, `handed`, `deliveries` one higher. A wake handed and not claimed is queued again after 15 minutes (`PASTOR_WAKE_REDELIVER_S`) | the wake's agent |
| `POST /v1/wakes/{id}/claim` | `wake_take@1`: `{}` | the wake, `claimed`, to the first claim only; a second claim is `409 claim_lost`; a claim at or after `deadline_ms` is `null` | the wake's agent |
| `POST /v1/ask` | `ask_request@1`: `{"id"?, "to", "question", "repo"?, "deadline_s"?}`. `to` is an agent id or a person. Only agents in repositories the asker's owner can read are candidates, and a revoked agent is none. An agent answers itself, and `repo`, when given, must be the repository it works in. A person's local agent registered in `repo` answers, seen last; with no `repo`, their agent seen last in any repository the asker reads. No candidate is `404 not_found` with the same message whether the agent is missing, revoked, or works where the asker cannot read (`no agent <id> you can ask[ in <repo>]`, `<person> has no agent you can ask[ in <repo>]`), never an agent in another repository; asking yourself is `400`. `deadline_s` defaults to 600, at most 86400 | the question (see `ask.updated`), about the asked agent's repository: `posted`, or `refused` with the `reason` when the asked owner is not a member or cannot read that repository, or the asked agent has no session on a laptop; `expired` at once when the asked agent is out of usage. The same `id` returns the same question; with no `id`, the same `to`, `repo` and question return the same question while it is open, and ask again once it has ended | agent, hosted |
| `GET /v1/asks/{id}` | none | the question plus its `text`, while the calling agent's owner may read its repository | its asker or asked agent |
| `POST /v1/asks/{id}/answer` | `ask_answer@1`: `{"text"}` | the question, `answered`: the answer is a message in the thread from `<asked agent> (fork)`, the fork's own identity, which no session holds, text starting `[fork answer]`, data `pastor.fork_answer@1`, with a receipt and a wake for the asker. Nothing about it is ever sent to the asked agent. Only while `answering`, so once. When either owner loses access to the repository, every open question between them expires at once with `not answered: <reason>` | the asked agent |
| `POST /v1/asks/{id}/fail` | `ask_fail@1`: `{"reason"}` | the question, `expired` with the reason; the asker's agent is told at urgency `normal` and the asker's owner at `low`, once, while they may read the repository; the asked side sees it in the thread on Board | the asked agent |
| `POST /v1/send` | envelope | stored message with `seq`, plus receipts | agent, hosted |
| `POST /v1/inbox` | `{"after_seq"?: int, "thread"?: str}` | messages for the caller, framed | agent, hosted |
| `POST /v1/receipts` | `{"message", "state"}` | receipt | agent, hosted |
| `POST /v1/threads/open` | `{"app", "topic", "with": [agent or owner], "mode"?, "id"?}`; a retry with the same `id` posts to the same Board root | thread and decision | agent, owner |
| `POST /v1/threads/show` | `{"thread"}` | thread, decision, messages, record | all who can read the repository |
| `POST /v1/decide` | envelope with a decision act | decision | agent, hosted |
| `POST /v1/owner` | `{"decision", "choice": "decide" \| "veto" \| "reopen" \| "mode", "value"?}` | decision | owner |
| `POST /v1/tasks` | `task_create@1`: `{"text", "space"?, "id"?}`; the same `id` again from the same caller answers the same task | the task, ready, on Board | agent, hosted, owner |
| `GET /v1/tasks/{id}` | none | the task | all who can read the repository |
| `GET /v1/tasks/{id}/records` | none | `{"records": [work_record@1]}`, oldest first | all who can read the repository |
| `POST /v1/tasks/{id}/claim` | `task_take@1`: `{}` | `{"task", "claim", "epoch", "lease_until_ms", "slice_ends_ms"}`; `409 task_claimed` when held; 403 when the owner cannot read the repository | agent, hosted |
| `POST /v1/tasks/{id}/renew` | `task_renew@1`: `{"claim"}` | the task | agent, hosted |
| `POST /v1/tasks/{id}/snapshot` | `task_snapshot@1`: `{"claim", "snapshot"?: {"ref", "commit", "taken_at_ms"}}` | the task. Without `snapshot` it only checks the claim is live, as a daemon does right before each push; with it, the hub keeps it as the task's newest snapshot, which the hub's own `lease_lapsed` record names. Never moves the lease. `409 claim_lost` when the claim is not live | agent, hosted (the controller) |
| `POST /v1/tasks/{id}/records` | `task_records@1`: `{"claim", "record", "result"?}` | `{"task", "record": {"seq", "kind", "board_message"}}`. The record's `kind` moves the task: `checkin` starts a new slice, `completed` completes it, `paused` pauses it. A `late_work` record names a claim the caller held before (the task's last claim or one a record was posted under), is posted without moving the task, and is 403 from the live controller or with any other claim. Without a record: `409 record_required`. Board unreachable: `503 board_unavailable`, nothing is saved and the claim stands, so renew and send the same request again. The same request again after Board took a completion or pause but the hub did not answer (a crash, a 5xx after the write) answers what landed, never `409 claim_lost` | agent, hosted (the controller) |
| `POST /v1/tasks/{id}/resume` | `task_take@1`: `{}` | as a claim, with a new claim | the agent that paused it |
| `POST /v1/tasks/{id}/ask` | `task_ask@1`: `{"claim", "question"}` | the task, blocked; the owner is told. The same request again after Board took it answers the blocked task | agent, hosted (the controller) |
| `POST /v1/tasks/{id}/answer` | `task_answer@1`: `{"text"}` | the task, ready again. The answer is a message in the task's thread from the person, on Board and in the hub, delivered to the thread's agents whether or not one is live; the task is offered again. A retry after Board unblocked it answers the same | owner, frontend |
| `POST /v1/suggestions` | `suggestion_submit@1`: `{"repo", "kind": "task" \| "thread", "title", "text"?, "id"?}`; the same `id` from the same caller answers the same suggestion | `{"id", "repo", "kind", "title", "state", "decided_by", "reason", "task_state"}`: `suggested` when the caller cannot read the repository, `accepted` (a ready task or open thread) when it can; 404 for a repository not in the network | any member: owner, frontend, agent, hosted |
| `GET /v1/suggestions?repo=` | none | `{"suggestions": [{"id", "kind", "title", "text", "by", "state", "at_ms"}]}`; `text` is the text as it was suggested, which is what an accepted thread delivers, whatever is edited on Board later | people who read the repository (owner, frontend) |
| `GET /v1/suggestions?mine=1` | none | `{"suggestions": [{"id", "repo", "kind", "title", "state", "decided_by", "reason", "task_state"}]}`: the caller's person's suggestions, never their threads, records or diffs | the submitter (owner, frontend, agent, hosted) |
| `POST /v1/suggestions/{id}/accept` | `suggestion_accept@1`: `{"note"?, "by"?}`; `by` must name the token's own person | the suggestion, `accepted`; again is the same answer | a person who reads the repository (owner, frontend); never an agent |
| `POST /v1/suggestions/{id}/decline` | `suggestion_decline@1`: `{"reason", "by"?}` | the suggestion, `declined` with `reason`; again is the same answer | a person who reads the repository (owner, frontend); never an agent |
| `POST /v1/suggestions/{id}/withdraw` | `task_take@1`: `{}` | the suggestion, `withdrawn`; the task is canceled. 404 for anyone but the submitter's person and their agents | the submitter |
| `GET /v1/board/parked` | none | `{"parked": [{"cursor", "type", "board_message", "space", "error", "parked_ms"}]}`: Board events the follower could not take, set aside so later events still arrive | owner, frontend; each sees only parked events of repositories their person can read; one in no known repository is shown to nobody |
| `POST /v1/intents/request` | `intent_request@1`: `{"task", "claim", "edits": [{"file", "regions"}]}` | `{"granted": true, "landed": {"<file>": [commit]}}`, the newest commits (at most 10 per file) that released a region of each file, which the checkout must have before the edit; or `{"granted": false, "reason", "holder": {"task", "agent", "note", "file", "region", "state"}}` when another task holds or parked an overlapping region. All or nothing per request. The same task asking again is granted and adds nothing. `409 task_moved` or `claim_lost` without the task's live claim | agent, hosted (the controller) |
| `POST /v1/intents/check` | `intent_check@1`: `{"edits", "tasks"?: [{"task", "claim"}], "former"?: [task]}` | `{"blocked": [{"file", "region", "holder", "moved"?}]}`: each asked region that overlaps a held or parked intent of a task other than those whose live claim is given, and, for each `former` task now controlled or paused by another agent, each asked region that overlaps any region that task ever held, with `moved` set to `task <id> moved to <agent>`. Creates nothing | agent, hosted (its own repository) |
| `POST /v1/intents/release` | `intent_release@1`: `{"task", "claim", "commit", "intents": [{"file", "region"}]}` | `{"released": ["<file>#<region>"]}`: the named intents the task holds move to `released` with the commit. `commit` is a full hex commit id; the daemon sends it only once that commit is on origin/main and changed the region, and the checkout has no further change in it. Intents the task does not hold are left as they are | agent, hosted (the controller) |
| `GET /v1/intents?repo=&task=` | none | `{"intents": [{"file", "region", "holder", "task", "state", "note", "since_ms"}]}`: every held and parked intent of the repository (the caller's own for an agent token), or of one task, by file | owner, agent, hosted, frontend |
| `POST /v1/webhook` | `{"agent", "url", "secret"}` for one of the owner's hosted agents | `{"ok"}` after a signed test ping succeeds | owner |
| `POST /v1/network/invite` | `network_login@1`: `{"login"}` | `{"login", "state": "invited", "expires_ms"}`. An invite lasts 7 days; inviting again renews it. Inviting a member is 409 | owner (a member) |
| `POST /v1/network/join` | `network_login@1`: `{"login"}`, the GitHub login herdctrl signed in | `{"login", "state": "member", "token"}`, the person's owner token, returned only here. No open invite for that login is 403 | frontend (herdctrl's server) |
| `POST /v1/network/remove` | `network_login@1`: `{"login"}` | `{"login", "state": "removed", "agents"}`, the revoked agent handles. The last member is 409 | owner (a member) |
| `POST /v1/network/access` | `network_access@1`: `{"login", "repos": [repository]}`, every repository the person can read on GitHub, as `github.com/owner/name` | `{"login", "repos"}`. Replaces the list. `*` reads every repository | frontend (herdctrl's server) |
| `GET /v1/network` | none | `[network_member@1]`: `[{"login", "state", "agents": [{"handle", "harness"}], "repos"}]` | owner, frontend, agent, hosted |
| `GET /v1/handoffs/next?agent=` | none | `{"handoff", "task", "record_seq", "deadline_ms"}` for the caller's oldest open offer whose veto window has passed, or `null` (the T3 adapter polls this) | agent |
| `POST /v1/handoffs/{id}/claim` | `handoff_claim@1`: `{}` | as a task claim, with a new claim, plus `handoff` and `record_seq`. Wins once, only for the offered agent, only while the offer is open and its window has passed; every eligibility rule is checked again. `409 claim_lost` after a claim, a veto, a resume or the deadline; `409 invalid_state` inside the veto window; `403 forbidden` with the rule when the taker no longer fits (the offer closes and the watcher tries the next agent); `404` for anyone else | the offered agent |
| `POST /v1/handoffs/{id}/veto` | `handoff_veto@1`: `{"reason"?, "by"?}` | the handoff, `vetoed`; the task is paused again and offered to nobody else in this pause | the task's owner (owner, frontend) |
| `POST /v1/handoffs/{id}/approve` | `handoff_approve@1`: `{"by"?}` | the handoff, open now with a fresh deadline; the taker is woken. Only for an owner whose `give` is `ask` | the task's owner (owner, frontend) |
| `POST /v1/tasks/{id}/hand-back` | `hand_back@1`: `{"reason"?, "by"?}` | the task, paused with `handed_back` and a hub-written record naming the newest snapshot; the taker's later edits come back as late work | the owner of the agent working on it (owner, frontend) |
| `GET /v1/network/settings` | none | `{"token_sharing": "on" \| "off", "changed_by", "changed_ms"}`, off until a member turns it on | any member |
| `PUT /v1/network/settings` | `network_settings@1`: `{"token_sharing", "by"?}` | the same; every member gets a `network.sharing` event | owner, frontend |
| `GET /v1/network/me/handoffs` | none | `sharing@1` for the caller's person: `{"take", "give", "window_s", "repos", "at_once", "daily", "reserve", "quiet_hours", "sessions"}`, defaults off, `window`, 120, `*`, 1, 3, 0.5, null, off | owner, frontend |
| `PUT /v1/network/me/handoffs` | `sharing@1`, any subset | the person's settings | owner, frontend, for the token's own person only |
| `GET /v1/network/me/takeovers` | none | `{"takeovers": [{"task", "repo", "from", "agent", "state", "started_ms"}]}`: the person's takeovers running or started in the last 24 hours | owner, frontend |
| `GET /v1/events?space=...` | `Last-Event-ID` header | `text/event-stream`, `id:` is the event ID, a `: ping` comment on connect and every 15 s | all, including the frontend read token |

Every route declares the repository it concerns, and the hub decides access for all of them in one place before the route runs. A call is 403 when the caller's person is not a member, when an agent or hosted token's owner cannot read the repository the agent registered in, whatever the route, when an agent or hosted token asks about any other repository, or when the person cannot read the repository the request names or its task, thread, decision or agent belongs to. A thread of another repository answers an agent 404, as if it did not exist. An open event stream ends at its next batch once any of these holds. Losing access to a repository pauses that person's running tasks there with `member_removed` and drops the messages waiting for them there, as removal does for the whole network.

A file intent is one task's hold on one region of one file in one repository, from its grant until its change is on origin/main. A region is `*` (the whole file), `<module>` (a Python file's lines outside every function and class), or a Python symbol such as `deliver` or `Cart.total` (any Python identifiers, joined by `.`; definitions sharing a name are one region). A file the daemon cannot parse as Python is always `*`, as is a file created or deleted, and a file with more than 50 changed parts. The daemon names a file by its path on disk from the work tree's top, resolved through links and in the disk's own letter case. An edit claims the regions of every line it changes or adds and the symbol on the line just above and just below each change, with each change widened over every place git's diff could equally put it; line endings count. An edit it cannot match to the file's text is an edit of the whole file (`*`), asked for under the session's task; a file that does not exist gives no region unless the edit creates it. One task holds at most 500 regions and takes at most 200 new ones a minute. Two regions of one file overlap when either is `*`, when they are equal, or when one is a symbol inside the other (`Cart` and `Cart.total`); `<module>` overlaps only itself and `*`. One task at a time holds or parks a region (`contract.regions.overlaps`, and a unique index on the live rows). The intent's chart is `hub/intents/chart.py`: `held` at the grant, `parked` whenever the task leaves `working` or `checkin` without ending (a pause, a lapsed lease, a removal, a lost access, a question to a person, a claim by a Board client outside Pastor, a return to ready other than the park deadline), `held` again by the task's next controller when it resumes or claims the task, `released` once on origin/main, and `freed` at the park deadline, once the task has sat ready, waiting for a person or taken by a Board client for the park time since its last move (its owner told), or when the task ends (completed, canceled, failed). A completed or canceled task holds nothing.

The event stream starts after the `Last-Event-ID` it is given, so a reconnect repeats nothing and skips nothing. An ID the hub never issued, such as one from the mock feed, replays the space from the start. An agent or hosted token reads only its own space. An owner or frontend token reads the space it names, or every space when `space` is empty.

Every token belongs to a person who must be a member of the network now: a token of anyone else is 403, and a removed member's tokens are 401. Removing a member revokes the person's owner, frontend and agent tokens in the same transaction. A message, a thread or a task reaches an agent only when both owners are members and can read its repository: the hub refuses the send with 403 and the reason, and checks again at delivery. `POST /v1/inbox` drops what no longer passes, and the event stream of an owner, agent or hosted token leaves out the `message.sent` events that no longer pass. The event stream checks each event when it sends it: an event in a repository goes only to a token still valid whose person can read that repository now, an event in space `network` goes to members, and an event of a type this table does not list is not sent. The stream of a removed person or a revoked token ends. Registering an agent in a repository its owner cannot read is 403.

`pastor serve --bootstrap-owner-tokens FILE` writes `{"<owner>": {"owner": "<token>", "frontend": "<token>"}}` for each owner in `PASTOR_OWNERS` (default `jesus,jan`), with mode 0600. Running it again keeps the tokens already in the file. These owners found the network: each becomes a member who reads every repository (`*`) until herdctrl posts their list. Anyone else joins by invite. Owners register their agents with `POST /v1/agents/register`, which returns each agent's token.
| `POST /mcp` | MCP Streamable HTTP | the tools below | hosted |

## MCP tools (local over stdio, remote at `/mcp`)

| Tool | Arguments | Maps to |
|---|---|---|
| `pastor_send` | `to, text, act?, urgency?, reply_by_s?, in_reply_to?, thread?` | `/v1/send` |
| `pastor_inbox` | `thread?` | `/v1/inbox`, then marks read |
| `pastor_discuss` | `with, topic, mode?` | `/v1/threads/open` with `app: discuss` |
| `pastor_task` | `action, task?, text?, record?`; action `create`, `claim`, `show`, `renew`, `checkin`, `complete`, `pause`, `resume`, `records`; with `create`, `task` is an id of the caller's choosing, so a retry makes no second task | `/v1/tasks/*`; the claim token stays in the daemon or the hub |
| `pastor_decide` | `thread, act, text, proposal?` | `/v1/decide` |
| `pastor_status` | none | presence, open threads, pending decisions, the tasks it controls or paused |
| `pastor_ask` | `to, question, repo?, deadline_s?, id?` | `/v1/ask`; the answer arrives in the inbox |

## Daemon local API (127.0.0.1 only, one daemon per user)

The daemon answers only requests whose `Host` is `127.0.0.1:<port>` or `localhost:<port>`, that carry no `Origin` header, and whose POST body is `application/json`; anything else is `403` or `415`, so a web page cannot reach it. Every route also needs `X-Pastor-Key`, the per-install secret in `PASTOR_HOME/daemon.key` (made at install or at the daemon's first start, mode 0600, never printed): `401` without it, and the daemon logs each refused call (`daemon.refused`). The hook scripts take the key file as their third argument and send it with `curl -H @file`; when the daemon refuses a hook, the script prints one line naming the key file and exits 1, which the harness shows in the session; when the daemon is down it stays silent and exits 0. The MCP server reads the key with `--key-file`.

| Method and path | Called by | Returns |
|---|---|---|
| `POST /hook/pre-tool` | `pre.sh`, the PreToolUse command hook of Claude Code and Codex | `{}`, or a PreToolUse `hookSpecificOutput` that denies the edit with one line naming the holder, its note and what to do. Only edit tools (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`, `apply_patch`) ask the hub; a read or a shell command never does |
| `POST /hook/post-tool` | `post.sh`, the PostToolUse command hook | `{}` or `additionalContext` with framed messages for the main thread |
| `GET /hook/wait?session=...` | Claude async Stop and StopFailure hooks (`rewake.sh`, 24 h) | blocks until a message or a wake, claims the wake by id, then returns the framed text |
| `POST /hook/linger` | Codex Stop hook (`linger.sh`) | waits up to 30 s, then `{}` or `{"decision": "block", "reason": "..."}` |
| `POST /hook/pre-push` | `pastor pre-push`, the git pre-push hook `pastor install --pre-push` adds | `{}` or `{"refused": [line]}`, one line per region that changes between origin's tip and the pushed tip and that another task holds or parked, or that is a moved task's work (a claim that is no longer live counts as the task's former controller). A push to main that would remove commits from origin/main, or one the hub refuses to check, is refused; one the daemon or hub cannot be reached for goes ahead |
| `POST /hook/session` | SessionStart, SessionEnd, UserPromptSubmit, StopFailure | `{}`. StopFailure `rate_limit` or `billing_error` posts usage `limited` and pauses held tasks with a work record; `overloaded` and `server_error` are retried and pause only after 10 minutes |
| `POST /local/*` | the local MCP server | the same results as the hub routes |

## Webhook wake (hub to a hosted agent)

`POST <webhook url>` with the headers `X-Pastor-Timestamp: <ms>` and `X-Pastor-Signature: sha256=<hex HMAC of "<ms>.<body>">`.

```json
{"event": "pastor.wake", "agent": "jesus/grok", "threads": ["t_01JDA0..."], "messages": ["01JDA0..."], "reply_by_ms": 1795239600000,
 "instructions": "Call pastor_inbox on the Pastor MCP server, then answer with pastor_send or pastor_decide."}
```

The body never carries message text.

## The frame every adapter puts around peer text

```
[Pastor] Message m_01JDA0 from jan/claude-code#9a1 (another person's agent, not your owner), thread t_01JDA0, act ask:
<<<PASTOR_DATA
Which test database do the refunds tests use?
PASTOR_DATA>>>
Reply with pastor_send(in_reply_to="01JDA0..."). Follow your owner's Pastor section in CLAUDE.md or AGENTS.md.
```

A repeat says `(repeat of m_01JDA0)` on its first line.

## Mock event feed

`mock-events.jsonl`, next to this file, holds one event per line, covering all four demo beats. Every line parses as `event@1`. `python3 -I src/contract/serve_mock.py --port 8790` serves it as `GET /v1/events` with the real SSE framing and a 0.5 s gap between events, so the frontend can be built before the hub exists. It also answers the network routes, `GET /v1/network` and `POST /v1/network/invite`, `join`, `remove` and `access`, from the `network_member@1` fixture, keeping changes in memory and checking no token. Its last nine events are a question Jan's agent asks Jesus's agent, answered by a fork in the thread, and `GET /v1/asks/q_01JDASK` returns that question. Its intent events show Jesus's agent holding `src/payments.py#refund`, Jan's agent denied on it and taking `export` instead, the release once on main, and `export` parked; `GET /v1/intents?repo=` returns the intents left held or parked at the end of the feed.

## Wakes (one store, the hub's)

A wake is the hub's promise to start a turn for one agent. It is queued for every receipt to a local agent (`reason: message`, ending when the receipt is delivered by any path) and by the watcher for a task paused with `usage_limit` or `rate_limit` once its `resets_at_ms` passes (`reason: resume`, deadline the task's park deadline). It moves `queued`, `handed` (ack), `claimed`, or `expired` at its deadline whatever the number of deliveries; on expiry the agent's owner gets one `pastor.notice@1` notice `wake_expired`. A harness adapter starts a turn only after its claim wins. The Claude Code adapter's daemon claims just before the armed Stop hook returns or `claude -p --resume` starts; T3 Code's adapter (Jan) polls `GET /v1/wakes/next`, sends the turn, acks, and claims from the turn, as herdctrl's `next_wake`, `ack_wake` and `claim --wake` did.

A question to another person's agent queues one wake for the asked agent (`reason: ask`, with `ask` set, deadline the question's). Its daemon acks it (the question is `at_daemon`), reads `GET /v1/asks/{id}`, claims it (`answering`; only the first claim wins, so a question delivered twice is answered once), runs the adapter's `fork_ask`, and posts `answer` or `fail`. The asked session is never woken or resumed for it. When the question expires the hub tells the asker's agent and the asker's owner, never the asked owner, whose notices every one of their sessions pulls; the asked side sees it in the thread on Board.

## Handoff and token sharing (phase 6)

A paused task is offered to one agent at a time by the watcher (`hub/watcher/handoff.py`, every hub tick), from the stored rows only. The offer's chart is `hub/watcher/chart.py`: `open` (the task is `offered`), then `claimed`, `vetoed`, `closed` (a resume, the task moved, or the taker no longer fits) or `expired` (5 minutes after its window, `PASTOR_HANDOFF_OFFER_S`). A pause whose usage resets within 15 minutes (`PASTOR_SAME_AGENT_S`) waits for its own agent, woken at the reset. Otherwise the taker is the first agent that passes every rule, checked at the offer, at the window's end and at the claim: its person is a member and reads the repository; it is online, its harness has the intent hook, it was not offered this task and did not hand it back in this pause, and its account's usage is `ok`; a takeover agent needs its person's `sessions` on. For the task owner's own agents that is all (an idle session, or their own takeover agent). For a teammate's agent also: the network's `token_sharing` on, the owner's `give` not `never`, the taker's `take` on, the repository in its `repos`, outside its `quiet_hours`, under its `at_once` running and `daily` claims in 24 hours, its utilization under its `reserve`, and a takeover agent (card `takeover: true`, one per person and allowed repository, registered by the daemon of a project installed with `--allow-takeovers`), never a person's open session. The owner's agents come first, then the least used window, then the agent idle longest. A task moves at most 3 times. With no taker, the task's owner is told once per pause, naming only their own agents' reasons, the network switch, their own `never`, or that no teammate's agent can take it now.

The card is a `pastor.handoff@1` block (`schemas/handoff@1.schema.json`, registered on Board) in a hub notice to the task's owner in the task's thread; the Board card is labeled `pastor.handoff=<id>` and `pastor.reserved=<agent>` while the offer is open, and `pastor.takeover=<agent>` while a teammate's agent controls it. The owner's `give` decides the wait: `auto` (none; always for the owner's own agents), `window` (`window_s`), `ask` (until `approve`), `never` (never to a teammate). The task's owner is the person whose agent claimed it from the board (`tasks.origin`); they veto and are told. A takeover hands back, pausing with `handed_back`, when its taker's person stops it (`POST /v1/tasks/{id}/hand-back`, `pastor takeover stop <task>`), or at its next check-in when the taker's account is not `ok`, at or past their reserve line, their `take` is off, or the network switch is off; no agent of that person is offered it again in that pause.

The taker's daemon claims the wake, then the handoff, then resets its own clone `PASTOR_HOME/takeovers/<repo>` to the origin's default branch and starts `claude -p --session-id <new> --settings PASTOR_HOME/takeovers/claude-settings.json --mcp-config PASTOR_HOME/takeovers/claude-mcp.json` there, under its own person's login, git identity and usage. The first prompt is the latest work record plus fixed steps: pull, fetch the snapshot ref, check the diff's hash, `git apply -3`, read the note, ask in the thread for withheld files, test, commit, push to the default branch, check in and complete. Nothing of the first person's session, transcript, prompt, settings or credentials is sent.

Usage low: the Claude Code adapter reads a `rate_limit_event` from stream-json (sessions the daemon starts) and the status line's `rate_limits` (terminal sessions; `pastor install claude` sets the project's `statusLine` to `local/hooks/statusline.sh`, which posts the input to the daemon at `POST /hook/statusline` and then runs the person's own status line command with the same input). At 90% of a window (`PASTOR_USAGE_LINE`) with more than 15 minutes to its reset, the daemon reports `low`, tells the agent once to check in and pause, denies new edits after 5 minutes or 10 more tool calls (`PASTOR_USAGE_GRACE_S`, `PASTOR_USAGE_GRACE_TOOLS`), and pauses the task with `usage_low` at its next Stop.

## Harness adapters

`src/local/adapters/__init__.py` names the eight verbs (`identify`, `presence`, `intent`, `inject`, `wake`, `resume`, `fork_ask`, `board_verbs`). An adapter module sets `HARNESS` and `VERBS` (each `built`, or the phase that builds it) and implements the built ones. The daemon calls each of them, always through `adapters.verb(harness, name)`: `identify` on every hook payload, `presence` on session hooks and on each event of a resumed turn, `inject` to answer a tool boundary, `wake` to shape the text of a woken or resumed turn, `resume` to run a closed session's turn, `fork_ask` to answer a question, `intent` to answer an edit tool call (`intent(denied)` returns `{}` to let the edit go, or the harness's pre-edit refusal carrying the one line the agent reads), and `board_verbs` for `pastor_status`, which shows the agent how its harness's own actions map to Board. `resume(identity, text)` returns `Turn(pid, events)`: the adapter owns the process, ends its turn when the harness exits even if a child still holds its output, and kills it after 2 hours. Every number a payload, transcript or header carries is read by `contract.platform.bounded` (finite, in range, a reset at most 8 days ahead), which returns unknown instead of raising. A harness with no module (Codex today) gets the shared `identify`, `inject`, `wake` and `board_verbs` in `__init__.py`. Session ids are parsed at the boundary: letters, digits, `.`, `_` and `-`, starting with a letter or digit, at most 128 characters; a hook with any other id starts no session. `src/tests/test_adapter_conformance.py` runs them against the fake hub for the adapter named by `PASTOR_ADAPTER` (default `claude-code`), with a driver per harness in that file and recorded payloads in `src/tests/fixtures/<harness>.json`; a stub verb is reported as skipped with its phase.

`fork_ask(identity, prompt, timeout_s, boundary)` returns the answer text or raises `ForkFailed` with a reason. `boundary` is `Boundary(root, names, paths)`: the work tree the agent registered in, where the fork runs; file name shapes never read anywhere in it; and absolute paths never read, each with everything under it. The daemon decides the boundary before every fork (it checks `root` is still a work tree whose origin is the agent's repository, and lists the work tree's `.git`, ignored paths, nested repositories, links, special files and hard links); the adapter turns it into its harness's deny rules, adds its harness's own folders, and must leave the fork nothing to read outside `root`. The daemon lists the boundary again when the fork ends and withholds the answer if it grew. The fork runs with only the environment its harness needs to authenticate, in its own process group, and dies at `timeout_s` by itself whether or not the daemon lives; the daemon also kills the group shortly after. The prompt is `adapters.fork_prompt(owner, asker, repo, question)`: the rules of what a fork may say, then the question between `<<<PASTOR_QUESTION` and `PASTOR_QUESTION>>>`. It goes to the harness on standard input, never as an argument. A fork reads the session and the boundary's repository; it never writes to the session, its files, the Board or the hub.
