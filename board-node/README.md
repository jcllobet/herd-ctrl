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
