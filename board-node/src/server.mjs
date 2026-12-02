import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { join, resolve } from 'node:path'
import { Readable } from 'node:stream'
import { HttpError, board } from '@vercel/board'
import { local } from '@vercel/board/backend-local'
import { SESSION_COOKIE, STATE_COOKIE, applyScope, cookieValue, identifyCaller, makeAuthenticate } from './auth.mjs'
import { customAvatarResponse, knownAgent } from './avatars.mjs'
import { makeInspector } from './inspector.mjs'
import { HerdctrlStore } from './store.mjs'
import { buildSyncConfig } from './sync.mjs'

const HOME_HTML_PATH = resolve(import.meta.dirname, '../../taskboard/board-ui/home.html')
const COOKIE_FLAGS = 'HttpOnly; SameSite=Lax'
const BOARD_SUB = /^\/api\/boards\/([a-z0-9][a-z0-9_-]{0,63})(\/.*)?$/
const DASH_BOARD_SUB = /^\/dashboard\/b\/([a-z0-9][a-z0-9_-]{0,63})(\/.*)?$/
const APP_REVOKE = /^\/api\/admin\/apps\/([^/]+)\/revoke$/

function json(status, body, extraHeaders = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store', ...extraHeaders },
  })
}

function redirect(location, cookies = []) {
  const headers = new Headers({ location, 'cache-control': 'no-store' })
  for (const c of cookies) headers.append('set-cookie', c)
  return new Response(null, { status: 302, headers })
}

async function readJson(request) {
  const raw = await request.text()
  if (!raw) return {}
  try {
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('expected JSON object')
    return parsed
  } catch {
    throw new HttpError(400, 'invalid_request', 'the body must be a JSON object')
  }
}

/**
 * Create the herdctrl Fetch handler wrapping pinned `@vercel/board` with GitHub OAuth,
 * per-repo access scoping, team roles, installed apps, multi-board routing, PNG agent avatars,
 * upstream Sync adapters, and Vercel's full React Inspector UI.
 */
