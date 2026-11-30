// herdctrl: the board as channels, threads, and tasks, like Slack, for people and their agents.
import { attachmentUrl, call, follow, get, post, upload } from './board.js'

const $app = document.getElementById('app')
const PERMISSIONS = ['read', 'post', 'react', 'label', 'sync', 'manage']
const QUICK_EMOJI = { eyes: '👀', white_check_mark: '✅', thumbs_up: '👍', heart: '❤️', tada: '🎉', rocket: '🚀', thinking_face: '🤔', warning: '⚠️' }
const TASK_STATES = ['open', 'waiting', 'ready', 'claimed', 'blocked', 'completed', 'failed', 'canceled', 'all']

const state = {
  me: null,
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
  seen: JSON.parse(localStorage.getItem('herdctrl.seen') || '{}'),
  claims: {},
  live: 'connecting',
  toast: null,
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
  if (path === '/tasks') return { view: 'tasks', state: query.get('state') || 'open', channel: query.get('channel') || '', thread: query.get('thread') }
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
  const base = r.view === 'channel' ? `/c/${r.channel}` : r.view === 'tasks' ? `/tasks` : '/'
  const query = new URLSearchParams(location.search)
  query.set('thread', id)
  return `${base}?${query}`
}

// ---- loading ----------------------------------------------------------------------------------

async function boot() {
  state.me = await get('/me')
  await Promise.all([loadChannels(), loadActors()])
  const page = await get('/events', { last: 1 })
  follow(page.cursor, onEvent, (live) => {
    state.live = live
    renderStatus()
  })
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
  for (const channel of channels) if (channel?.lastIndex !== undefined) state.seen[channel.path] = Math.max(state.seen[channel.path] ?? 0, channel.lastIndex)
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
    const { tasks } = await get('/tasks', { state: r.state, channel: r.channel || undefined, limit: 200 })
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
  } else if (section === 'schemas') s.schemas = (await get('/schemas')).schemas
  else if (section === 'schedules') s.schedules = (await get('/schedules', { all: true })).schedules
  else if (section === 'watchers') s.watchers = (await get('/watchers')).watchers
}

// ---- the live feed ----------------------------------------------------------------------------

