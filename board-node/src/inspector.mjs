import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { inspector } from '@vercel/board/inspect'

const require = createRequire(import.meta.url)
const BOARD_PKG_DIR = dirname(require.resolve('@vercel/board/package.json'))
const APP_JS_PATH = join(BOARD_PKG_DIR, 'dist/inspect/app.js')
const TOKEN = 'page'

let cachedAppJs = null
let cachedCss = null

async function loadAppJs() {
  if (!cachedAppJs) cachedAppJs = await readFile(APP_JS_PATH, 'utf8')
  return cachedAppJs
}

/** Extract upstream Inspector's exact CSS once by asking its own `inspector()` handler for its HTML shell. */
async function loadCss() {
  if (cachedCss !== null) return cachedCss
  const dummy = { me: async () => ({ actor: 'a', principal: 'a', kind: 'person', handle: 'a', name: 'a', avatar: null, profile: null, expiresAt: null, can: {} }) }
  const handler = inspector({ board: dummy, basePath: '/dashboard' })
  const res = await handler(new Request('http://127.0.0.1/dashboard'))
  const html = await res.text()
  const match = /<style>([\s\S]*?)<\/style>/.exec(html)
  cachedCss = match ? match[1] : ''
  return cachedCss
}

function escapeAttr(value) {
  return String(value).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)
}

function htmlShell(base, version) {
  return async () => {
    const css = await loadCss()
    return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="inspect-token" content="${TOKEN}">
<meta name="inspect-profile" content="null">
<meta name="inspect-base" content="${escapeAttr(base)}">
<title>herdctrl</title>
<style>${css}</style>
</head>
<body>
<div id="root"></div>
<script type="module" src="${escapeAttr(base)}/app.js?v=${escapeAttr(version)}"></script>
</body>
</html>`
  }
}

const CSP = [
  "default-src 'none'",
  'img-src https: http://localhost:* http://127.0.0.1:* data: blob:',
  'media-src blob:',
  "style-src 'unsafe-inline'",
  "script-src 'self'",
  "connect-src 'self'",
  "form-action 'none'",
  "base-uri 'none'",
  "frame-ancestors 'none'",
].join('; ')

/**
 * Serve Vercel Board's prebuilt 5,971-line React Inspector UI at `basePath` (e.g. `/dashboard`),
 * proxying `/dashboard/board/*` into `forwardToBoard(request, subPath)` WITH the visitor's own
 * GitHub session cookie so every person reads and writes as themselves (and receives mention alerts).
 */
export function makeInspector({ basePath = '/dashboard', origin, version = '0.57.0', forwardToBoard }) {
  const base = basePath.replace(/\/+$/, '')
  const renderShell = htmlShell(base, version)

  return async function handleInspector(request, pathname, search) {
    if (pathname === `${base}/app.js`) {
      return new Response(await loadAppJs(), {
        status: 200,
        headers: { 'content-type': 'text/javascript; charset=utf-8', 'cache-control': 'public, max-age=3600' },
      })
    }

    if (pathname === `${base}/board` || pathname.startsWith(`${base}/board/`)) {
      const reading = request.method === 'GET' || request.method === 'HEAD'
      const site = request.headers.get('sec-fetch-site')
      if (request.headers.get('x-inspect-token') !== TOKEN || (site !== null && site !== 'same-origin')) {
        return Response.json({ error: { code: 'forbidden', message: "the board is reachable only from the inspector's own page" } }, { status: 403 })
      }
      if (!reading) {
        const reqOrigin = request.headers.get('origin') || ''
        if (!reqOrigin || new URL(reqOrigin).host !== new URL(origin).host) {
          return Response.json({ error: { code: 'forbidden', message: 'cross-origin write refused' } }, { status: 403 })
        }
      }
      const subPath = pathname.slice(`${base}/board`.length) || '/'
      return forwardToBoard(request, subPath, search)
    }

    if (request.method !== 'GET') return null
    return new Response(await renderShell(), {
      status: 200,
      headers: {
        'content-type': 'text/html; charset=utf-8',
        'cache-control': 'no-store',
        'content-security-policy': CSP,
      },
    })
  }
}
