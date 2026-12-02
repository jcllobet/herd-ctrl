import { createHash, randomBytes, timingSafeEqual } from 'node:crypto'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { DatabaseSync } from 'node:sqlite'

export const ROLES = ['owner', 'member', 'viewer']
export const ROLE_CAPS = { owner: null, member: null, viewer: ['read', 'react'] }
export const SCOPE_PERMS = {
  'read:board': ['read'],
  'write:board': ['read', 'post', 'react', 'label'],
  'sync:board': ['read', 'sync'],
  'admin:board': ['read', 'post', 'react', 'label', 'sync', 'manage'],
}

const SLUG = /^[a-z0-9][a-z0-9_-]{0,63}$/
const SCHEMA = `
CREATE TABLE IF NOT EXISTS members (
  principal TEXT PRIMARY KEY, user_id INTEGER NOT NULL, login TEXT NOT NULL,
  avatar TEXT, repos TEXT NOT NULL, github TEXT, refresh TEXT,
  github_expires REAL, refreshed REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS web_sessions (
  hash TEXT PRIMARY KEY, principal TEXT NOT NULL, until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
  hash TEXT PRIMARY KEY, principal TEXT NOT NULL, kind TEXT NOT NULL,
  handle TEXT NOT NULL, name TEXT NOT NULL, avatar TEXT,
  can TEXT NOT NULL, expires REAL
);
CREATE TABLE IF NOT EXISTS roles (
  login TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('owner','member','viewer')),
  updated_by TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS apps (
  client_id TEXT PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  secret_hash TEXT NOT NULL, scopes TEXT NOT NULL, created_by TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_tokens (
  hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS boards (
  id TEXT PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  is_default INTEGER NOT NULL DEFAULT 0, created_by TEXT, created_at TEXT NOT NULL
);
`

export const digest = (value) => createHash('sha256').update(value).digest('hex')
export const nowIso = () => new Date().toISOString()
export const slugify = (name) =>
  name.trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^[-_]+|[-_]+$/g, '').slice(0, 64)

export function appCap(scopes) {
  const perms = new Set()
  for (const scope of scopes) {
    if (!Object.hasOwn(SCOPE_PERMS, scope)) throw new Error(`unknown scope ${scope}`)
    for (const p of SCOPE_PERMS[scope]) perms.add(p)
  }
  return [...perms]
}

/** Shared SQLite store for herdctrl's GitHub members, sessions, tokens, roles, apps, and named boards. */
export class HerdctrlStore {
  constructor(directory, origin, initialOwners = []) {
    this.directory = directory
    this.origin = origin.replace(/\/+$/, '')
    mkdirSync(directory, { recursive: true })
    this.db = new DatabaseSync(join(directory, 'herdctrl.sqlite3'))
    this.db.exec('PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=15000;')
    this.db.exec(SCHEMA)
    if (this.db.prepare('SELECT COUNT(*) AS n FROM boards').get().n === 0) {
      this.db.prepare('INSERT INTO boards VALUES (?,?,?,?,?,?)').run('brd_general', 'general', 'General', 1, 'system', nowIso())
    }
    for (const login of initialOwners) {
      const clean = login.trim().toLowerCase()
      if (clean) this.db.prepare('INSERT OR IGNORE INTO roles VALUES (?,?,?,?)').run(clean, 'owner', 'system', nowIso())
    }
  }

  roleOf(login) {
    const row = this.db.prepare('SELECT role FROM roles WHERE login=?').get(login.toLowerCase())
    return row ? row.role : 'member'
  }

  listRoles() {
    return this.db.prepare('SELECT login, role, updated_by, updated_at FROM roles ORDER BY login').all()
  }

  setRole(actor, login, role) {
    if (!ROLES.includes(role)) throw new Error(`role must be one of ${ROLES.join(', ')}`)
    const clean = login.trim().toLowerCase()
    if (!clean || clean.length > 100) throw new Error('login is required')
    this.db.prepare(
      'INSERT INTO roles VALUES (?,?,?,?) ON CONFLICT(login) DO UPDATE SET role=excluded.role, updated_by=excluded.updated_by, updated_at=excluded.updated_at',
    ).run(clean, role, actor, nowIso())
    return { login: clean, role }
  }