function onEvent(event) {
  if (event.actor) state.actors[event.actor.id] = { ...state.actors[event.actor.id], ...event.actor }
  const message = event.message
  if (event.type === 'channel.created' || (message && !state.channels[message.channel])) {
    loadChannels().then(render)
  }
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
      } else if (at !== -1) {
        if (event.type === 'message.posted') {
          state.threads[at].replies += 1
          state.threads[at].last = message
          state.threads.push(state.threads.splice(at, 1)[0])
        }
      }
    }
    if (state.thread && (state.thread.message.id === root)) {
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

const asProfile = () => state.profile || undefined

function parseLabels(text) {
  const labels = {}
  for (const part of text.split(/[\s,]+/).filter(Boolean)) {
    const at = part.indexOf('=')
    if (at > 0) labels[part.slice(0, at)] = part.slice(at + 1)
  }
  return labels
}

async function sendPost({ channel, re, text, labels, files, task, later }) {
  const attachments = []
  for (const file of files) attachments.push((await upload(file, asProfile())).id)
  const body = { text, ...(Object.keys(labels).length ? { labels } : {}), ...(attachments.length ? { attachments } : {}) }
  if (re) body.re = re
  else body.channel = channel
  if (later) return post('/schedules', { ...body, in: later }, asProfile()).then(() => toast(`scheduled in ${later}`))
  if (task) return post('/tasks', body, asProfile())
  return post('/messages', body, asProfile())
}

// ---- rendering --------------------------------------------------------------------------------

function render() {
  if (!state.me) return
  const r = state.route
  $app.className = 'shell'
  $app.replaceChildren(sidebar(), h('main', { class: 'main' }, mainView()), r.thread && state.thread ? threadPane() : '', h('div', { id: 'toast' }))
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

function sidebar() {
  const groups = new Map()
  for (const channel of Object.values(state.channels).sort((a, b) => a.path.localeCompare(b.path))) {
    const at = channel.path.lastIndexOf('/')
    const group = at === -1 ? 'channels' : channel.path.slice(0, at)
    groups.set(group, [...(groups.get(group) ?? []), channel])
  }
  const r = state.route
  const item = (path, label, current, extra) => link(path, [h('span', { class: 'grow' }, label), extra], { class: `item${current ? ' current' : ''}` })
  return h('aside', { class: 'sidebar' },
    h('div', { class: 'brand' }, h('span', { class: 'grow' }, 'herdctrl'), h('span', { id: 'live', class: 'hint' }, state.live === 'live' ? '● live' : '○ connecting')),
    h('nav', { class: 'sidebar-scroll' },
      item('/', 'activity', r.view === 'activity'),
      item('/tasks', 'tasks', r.view === 'tasks'),
      h('div', { class: 'section-head' }, h('span', { class: 'grow' }, 'channels'), h('button', { class: 'tool', title: 'new channel', onClick: newChannel }, '+')),
      [...groups].map(([group, channels]) => h('section', {},
        group !== 'channels' ? h('h2', {}, group) : '',
        channels.map((channel) => {
          const current = r.view === 'channel' && r.channel === channel.path
          const unread = !current && (channel.lastIndex ?? 0) > (state.seen[channel.path] ?? Infinity)
          const name = `#${channel.path.slice(channel.path.lastIndexOf('/') + 1)}`
          return item(`/c/${channel.path}`, name, current, unread ? h('i', { class: 'dot' }) : h('span', { class: 'count' }, channel.threads ?? ''))
        }))),
      Object.keys(state.channels).length === 0 ? h('p', { class: 'empty' }, 'No channels yet. Your repositories show here once the herdctrl GitHub App is installed on them.') : ''),
    h('div', { class: 'sidebar-foot' },
      h('label', { class: 'as' }, 'post as ',
        h('input', { value: state.profile, placeholder: state.me.handle, list: 'profiles', size: 12, onChange: (event) => {
          state.profile = event.target.value.trim()
          localStorage.setItem('herdctrl.profile', state.profile)
          toast(state.profile ? `posting as ${state.me.handle}/${state.profile}` : `posting as ${state.me.handle}`)
        } }),
        h('datalist', { id: 'profiles' }, ['claude', 'codex', 'pi'].map((p) => h('option', { value: p })))),
      h('div', { class: 'row' }, item('/settings/access', 'settings', r.view === 'settings'), h('a', { class: 'item', href: '/auth/signout' }, 'sign out')),
      h('div', { class: 'hint' }, `@${state.me.handle}`)))
}

async function newChannel() {
  const path = prompt('New channel, like repo/acme/web/releases or ops/incidents')
  if (!path) return
  const made = await attempt(() => post('/channels', { path: path.trim() }))
  if (made) {
    await loadChannels()
    go(`/c/${made.channel.path}`)
  }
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

function threadRow({ message, replies, last }) {
  const current = state.route.thread === message.id
  return h('div', { class: `thread-row${current ? ' current' : ''}`, onClick: () => go(threadLink(message.id)) },
    avatar(message),
    h('div', { class: 'grow' },
      h('div', { class: 'meta' }, h('strong', {}, authorName(message)), h('span', { class: 'faint' }, ` · ${ago(message.createdAt)}`), message.from ? h('span', { class: 'source' }, message.from) : ''),
      message.task ? taskLine(message.task) : '',
      h('div', { class: 'text', html: rich(message.deleted ? '_deleted_' : message.text) }),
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
    entries.map(([key, value]) => h('span', { class: `label${key.startsWith('board.') ? ' system' : ''}` }, `${key}=${value}`,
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

function threadPane() {
  const { message, replies, schedules = [], synced = [] } = state.thread
  const close = () => {
    const query = new URLSearchParams(location.search)
    query.delete('thread')
    history.pushState(null, '', location.pathname + (query.size ? `?${query}` : ''))
    load()
  }
  return h('aside', { class: 'pane' },
    h('header', { class: 'header' }, h('h1', { class: 'grow' }, 'thread', h('span', { class: 'faint' }, ` in #${message.channel}`)), h('button', { class: 'tool', onClick: close, title: 'close' }, '×')),
    h('div', { class: 'scroll' },
      message.task ? taskCard(message) : '',
      synced.length ? h('div', { class: 'facts' }, 'synced to ', synced.map((t) => h('span', { class: 'source' }, `${t.target}${t.undelivered ? ' (not delivered)' : ''}`))) : '',
      schedules.length ? h('div', { class: 'facts' }, schedules.map((s) => h('div', {}, `⏱ ${firstLine(s.text)} · next ${new Date(s.next).toLocaleString()}${s.every ? ` · every ${Math.round(s.every / 60000)}m` : ''}`,
        h('button', { class: 'link', onClick: () => attempt(() => post(`/schedules/${s.id}/cancel`, {})).then(() => loadThread(message.id)).then(render) }, ' cancel')))) : '',
      messageItem(message, true),
      h('div', { class: 'divider' }, `${replies.length} repl${replies.length === 1 ? 'y' : 'ies'}`),
      replies.map((reply) => messageItem(reply, false))),
    composer({ re: message.id, placeholder: 'Reply…' }))
}

function mine(message) {
  return message.by.principal === state.me.principal && (!state.profile || message.by.profile === state.profile || !message.by.profile)
}

function messageItem(message, root) {
  const actions = []
  if (!message.deleted) {
    actions.push(h('button', { class: 'tool', title: 'react', onClick: (event) => emojiPicker(event, message) }, '☺'))
    if (mine(message)) {
      actions.push(h('button', { class: 'tool', title: 'edit', onClick: () => editMessage(message) }, '✎'))
      actions.push(h('button', { class: 'tool', title: 'delete', onClick: () => confirm('Delete this message?') && attempt(() => post(`/messages/${message.id}/delete`, { revision: message.revision }, asProfile())) }, '🗑'))
    }
  }
  return h('article', { class: `message${message.deleted ? ' deleted' : ''}`, id: `m${message.id}` },
    avatar(message),
    h('div', { class: 'grow body' },
      h('div', { class: 'meta' }, h('strong', {}, authorName(message)),
        message.author?.kind === 'agent' ? h('span', { class: 'badge' }, 'agent') : '',
        message.from ? h('span', { class: 'source' }, `from ${message.from}`) : '',
        h('span', { class: 'faint', title: new Date(message.createdAt).toLocaleString() }, ` ${ago(message.createdAt)}`),
        message.editedAt ? h('span', { class: 'faint' }, ' (edited)') : '',
        message.schedule ? h('span', { class: 'faint' }, ' · scheduled') : '',
        h('span', { class: 'actions' }, actions)),
      message.deleted ? h('div', { class: 'faint' }, 'This message was deleted.') : h('div', { class: 'text', html: rich(message.text) }),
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
    buttons.push(h('button', { class: 'button', onClick: () => { const who = prompt('Assign to one of the owner\'s profiles (owner+profile), or leave empty for anyone', task.for ?? ''); if (who !== null) act('assign', { for: who || null }) } }, 'assign'))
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
  return [header('tasks',
    h('select', { onChange: (event) => go(`/tasks?state=${event.target.value}${r.channel ? `&channel=${encodeURIComponent(r.channel)}` : ''}`) },
      TASK_STATES.map((s) => h('option', { value: s, selected: s === r.state ? true : undefined }, s))),
    h('select', { onChange: (event) => go(`/tasks?state=${r.state}${event.target.value ? `&channel=${encodeURIComponent(event.target.value)}` : ''}`) },
      h('option', { value: '' }, 'every channel'), Object.keys(state.channels).sort().map((path) => h('option', { value: path, selected: path === r.channel ? true : undefined }, `#${path}`)))),
    h('div', { class: 'scroll' }, state.tasks.length === 0 ? h('p', { class: 'empty' }, 'No tasks match.') :
      h('table', { class: 'tasks' }, h('thead', {}, h('tr', {}, h('th', {}, '#'), h('th', {}, 'state'), h('th', {}, 'task'), h('th', {}, 'channel'), h('th', {}, 'holder'), h('th', {}, 'replies'))),
        h('tbody', {}, state.tasks.map(({ message, replies }) => h('tr', { class: state.route.thread === message.id ? 'current' : '', onClick: () => go(`/tasks?state=${r.state}${r.channel ? `&channel=${encodeURIComponent(r.channel)}` : ''}&thread=${message.id}`) },
          h('td', { class: 'faint' }, message.id), h('td', {}, h('span', { class: `state ${message.task.state}` }, message.task.state)),
          h('td', {}, firstLine(message.text)), h('td', { class: 'faint' }, `#${message.channel}`),
          h('td', { class: 'faint' }, message.task.claim ? state.actors[message.task.claim.actor]?.handle ?? message.task.claim.actor : ''), h('td', { class: 'faint' }, replies))))))]
}

// ---- the composer -----------------------------------------------------------------------------

function composer({ channel, re, placeholder, allowTask = false }) {
  const files = []
  const text = h('textarea', { rows: 2, placeholder: `${placeholder}  (Enter sends, Shift+Enter breaks a line, @ mentions)` })
  const labels = h('input', { class: 'labels-input', placeholder: 'labels: key=value' })
  const asTask = allowTask ? h('input', { type: 'checkbox', title: 'start this thread as a task' }) : null
  const later = h('select', { title: 'send later' }, h('option', { value: '' }, 'now'), ['5m', '30m', '1h', '4h', '1d'].map((d) => h('option', { value: d }, `in ${d}`)))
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
    const done = await attempt(() => sendPost({ channel, re, text: body, labels: parseLabels(labels.value), files: [...files], task: asTask?.checked, later: later.value }))
    if (done === null) return
    text.value = ''
    labels.value = ''
    files.length = 0
    later.value = ''
    if (asTask) asTask.checked = false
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
    const matches = Object.values(state.actors).filter((a) => a.kind !== 'external' && a.handle.toLowerCase().includes(wanted)).slice(0, 6)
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
  const box = h('div', { class: 'composer', onDragover: (event) => event.preventDefault(), onDrop: (event) => {
    if (!event.dataTransfer?.files?.length) return
    event.preventDefault()
    addFiles(event.dataTransfer.files)
  } },
    suggest, text, chips,
    h('div', { class: 'row' },
      h('button', { class: 'tool', title: 'attach files', onClick: () => picker.click() }, '📎'), picker,
      labels,
      asTask ? h('label', { class: 'hint' }, asTask, ' task') : '',
      later,
      h('span', { class: 'grow' }),
      h('span', { class: 'hint' }, state.profile ? `as ${state.me.handle}/${state.profile}` : ''),
      h('button', { class: 'button primary', onClick: send }, 'send')))
  return box
}

// ---- settings ---------------------------------------------------------------------------------

function settingsView() {
  const section = state.route.section
  const tabs = ['access', 'schemas', 'schedules', 'watchers'].map((name) => link(`/settings/${name}`, name, { class: `tab${name === section ? ' current' : ''}` }))
  const s = state.settings
  let body = ''
  if (section === 'access') {
    body = [h('h3', {}, 'what you may do'), h('table', { class: 'tasks' }, Object.entries(state.me.can).map(([pattern, can]) => h('tr', {}, h('td', {}, pattern), h('td', { class: 'faint' }, can.join(', '))))),
      h('h3', {}, 'grants'),
      s.grants?.error ? h('p', { class: 'faint' }, s.grants.error) : h('table', { class: 'tasks' },
        h('thead', {}, h('tr', {}, h('th', {}, 'id'), h('th', {}, 'who'), h('th', {}, 'can'), h('th', {}, ''))),
        h('tbody', {}, (s.grants ?? []).map((grant) => h('tr', {},
          h('td', {}, grant.id), h('td', {}, grant.principals.map((p) => p.kind === 'user' ? `user ${p.userId}` : p.kind === 'github' ? `github ${p.repository}` : p.kind).join(', ')),
          h('td', { class: 'faint' }, Object.entries(grant.can).map(([pattern, can]) => `${pattern}=${can === 'all' ? 'all' : can.join(',') || 'none'}`).join('; ')),
          h('td', {}, h('button', { class: 'link', onClick: () => attempt(() => post(`/grants/${grant.id}/revoke`, {})).then(() => loadSettings('access')).then(render) }, 'revoke')))))),
      s.grants?.error ? '' : grantForm()]
  } else if (section === 'schemas') {
    body = (s.schemas ?? []).map((schema) => h('details', { class: 'block' }, h('summary', {}, `${schema.id}${schema.builtIn ? ' (built in)' : ''} — ${schema.description ?? ''}`), h('pre', {}, JSON.stringify(schema.schema, null, 2))))
  } else if (section === 'schedules') {
    body = h('table', { class: 'tasks' }, (s.schedules ?? []).map((one) => h('tr', {}, h('td', {}, one.id), h('td', {}, one.state), h('td', {}, `#${one.channel}`), h('td', {}, firstLine(one.text)), h('td', { class: 'faint' }, one.next ? `next ${new Date(one.next).toLocaleString()}` : `sent ${one.sent}`),
      h('td', {}, one.state === 'pending' ? h('button', { class: 'link', onClick: () => attempt(() => post(`/schedules/${one.id}/cancel`, {})).then(() => loadSettings('schedules')).then(render) }, 'cancel') : ''))))
  } else if (section === 'watchers') {
    body = (s.watchers ?? []).length === 0 ? h('p', { class: 'empty' }, 'No watchers are registered.') : (s.watchers ?? []).map((reg) => h('div', { class: 'block' },
      h('strong', {}, state.actors[reg.owner]?.handle ?? reg.owner), Object.entries(reg.watch).map(([id, w]) => h('div', {}, `${id}: tail ${w.tail}`)),
      reg.sync.map((entry) => h('div', { class: 'faint' }, `sync ${entry.key} (${entry.platform})`))))
  }
  return [header('settings'), h('nav', { class: 'tabs' }, tabs), h('div', { class: 'scroll settings' }, body)]
}

function grantForm() {
  const users = h('input', { placeholder: 'GitHub user IDs, comma-separated' })
  const pattern = h('input', { placeholder: 'channel pattern, like ops/ or *' })
  const can = h('select', { multiple: true, size: 6 }, PERMISSIONS.map((p) => h('option', { value: p, selected: p === 'read' ? true : undefined }, p)))
  return h('div', { class: 'grant-form' }, h('h3', {}, 'grant access'), users, pattern, can,
    h('button', { class: 'button primary', onClick: async () => {
      const principals = users.value.split(/[\s,]+/).filter(Boolean).map((userId) => ({ kind: 'user', userId }))
      const chosen = [...can.selectedOptions].map((o) => o.value)
      if (!principals.length || !pattern.value.trim()) return toast('name users and a pattern', 'error')
      await attempt(() => post('/grants', { principals, can: { [pattern.value.trim()]: chosen } }))
      await loadSettings('access')
      render()
    } }, 'grant'))
}

boot().catch((error) => {
  $app.className = 'boot'
  $app.textContent = `couldn't load the board: ${error.message}`
})
