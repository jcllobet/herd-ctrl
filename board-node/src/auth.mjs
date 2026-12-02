import { HttpError } from '@vercel/board'
import { compileAccess, oidcTokens, parseCan } from '@vercel/board/access'
import { ROLE_CAPS, appCap } from './store.mjs'

export const SESSION_COOKIE = 'hb_session'
export const STATE_COOKIE = 'hb_state'
const REFRESH_SECONDS = 6 * 3600

export function cookieValue(header, name) {
  if (!header) return ''
  for (const part of header.split(';')) {
    const eq = part.indexOf('=')
    if (eq > 0 && part.slice(0, eq).trim() === name) return decodeURIComponent(part.slice(eq + 1).trim())
  }
  return ''
}

function canHeaderText(access) {
  const entries = Object.entries(access.summary()).map(([p, perms]) => `${p}=${perms.join(',')}`)
  return entries.length > 0 ? entries.join(';') : '*='
}

/** Compute the effective channel-access cap for a GitHub member (`null` for uncapped owners). */
function memberScope(store, member) {
  const role = store.roleOf(member.login)
  if (role === 'owner') return null
  const repoRules = {}
  for (const r of member.repos || []) repoRules[`${r.channel}/`] = 'all'
  let access = Object.keys(repoRules).length ? compileAccess(repoRules) : compileAccess([])
  const cap = ROLE_CAPS[role]
  if (cap) access = access.narrow(compileAccess({ '*': cap }))
  return access
}

/** Refresh a member's GitHub repository list every 6 hours in the background when stale. */
async function refreshIfStale(store, github, member) {
  if (!github || !member.github || Date.now() / 1000 - member.refreshed < REFRESH_SECONDS) return member
  try {
    let token = member.github
    let refreshToken = member.refresh
    let expiresIn = Math.max(60, Math.floor((member.github_expires || Date.now() / 1000 + 3600) - Date.now() / 1000))
    if (member.github_expires && member.github_expires <= Date.now() / 1000 + 60 && member.refresh) {
      const grant = await github.exchange({ grant_type: 'refresh_token', refresh_token: member.refresh })
      token = grant.access_token
      refreshToken = grant.refresh_token ?? member.refresh
      expiresIn = grant.expires_in
    }
    const { user, repos } = await github.repositories(token)
    return store.rememberMember({ user, repos, accessToken: token, refreshToken, expiresIn })
  } catch (err) {
    console.warn(`refreshing ${member.login}'s repos failed: ${err.message}`)
    return member
  }
}

/**
 * Identify a herdctrl caller from session cookie, app token (`tba_`), or personal/owner token (`tb_`).
 * Returns `{ principal, scope, isOwner }` or `null` (letting `oidcTokens()` handle JWTs).
 */
export async function identifyCaller(request, store, github, origin) {
  const headers = request.headers
  const session = cookieValue(headers.get('cookie'), SESSION_COOKIE)
  if (session) {
    const pid = store.sessionPrincipal(session)
    if (!pid) throw new HttpError(401, 'unauthorized', 'your session ended; sign in again')
    if (request.method && request.method !== 'GET' && request.method !== 'HEAD') {
      const reqOrigin = headers.get('origin') || ''
      if (!reqOrigin || new URL(reqOrigin).host !== new URL(origin).host) {
        throw new HttpError(403, 'forbidden', "a write with a session cookie must come from this site's own pages")
      }
    }
    let member = store.member(pid)
    if (!member) throw new HttpError(401, 'unauthorized', 'unknown session member; sign in again')
    member = await refreshIfStale(store, github, member)
    const scope = memberScope(store, member)
    return {
      principal: { id: member.principal, kind: 'person', handle: member.login },
      scope,
      isOwner: store.roleOf(member.login) === 'owner',
    }
  }

  const auth = headers.get('authorization') || ''
  if (!auth.startsWith('Bearer ')) return null
  const raw = auth.slice(7)

  if (raw.startsWith('tba_')) {
    const found = store.findAppToken(raw)
    if (!found) throw new HttpError(401, 'unauthorized', 'invalid or expired app token')
    const cap = appCap(found.app.scopes)
    return {
      principal: { id: `herdctrl:app:${found.app.client_id}`, kind: 'person', handle: found.app.slug, expiresAt: found.expiresAt },
      scope: compileAccess({ '*': cap }),
      isOwner: false,
    }
  }

  if (raw.startsWith('tb_')) {
    const row = store.findToken(raw)
    if (!row) throw new HttpError(401, 'unauthorized', 'invalid or expired token')
    let scope = row.can === 'all' ? null : compileAccess(row.can)
    let isOwner = store.roleOf(row.handle) === 'owner' || row.principal.startsWith('local:user:')
    if (row.principal.startsWith('github:user:')) {
      let member = store.member(row.principal)
      if (member) {
        member = await refreshIfStale(store, github, member)
        const mScope = memberScope(store, member)
        if (mScope) scope = scope ? scope.narrow(mScope) : mScope
        isOwner = store.roleOf(member.login) === 'owner'
      }
    }
    return {
      principal: {
        id: row.principal,
        kind: row.kind,
        handle: row.handle,
        expiresAt: row.expires ? new Date(row.expires * 1000) : null,
      },
      scope,
      isOwner,
    }
  }

  return null
}

/** Return a Request with `x-board-can` intersected with `scope` (never widening). */
export function applyScope(request, scope) {
  if (!scope) return request
  const incoming = request.headers.get('x-board-can')
  const effective = incoming ? scope.narrow(compileAccess(parseCan(incoming))) : scope
  const headers = new Headers(request.headers)
  headers.set('x-board-can', canHeaderText(effective))
  return new Request(request, { headers })
}

/** Build the `authenticate` function passed to upstream `board({ authenticate })`: GitHub + tokens + GitHub Actions/custom OIDC (NO Vercel login). */
export function makeAuthenticate(store, github, origin) {
  const oidc = oidcTokens()
  return async (request) => {
    const identified = await identifyCaller(request, store, github, origin)
    if (identified) return identified.principal
    // Only allow non-Vercel OIDC tokens (GitHub Actions + granted custom OIDC issuers)
    const auth = request.headers.get('authorization') || ''
    if (auth.startsWith('Bearer ') && auth.slice(7).split('.').length === 3) {
      try {
        const payload = JSON.parse(Buffer.from(auth.slice(7).split('.')[1], 'base64url').toString('utf8'))
        if (typeof payload.iss === 'string' && /^https:\/\/oidc\.vercel\.com(?:\/|$)/.test(payload.iss)) {
          throw new HttpError(401, 'unauthorized', 'Vercel login is disabled on herdctrl; sign in with GitHub')
        }
      } catch (err) {
        if (err instanceof HttpError) throw err
      }
      return oidc(request)
    }
    return null
  }
}
