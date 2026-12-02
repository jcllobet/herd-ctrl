// herdctrl: the board as channels, threads, and tasks, like Slack, for people and their agents.
import { attachmentUrl, follow, get, post, setBoardBase, siteGet, sitePost, upload } from './board.js'

const $app = document.getElementById('app')
const PERMISSIONS = ['read', 'post', 'react', 'label', 'sync', 'manage']
const QUICK_EMOJI = { eyes: '👀', white_check_mark: '✅', thumbs_up: '👍', heart: '❤️', tada: '🎉', rocket: '🚀', thinking_face: '🤔', warning: '⚠️' }
const TASK_STATES = ['open', 'waiting', 'ready', 'claimed', 'blocked', 'completed', 'failed', 'canceled', 'all']
const SCOPES = ['read:board', 'write:board', 'sync:board', 'admin:board']

const state = {
  me: null,
  discovery: null,
  boards: [],
  boardSlug: localStorage.getItem('herdctrl.board') || 'general',
  channels: {},
  actors: {},
  route: null,
  threads: [],
  older: null,
  thread: null,
  activity: [],
  tasks: [],
  filters: { label: '', from: '', text: '' },
  profile: localStorage.getItem('herdctrl.profile') || '',
  avatars: JSON.parse(localStorage.getItem('herdctrl.avatars') || '{}'),
  seen: JSON.parse(localStorage.getItem('herdctrl.seen') || '{}'),
  claims: {},
  live: 'connecting',
  stopFollow: null,
  toast: null,
  modal: null,
  replyTo: null,
  settings: {},
}

// ---- small DOM helpers ------------------------------------------------------------------------

function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag)
  for (const [key, value] of Object.entries(attrs ?? {})) {
    if (value === undefined || value === null || value === false) continue
    if (key.startsWith('on')) node.addEventListener(key.slice(2).toLowerCase(), value)
    else if (key === 'html') node.innerHTML = value
    else node.setAttribute(key, value === true ? '' : value)
  }
  for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child.nodeType ? child : String(child))
  return node
}

const esc = (text) => String(text).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c])

function ago(iso) {
  if (!iso) return ''
  const seconds = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000))
  if (seconds < 60) return `${seconds}s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`
  return `${Math.floor(seconds / 86400)}d`
}

function left(iso) {
  const seconds = Math.max(0, Math.ceil((Date.parse(iso) - Date.now()) / 1000))
  return seconds >= 3600 ? `${Math.floor(seconds / 3600)}h ${String(Math.floor((seconds % 3600) / 60)).padStart(2, '0')}m` : `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
}

/** A text's first line as plain words: an exact mention by actor ID shows as that actor's handle. */
const firstLine = (text) => ((text || '').split('\n').find((line) => line.trim())?.trim() ?? '').replace(/@\[([^\]\s]+)\]/g, (_, id) => `@${state.actors[id]?.handle ?? id}`)
const authorName = (message) => (message.author ? (message.author.via ? `${message.author.name} via ${message.author.via.name}` : message.author.name) : message.by.actor)
const initial = (name) => (name || '?').trim().charAt(0).toUpperCase()

function toast(text, kind = 'info') {
  state.toast = { text, kind }
  renderToast()
  clearTimeout(toast.timer)
  toast.timer = setTimeout(() => {
    state.toast = null
    renderToast()
  }, 5000)
}

async function attempt(work) {
  try {
    return await work()
  } catch (error) {
    toast(error.message || String(error), 'error')
    return null
  }
}

/** Text as the board stores it, shown: escaped, then code, bold, links, and mentions by name. */
function rich(text) {
  const blocks = []
  let out = esc(text).replace(/```(?:[^\n`]*)\n([\s\S]*?)```/g, (_, code) => {
    blocks.push(`<pre>${code}</pre>`)
    return `\u0000${blocks.length - 1}\u0000`
  })
  out = out
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/@\[([^\]\s]+)\]/g, (_, id) => `<span class="mention${id === state.me?.actor || id === state.me?.principal ? ' me' : ''}">@${esc(state.actors[id]?.handle ?? id)}</span>`)
    .replace(/(^|[^\w@])@([a-z0-9][a-z0-9._/-]*[a-z0-9])/gi, (_, before, handle) => `${before}<span class="mention${handle.toLowerCase() === state.me?.handle.toLowerCase() ? ' me' : ''}">@${handle}</span>`)
  return out.replace(/\u0000(\d+)\u0000/g, (_, at) => blocks[Number(at)])
}

// ---- routing ----------------------------------------------------------------------------------

function route() {
  const path = decodeURIComponent(location.pathname.replace(/^\/dashboard/, '') || '/')
  const query = new URLSearchParams(location.search)
  if (path.startsWith('/c/')) return { view: 'channel', channel: path.slice(3), thread: query.get('thread') }
  if (path === '/tasks') {
    return {
      view: 'tasks',
      state: query.get('state') || 'open',
      channel: query.get('channel') || '',
      label: query.get('label') || '',
      owner: query.get('owner') || '',
      for: query.get('for') || '',
      thread: query.get('thread'),
    }
  }
  if (path.startsWith('/settings')) return { view: 'settings', section: path.split('/')[2] || 'access' }
  return { view: 'activity', thread: query.get('thread') }
}

function go(path, replace = false) {
  history[replace ? 'replaceState' : 'pushState'](null, '', '/dashboard' + path)
  load()
}

window.addEventListener('popstate', () => load())

function link(path, label, attrs = {}) {
  return h('a', { href: '/dashboard' + path, ...attrs, onClick: (event) => {
    if (event.metaKey || event.ctrlKey) return
    event.preventDefault()
    go(path)
  } }, label)
}

const threadLink = (id) => {
  const r = state.route
  const base = r.view === 'channel' ? `/c/${r.channel}` : r.view === 'tasks' ? '/tasks' : '/'
  const query = new URLSearchParams(location.search)
  query.set('thread', id)
  return `${base}?${query}`
}

const tasksUrl = (changes) => {
  const r = state.route
  const next = { state: r.state || 'open', channel: r.channel || '', label: r.label || '', owner: r.owner || '', for: r.for || '', ...changes }
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(next)) if (v) q.set(k, v)
  return `/tasks?${q}`
}

// ---- loading ----------------------------------------------------------------------------------

async function connectBoard(slug) {
  state.boardSlug = slug
  localStorage.setItem('herdctrl.board', slug)
  setBoardBase(slug === 'general' ? '/api/board' : `/api/boards/${encodeURIComponent(slug)}`)
  state.stopFollow?.()
  state.channels = {}
  state.threads = []
  state.thread = null
  state.activity = []
  state.tasks = []
  const [me, discovery] = await Promise.all([get('/me'), get('/')])
  state.me = me
  state.discovery = discovery
  await Promise.all([loadChannels(), loadActors()])
  const page = await get('/events', { last: 1 })
  state.stopFollow = follow(page.cursor, onEvent, (live) => {
    state.live = live
    renderStatus()
  })
}

async function boot() {
  const listed = await siteGet('/api/boards').catch(() => ({ boards: [{ id: 'brd_general', slug: 'general', name: 'General', default: true }] }))
  state.boards = listed.boards ?? []
  if (!state.boards.some((b) => b.slug === state.boardSlug)) state.boardSlug = 'general'
  await connectBoard(state.boardSlug)
  askForNotifications()
  load()
}

async function loadChannels() {
  const { channels } = await get('/channels', { limit: 500 })
  state.channels = Object.fromEntries(channels.map((channel) => [channel.path, channel]))
  if (Object.keys(state.seen).length === 0) markSeen(...channels)
}

async function loadActors() {
  const { actors } = await get('/actors')
  state.actors = Object.fromEntries(actors.map((actor) => [actor.id, actor]))
}

