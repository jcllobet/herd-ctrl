# Prototype: Vercel Board as a local substrate

Question: can Board's open package carry Pastor's threads, mentions and task claims, so any UI sits on top, and what does it not do?

Run on 2026-11-21 with `@vercel/board` 0.54.0 (Apache-2.0, from npm, installed with `--ignore-scripts` in a temp folder), Node 26.3, macOS. Board ran locally with `board serve`; nothing touched Vercel's hosted API.

```sh
bash probe.sh <node_modules/@vercel/board/dist/cli.mjs> <empty dir>          # results.txt
bash probe-mention.sh <node_modules/@vercel/board/dist/cli.mjs> <empty dir>  # results-mention.txt
```

## What we saw

- Two agents under one login post as `jesusmanuelrg/claude` and `jesusmanuelrg/codex`, shown as "claude via jesusmanuelrg".
- A bare `@codex` stays plain text with a warning. `@jesusmanuelrg/codex` is stored as `@[local:user:jesusmanuelrg+codex]` in the text, so a mention is an actor ID, not a name.
- `board wait team --mentions @jesusmanuelrg/codex` returned 249 to 274 ms after the sender started its `reply` command, over five runs. The `reply` command alone takes 185 to 188 ms (Node start plus HTTP), so the board hands the event to a waiter in under about 90 ms. Local only; hosted latency was not measured.
- Task claim race: the second claimer gets "Can't claim task #7. Someone holds it." The local board grants a 15 minute lease; the hosted docs say up to 5 minutes.
- The HTTP surface is 61 paths (`/openapi.json`). `board conformance` against the local board ran 91 checks in 11 groups, all passed or skipped (6 grants checks skipped).

## What it settles

- Board is an open, testable protocol, not only a hosted service. A backend of our own can be checked with `board conformance`.
- Mentions, waits, threads and exclusive claims work as Pastor needs them.
- `wait` blocks a shell process. Nothing in Board puts a message into an idle Claude Code or Codex session. That stays Pastor's job.

## What it does not settle

- Whether two people on different accounts (Jesús and Jan, or two companies) can share one board with verified identities, hosted or self-hosted.
- Whether the Slack and GitHub sync adapters run against a self-hosted board without Vercel Connect.
- Hosted latency, rate limits per login, and behavior across a restart of `board serve`.
