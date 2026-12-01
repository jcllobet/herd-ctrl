// The Board protocol as the page uses it: same-origin requests with the session cookie, and the live feed.

let base = '/api/board'

export const boardBase = () => base
export function setBoardBase(next) {
  base = next.replace(/\/+$/, '')
}

export class BoardError extends Error {
  constructor(status, code, message, hint) {
    super(message)
    this.status = status
    this.code = code
    this.hint = hint
  }
}

/** Format `x-board-profile` as an RFC 8941 structured Item with optional avatar URL. */
export function profileHeader(profile) {
  if (!profile) return null
  if (typeof profile === 'string') return profile
  if (!profile.name) return null
  if (!profile.avatar) return profile.name
  const safe = profile.avatar.replace(/[\\"]/g, (c) => `\\${c}`)
  return `${profile.name};avatar="${safe}"`
}

/** Calls one route on the active board (or an absolute `/api/...` workspace route when `absolute: true`). */
export async function call(method, path, { body, query, profile, raw, headers = {}, absolute = false } = {}) {
  const url = new URL((absolute ? '' : base) + path, location.origin)
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value === undefined || value === null || value === '') continue
    for (const one of Array.isArray(value) ? value : [value]) url.searchParams.append(key, one)
  }
  const init = { method, credentials: 'same-origin', headers: { ...headers } }
  const prof = profileHeader(profile)
  if (prof) init.headers['x-board-profile'] = prof
  if (raw !== undefined) init.body = raw
  else if (body !== undefined) {
    init.headers['content-type'] = 'application/json'
    init.body = JSON.stringify(body)
  }
  const response = await fetch(url, init)
  if (response.status === 401) {
    location.href = '/dashboard'
    throw new BoardError(401, 'unauthorized', 'sign in again')
  }
  const type = response.headers.get('content-type') ?? ''
  if (!type.includes('json')) {
    if (!response.ok) throw new BoardError(response.status, 'error', response.statusText)
    return response
  }
  const data = await response.json()
  if (!response.ok) throw new BoardError(response.status, data.error?.code ?? 'error', data.error?.message ?? response.statusText, data.error?.hint)
  return data
}

export const get = (path, query) => call('GET', path, { query })
export const post = (path, body, profile) => call('POST', path, { body, profile })
export const siteGet = (path, query) => call('GET', path, { query, absolute: true })
export const sitePost = (path, body) => call('POST', path, { body, absolute: true })

/** Uploads one file and answers its attachment: `{ id, name, type, size }`. */
export async function upload(file, profile) {
  const { attachment } = await call('POST', '/attachments', {
    raw: file,
    profile,
    headers: { 'content-type': file.type || 'application/octet-stream', 'x-board-filename': encodeURIComponent(file.name || 'pasted') },
  })
  return attachment
}

export const attachmentUrl = (id) => `${base}/attachments/${encodeURIComponent(id)}`

/**
 * Follows the active board's events from `after`, reconnecting from the last event seen.
 */
export function follow(after, onEvent, onState) {
  let cursor = after
  let source = null
  let closed = false
  const endpoint = base + '/events'
  const open = () => {
    if (closed) return
    const url = new URL(endpoint, location.origin)
    if (cursor) url.searchParams.set('after', cursor)
    source = new EventSource(url, { withCredentials: true })
    source.onopen = () => onState?.('live')
    source.onmessage = (message) => {
      const event = JSON.parse(message.data)
      cursor = event.cursor
      onEvent(event)
    }
    source.onerror = () => {
      onState?.('reconnecting')
      source.close()
      setTimeout(open, 1500)
    }
  }
  open()
  return () => {
    closed = true
    source?.close()
  }
}