function markSeen(...channels) {
  for (const channel of channels) if (channel?.lastIndex !== undefined) state.seen[`${state.boardSlug}:${channel.path}`] = Math.max(state.seen[`${state.boardSlug}:${channel.path}`] ?? 0, channel.lastIndex)
  localStorage.setItem('herdctrl.seen', JSON.stringify(state.seen))
}

async function load() {
  state.route = route()
  const r = state.route
  render()
  if (r.view === 'channel') {
    markSeen(state.channels[r.channel])
    await loadThreads()
  } else if (r.view === 'activity') {
    const { events } = await get('/events', { last: 100 })
    state.activity = events.filter((event) => event.type === 'message.posted').reverse()
  } else if (r.view === 'tasks') {
    const { tasks } = await get('/tasks', {
      state: r.state,
      channel: r.channel || undefined,
      label: r.label || undefined,
      owner: r.owner || undefined,
      for: r.for || undefined,
      limit: 200,
    })
    state.tasks = tasks
  } else if (r.view === 'settings') {
    await loadSettings(r.section)
  }
  if (r.thread) await loadThread(r.thread)
  else state.thread = null
  render()
}

async function loadThreads(more = false) {
  const r = state.route
  const { label, from, text } = state.filters
  const page = await get('/threads', { channel: r.channel, label: label || undefined, from: from || undefined, text: text || undefined, before: more ? state.older : undefined, limit: 40 })
  state.threads = more ? [...page.threads, ...state.threads] : page.threads
  state.older = page.older ?? null
}

async function loadThread(id) {
  state.replyTo = null
  state.thread = await attempt(() => get(`/messages/${encodeURIComponent(id)}`))
  if (state.thread) {
    const synced = await attempt(() => get(`/messages/${encodeURIComponent(id)}/sync`))
    state.thread.synced = synced?.targets ?? []
  }
}

async function loadSettings(section) {
  const s = state.settings
  if (section === 'access') {
    s.grants = await get('/grants').then((r) => r.grants).catch((error) => ({ error: error.message }))
    s.roles = await siteGet('/api/admin/roles').then((r) => r.roles).catch(() => null)
    s.apps = await siteGet('/api/admin/apps').then((r) => r.apps).catch(() => null)
  } else if (section === 'schemas') s.schemas = (await get('/schemas')).schemas
  else if (section === 'schedules') s.schedules = (await get('/schedules', { all: true })).schedules
  else if (section === 'watchers') s.watchers = (await get('/watchers')).watchers
  else if (section === 'sync') {
    const key = s.syncKey || state.discovery?.sync?.[0]?.key || 'slack'
    s.syncKey = key
    s.inbox = await get(`/inbox/${encodeURIComponent(key)}`, { limit: 50 }).then((r) => r.events).catch((error) => ({ error: error.message }))
  }
}

// ---- the live feed ----------------------------------------------------------------------------

function onEvent(event) {
  if (event.actor) state.actors[event.actor.id] = { ...state.actors[event.actor.id], ...event.actor }
  const message = event.message
  if (event.type === 'channel.created' || (message && !state.channels[message.channel])) loadChannels().then(render)
  if (message) {
    const channel = state.channels[message.channel]
    if (channel && event.type === 'message.posted') {
      channel.lastIndex = Number(event.cursor)
      channel.messages = (channel.messages ?? 0) + 1
      if (state.route.view === 'channel' && state.route.channel === message.channel) markSeen(channel)
    }
    if (event.type === 'message.posted') {
      state.activity.unshift(event)
      notify(event)
    }
    const root = message.re ?? message.id
    const at = state.threads.findIndex((t) => t.message.id === root)
    if (state.route.view === 'channel' && message.channel === state.route.channel) {
      if (message.re === null) {
        if (at === -1) state.threads.push({ message, replies: 0, last: null })
        else state.threads[at].message = message
      } else if (at !== -1 && event.type === 'message.posted') {
        state.threads[at].replies += 1
        state.threads[at].last = message
        state.threads.push(state.threads.splice(at, 1)[0])
      }
    }
    if (state.thread && state.thread.message.id === root) {
      if (message.id === root) state.thread.message = message
      else {
        const found = state.thread.replies.findIndex((m) => m.id === message.id)
        if (found === -1) state.thread.replies.push(message)
        else state.thread.replies[found] = message
      }
    }
    for (const task of state.tasks) if (task.message.id === message.id) task.message = message
  }
  render()
}

function mentionsMe(text) {
  const me = state.me
  return text.includes(`@[${me.principal}]`) || new RegExp(`(^|[^\\w@])@${me.handle}(?![\\w/])`, 'i').test(text)
}

function notify(event) {
  const message = event.message
  if (!message || message.by.principal === state.me.principal || !mentionsMe(message.text)) return
  if (!('Notification' in window) || Notification.permission !== 'granted') return
  const note = new Notification(`${authorName(message)} in #${message.channel}`, { body: firstLine(message.text).slice(0, 140), tag: `herdctrl-${message.id}` })
  note.onclick = () => {
    window.focus()
    go(`/c/${message.channel}?thread=${message.re ?? message.id}`)
  }
}

function askForNotifications() {
  if (!('Notification' in window) || Notification.permission !== 'default') return
  const ask = () => Notification.requestPermission().finally(() => window.removeEventListener('keydown', ask) || window.removeEventListener('click', ask))
  window.addEventListener('click', ask, { once: true })
  window.addEventListener('keydown', ask, { once: true })
}

// ---- writing ----------------------------------------------------------------------------------

const asProfile = () => (state.profile ? { name: state.profile, avatar: state.avatars[state.profile] || null } : undefined)

function parseLabels(text) {
  const labels = {}
  for (const part of text.split(/[\s,]+/).filter(Boolean)) {
    const at = part.indexOf('=')
    if (at > 0) labels[part.slice(0, at)] = part.slice(at + 1)
  }
  return labels
}

async function sendPost({ channel, re, text, labels, files, task, needs, forActor, noSync, syncTarget, later, every, times, until }) {
  const attachments = []
  for (const file of files) attachments.push((await upload(file, asProfile())).id)
  const body = { text, ...(Object.keys(labels).length ? { labels } : {}), ...(attachments.length ? { attachments } : {}), ...(noSync ? { noSync: true } : {}) }
  if (re) body.re = re
  else body.channel = channel
  if (later || every) {
    const sched = { ...body }
    if (later) sched.in = later
    if (every) sched.every = every
    if (times) sched.times = Number(times)
    if (until) sched.until = new Date(until).toISOString()
    return post('/schedules', sched, asProfile()).then(() => toast(every ? `scheduled every ${every}` : `scheduled in ${later}`))
  }
  if (task) {
    const parsedNeeds = (needs || '').split(/[\s,]+/).filter(Boolean)
    if (parsedNeeds.length) body.needs = parsedNeeds
    if (forActor) body.for = forActor.includes('+') ? forActor : `${state.me.principal}+${forActor}`
    return post('/tasks', body, asProfile())
  }
  if (syncTarget && !noSync) body.sync = syncTarget.split(/[\s,]+/).filter(Boolean)
  return post('/messages', body, asProfile())
}

// ---- rendering --------------------------------------------------------------------------------

function render() {
  if (!state.me) return
  const r = state.route
  $app.className = 'shell'
  $app.replaceChildren(
    sidebar(),
    h('main', { class: 'main' }, mainView()),
    r.thread && state.thread ? threadPane() : '',
    state.modal ? modalOverlay() : '',
    h('div', { id: 'toast' }),
  )
  renderToast()
}

function renderStatus() {
  const node = document.getElementById('live')
  if (node) node.textContent = state.live === 'live' ? '● live' : '○ reconnecting'
}

