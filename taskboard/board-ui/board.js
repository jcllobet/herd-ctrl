// The Board protocol as the page uses it: same-origin requests with the session cookie, and the live feed.

const BASE = '/api/board'

export class BoardError extends Error {
  constructor(status, code, message, hint) {
    super(message)
    this.status = status
    this.code = code
    this.hint = hint
  }
}

/** Calls one route. `profile` posts as one of your profiles; a 401 sends the page back through sign-in. */
export async function call(method, path, { body, query, profile, raw, headers = {} } = {}) {
  const url = new URL(BASE + path, location.origin)
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value === undefined || value === null || value === '') continue
    for (const one of Array.isArray(value) ? value : [value]) url.searchParams.append(key, one)
  }
  const init = { method, credentials: 'same-origin', headers: { ...headers } }
  if (profile) init.headers['x-board-profile'] = profile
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

/** Uploads one file and answers its attachment: `{ id, name, type, size }`. */
export async function upload(file, profile) {
  const { attachment } = await call('POST', '/attachments', {
    raw: file,
    profile,
    headers: { 'content-type': file.type || 'application/octet-stream', 'x-board-filename': encodeURIComponent(file.name || 'pasted') },
  })
  return attachment
}

export const attachmentUrl = (id) => `${BASE}/attachments/${encodeURIComponent(id)}`

/**
 * Follows the board's events from `after`, with the server-sent stream, which reconnects from the last
 * event it saw. `onEvent` gets each event; `onState` gets 'live' or 'reconnecting'.
 */
export function follow(after, onEvent, onState) {
  let cursor = after
  let source = null
  let closed = false
  const open = () => {
    if (closed) return
    const url = new URL(BASE + '/events', location.origin)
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