  rememberMember({ user, repos, accessToken, refreshToken, expiresIn }) {
    const principal = `github:user:${user.id}`
    const expires = Date.now() / 1000 + (expiresIn ?? 2 ** 31)
    this.db.prepare(
      `INSERT INTO members VALUES (?,?,?,?,?,?,?,?,?)
       ON CONFLICT(principal) DO UPDATE SET login=excluded.login, avatar=excluded.avatar, repos=excluded.repos,
       github=excluded.github, refresh=excluded.refresh, github_expires=excluded.github_expires, refreshed=excluded.refreshed`,
    ).run(principal, user.id, user.login, user.avatar_url ?? null, JSON.stringify(repos), accessToken ?? null,
      refreshToken ?? null, expires, Date.now() / 1000)
    return this.member(principal)
  }

  member(principal) {
    const row = this.db.prepare('SELECT * FROM members WHERE principal=?').get(principal)
    if (!row) return null
    return { ...row, repos: JSON.parse(row.repos) }
  }

  memberByLogin(login) {
    const row = this.db.prepare('SELECT * FROM members WHERE lower(login)=?').get(login.toLowerCase())
    if (!row) return null
    return { ...row, repos: JSON.parse(row.repos) }
  }

  startSession(principal, days = 30) {
    const session = randomBytes(32).toString('base64url')
    const now = Date.now() / 1000
    this.db.prepare('DELETE FROM web_sessions WHERE until<=?').run(now)
    this.db.prepare('INSERT INTO web_sessions VALUES (?,?,?)').run(digest(session), principal, now + days * 86400)
    return session
  }

  sessionPrincipal(session) {
    const row = this.db.prepare('SELECT principal FROM web_sessions WHERE hash=? AND until>?').get(digest(session), Date.now() / 1000)
    return row ? row.principal : null
  }

  endSession(session) {
    this.db.prepare('DELETE FROM web_sessions WHERE hash=?').run(digest(session))
  }

  issueToken(principal, kind, handle, name, avatar = null, can = 'all', days = 30) {
    const token = 'tb_' + randomBytes(32).toString('base64url')
    const expires = days ? Date.now() / 1000 + days * 86400 : null
    this.db.prepare('INSERT INTO tokens VALUES (?,?,?,?,?,?,?,?)').run(digest(token), principal, kind, handle, name, avatar, JSON.stringify(can), expires)
    return token
  }

  seedOwnerToken(rawToken, login) {
    if (!rawToken || !login) return
    const existing = this.memberByLogin(login)
    const principal = existing ? existing.principal : `local:user:${login}`
    const avatar = existing ? existing.avatar : null
    this.db.prepare('INSERT OR REPLACE INTO tokens VALUES (?,?,?,?,?,?,?,?)').run(
      digest(rawToken), principal, 'person', login, login, avatar, JSON.stringify('all'), null,
    )
  }

  findToken(rawToken) {
    const row = this.db.prepare('SELECT * FROM tokens WHERE hash=?').get(digest(rawToken))
    if (!row) return null
    if (row.expires !== null && row.expires <= Date.now() / 1000) return null
    return { ...row, can: JSON.parse(row.can) }
  }

  listApps() {
    return this.db.prepare('SELECT client_id, slug, name, scopes, created_by, created_at FROM apps ORDER BY slug').all().map((r) => ({
      clientId: r.client_id, slug: r.slug, name: r.name, scopes: JSON.parse(r.scopes), createdBy: r.created_by, createdAt: r.created_at,
    }))
  }

  getApp(idOrSlug) {
    const row = this.db.prepare('SELECT * FROM apps WHERE client_id=? OR slug=?').get(idOrSlug, idOrSlug.toLowerCase())
    return row ? { ...row, scopes: JSON.parse(row.scopes) } : null
  }