function renderToast() {
  const node = document.getElementById('toast')
  if (!node) return
  node.className = state.toast ? `toast ${state.toast.kind}` : ''
  node.textContent = state.toast?.text ?? ''
}

function modalOverlay() {
  return h('div', { class: 'modal-backdrop', onClick: (event) => { if (event.target.className === 'modal-backdrop') { state.modal = null; render() } } },
    h('div', { class: 'modal' }, state.modal))
}

function sidebar() {
  const groups = new Map()
  for (const channel of Object.values(state.channels).sort((a, b) => a.path.localeCompare(b.path))) {
    const at = channel.path.lastIndexOf('/')
    const group = at === -1 ? 'channels' : channel.path.slice(0, at)
    groups.set(group, [...(groups.get(group) ?? []), channel])
  }
  const r = state.route
  const item = (path, label, current, extra) => link(path, [h('span', { class: 'grow' }, label), extra], { class: `item${current ? ' current' : ''}` })
  const boardPicker = h('select', { class: 'board-select', title: 'switch board', onChange: async (event) => {
    if (event.target.value === '__new__') {
      event.target.value = state.boardSlug
      openNewBoardModal()
      return
    }
    await attempt(async () => {
      await connectBoard(event.target.value)
      go('/')
    })
  } },
    state.boards.map((b) => h('option', { value: b.slug, selected: b.slug === state.boardSlug ? true : undefined }, b.name)),
    h('option', { value: '__new__' }, '+ new board…'))
  const currentAvatar = state.profile ? (state.avatars[state.profile] || '') : ''
  return h('aside', { class: 'sidebar' },
    h('div', { class: 'brand' }, boardPicker, h('span', { id: 'live', class: 'hint' }, state.live === 'live' ? '● live' : '○')),
    h('nav', { class: 'sidebar-scroll' },
      item('/', 'activity', r.view === 'activity'),
      item('/tasks', 'tasks', r.view === 'tasks'),
      h('div', { class: 'section-head' }, h('span', { class: 'grow' }, 'channels'), h('button', { class: 'tool', title: 'new channel', onClick: openNewChannelModal }, '+')),
      [...groups].map(([group, channels]) => h('section', {},
        group !== 'channels' ? h('h2', {}, group) : '',
        channels.map((channel) => {
          const current = r.view === 'channel' && r.channel === channel.path
          const unread = !current && (channel.lastIndex ?? 0) > (state.seen[`${state.boardSlug}:${channel.path}`] ?? Infinity)
          const name = `#${channel.path.slice(channel.path.lastIndexOf('/') + 1)}`
          return item(`/c/${channel.path}`, name, current, unread ? h('i', { class: 'dot' }) : h('span', { class: 'count' }, channel.threads ?? ''))
        }))),
      Object.keys(state.channels).length === 0 ? h('p', { class: 'empty' }, 'No channels yet.') : ''),
    h('div', { class: 'sidebar-foot' },
      h('label', { class: 'as' }, 'post as ',
        h('input', { value: state.profile, placeholder: state.me.handle, list: 'profiles', size: 12, onChange: (event) => {
          state.profile = event.target.value.trim()
          localStorage.setItem('herdctrl.profile', state.profile)
          toast(state.profile ? `posting as ${state.me.handle}/${state.profile}` : `posting as ${state.me.handle}`)
          render()
        } }),
        h('datalist', { id: 'profiles' }, ['claude', 'codex', 'pi'].map((p) => h('option', { value: p })))),
      state.profile ? h('label', { class: 'as' }, 'avatar ',
        h('input', { value: currentAvatar, placeholder: 'https://… (optional)', size: 14, onChange: (event) => {
          const url = event.target.value.trim()
          if (url) state.avatars[state.profile] = url
          else delete state.avatars[state.profile]
          localStorage.setItem('herdctrl.avatars', JSON.stringify(state.avatars))
          toast(url ? `avatar saved for ${state.profile}` : `avatar cleared for ${state.profile}`)
        } })) : '',
      h('div', { class: 'row' }, item('/settings/access', 'settings', r.view === 'settings'), h('a', { class: 'item', href: '/auth/signout' }, 'sign out')),
      h('div', { class: 'hint' }, `@${state.me.handle}`)))
}

function openNewChannelModal() {
  const pathInput = h('input', { placeholder: 'e.g. repo/acme/web/releases or security', autofocus: true })
  const privCheck = h('input', { type: 'checkbox' })
  state.modal = [
    h('h3', {}, 'New channel'),
    h('label', { class: 'field' }, 'Channel path', pathInput),
    h('label', { class: 'row' }, privCheck, ' Private (closes the channel to everyone except you via grants)'),
    h('div', { class: 'buttons' },
      h('button', { class: 'button primary', onClick: async () => {
        const path = pathInput.value.trim()
        if (!path) return
        const created = await attempt(async () => {
          if (privCheck.checked) {
            const pattern = `${path}/`
            const userId = state.me.principal.split(':').slice(2).join(':')
            await post('/grants/batch', {
              grants: [
                { principals: [{ kind: 'everyone' }], can: { [pattern]: [] } },
                { principals: [{ kind: 'user', userId }], can: { [pattern]: 'all' } },
              ],
            })
          }
          return post('/channels', { path })
        })
        if (created) {
          state.modal = null
          await loadChannels()
          go(`/c/${created.channel.path}`)
        }
      } }, 'create'),
      h('button', { class: 'button', onClick: () => { state.modal = null; render() } }, 'cancel')),
  ]
  render()
}

function openNewBoardModal() {
  const nameInput = h('input', { placeholder: 'e.g. Engineering' })
  const slugInput = h('input', { placeholder: 'slug (optional, e.g. engineering)' })
  state.modal = [
    h('h3', {}, 'New board'),
    h('label', { class: 'field' }, 'Board name', nameInput),
    h('label', { class: 'field' }, 'URL slug', slugInput),
    h('div', { class: 'buttons' },
      h('button', { class: 'button primary', onClick: async () => {
        const name = nameInput.value.trim()
        if (!name) return
        const res = await attempt(() => sitePost('/api/boards', { name, ...(slugInput.value.trim() ? { slug: slugInput.value.trim() } : {}) }))
        if (res?.board) {
          state.modal = null
          state.boards.push(res.board)
          await connectBoard(res.board.slug)
          go('/')
        }
      } }, 'create'),
      h('button', { class: 'button', onClick: () => { state.modal = null; render() } }, 'cancel')),
  ]
  render()
}

function mainView() {
  const r = state.route
  if (r.view === 'channel') return channelView()
  if (r.view === 'tasks') return tasksView()
  if (r.view === 'settings') return settingsView()
  return activityView()
}

function header(title, ...extra) {
  return h('header', { class: 'header' }, h('h1', { class: 'grow' }, title), ...extra)
}

function activityView() {
  return [header('activity', h('span', { class: 'hint' }, 'newest across every channel you read')),
    h('div', { class: 'scroll' }, state.activity.length === 0 ? h('p', { class: 'empty' }, 'Nothing yet.') :
      state.activity.slice(0, 200).map((event) => {
        const m = event.message
        return h('div', { class: 'row-item', onClick: () => go(`/c/${m.channel}?thread=${m.re ?? m.id}`) },
          avatar(m), h('div', { class: 'grow' },
            h('div', { class: 'meta' }, h('strong', {}, authorName(m)), h('span', { class: 'faint' }, ` in #${m.channel} · ${ago(m.createdAt)}`), m.re ? h('span', { class: 'faint' }, ' · reply') : ''),
            h('div', { class: 'preview' }, firstLine(m.text) || (m.attachments.length ? `${m.attachments.length} file(s)` : ''))))
      }))]
}

