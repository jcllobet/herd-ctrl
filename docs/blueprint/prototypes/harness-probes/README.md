# Harness probes, 2026-11-21

Four throwaway runs that settled revision 2's risky choices. Claude Code 2.1.330, T3 Code v0.1.11 with its Claude provider, model haiku. Each ran in a fresh git repository under `/tmp`, and T3 used its own data folder (`--base-dir`), so nothing touched a real project.

| File | What it shows |
|---|---|
| `intent_hook.py` | The PreToolUse hook: logs every Read and Edit with the file and the text being replaced, and denies the first edit to `calc.py` with a peer's note |
| `t3-claude-provider-hook-log.jsonl` | The same hook firing inside a T3 Code thread: Read, the denied Edit, the retried Edit |
| `t3wake.sh`, `t3busy.sh` | Idle wake after 60 s, and a second message sent during a running 20 s turn |
| `t3-idle-busy-results.txt` | Timestamps. Idle: sent 1795287181.92, answered 1795287183.96. Busy: second send at 1795287222.28 waited and finished at 1795287243.75, after the first turn |
| `claude-fork-busy-timing.txt` | A fork of a Claude Code session answered between 1795287414.95 and 1795287419.75 while the original ran from 1795287404.89 to 1795287437.62 |

The first busy T3 run was discarded: the agent refused a bare `sleep 25`, so its turn ended early. The rerun used a foreground Python sleep.

Results and decisions are in `docs/DECISIONS.md` under "Prototypes run for this revision".
