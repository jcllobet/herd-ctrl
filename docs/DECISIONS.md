# Decisions

## Taskboard bridge (2026-11-21)

Goal: Pastor's task parts show up on Jan's taskboard and stay in step with it. Agents can ask humans for input through the board, and the answers come back through Pastor.

### Shape

- The bridge is the hub component `src/hub/board/`. The slot was already reserved: it has a route table, a 1 s tick slot and the `escalations` table. No second process and no second token are needed.
- It is on only when `PASTOR_BOARD_URL` and `PASTOR_BOARD_TOKEN_FILE` are set. The token file is read when the bridge calls the board and is never logged.
- It talks to the board only through the board's public HTTP API (`POST /v1/<action>`, bearer token). Nothing under `taskboard/` is imported or changed. The tests import `taskboard_core` only to start a real board server.

### Pastor to board: an outbox read from the event log

- The hub tick reads `task.part_*` events in id order. Event ids are monotonic: `new_id(after=last)`. The bridge keeps its cursor in `board_cursor`.
- It applies each event to the board, then advances the cursor. If the board is unreachable, the cursor stays where it is and the tick retries.
- `board_links(part, board_task, claim)` maps each part to its board task. A part with a link is never added again, so a crash between `add` and the cursor write cannot duplicate the task.
- The event-to-board table:

| Pastor event | Board call |
|---|---|
| `task.part_opened` | `add`, with the needs of linked parts |
| `task.part_claimed` | `claim` as the holder, then keep the claim token |
| `task.part_started`, `blocked`, `cleared`, `escalated`, `unblocked` | `note` |
| `task.part_done` | `done` |
| `task.part_released`, `task.part_lease_lapsed` | `fail`, then `reopen` |
| `task.part_dropped` | `fail` if claimed, otherwise `note` |

- `task.part_renewed` needs no board call. The bridge claims with the longest lease the board allows, 86400 s.

### Push or poll

- The board has no outbound hooks. Human-input requests leave it only through `next_notification` polling.
- Pastor has no generic in-process subscriber, and its webhooks only wake hosted agents.
- So both directions poll from the hub tick, every 1 s. Calling the board inside the transaction that records an event would hold the hub write lock across HTTP.

### Claiming a specific task on the board (prototyped, settled by evidence)

- The board's `claim` always takes the oldest ready task, but Pastor parts are claimed in any order. Two options were prototyped against a real `Board`, with three parts claimed in the order c, a, b. The script is `/tmp/pb-proto/proto.py`.
  - A. Gate tasks: one held gate task per part, which the part needs. When Pastor claims the part, the gate is closed. This was correct, but it showed 6 rows for 3 parts.
  - B. Requeue: claim repeatedly until the target comes up, then `fail` and `reopen` every other task taken on the way. This was correct and showed 3 rows. The only cost is a note pair on a task that was taken by mistake.
- Chosen: B, because it keeps one board row per part.
- Both options assume that the bridge is the only claimer on this board. Give a Pastor space its own board.

### Board to Pastor: human input

- `POST /v1/board/ask {part, question, destination?}`: the holder of a part asks a human. The default destination is `slack`; `session:<name>` is the other form.
  - The hub records an escalation in the `escalations` table.
  - The tick calls the board's `ask` with the bridge's claim. The board's own Slack or T3 sender then delivers the question.
- For the destination `session:pastor`, the tick drains `next_notification` and tells the escalation's owner through Pastor delivery. It then acknowledges the notification.
- The owner, or anyone working on the board, answers:
  - an owner through `POST /v1/board/answer {request, text}`, which forwards to the board's `answer`;
  - anyone else with `taskboard answer` directly.
- The tick reads the board task's notes and finds the answer. It tells the holder agent, claims the board task again for the holder, and records `escalation.answered` and then `escalation.applied`.