function channelView() {
  const r = state.route
  const f = state.filters
  const filter = (key, placeholder) => h('input', { class: 'filter', placeholder, value: f[key], onChange: async (event) => {
    f[key] = event.target.value.trim()
    await loadThreads()
    render()
  } })
  return [header(`#${r.channel}`, filter('label', 'label: state=open'), filter('from', 'from: slack'), filter('text', 'search text')),
    h('div', { class: 'scroll threads' },
      state.older ? h('button', { class: 'more', onClick: async () => { await loadThreads(true); render() } }, 'older threads') : '',
      state.threads.length === 0 ? h('p', { class: 'empty' }, 'No threads here yet. Start one below.') : '',
      state.threads.map((summary) => threadRow(summary))),
    composer({ channel: r.channel, placeholder: `Message #${r.channel}`, allowTask: true })]
}

function undeliveredBadge(message) {
  const entries = Object.entries(message.undelivered ?? {})
  if (!entries.length) return ''
  return h('div', { class: 'undelivered' }, entries.map(([target, reason]) => h('span', { class: 'warn-chip', title: reason }, `⚠ ${target}: ${reason}`)))
}

function threadRow({ message, replies, last }) {
  const current = state.route.thread === message.id
  return h('div', { class: `thread-row${current ? ' current' : ''}`, onClick: () => go(threadLink(message.id)) },
    avatar(message),
    h('div', { class: 'grow' },
      h('div', { class: 'meta' }, h('strong', {}, authorName(message)), h('span', { class: 'faint' }, ` · ${ago(message.createdAt)}`),
        message.from ? h('span', { class: 'source' }, message.from) : '', message.noSync ? h('span', { class: 'badge' }, 'board only') : ''),
      message.task ? taskLine(message.task) : '',
      h('div', { class: 'text', html: rich(message.deleted ? '_deleted_' : message.text) }),
      undeliveredBadge(message),
      labelChips(message),
      replies ? h('div', { class: 'replies' }, `${replies} repl${replies === 1 ? 'y' : 'ies'}`, last ? h('span', { class: 'faint' }, ` · last ${ago(last.createdAt)} by ${authorName(last)}`) : '') : ''))
}

function avatar(message) {
  const author = message.author
  if (author?.avatar) return h('img', { class: 'avatar', src: author.avatar, alt: '' })
  return h('span', { class: `avatar ${author?.kind ?? ''}` }, initial(author?.name ?? message.by.actor))
}

function labelChips(message, editable = false) {
  const entries = Object.entries(message.labels ?? {})
  if (!entries.length && !editable) return ''
  return h('div', { class: 'labels' },
    entries.map(([key, value]) => h('span', { class: `label${key.startsWith('board.') ? ' system' : ''}`, title: `${key}=${value}` }, `${key}=${value}`,
      editable && !key.startsWith('board.') ? h('button', { class: 'x', title: `unset ${key}`, onClick: () => attempt(() => post(`/messages/${message.id}/labels`, { unset: [key] }, asProfile())) }, '×') : '')),
    editable ? h('button', { class: 'chip-add', title: 'set a label', onClick: async () => {
      const text = prompt('Label as key=value')
      const labels = text ? parseLabels(text) : {}
      if (Object.keys(labels).length) await attempt(() => post(`/messages/${message.id}/labels`, { set: labels }, asProfile()))
    } }, '+ label') : '')
}

function taskLine(task) {
  const holder = task.claim ? ` · ${state.actors[task.claim.actor]?.handle ?? task.claim.actor} for ${left(task.claim.until)}` : ''
  const needs = task.needs.length ? ` · needs ${task.needs.map((n) => `#${n}`).join(', ')}` : ''
  const target = task.for ? ` · for ${state.actors[task.for]?.handle ?? task.for}` : ''
  return h('div', { class: `task-line ${task.state}` }, h('span', { class: 'state' }, task.state), holder + needs + target,
    task.result ? h('span', { class: 'faint' }, ` · ${task.result}`) : '', task.reason ? h('span', { class: 'faint' }, ` · ${task.reason}`) : '',
    task.blocked ? h('span', { class: 'faint' }, ` · ${task.blocked.reason}`) : '')
}

// ---- the thread pane --------------------------------------------------------------------------

function openAdoptTaskModal(root) {
  const forInput = h('input', { placeholder: 'optional: pi, claude, codex (or leave empty for pool)', autofocus: true })
  const needsInput = h('input', { placeholder: 'optional: waits for task IDs, comma-separated' })
  state.modal = [
    h('h3', {}, `Make thread #${root.id} a task`),
    h('label', { class: 'field' }, 'Assign to agent profile', forInput),
    h('label', { class: 'field' }, 'Needs (task IDs)', needsInput),
    h('div', { class: 'buttons' },
      h('button', { class: 'button primary', onClick: async () => {
        const body = { re: root.id }
        const needs = needsInput.value.split(/[\s,]+/).filter(Boolean)
        if (needs.length) body.needs = needs
        const assignee = forInput.value.trim()
        if (assignee) body.for = assignee.includes('+') ? assignee : `${state.me.principal}+${assignee}`
        const made = await attempt(() => post('/tasks', body, asProfile()))
        if (made) {
          state.modal = null
          toast(`thread #${root.id} is now a task`)
          await loadThread(root.id)
          render()
        }
      } }, 'make task'),
      h('button', { class: 'button', onClick: () => { state.modal = null; render() } }, 'cancel')),
  ]
  render()
}

function threadPane() {
  const { message, replies, schedules = [], synced = [] } = state.thread
  const close = () => {
    state.replyTo = null
    const query = new URLSearchParams(location.search)
    query.delete('thread')
    history.pushState(null, '', location.pathname + (query.size ? `?${query}` : ''))
    load()
  }
  const byId = Object.fromEntries([[message.id, message], ...replies.map((r) => [r.id, r])])
  return h('aside', { class: 'pane' },
    h('header', { class: 'header' },
      h('h1', { class: 'grow' }, 'thread', h('span', { class: 'faint' }, ` in #${message.channel}`)),
      !message.task && !message.deleted ? h('button', { class: 'button', title: 'promote this thread to a task', onClick: () => openAdoptTaskModal(message) }, 'make task') : '',
      h('button', { class: 'tool', onClick: close, title: 'close' }, '×')),
    h('div', { class: 'scroll' },
      message.task ? taskCard(message) : '',
      synced.length ? h('div', { class: 'facts' }, 'synced to ', synced.map((t) => {
        const label = `${t.target}${t.undelivered ? ` (failed: ${t.undelivered})` : ''}`
        return t.url ? h('a', { class: `source${t.undelivered ? ' warn' : ''}`, href: t.url, target: '_blank', rel: 'noopener noreferrer' }, `${label} ↗`)
          : h('span', { class: `source${t.undelivered ? ' warn' : ''}` }, label)
      })) : '',
      schedules.length ? h('div', { class: 'facts' }, schedules.map((s) => h('div', {}, `⏱ ${firstLine(s.text)} · next ${new Date(s.next).toLocaleString()}${s.every ? ` · every ${Math.round(s.every / 60000)}m` : ''}${s.times ? ` (${s.sent}/${s.times})` : ''}`,
        h('button', { class: 'link', onClick: () => attempt(() => post(`/schedules/${s.id}/cancel`, {})).then(() => loadThread(message.id)).then(render) }, ' cancel')))) : '',
      messageItem(message, true, byId),
      h('div', { class: 'divider' }, `${replies.length} repl${replies.length === 1 ? 'y' : 'ies'}`),
      replies.map((reply) => messageItem(reply, false, byId))),
    composer({ re: state.replyTo?.id ?? message.id, placeholder: state.replyTo ? `Reply to ${authorName(state.replyTo)}…` : 'Reply…', replyTo: state.replyTo }))
}