  createApp(actor, { name, slug, scopes }) {
    const cleanName = String(name ?? '').trim()
    if (!cleanName || cleanName.length > 80) throw new Error('name is 1 to 80 characters')
    const cleanSlug = (slug ? String(slug) : slugify(cleanName)).trim().toLowerCase()
    if (!SLUG.test(cleanSlug)) throw new Error('slug is lowercase letters, numbers, - and _')
    const chosen = Array.isArray(scopes) && scopes.length ? scopes : ['read:board', 'write:board']
    appCap(chosen)
    if (this.db.prepare('SELECT 1 FROM apps WHERE slug=?').get(cleanSlug)) {
      const err = new Error(`an app with slug ${cleanSlug} already exists`)
      err.status = 409
      err.code = 'app_exists'
      throw err
    }
    const clientId = 'app_' + randomBytes(8).toString('hex')
    const clientSecret = 'hcs_' + randomBytes(32).toString('base64url')
    const createdAt = nowIso()
    this.db.prepare('INSERT INTO apps VALUES (?,?,?,?,?,?,?)').run(clientId, cleanSlug, cleanName, digest(clientSecret), JSON.stringify(chosen), actor, createdAt)
    return { app: { clientId, slug: cleanSlug, name: cleanName, scopes: chosen, createdBy: actor, createdAt }, client_secret: clientSecret }
  }

  revokeApp(idOrSlug) {
    const app = this.getApp(idOrSlug)
    if (!app) return { revoked: false }
    this.db.prepare('DELETE FROM apps WHERE client_id=?').run(app.client_id)
    this.db.prepare('DELETE FROM app_tokens WHERE client_id=?').run(app.client_id)
    return { revoked: true }
  }

  issueAppToken(clientId, clientSecret) {
    const app = this.getApp(String(clientId ?? ''))
    if (!app || typeof clientSecret !== 'string') return null
    const a = Buffer.from(digest(clientSecret), 'hex')
    const b = Buffer.from(app.secret_hash, 'hex')
    if (a.length !== b.length || !timingSafeEqual(a, b)) return null
    const token = 'tba_' + randomBytes(32).toString('base64url')
    const expires = Date.now() / 1000 + 12 * 3600
    this.db.prepare('DELETE FROM app_tokens WHERE expires<=?').run(Date.now() / 1000)
    this.db.prepare('INSERT INTO app_tokens VALUES (?,?,?)').run(digest(token), app.client_id, expires)
    return {
      access_token: token, token_type: 'Bearer', expires_at: new Date(expires * 1000).toISOString(),
      app: { clientId: app.client_id, slug: app.slug, name: app.name, scopes: app.scopes },
    }
  }

  findAppToken(rawToken) {
    const row = this.db.prepare('SELECT client_id, expires FROM app_tokens WHERE hash=? AND expires>?').get(digest(rawToken), Date.now() / 1000)
    if (!row) return null
    const app = this.getApp(row.client_id)
    return app ? { app, expiresAt: new Date(row.expires * 1000) } : null
  }

  boardView(row) {
    const url = row.is_default ? `${this.origin}/api/board` : `${this.origin}/api/boards/${row.slug}`
    return { id: row.id, slug: row.slug, name: row.name, default: Boolean(row.is_default), url }
  }

  listBoards() {
    const rows = this.db.prepare('SELECT * FROM boards ORDER BY is_default DESC, slug').all()
    const boards = rows.map((r) => this.boardView(r))
    return { boards, defaultBoardId: boards.find((b) => b.default)?.id ?? null }
  }

  getBoard(slug) {
    const row = this.db.prepare('SELECT * FROM boards WHERE slug=?').get(slug.toLowerCase())
    return row ? this.boardView(row) : null
  }

  createBoard(actor, { name, slug }) {
    const cleanName = String(name ?? '').trim()
    if (!cleanName || cleanName.length > 80) throw new Error('name is 1 to 80 characters')
    const cleanSlug = (slug ? String(slug) : slugify(cleanName)).trim().toLowerCase()
    if (!SLUG.test(cleanSlug)) throw new Error('slug is lowercase letters, numbers, - and _')
    if (this.db.prepare('SELECT 1 FROM boards WHERE slug=?').get(cleanSlug)) {
      const err = new Error(`a board named ${cleanSlug} already exists`)
      err.status = 409
      err.code = 'board_exists'
      throw err
    }
    const id = 'brd_' + randomBytes(6).toString('hex')
    this.db.prepare('INSERT INTO boards VALUES (?,?,?,?,?,?)').run(id, cleanSlug, cleanName, 0, actor, nowIso())
    return { board: this.boardView(this.db.prepare('SELECT * FROM boards WHERE id=?').get(id)) }
  }
}
