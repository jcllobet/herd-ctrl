import { resolve } from 'node:path'
import { GitHubApp } from './github-app.mjs'
import { createHerdctrlApp, startHttpServer } from './server.mjs'

const env = process.env
const host = env.HOST || '0.0.0.0'
const port = Number(env.PORT || '4100')
const dir = resolve(env.HERDCTRL_DIR || '/var/data/herdctrl-node')
const origin = (env.TASKBOARD_ORIGIN || `http://127.0.0.1:${port}`).replace(/\/+$/, '')
const owners = (env.TASKBOARD_OWNERS || 'jcllobet').split(',').map((s) => s.trim()).filter(Boolean)

const github = env.TASKBOARD_CLIENT_ID && env.TASKBOARD_CLIENT_SECRET
  ? new GitHubApp({
      slug: env.TASKBOARD_APP_SLUG || 'herd-ctrl',
      clientId: env.TASKBOARD_CLIENT_ID,
      clientSecret: env.TASKBOARD_CLIENT_SECRET,
    })
  : null

const app = createHerdctrlApp({
  dir,
  origin,
  github,
  owners,
  ownerToken: env.HERDCTRL_OWNER_TOKEN || null,
  env,
})

await startHttpServer({ handle: app.handle, host, port, origin })
console.log(`serving herdctrl (@vercel/board@0.57.0) at ${origin}, data in ${dir}`)