function mine(message) {
  return message.by.principal === state.me.principal && (!state.profile || message.by.profile === state.profile || !message.by.profile)
}

function linkPreviews(message) {
  if (!message.links?.length) return ''
  return h('div', { class: 'link-cards' }, message.links.map((item) => h('div', { class: 'link-card' },
    item.snapshot ? [h('div', { class: 'meta' }, h('strong', {}, item.snapshot.author), h('span', { class: 'faint' }, item.snapshot.createdAt ? ` · ${ago(item.snapshot.createdAt)}` : '')),
      h('div', { class: 'text', html: rich(item.snapshot.text || '') })] : '',
    h('div', { class: 'row' },
      h('a', { class: 'link', href: item.url, target: '_blank', rel: 'noopener noreferrer' }, `${item.url} ↗`),
      item.message ? h('button', { class: 'link', onClick: () => go(threadLink(item.message)) }, `open #${item.message}`) : ''))))
}

function replyQuote(message, byId) {
  if (!message.replyTo) return ''
  const parent = byId?.[message.replyTo]
  const label = parent ? `${authorName(parent)}: ${firstLine(parent.deleted ? 'deleted message' : parent.text)}` : `message #${message.replyTo}`
  return h('button', { class: 'reply-quote', title: 'jump to replied message', onClick: () => {
    const el = document.getElementById(`m${message.replyTo}`)
    if (!el) return
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el.classList.add('flash')
    setTimeout(() => el.classList.remove('flash'), 1200)
  } }, `↩ ${label}`)
}

function messageItem(message, root, byId = {}) {
  const actions = []
  if (!message.deleted) {
    if (!root) actions.push(h('button', { class: 'tool', title: 'reply to this message', onClick: () => { state.replyTo = message; render() } }, '↩'))
    actions.push(h('button', { class: 'tool', title: 'react', onClick: (event) => emojiPicker(event, message) }, '☺'))
    if (mine(message)) {
      actions.push(h('button', { class: 'tool', title: 'edit', onClick: () => editMessage(message) }, '✎'))
      actions.push(h('button', { class: 'tool', title: 'delete', onClick: () => confirm('Delete this message?') && attempt(() => post(`/messages/${message.id}/delete`, { revision: message.revision }, asProfile())) }, '🗑'))
    }
  }
  return h('article', { class: `message${message.deleted ? ' deleted' : ''}`, id: `m${message.id}` },
    avatar(message),
    h('div', { class: 'grow body' },
      replyQuote(message, byId),
      h('div', { class: 'meta' }, h('strong', {}, authorName(message)),
        message.author?.kind === 'agent' ? h('span', { class: 'badge' }, 'agent') : '',
        message.from ? h('span', { class: 'source' }, `from ${message.from}`) : '',
        message.noSync ? h('span', { class: 'badge' }, 'board only') : '',
        h('span', { class: 'faint', title: new Date(message.createdAt).toLocaleString() }, ` ${ago(message.createdAt)}`),
        message.editedAt ? h('span', { class: 'faint' }, ' (edited)') : '',
        message.schedule ? h('span', { class: 'faint' }, ' · scheduled') : '',
        h('span', { class: 'actions' }, actions)),
      message.deleted ? h('div', { class: 'faint' }, 'This message was deleted.') : h('div', { class: 'text', html: rich(message.text) }),
      undeliveredBadge(message),
      linkPreviews(message),
      (message.blocks ?? []).map((block) => h('details', { class: 'block' }, h('summary', {}, `${block.schema}@${block.version}`), h('pre', {}, JSON.stringify(block.data, null, 2)))),
      attachments(message),
      reactions(message),
      labelChips(message, root && !message.deleted)))
}

function attachments(message) {
  if (!message.attachments?.length) return ''
  return h('div', { class: 'files' }, message.attachments.map((file) => {
    const url = attachmentUrl(file.id)
    if (file.type.startsWith('image/')) return h('a', { href: url, target: '_blank' }, h('img', { class: 'inline-image', src: url, alt: file.name, loading: 'lazy' }))
    if (file.type === 'video/mp4' || file.type === 'video/webm') return h('video', { class: 'inline-image', src: url, controls: true })
    return h('a', { class: 'file', href: url, download: file.name }, `📎 ${file.name}`, h('span', { class: 'faint' }, ` ${Math.ceil(file.size / 1024)} KB`))
  }))
}

function reactions(message) {
  const entries = Object.entries(message.reactions ?? {})
  if (!entries.length) return ''
  return h('div', { class: 'reactions' }, entries.map(([emoji, actors]) => {
    const minePick = actors.includes(state.me.actor) || actors.some((a) => a.startsWith(state.me.principal))
    return h('button', { class: `reaction${minePick ? ' mine' : ''}`, title: actors.map((a) => state.actors[a]?.handle ?? a).join(', '),
      onClick: () => attempt(() => post(`/messages/${message.id}/reactions`, { emoji, remove: minePick }, asProfile())) }, `${QUICK_EMOJI[emoji] ?? `:${emoji}:`} ${actors.length}`)
  }))
}

function emojiPicker(event, message) {
  document.querySelector('.picker')?.remove()
  const box = h('div', { class: 'picker', style: `left:${event.clientX - 120}px;top:${event.clientY + 10}px` },
    Object.entries(QUICK_EMOJI).map(([name, char]) => h('button', { title: name, onClick: () => {
      box.remove()
      attempt(() => post(`/messages/${message.id}/reactions`, { emoji: name }, asProfile()))
    } }, char)),
    h('input', { placeholder: 'any :name:', size: 9, onKeydown: (key) => {
      if (key.key !== 'Enter') return
      box.remove()
      attempt(() => post(`/messages/${message.id}/reactions`, { emoji: key.target.value.replace(/:/g, '') }, asProfile()))
    } }))
  document.body.append(box)
  setTimeout(() => document.addEventListener('click', (click) => !box.contains(click.target) && box.remove(), { once: true }))
}

async function editMessage(message) {
  const text = prompt('Edit message', message.text)
  if (text === null || text === message.text) return
  await attempt(() => post(`/messages/${message.id}/edit`, { text, revision: message.revision }, asProfile()))
}

// ---- tasks ------------------------------------------------------------------------------------