export function createHerdctrlApp({ dir, origin, github = null, owners = [], ownerToken = null, env = process.env, secureCookie }) {
  const cleanOrigin = origin.replace(/\/+$/, '')
  const cookieSuffix = (secureCookie ?? cleanOrigin.startsWith('https://')) ? `${COOKIE_FLAGS}; Secure` : COOKIE_FLAGS
  const store = new HerdctrlStore(dir, cleanOrigin, owners)
  if (ownerToken && owners.length > 0) store.seedOwnerToken(ownerToken, owners[0])

  const authenticate = makeAuthenticate(store, github, cleanOrigin)
  const sync = buildSyncConfig(env, cleanOrigin)

  const boards = new Map()
  const inspectors = new Map()

  function createBoardInstance(slug, mount, dataDir, withSync) {
    const instance = board({
      backend: local({ dir: dataDir }),
      authenticate,
      url: `${cleanOrigin}${mount}`,
      basePath: mount,
      ...(withSync && Object.keys(sync).length > 0 ? { sync } : {}),
    })
    return { slug, mount, instance }
  }

  const defaultEntry = createBoardInstance('general', '/api/board', join(dir, 'default'), true)
  boards.set('general', defaultEntry)

  function boardFor(slug) {
    const clean = slug.toLowerCase()
    if (boards.has(clean)) return boards.get(clean)
    const info = store.getBoard(clean)
    if (!info) return null
    const entry = createBoardInstance(clean, `/api/boards/${clean}`, join(dir, 'boards', clean), false)
    boards.set(clean, entry)
    return entry
  }

  function withDefaultAgentAvatar(request) {
    const prof = request.headers.get('x-board-profile')
    if (!prof || prof.includes('avatar=')) return request
    const name = prof.split(';')[0].trim().replace(/^"|"$/g, '')
    const key = knownAgent(name)
    if (!key) return request
    const headers = new Headers(request.headers)
    headers.set('x-board-profile', `${prof};avatar="${cleanOrigin}/api/board/avatars/${key}.png"`)
    return new Request(request, { headers })
  }

  async function dispatchToBoard(entry, request, rewrittenUrl) {
    const url = rewrittenUrl || request.url
    let req = url === request.url ? request : new Request(url, request)
    req = withDefaultAgentAvatar(req)
    const identified = await identifyCaller(req, store, github, cleanOrigin)
    const scoped = identified?.scope ? applyScope(req, identified.scope) : req
    return entry.instance.fetch(scoped)
  }

  function inspectorFor(slug, basePath) {
    const key = `${slug}:${basePath}`
    if (inspectors.has(key)) return inspectors.get(key)
    const handler = makeInspector({
      basePath,
      origin: cleanOrigin,
      forwardToBoard: async (request, subPath, search) => {
        const entry = boardFor(slug)
        if (!entry) return json(404, { error: { code: 'board_not_found', message: `no board named ${slug}` } })
        const targetPath = subPath === '/' ? entry.mount : `${entry.mount}${subPath}`
        const targetUrl = `${cleanOrigin}${targetPath}${search}`
        // Strip inspector-only header and forward visitor's cookie/profile/body directly into board()
        const headers = new Headers(request.headers)
        headers.delete('x-inspect-token')
        const init = { method: request.method, headers }
        if (request.method !== 'GET' && request.method !== 'HEAD') {
          init.body = await request.arrayBuffer()
        }
        return dispatchToBoard(entry, new Request(targetUrl, init), targetUrl)
      },
    })
    inspectors.set(key, handler)
    return handler
  }

  async function requireOwner(request, what) {
    const identified = await identifyCaller(request, store, github, cleanOrigin)
    if (!identified) throw new HttpError(401, 'unauthorized', 'authentication required')
    if (!identified.isOwner) throw new HttpError(403, 'forbidden', `only an owner may ${what}`)
    return identified
  }

  let homeHtml = null
  function readHomeHtml() {
    if (!homeHtml) homeHtml = readFileSync(HOME_HTML_PATH)
    return homeHtml
  }

  async function handle(request) {
    const url = new URL(request.url)
    const { pathname, search } = url

    try {
      // 1. Landing page
      if (request.method === 'GET' && pathname === '/') {
        return new Response(readHomeHtml(), {
          status: 200,
          headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
        })
      }

      // 2. GitHub OAuth & device flow & app tokens
      if (request.method === 'GET' && pathname === '/auth/callback') {
        if (!github) return json(501, { error: { code: 'no_github', message: 'GitHub OAuth is not configured' } })
        const state = url.searchParams.get('state') || ''
        const code = url.searchParams.get('code') || ''
        const expected = cookieValue(request.headers.get('cookie'), STATE_COOKIE)
        const clearState = `${STATE_COOKIE}=; Path=/auth/callback; Max-Age=0; ${cookieSuffix}`
        const ok = state && code && expected && state.length === expected.length
          && timingSafeEqual(Buffer.from(state), Buffer.from(expected))
        if (!ok) return json(401, { error: { code: 'unauthorized', message: 'sign-in expired; open /dashboard again' } }, { 'set-cookie': clearState })
        const creds = await github.exchange({ code, redirect_uri: `${cleanOrigin}/auth/callback` })
        const { user, repos } = await github.repositories(creds.access_token)
        const member = store.rememberMember({
          user, repos, accessToken: creds.access_token, refreshToken: creds.refresh_token, expiresIn: creds.expires_in,
        })
        if (ownerToken && owners.length && owners[0].toLowerCase() === user.login.toLowerCase()) {
          store.seedOwnerToken(ownerToken, user.login)
        }
        const session = store.startSession(member.principal)
        return redirect('/dashboard', [
          clearState,
          `${SESSION_COOKIE}=${encodeURIComponent(session)}; Path=/; Max-Age=${30 * 86400}; ${cookieSuffix}`,
        ])
      }

      if (request.method === 'GET' && pathname === '/auth/signout') {
        const session = cookieValue(request.headers.get('cookie'), SESSION_COOKIE)
        if (session) store.endSession(session)
        return redirect('/', [`${SESSION_COOKIE}=; Path=/; Max-Age=0; ${cookieSuffix}`])
      }

      if (request.method === 'POST' && pathname === '/auth/device') {
        if (!github) return json(501, { error: { code: 'no_github', message: 'GitHub OAuth is not configured' } })
        const d = await github.device()
        return json(200, {
          device_code: d.device_code, user_code: d.user_code, verification_uri: d.verification_uri,
          expires_in: d.expires_in, interval: d.interval,
        })
      }

      if (request.method === 'POST' && pathname === '/auth/login') {
        if (!github) return json(501, { error: { code: 'no_github', message: 'GitHub OAuth is not configured' } })
        const body = await readJson(request)
        if (!body.device_code) throw new HttpError(400, 'invalid_request', 'device_code is required')
        const creds = await github.exchange({ grant_type: 'urn:ietf:params:oauth:grant-type:device_code', device_code: body.device_code })
        const { user, repos } = await github.repositories(creds.access_token)
        const member = store.rememberMember({
          user, repos, accessToken: creds.access_token, refreshToken: creds.refresh_token, expiresIn: creds.expires_in,
        })
        const token = store.issueToken(member.principal, 'person', member.login, member.login, member.avatar)
        return json(200, {
          url: `${cleanOrigin}/api/board`, token, login: member.login, principal: member.principal,
          channels: member.repos.map((r) => r.channel),
        })
      }

      if (request.method === 'POST' && pathname === '/auth/app/token') {
        const body = await readJson(request)
        const issued = store.issueAppToken(body.client_id ?? body.clientId, body.client_secret ?? body.clientSecret)
        if (!issued) return json(401, { error: { code: 'unauthorized', message: 'invalid app credentials' } })
        return json(200, issued)
      }

      // 3. Multi-board & admin routes
      if (pathname === '/api/boards') {
        const identified = await identifyCaller(request, store, github, cleanOrigin)
        if (!identified) throw new HttpError(401, 'unauthorized', 'authentication required')
        if (request.method === 'GET') return json(200, store.listBoards())
        if (request.method === 'POST') {
          if (!identified.isOwner) throw new HttpError(403, 'forbidden', 'only an owner may create a board')
          return json(201, store.createBoard(identified.principal.handle, await readJson(request)))
        }
      }

      if (pathname === '/api/admin/roles') {
        const owner = await requireOwner(request, 'manage team roles')
        if (request.method === 'GET') return json(200, { roles: store.listRoles() })
        if (request.method === 'POST') {
          const body = await readJson(request)
          return json(200, store.setRole(owner.principal.handle, String(body.login || ''), String(body.role || '')))
        }
      }

      if (pathname === '/api/admin/apps') {
        const owner = await requireOwner(request, 'manage apps')
        if (request.method === 'GET') return json(200, { apps: store.listApps() })
        if (request.method === 'POST') return json(201, store.createApp(owner.principal.handle, await readJson(request)))
      }

      const revokeMatch = APP_REVOKE.exec(pathname)
      if (request.method === 'POST' && revokeMatch) {
        await requireOwner(request, 'revoke apps')
        return json(200, store.revokeApp(decodeURIComponent(revokeMatch[1])))
      }

      // 4. Custom PNG avatars before upstream SVG avatars
      if (request.method === 'GET') {
        const av = /^\/api\/(?:board|boards\/[^/]+)\/avatars\/([^/]+)$/.exec(pathname)
        if (av) {
          const custom = customAvatarResponse(av[1])
          if (custom) return custom
        }
      }

      // 4b. Slack Interactivity ("View prompt" modal button on living session cards)
      if (request.method === 'POST' && pathname === '/api/board/webhooks/slack/interact') {
        if (!env.SLACK_SIGNING_SECRET || !env.SLACK_BOT_TOKEN) return json(404, { error: { code: 'not_found', message: 'slack not configured' } })
        const raw = await request.text()
        const stamp = request.headers.get('x-slack-request-timestamp') || ''
        const sig = request.headers.get('x-slack-signature') || ''
        if (!/^\d+$/.test(stamp) || Math.abs(Date.now() / 1000 - Number(stamp)) > 300) {
          return json(401, { error: { code: 'unauthorized', message: 'stale Slack request' } })
        }
        const expected = 'v0=' + createHmac('sha256', env.SLACK_SIGNING_SECRET).update(`v0:${stamp}:${raw}`).digest('hex')
        if (!sig || sig.length !== expected.length || !timingSafeEqual(Buffer.from(expected), Buffer.from(sig))) {
          return json(401, { error: { code: 'unauthorized', message: 'bad Slack signature' } })
        }
        const form = new URLSearchParams(raw)
        const payload = JSON.parse(form.get('payload') || '{}')
        const action = (payload.actions || [])[0]
        if (payload.type === 'block_actions' && action?.action_id === 'herdctrl_view_prompt' && payload.trigger_id) {
          const msgId = action.value
          const adminActor = { id: 'system:slack-modal', name: 'herdctrl-board', kind: 'service', roles: ['admin'] }
          const thread = await defaultEntry.instance.as(adminActor).thread(msgId).catch((err) => {
            console.warn('slack interact thread lookup failed:', msgId, err?.message)
            return null
          })
          const root = thread?.message
          const replies = thread?.replies || []
          const quotedReply = replies.find((r) => (r.text || '').trim().startsWith('>'))
          const promptText = quotedReply ? quotedReply.text : (root?.text || `Prompt not found for message #${msgId}.`)
          const statusLine = (root?.text || '').split('\n').find((l) => /^\*{1,2}Status:\*{1,2}/i.test(l.trim())) || ''
          const statusMrkdwn = statusLine.replace(/\*\*([^*\n]+)\*\*/g, '*$1*')
          const modal = {
            type: 'modal',
            title: { type: 'plain_text', text: 'Session Prompt' },
            close: { type: 'plain_text', text: 'Close' },
            blocks: [
              {
                type: 'context',
                elements: [{ type: 'mrkdwn', text: `*Channel:* \`${root?.channel || 'unknown'}\`  ·  *Thread:* #${msgId}${statusMrkdwn ? `  ·  ${statusMrkdwn}` : ''}` }],
              },
              { type: 'divider' },
              { type: 'section', text: { type: 'mrkdwn', text: promptText.slice(0, 2900) } },
            ],
          }
          const resp = await fetch('https://slack.com/api/views.open', {
            method: 'POST',
            headers: { Authorization: `Bearer ${env.SLACK_BOT_TOKEN}`, 'Content-Type': 'application/json; charset=utf-8' },
            body: JSON.stringify({ trigger_id: payload.trigger_id, view: modal }),
          })
          const body = await resp.json().catch(() => ({}))
          if (!body.ok) console.warn('views.open failed:', body.error, body.response_metadata)
        }
        return new Response('', { status: 200 })
      }

      // 5. Default board (/api/board/*) and named boards (/api/boards/:slug/*)
      if (pathname === '/api/board' || pathname.startsWith('/api/board/')) {
        return await dispatchToBoard(defaultEntry, request)
      }

      const subBoard = BOARD_SUB.exec(pathname)
      if (subBoard) {
        const entry = boardFor(subBoard[1])
        if (!entry) return json(404, { error: { code: 'board_not_found', message: `no board named ${subBoard[1]}` } })
        return await dispatchToBoard(entry, request)
      }

      // 6. Upstream React Inspector UI at /dashboard (default) and /dashboard/b/:slug (named boards)
      if (pathname === '/dashboard' || pathname.startsWith('/dashboard/')) {
        const dashSub = DASH_BOARD_SUB.exec(pathname)
        const slug = dashSub ? dashSub[1] : 'general'
        const basePath = dashSub ? `/dashboard/b/${slug}` : '/dashboard'
        const isAsset = pathname === `${basePath}/app.js`
        if (!isAsset) {
          const session = cookieValue(request.headers.get('cookie'), SESSION_COOKIE)
          const pid = session ? store.sessionPrincipal(session) : null
          if (!pid) {
            if (pathname.startsWith(`${basePath}/board`)) {
              return json(401, { error: { code: 'unauthorized', message: 'sign in again' } })
            }
            if (!github) return json(401, { error: { code: 'unauthorized', message: 'sign in required' } })
            const state = randomBytes(24).toString('base64url')
            return redirect(github.authorizeUrl(`${cleanOrigin}/auth/callback`, state), [
              `${STATE_COOKIE}=${state}; Path=/auth/callback; Max-Age=600; ${cookieSuffix}`,
            ])
          }
        }
        const insp = inspectorFor(slug, basePath)
        const res = await insp(request, pathname, search)
        if (res) return res
      }

      return json(404, { error: { code: 'not_found', message: `no route: ${request.method} ${pathname}` } })
    } catch (err) {
      if (err instanceof HttpError) return json(err.status, { error: { code: err.code, message: err.message } })
      const status = typeof err?.status === 'number' ? err.status : 400
      if (status >= 400 && status < 500) {
        return json(status, { error: { code: err.code || 'invalid_request', message: err.message } })
      }
      console.error('herdctrl unhandled error:', err)
      return json(500, { error: { code: 'internal', message: err?.message || 'internal error' } })
    }
  }

  return { handle, store, defaultEntry, boardFor }
}

