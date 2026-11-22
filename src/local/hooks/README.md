# Pastor hook scripts

POSIX `sh` scripts that pass a hook's JSON input to the local daemon with `curl` and print what it answers. Each takes the daemon URL as its first argument (or `PASTOR_DAEMON_URL`, default `http://127.0.0.1:8788`), the harness as its second (or `PASTOR_HARNESS`), and the daemon key file as its third (default `$PASTOR_HOME/daemon.key`), which curl sends as the `X-Pastor-Key` header with `-H @file` so the key never shows in a process list. Every script exits 0 and prints nothing when the daemon is down, and gives up after its `curl -m` limit when the daemon hangs, so Pastor never blocks a session (D21).

| Script | Hook | Daemon route | Default harness | Answer |
|---|---|---|---|---|
| `pre.sh` | PreToolUse (Codex) | `POST /hook/pre-tool` | `codex` | `{}`, or a deny or context note, within 1 s |
| `post.sh` | PostToolUse (Codex) | `POST /hook/post-tool` | `codex` | `{}`, or framed messages as `additionalContext`, within 1 s |
| `linger.sh` | Stop (Codex) | `POST /hook/linger` | `codex` | `{}`, or `{"decision": "block", "reason": <framed messages>}` within 30 s |
| `rewake.sh` | Stop, `async` with `asyncRewake` (Claude Code) | `POST /hook/wait` | `claude-code` | exit 2 with the framed messages on stderr, which wakes the session |
| `session.sh` | SessionStart, UserPromptSubmit, Stop, SessionEnd | `POST /hook/session` | `claude-code` | nothing |

Each script also sends its parent pid (`ppid=$PPID`), which is how the daemon ties a session's local MCP server to that session.

Claude Code calls `/hook/pre-tool?harness=claude-code` and `/hook/post-tool?harness=claude-code` as `http` hooks with `"timeout": 1`, and runs `rewake.sh` as an async Stop hook with `"timeout": 3000`. Codex has no `http` hooks, so it runs `pre.sh`, `post.sh` and `linger.sh` as command hooks with timeouts of 2, 2 and 35 seconds.