function taskCard(root) {
  const task = root.task
  const claim = state.claims[root.id]
  const act = (verb, body = {}) => attempt(async () => {
    const answer = await post(`/tasks/${root.id}/${verb}`, body, asProfile())
    if (answer.claim) state.claims[root.id] = answer.claim
    if (['complete', 'fail', 'release', 'block'].includes(verb)) delete state.claims[root.id]
    if (answer.until && state.claims[root.id]) state.claims[root.id].until = answer.until
    await loadThread(root.id)
    render()
  })
  const proof = claim ? { epoch: claim.epoch, token: claim.token } : null
  const buttons = []
  const ready = task.state === 'ready' || (task.state === 'claimed' && Date.parse(task.claim.until) <= Date.now())
  if (ready) buttons.push(h('button', { class: 'button', onClick: () => act('claim', { lease: 900 }) }, 'claim'))
  if (proof && task.state === 'claimed') {
    buttons.push(h('button', { class: 'button', onClick: () => act('renew', { ...proof, lease: 900 }) }, 'renew'))
    buttons.push(h('button', { class: 'button', onClick: () => act('release', proof) }, 'release'))
    buttons.push(h('button', { class: 'button primary', onClick: () => { const result = prompt('Result (a line or two)'); if (result !== null) act('complete', { ...proof, ...(result ? { result } : {}) }) } }, 'complete'))
    buttons.push(h('button', { class: 'button', onClick: () => { const reason = prompt('Why did it fail?'); if (reason) act('fail', { ...proof, reason }) } }, 'fail'))
    buttons.push(h('button', { class: 'button', onClick: () => { const reason = prompt('What do you need from a person?'); if (reason) act('block', { ...proof, reason, kind: 'needs_input' }) } }, 'ask a person'))
  }
  if (['waiting', 'ready'].includes(task.state)) buttons.push(h('button', { class: 'button', onClick: () => { const reason = prompt('Hold it for a person: why?'); if (reason) act('block', { reason }) } }, 'hold'))
  if (task.state === 'blocked') buttons.push(h('button', { class: 'button primary', onClick: () => act('unblock') }, 'unblock'))
  if (task.state === 'failed') buttons.push(h('button', { class: 'button', onClick: () => act('reopen') }, 'reopen'))
  if (!['completed', 'canceled'].includes(task.state)) {
    buttons.push(h('button', { class: 'button', onClick: () => { const who = prompt("Assign to one of the owner's profiles (owner+profile), or leave empty for anyone", task.for ?? ''); if (who !== null) act('assign', { for: who || null }) } }, 'assign'))
    if (!['claimed', 'failed'].includes(task.state)) buttons.push(h('button', { class: 'button', onClick: () => { const needs = prompt('Waits for task IDs, comma-separated', task.needs.join(', ')); if (needs !== null) act('needs', { needs: needs.split(/[\s,]+/).filter(Boolean) }) } }, 'needs'))
    buttons.push(h('button', { class: 'button danger', onClick: () => { const reason = prompt('Cancel: why?'); if (reason) act('cancel', { reason }) } }, 'cancel'))
  }
  return h('section', { class: `task-card ${task.state}` },
    h('div', { class: 'row' }, h('strong', {}, `task #${root.id}`), taskLine(task)),
    h('div', { class: 'faint' }, `owner ${state.actors[task.owner]?.handle ?? task.owner}`, claim ? ` · this tab holds it until ${new Date(claim.until).toLocaleTimeString()}` : ''),
    h('div', { class: 'buttons' }, buttons))
}

function tasksView() {
  const r = state.route
  const claimNext = async () => {
    const channel = r.channel || Object.keys(state.channels).sort()[0]
    if (!channel) return toast('pick a channel first', 'error')
    const body = { channel, lease: 900 }
    if (r.label) body.label = parseLabels(r.label)
    const answer = await attempt(() => post('/tasks/claim', body, asProfile()))
    if (!answer) return
    if (!answer.task) return toast('no ready task to claim')
    state.claims[answer.task.id] = answer.claim
    toast(`claimed task #${answer.task.id}`)
    go(tasksUrl({ thread: answer.task.id }))
  }
  return [header('tasks', h('button', { class: 'button primary', onClick: claimNext }, 'claim next ready')),
    h('div', { class: 'toolbar' },
      h('select', { onChange: (event) => go(tasksUrl({ state: event.target.value })) },
        TASK_STATES.map((s) => h('option', { value: s, selected: s === r.state ? true : undefined }, s))),
      h('select', { onChange: (event) => go(tasksUrl({ channel: event.target.value })) },
        h('option', { value: '' }, 'every channel'), Object.keys(state.channels).sort().map((path) => h('option', { value: path, selected: path === r.channel ? true : undefined }, `#${path}`))),
      h('input', { class: 'filter', placeholder: 'label: k=v', value: r.label, onChange: (event) => go(tasksUrl({ label: event.target.value.trim() })) }),
      h('input', { class: 'filter', placeholder: 'owner', value: r.owner, onChange: (event) => go(tasksUrl({ owner: event.target.value.trim() })) }),
      h('input', { class: 'filter', placeholder: 'for (assignee)', value: r.for, onChange: (event) => go(tasksUrl({ for: event.target.value.trim() })) })),
    h('div', { class: 'scroll' }, state.tasks.length === 0 ? h('p', { class: 'empty' }, 'No tasks match.') :
      h('table', { class: 'tasks' }, h('thead', {}, h('tr', {}, h('th', {}, '#'), h('th', {}, 'state'), h('th', {}, 'task'), h('th', {}, 'channel'), h('th', {}, 'holder'), h('th', {}, 'replies'))),
        h('tbody', {}, state.tasks.map(({ message, replies }) => h('tr', { class: state.route.thread === message.id ? 'current' : '', onClick: () => go(tasksUrl({ thread: message.id })) },
          h('td', { class: 'faint' }, message.id), h('td', {}, h('span', { class: `state ${message.task.state}` }, message.task.state)),
          h('td', {}, firstLine(message.text)), h('td', { class: 'faint' }, `#${message.channel}`),
          h('td', { class: 'faint' }, message.task.claim ? state.actors[message.task.claim.actor]?.handle ?? message.task.claim.actor : ''), h('td', { class: 'faint' }, replies))))))]
}

// ---- the composer -----------------------------------------------------------------------------

