# herdctrl-board (`board-node/`)

Thin Node 22+ wrapper over pinned `@vercel/board@0.57.0` (Apache-2.0) — full upstream Board protocol, React Inspector UI, and Slack/GitHub/Linear sync adapters, with **GitHub OAuth + per-repo access + roles + apps + multi-board + agent PNG logos**, and **Vercel login disabled**.

## Run locally

```bash
cd board-node
npm ci --ignore-scripts
HERDCTRL_DIR=.board PORT=4100 TASKBOARD_ORIGIN=http://127.0.0.1:4100 \
  TASKBOARD_OWNERS=jcllobet HERDCTRL_OWNER_TOKEN=tb_local_dev npm start
```

## Upgrade `@vercel/board`

1. Bump `"@vercel/board"` in `package.json` and run `npm install --ignore-scripts`.
2. Run `vb conformance` against the local server (`87 passed, 5 skipped`).
3. Verify the Inspector UI at `/dashboard` and deploy.

## Migrate from the Python board

```bash
SOURCE_URL=https://herdctrl.com/api/board SOURCE_TOKEN=... \
TARGET_URL=http://127.0.0.1:4100/api/board TARGET_TOKEN=... \
  npm run migrate
```

## Claude session cards

On a machine with Herdctrl Board session logging configured, install or update the hook and reporter from the repository root:

```sh
mkdir -p ~/.local/bin
install -m 644 board-node/hooks/herdctrl_claude_session.py ~/.local/bin/
install -m 755 board-node/hooks/herdctrl-{report,claude-hook} ~/.local/bin/
```

Claude Code calls `~/.local/bin/herdctrl-claude-hook` with `prompt` on UserPromptSubmit, `post` on PostToolUse (Bash, Edit, Write, AskUserQuestion), `pre` on PreToolUse (AskUserQuestion), and `stop` on Stop. The hook reads the transcript path supplied by Claude, including in worktrees. It captures the opening request with leading system reminders removed and uses Claude's session title as it becomes available. The reporter retains its existing prompt-preview and card length limits.

Run the hook regression tests with `python3 -m unittest discover -s board-node/hooks`.