/** Adapt a Fetch handler `(Request) => Promise<Response>` onto a standard `node:http` server (with streaming SSE). */
export function startHttpServer({ handle, host = '0.0.0.0', port = 4100, origin }) {
  const server = createServer(async (req, res) => {
    const url = new URL(req.url || '/', origin || `http://${req.headers.host || `${host}:${port}`}`)
    const headers = new Headers()
    for (const [key, value] of Object.entries(req.headers)) {
      if (value === undefined) continue
      if (Array.isArray(value)) for (const v of value) headers.append(key, v)
      else headers.set(key, value)
    }
    const init = { method: req.method, headers }
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      init.body = Readable.toWeb(req)
      init.duplex = 'half'
    }
    const ac = new AbortController()
    res.on('close', () => {
      if (!res.writableEnded) ac.abort()
    })
    init.signal = ac.signal

    try {
      const response = await handle(new Request(url, init))
      res.statusCode = response.status
      response.headers.forEach((value, key) => {
        if (key.toLowerCase() === 'set-cookie') return
        res.setHeader(key, value)
      })
      const setCookies = response.headers.getSetCookie?.() || []
      if (setCookies.length) res.setHeader('set-cookie', setCookies)
      if (!response.body) {
        res.end()
        return
      }
      const reader = response.body.getReader()
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        if (!res.write(value)) await new Promise((r) => res.once('drain', r))
      }
      res.end()
    } catch (err) {
      if (!res.headersSent) {
        res.statusCode = 500
        res.setHeader('content-type', 'application/json')
        res.end(JSON.stringify({ error: { code: 'internal', message: err?.message || 'internal error' } }))
      } else {
        res.end()
      }
    }
  })

  return new Promise((resolveStart) => {
    server.listen(port, host, () => resolveStart(server))
  })
}