function composer({ channel, re, placeholder, allowTask = false, replyTo = null }) {
  const files = []
  const text = h('textarea', { rows: 2, placeholder: `${placeholder}  (Enter sends, Shift+Enter breaks a line, @ mentions)` })
  const labels = h('input', { class: 'labels-input', placeholder: 'labels: key=value' })
  const noSync = h('input', { type: 'checkbox', title: 'keep on the board only (do not sync out)' })
  const syncTarget = allowTask ? h('input', { class: 'labels-input', placeholder: 'sync: slack:#chan' }) : null
  const asTask = allowTask ? h('input', { type: 'checkbox', title: 'start this thread as a task' }) : null
  const needsInput = allowTask ? h('input', { class: 'labels-input', placeholder: 'needs: 12, 13' }) : null
  const forInput = allowTask ? h('input', { class: 'labels-input', placeholder: 'for: claude' }) : null
  const taskRow = allowTask ? h('div', { class: 'row composer-extra', hidden: true }, h('span', { class: 'hint' }, 'task options:'), needsInput, forInput) : null
  const later = h('select', { title: 'send later' }, h('option', { value: '' }, 'now'), ['5m', '30m', '1h', '4h', '1d'].map((d) => h('option', { value: d }, `in ${d}`)))
  const every = h('select', { title: 'repeat every' }, h('option', { value: '' }, 'once'), ['5m', '30m', '1h', '1d'].map((d) => h('option', { value: d }, `every ${d}`)))
  const times = h('input', { class: 'small-input', type: 'number', min: '1', placeholder: 'times' })
  const until = h('input', { class: 'labels-input', type: 'datetime-local', title: 'until' })
  const schedRow = h('div', { class: 'row composer-extra', hidden: true }, h('span', { class: 'hint' }, 'repeat:'), every, times, until)
  if (asTask) asTask.addEventListener('change', () => { taskRow.hidden = !asTask.checked })
  const toggleSched = () => { schedRow.hidden = !later.value && !every.value }
  later.addEventListener('change', toggleSched)
  every.addEventListener('change', toggleSched)
  const chips = h('div', { class: 'file-chips' })
  const suggest = h('div', { class: 'suggest', hidden: true })
  const showFiles = () => chips.replaceChildren(...files.map((file, at) => h('span', { class: 'chip' }, file.name, h('button', { class: 'x', onClick: () => { files.splice(at, 1); showFiles() } }, '×'))))
  const addFiles = (list) => {
    for (const file of list) if (files.length < 10) files.push(file)
    showFiles()
  }
  const picker = h('input', { type: 'file', multiple: true, hidden: true, onChange: (event) => addFiles(event.target.files) })
  const send = async () => {
    const body = text.value
    if (!body.trim() && !files.length) return
    const done = await attempt(() => sendPost({
      channel, re, text: body, labels: parseLabels(labels.value), files: [...files],
      task: asTask?.checked, needs: needsInput?.value, forActor: forInput?.value?.trim(),
      noSync: noSync.checked, syncTarget: syncTarget?.value?.trim(),
      later: later.value, every: every.value, times: times.value, until: until.value,
    }))
    if (done === null) return
    text.value = ''
    labels.value = ''
    files.length = 0
    later.value = ''
    every.value = ''
    times.value = ''
    until.value = ''
    noSync.checked = false
    if (syncTarget) syncTarget.value = ''
    if (asTask) { asTask.checked = false; taskRow.hidden = true; needsInput.value = ''; forInput.value = '' }
    schedRow.hidden = true
    if (state.replyTo) { state.replyTo = null; render() }
    showFiles()
  }
  text.addEventListener('keydown', (event) => {
    if (!suggest.hidden && (event.key === 'Enter' || event.key === 'Tab')) {
      event.preventDefault()
      suggest.querySelector('button')?.click()
      return
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      send()
    }
  })
  text.addEventListener('input', () => {
    const before = text.value.slice(0, text.selectionStart)
    const found = /(^|\s)@([a-z0-9._/-]*)$/i.exec(before)
    if (!found) return (suggest.hidden = true)
    const wanted = found[2].toLowerCase()
    const matches = Object.values(state.actors).filter((a) => a.handle.toLowerCase().includes(wanted)).slice(0, 6)
    suggest.hidden = matches.length === 0
    suggest.replaceChildren(...matches.map((actor) => h('button', { onClick: (event) => {
      event.preventDefault()
      const start = text.selectionStart - found[2].length
      text.value = `${text.value.slice(0, start)}${actor.handle} ${text.value.slice(text.selectionStart)}`
      suggest.hidden = true
      text.focus()
    } }, `@${actor.handle}`, h('span', { class: 'faint' }, ` ${actor.name}`))))
  })
  text.addEventListener('paste', (event) => {
    const pasted = [...(event.clipboardData?.files ?? [])]
    if (pasted.length) {
      event.preventDefault()
      addFiles(pasted)
    }
  })
  return h('div', { class: 'composer', onDragover: (event) => event.preventDefault(), onDrop: (event) => {
    if (!event.dataTransfer?.files?.length) return
    event.preventDefault()
    addFiles(event.dataTransfer.files)
  } },
    replyTo ? h('div', { class: 'reply-banner' }, h('span', { class: 'grow' }, `↩ replying to ${authorName(replyTo)}: ${firstLine(replyTo.text)}`),
      h('button', { class: 'x', title: 'cancel nested reply', onClick: () => { state.replyTo = null; render() } }, '×')) : '',
    suggest, text, chips, taskRow || '', schedRow,
    h('div', { class: 'row' },
      h('button', { class: 'tool', title: 'attach files', onClick: () => picker.click() }, '📎'), picker,
      labels,
      syncTarget || '',
      asTask ? h('label', { class: 'hint' }, asTask, ' task') : '',
      h('label', { class: 'hint' }, noSync, ' board only'),
      later,
      h('span', { class: 'grow' }),
      h('span', { class: 'hint' }, state.profile ? `as ${state.me.handle}/${state.profile}` : ''),
      h('button', { class: 'button primary', onClick: send }, 'send')))
}

// ---- settings ---------------------------------------------------------------------------------

function settingsView() {
  const section = state.route.section
  const tabs = ['access', 'schemas', 'schedules', 'watchers', 'sync'].map((name) => link(`/settings/${name}`, name, { class: `tab${name === section ? ' current' : ''}` }))
  const s = state.settings
  let body = ''
  if (section === 'access') {
    body = [
      h('h3', {}, 'what you may do'),
      h('table', { class: 'tasks' }, Object.entries(state.me.can).map(([pattern, can]) => h('tr', {}, h('td', {}, pattern), h('td', { class: 'faint' }, can.join(', '))))),
      explainForm(),
      h('h3', {}, 'grants'),
      s.grants?.error ? h('p', { class: 'faint' }, s.grants.error) : h('table', { class: 'tasks' },
        h('thead', {}, h('tr', {}, h('th', {}, 'id'), h('th', {}, 'who'), h('th', {}, 'can'), h('th', {}, ''))),
        h('tbody', {}, (s.grants ?? []).map((grant) => h('tr', {},
          h('td', {}, grant.id),
          h('td', {}, grant.principals.map((p) => p.kind === 'user' ? `user ${p.userId}` : p.kind === 'github' ? `github ${p.repository}` : p.kind === 'oidc' ? `oidc ${p.issuer}` : p.kind === 'app' ? `app ${p.clientId}` : p.kind).join(', ')),
          h('td', { class: 'faint' }, Object.entries(grant.can).map(([pattern, can]) => `${pattern}=${can === 'all' ? 'all' : can.join(',') || 'none'}`).join('; ')),
          h('td', {}, h('button', { class: 'link', onClick: () => attempt(() => post(`/grants/${grant.id}/revoke`, {})).then(() => loadSettings('access')).then(render) }, 'revoke')))))),
      s.grants?.error ? '' : grantForm(),
      s.roles ? rolesSection(s.roles) : '',
      s.apps ? appsSection(s.apps) : '',
    ]
  } else if (section === 'schemas') {
    body = [
      ...(s.schemas ?? []).map((schema) => h('details', { class: 'block' }, h('summary', {}, `${schema.id}${schema.builtIn ? ' (built in)' : ''} — ${schema.description ?? ''}`), h('pre', {}, JSON.stringify(schema.schema, null, 2)))),
      registerSchemaForm(),
    ]
  } else if (section === 'schedules') {
    body = h('table', { class: 'tasks' }, (s.schedules ?? []).map((one) => h('tr', {}, h('td', {}, one.id), h('td', {}, one.state), h('td', {}, `#${one.channel}`), h('td', {}, firstLine(one.text)), h('td', { class: 'faint' }, one.next ? `next ${new Date(one.next).toLocaleString()}${one.every ? ` · every ${Math.round(one.every / 60000)}m` : ''}` : `sent ${one.sent}`),
      h('td', {}, one.state === 'pending' ? h('button', { class: 'link', onClick: () => attempt(() => post(`/schedules/${one.id}/cancel`, {})).then(() => loadSettings('schedules')).then(render) }, 'cancel') : ''))))
  } else if (section === 'watchers') {
    body = (s.watchers ?? []).length === 0 ? h('p', { class: 'empty' }, 'No watchers are registered.') : (s.watchers ?? []).map((reg) => h('div', { class: 'block' },
      h('strong', {}, state.actors[reg.owner]?.handle ?? reg.owner), Object.entries(reg.watch).map(([id, w]) => h('div', {}, `${id}: tail ${w.tail}`)),
      reg.sync.map((entry) => h('div', { class: 'faint' }, `sync ${entry.key} (${entry.platform})`))))
  } else if (section === 'sync') {
    body = syncSettingsView(s)
  }
  return [header('settings'), h('nav', { class: 'tabs' }, tabs), h('div', { class: 'scroll settings' }, body)]
}

function explainForm() {
  const channel = h('input', { placeholder: 'channel, e.g. repo/jcllobet/pastor-ai', value: Object.keys(state.channels)[0] || '' })
  const kind = h('select', {}, h('option', { value: '' }, 'me'), ['user', 'github', 'app', 'oidc'].map((k) => h('option', { value: k }, k)))
  const who = h('input', { placeholder: 'ID / owner/repo / slug / issuer' })
  const out = h('pre', { class: 'explain-out', hidden: !state.settings.explained }, state.settings.explained ? JSON.stringify(state.settings.explained, null, 2) : '')
  return h('div', { class: 'grant-form' },
    h('h3', {}, 'explain access'),
    h('div', { class: 'row' }, channel, kind, who,
      h('button', { class: 'button', onClick: async () => {
        const q = { channel: channel.value.trim() }
        if (!q.channel) return toast('name a channel', 'error')
        if (kind.value && who.value.trim()) q[kind.value] = who.value.trim()
        const ans = await attempt(() => get('/grants/explain', q))
        if (ans) {
          state.settings.explained = ans
          out.hidden = false
          out.textContent = JSON.stringify(ans, null, 2)
        }
      } }, 'explain')),
    out)
}

function grantForm() {
  const kind = h('select', {}, ['user', 'github', 'app', 'everyone'].map((k) => h('option', { value: k }, k)))
  const who = h('input', { placeholder: 'user IDs / owner/repo / app client ID' })
  const pattern = h('input', { placeholder: 'channel pattern, like ops/ or *' })
  const can = h('select', { multiple: true, size: 6 }, PERMISSIONS.map((p) => h('option', { value: p, selected: p === 'read' ? true : undefined }, p)))
  return h('div', { class: 'grant-form' }, h('h3', {}, 'grant access'), h('div', { class: 'row' }, kind, who), pattern, can,
    h('button', { class: 'button primary', onClick: async () => {
      const k = kind.value
      const vals = who.value.split(/[\s,]+/).filter(Boolean)
      const principals = k === 'everyone' ? [{ kind: 'everyone' }]
        : vals.map((v) => (k === 'user' ? { kind: 'user', userId: v } : k === 'github' ? { kind: 'github', repository: v } : { kind: 'app', app: v }))
      const chosen = [...can.selectedOptions].map((o) => o.value)
      if (!principals.length || !pattern.value.trim()) return toast('name principals and a pattern', 'error')
      await attempt(() => post('/grants', { principals, can: { [pattern.value.trim()]: chosen } }))
      await loadSettings('access')
      render()
    } }, 'grant'))
}

function rolesSection(roles) {
  const login = h('input', { placeholder: 'GitHub login' })
  const role = h('select', {}, ['owner', 'member', 'viewer'].map((r) => h('option', { value: r }, r)))
  return h('div', { class: 'grant-form' },
    h('h3', {}, 'team roles'),
    h('table', { class: 'tasks' }, roles.map((r) => h('tr', {}, h('td', {}, r.login), h('td', { class: 'faint' }, r.role)))),
    h('div', { class: 'row' }, login, role, h('button', { class: 'button', onClick: async () => {
      if (!login.value.trim()) return
      await attempt(() => sitePost('/api/admin/roles', { login: login.value.trim(), role: role.value }))
      await loadSettings('access')
      render()
    } }, 'set role')))
}

function appsSection(apps) {
  const name = h('input', { placeholder: 'app name, e.g. Deploy Bot' })
  const scopes = h('select', { multiple: true, size: 4 }, SCOPES.map((sc) => h('option', { value: sc, selected: sc === 'read:board' ? true : undefined }, sc)))
  return h('div', { class: 'grant-form' },
    h('h3', {}, 'installed apps'),
    apps.length ? h('table', { class: 'tasks' }, apps.map((a) => h('tr', {},
      h('td', {}, a.name), h('td', { class: 'faint' }, a.clientId), h('td', { class: 'faint' }, a.scopes.join(', ')),
      h('td', {}, h('button', { class: 'link', onClick: async () => { await attempt(() => sitePost(`/api/admin/apps/${a.clientId}/revoke`, {})); await loadSettings('access'); render() } }, 'revoke'))))) : h('p', { class: 'faint' }, 'No apps installed.'),
    state.settings.newAppSecret ? h('pre', {}, `Created ${state.settings.newAppSecret.app.clientId}\nclient_secret (shown once): ${state.settings.newAppSecret.client_secret}`) : '',
    name, scopes,
    h('button', { class: 'button', onClick: async () => {
      const chosen = [...scopes.selectedOptions].map((o) => o.value)
      if (!name.value.trim() || !chosen.length) return toast('name the app and pick scopes', 'error')
      const made = await attempt(() => sitePost('/api/admin/apps', { name: name.value.trim(), scopes: chosen }))
      if (made) {
        state.settings.newAppSecret = made
        await loadSettings('access')
        render()
      }
    } }, 'create app'))
}

function registerSchemaForm() {
  const name = h('input', { placeholder: 'schema name, e.g. deploy-check' })
  const version = h('input', { type: 'number', value: '1', min: '1', class: 'small-input' })
  const desc = h('input', { placeholder: 'description (optional)' })
  const jsonText = h('textarea', { rows: 6, placeholder: '{"type":"object","required":["ok"],"properties":{"ok":{"type":"boolean"}},"additionalProperties":false}' })
  return h('div', { class: 'grant-form' },
    h('h3', {}, 'register a schema version'),
    h('div', { class: 'row' }, name, version),
    desc, jsonText,
    h('button', { class: 'button primary', onClick: async () => {
      let schema
      try { schema = JSON.parse(jsonText.value) } catch { return toast('schema must be valid JSON', 'error') }
      const body = { name: name.value.trim(), version: Number(version.value), schema }
      if (desc.value.trim()) body.description = desc.value.trim()
      const res = await attempt(() => post('/schemas', body))
      if (res) {
        toast(`registered ${res.schema.id}`)
        await loadSettings('schemas')
        render()
      }
    } }, 'register schema'))
}

function syncSettingsView(s) {
  const entries = state.discovery?.sync ?? []
  const keyInput = h('input', { value: s.syncKey || 'slack', placeholder: 'sync key (slack, github, linear)' })
  const targetInput = h('input', { placeholder: 'source target: #channel or ENG-12' })
  const sourceOut = h('pre', { hidden: !s.sourceRead }, s.sourceRead ? JSON.stringify(s.sourceRead, null, 2) : '')
  return [
    h('h3', {}, 'configured syncs'),
    entries.length ? h('div', { class: 'labels' }, entries.map((e) => h('span', { class: 'label' }, `${e.key} (${e.platform})`))) : h('p', { class: 'faint' }, 'No sync adapters are active on this board.'),
    h('h3', {}, 'sync inbox'),
    h('div', { class: 'row' }, keyInput, h('button', { class: 'button', onClick: async () => {
      s.syncKey = keyInput.value.trim() || 'slack'
      await loadSettings('sync')
      render()
    } }, 'load inbox')),
    s.inbox?.error ? h('p', { class: 'faint' }, s.inbox.error)
      : (s.inbox ?? []).length === 0 ? h('p', { class: 'faint' }, `No inbox events for ${s.syncKey}.`)
        : h('table', { class: 'tasks' }, (s.inbox ?? []).map((e) => h('tr', {}, h('td', { class: 'faint' }, e.id), h('td', {}, e.event?.kind || ''), h('td', { class: 'faint' }, e.channel), h('td', { class: 'faint' }, ago(e.createdAt))))),
    h('h3', {}, 'read or join a source on demand'),
    h('div', { class: 'row' }, targetInput,
      h('button', { class: 'button', onClick: async () => {
        const res = await attempt(() => get(`/sources/${encodeURIComponent(keyInput.value.trim())}/read`, { target: targetInput.value.trim(), limit: 20 }))
        if (res) { s.sourceRead = res; sourceOut.hidden = false; sourceOut.textContent = JSON.stringify(res, null, 2) }
      } }, 'read source'),
      h('button', { class: 'button', onClick: async () => {
        const res = await attempt(() => post(`/sources/${encodeURIComponent(keyInput.value.trim())}/join`, { target: targetInput.value.trim() }))
        if (res) toast(res.joined ? `joined ${res.name || res.channel}` : `already in ${res.name || res.channel}`)
      } }, 'join channel')),
    sourceOut,
  ]
}

boot().catch((error) => {
  $app.className = 'boot'
  $app.textContent = `couldn't load the board: ${error.message}`
})
