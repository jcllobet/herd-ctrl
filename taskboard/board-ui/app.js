const STATES = ['open', 'waiting', 'ready', 'claimed', 'blocked', 'completed', 'failed', 'all']
const POLL_MS = 2000

const ICONS = {
  ready: '<circle cx="12" cy="12" r="10"/>',
  waiting: '<path d="M10.1 2.18a9.93 9.93 0 0 1 3.8 0M17.6 3.71a9.95 9.95 0 0 1 2.69 2.7M21.82 10.1a9.93 9.93 0 0 1 0 3.8M20.29 17.6a9.95 9.95 0 0 1-2.7 2.69M13.9 21.82a9.94 9.94 0 0 1-3.8 0M6.4 20.29a9.95 9.95 0 0 1-2.69-2.7M2.18 13.9a9.93 9.93 0 0 1 0-3.8M3.71 6.4a9.95 9.95 0 0 1 2.7-2.69"/>',
  claimed: '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="1"/>',
  blocked: '<circle cx="12" cy="12" r="10"/><path d="M10 15V9M14 15V9"/>',
  completed: '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
  failed: '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6M9 9l6 6"/>',
  filter: '<path d="M3 6h18M7 12h10M10 18h4"/>',
  close: '<path d="M18 6 6 18M6 6l12 12"/>',
  sidebar: '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18M16 15l-3-3 3-3"/>',
  chevrons: '<path d="m7 15 5 5 5-5M7 9l5-5 5 5"/>',
}

const view = {
  board: null,
  live: false,
  error: '',
  me: localStorage.getItem('taskboard.me') || 'operator',
  naming: false,
  sidebar: true,
  fields: false,
  signature: '',
  account: null,
  picking: false,
}

/** Build an element. Strings and numbers become text nodes, so board text is never parsed as HTML. */
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag)
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value)
    else if (key === 'class') node.className = value
    else node.setAttribute(key, value === true ? '' : value)
  }
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false))
  return node
}

function icon(name) {
  const span = document.createElement('span')
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`
  return span.firstChild
}

function route() {
  const [path, query = ''] = location.hash.replace(/^#\/?/, '').split('?')
  const params = new URLSearchParams(query)
  return {
    page: path === 'activity' ? 'activity' : 'tasks',
    state: STATES.includes(params.get('state')) ? params.get('state') : 'open',
    worker: params.get('worker') || '',
    repo: Number(params.get('repo')) || null,
    task: params.get('task') || null,
  }
}

/** Return the hash for the current route with changes applied; null values remove a parameter. */
function link(changes) {
  const next = { ...route(), ...changes }
  const params = new URLSearchParams()
  if (next.state !== 'open') params.set('state', next.state)
  if (next.worker) params.set('worker', next.worker)
  if (next.repo) params.set('repo', next.repo)
  if (next.task) params.set('task', next.task)
  const query = params.toString()
  return `#/${next.page}${query ? `?${query}` : ''}`
}

const byId = () => Object.fromEntries((view.board?.tasks ?? []).map((task) => [task.key, task]))
const repoName = (id) => view.account?.repos.find((repo) => repo.id === id)?.name ?? ''
const shortName = (id) => repoName(id).split('/').pop()
const filterKey = () => `taskboard.repos.${view.account?.login ?? 'local'}`

/** The repositories the viewer chose to show, defaulting to every one they can open. */
function chosen() {
  const all = view.account?.repos ?? []
  const saved = JSON.parse(localStorage.getItem(filterKey()) || 'null')
  return Array.isArray(saved) ? all.filter((repo) => saved.includes(repo.id)) : all
}

function choose(ids) {
  localStorage.setItem(filterKey(), JSON.stringify(ids))
  view.raw = null
  poll()
}

function unmet(task, tasks) {
  return task.needs.filter((id) => tasks[id]?.state !== 'done')
}

/** Map a taskboard row to the inspector's states. A running task whose lease has lapsed is ready again. */
function stateOf(task, tasks, now = Date.now()) {
  if (task.state === 'done') return 'completed'
  if (task.state === 'failed') return 'failed'
  if (task.state === 'waiting_for_human') return 'blocked'
  if (task.state === 'running' && task.deadline_ms > now) return 'claimed'
  return unmet(task, tasks).length ? 'waiting' : 'ready'
}

function matches(state, tab) {
  if (tab === 'all') return true
  if (tab === 'open') return state !== 'completed' && state !== 'failed'
  return state === tab
}

const lastAt = (task) => task.notes.at(-1)?.at_ms
const firstLine = (text) => text.split('\n').find((line) => line.trim()) ?? ''
const initial = (name) => (name || '?').trim().charAt(0).toUpperCase()

function ago(ms) {
  if (!ms) return ''
  const seconds = Math.max(0, Math.round((Date.now() - ms) / 1000))
  if (seconds < 60) return `${seconds}s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`
  return `${Math.floor(seconds / 86400)}d`
}

function left(until) {
  const ms = until - Date.now()
  if (ms <= 0) return 'lease ran out'
  const total = Math.floor(ms / 1000)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = String(total % 60).padStart(2, '0')
  return `${hours ? `${hours}:${String(minutes).padStart(2, '0')}` : minutes}:${seconds} left`
}

const Ago = (ms) => h('span', { class: 'time', 'data-at': ms ?? '', title: ms ? new Date(ms).toLocaleString() : '' }, ago(ms))
const Lease = (until) => h('span', { class: 'lease', 'data-until': until, title: `until ${new Date(until).toLocaleString()}` }, left(until))
const StateMark = (state) => h('span', { class: `task-state ${state}` }, icon(state === 'canceled' ? 'failed' : state), state)
const Needs = (keys) => keys.map((key) => h('a', { class: 'need', href: link({ task: key }) }, `#${key.split(':')[1]}`))

async function call(repo, action, body) {
  const response = await fetch(`api/boards/${repo}/${action}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const payload = await response.json()
  if (!response.ok) throw new Error(payload.hint ? `${payload.message}. ${payload.hint}` : payload.message)
  await poll()
  return payload
}

async function read(url) {
  const response = await fetch(url, { cache: 'no-store' })
  const payload = await response.json()
  if (response.status === 401 && payload.signin) location.href = payload.signin
  if (!response.ok) throw new Error(payload.message)
  return payload
}

/** Read the viewer's account once, then every chosen repository's board, and merge their tasks. */
async function poll() {
  try {
    view.account ??= await read('api/me')
    const repos = chosen()
    const boards = await Promise.all(repos.map((repo) => (repo.board ? read(`api/boards/${repo.id}/board`) : { tasks: [] })))
    const tasks = boards.flatMap((board, index) => board.tasks.map((task) => ({
      ...task,
      repo: repos[index].id,
      key: `${repos[index].id}:${task.id}`,
      needs: task.needs.map((id) => `${repos[index].id}:${id}`),
    })))
    view.live = true
    view.error = ''
    const payload = { name: view.account.login ? `@${view.account.login}` : repos[0]?.name ?? 'taskboard', at: view.account.at, readonly: view.account.readonly, tasks }
    const text = JSON.stringify([payload, repos.map((repo) => repo.id)])
    if (text !== view.raw) {
      view.raw = text
      view.board = payload
      render()
    } else renderHeaderLive()
  } catch (error) {
    view.live = false
    view.error = String(error.message || error)
    if (!view.board) document.getElementById('app').replaceChildren(h('span', { class: 'error' }, `cannot read the board: ${view.error}`))
    else renderHeaderLive()
  }
}

function Repos(r, tasks) {
  const all = view.account.repos
  if (all.length < 2) return null
  const picked = new Set(chosen().map((repo) => repo.id))
  const open = (id) => view.board.tasks.filter((task) => task.repo === id && matches(stateOf(task, tasks), 'open')).length
  const head = h('h2', {}, 'repos', h('button', { class: 'tool', title: 'choose which repos to show', onclick: () => { view.picking = !view.picking; render() } }, view.picking ? 'done' : 'edit'))
  if (view.picking) {
    return [head, all.map((repo) => h('label', { class: 'item pick' },
      h('input', { type: 'checkbox', checked: picked.has(repo.id), onchange: (event) => {
        const next = all.filter((other) => (other.id === repo.id ? event.target.checked : picked.has(other.id))).map((other) => other.id)
        choose(next)
      } }),
      h('span', { class: 'name', title: repo.name }, repo.name),
      !repo.board && h('span', { class: 'count' }, 'no board')))]
  }
  return [head, chosen().map((repo) => h('a', { class: 'item', href: link({ page: 'tasks', repo: r.repo === repo.id ? null : repo.id, worker: null }), 'aria-current': r.repo === repo.id ? 'page' : null, title: repo.name },
    h('span', { class: 'name' }, shortName(repo.id)), h('span', { class: 'count' }, repo.board ? open(repo.id) : '–')))]
}

function Sidebar(r) {
  const tasks = byId()
  const all = view.board.tasks
  const open = all.filter((task) => matches(stateOf(task, tasks), 'open')).length
  const workers = [...new Set(all.flatMap((task) => [task.target, task.worker]).filter(Boolean))].sort()
  const item = (href, current, name, count) =>
    h('a', { class: 'item', href, 'aria-current': current ? 'page' : null }, h('span', { class: 'name' }, name), count !== undefined && h('span', { class: 'count' }, count))
  const whoami = view.naming
    ? h('form', {
        class: 'whoami',
        onsubmit: (event) => {
          event.preventDefault()
          const name = event.target.elements.me.value.trim()
          if (name) {
            view.me = name
            localStorage.setItem('taskboard.me', name)
          }
          view.naming = false
          render()
        },
      }, h('input', { name: 'me', value: view.me, 'aria-label': 'your name', autofocus: true, onblur: (event) => event.target.form.requestSubmit() }))
    : h('button', { class: 'whoami', title: 'change who you reply as', onclick: () => { view.naming = true; render() } },
        h('span', { class: 'avatar' }, initial(view.me)), h('span', { class: 'grow' }, `as ${view.me}`), icon('chevrons'))
  return h('aside', { class: `sidebar${view.sidebar ? '' : ' closed'}` },
    h('div', { class: 'brand' },
      h('div', { class: 'which' }, h('span', { class: 'name' }, view.board.name), h('span', { class: 'at', title: view.board.at }, view.board.at)),
      h('button', { class: 'tool', title: 'hide the sidebar', onclick: () => { view.sidebar = false; render() } }, icon('sidebar'))),
    h('div', { class: 'sidebar-scroll' },
      item(link({ page: 'activity', worker: null }), r.page === 'activity', 'activity'),
      item(link({ page: 'tasks', worker: null, repo: null }), r.page === 'tasks' && !r.worker && !r.repo, 'tasks', open),
      Repos(r, tasks),
      workers.length > 0 && h('h2', {}, 'workers'),
      workers.map((name) => item(link({ page: 'tasks', worker: name }), r.page === 'tasks' && r.worker === name, `@${name}`))),
    h('div', { class: 'sidebar-foot' }, view.account.login
      ? h('div', { class: 'whoami' }, h('span', { class: 'avatar' }, initial(view.account.login)), h('span', { class: 'grow', title: 'read-only viewer' }, view.account.login), h('a', { class: 'tool', href: '/auth/signout', title: 'sign out' }, 'sign out'))
      : whoami))
}

function Header(title, meta, extra) {
  return h('header', { class: 'header' },
    !view.sidebar && h('button', { class: 'tool', title: 'show the sidebar', onclick: () => { view.sidebar = true; render() } }, icon('sidebar')),
    h('span', { class: 'title' }, title),
    h('span', { class: 'meta' }, meta),
    h('span', { class: 'spacer' }),
    extra,
    h('span', { class: `live ${view.live ? 'on' : 'off'}`, title: view.error || 'polling the board' }, h('i'), view.live ? 'live' : 'offline'))
}

function TaskNow(task, state, tasks) {
  if (state === 'claimed') return [task.worker, ' · ', Lease(task.deadline_ms)]
  if (state === 'ready') return task.state === 'running' ? 'lease ran out' : task.target ? `for ${task.target}` : ''
  if (state === 'waiting') return ['needs ', Needs(unmet(task, tasks))]
  if (state === 'blocked') return task.request?.question ?? 'needs a person'
  return task.result ?? ''
}

function TaskRow(task, tasks, current) {
  const state = stateOf(task, tasks)
  const open = () => { location.hash = link({ task: task.key }) }
  return h('div', {
    class: 'task-row', role: 'link', tabindex: 0, 'aria-current': current ? 'true' : null,
    onclick: (event) => { if (!event.target.closest('a')) open() },
    onkeydown: (event) => { if (event.key === 'Enter') open() },
  },
    StateMark(state),
    h('span', { class: 'task-title' }, h('span', { class: 'faint' }, `#${task.id}`), ' ', firstLine(task.instruction),
      task.notes.length > 1 && h('span', { class: 'label' }, `notes=${task.notes.length}`)),
    h('span', { class: 'task-now' }, TaskNow(task, state, tasks)),
    h('span', { class: 'task-where' }, [view.account.repos.length > 1 && shortName(task.repo), task.target && `@${task.target}`].filter(Boolean).join(' · ')),
    Ago(lastAt(task)))
}

function TasksPage(r) {
  const tasks = byId()
  const rows = view.board.tasks.filter((task) => matches(stateOf(task, tasks), r.state) && (!r.repo || task.repo === r.repo) && (!r.worker || task.target === r.worker || task.worker === r.worker))
  const chip = [
    r.repo && h('span', { class: 'label' }, `in ${repoName(r.repo)}`, h('a', { href: link({ repo: null }), title: 'remove' }, '×')),
    r.worker && h('span', { class: 'label' }, `worker ${r.worker}`, h('a', { href: link({ worker: null }), title: 'remove' }, '×')),
  ]
  return [
    Header('tasks', 'oldest first', h('a', { class: `tool${r.worker ? ' on' : ''}`, href: link({ worker: null }), title: r.worker ? 'clear the worker filter' : 'filter by worker in the sidebar' }, icon('filter'), r.worker && h('span', { class: 'count' }, '1'))),
    h('nav', { class: 'tabs' },
      STATES.map((name) => h('a', { class: 'tab', href: link({ state: name, task: null }), 'aria-current': r.state === name ? 'page' : null }, name)),
      chip),
    h('div', { class: 'page' },
      rows.length === 0
        ? h('p', { class: 'empty' }, r.state === 'open' && !r.worker ? 'no open tasks' : 'no tasks match')
        : h('div', { class: 'task-rows' }, rows.map((task) => TaskRow(task, tasks, r.task === task.key)))),
  ]
}

function ActivityPage(r) {
  const entries = view.board.tasks
    .flatMap((task) => task.notes.map((note) => ({ task, note })))
    .sort((a, b) => b.note.at_ms - a.note.at_ms)
    .slice(0, 300)
  return [
    Header('activity', 'newest first'),
    h('div', { class: 'page' },
      entries.length === 0
        ? h('p', { class: 'empty' }, 'nothing has happened yet')
        : entries.map(({ task, note }) =>
            h('a', { class: 'activity-row', href: link({ task: task.key }), 'aria-current': r.task === task.key ? 'true' : null },
              Ago(note.at_ms),
              h('span', { class: 'author' }, note.author),
              h('span', { class: 'text' }, h('span', { class: 'faint' }, `${view.account.repos.length > 1 ? shortName(task.repo) : ''}#${task.id} `), note.kind ? h('span', { class: 'kind' }, `[${note.kind}] `) : '', firstLine(note.text))))),
  ]
}

function Composer({ placeholder, submit, onSend, fields, extra }) {
  const text = h('textarea', { placeholder, rows: 2, 'aria-label': placeholder })
  const error = h('p', { class: 'composer-error error', hidden: true })
  const button = h('button', { class: 'send', type: 'submit' }, submit)
  const inputs = fields ? fields.map(([name, hint]) => h('label', {}, name, h('input', { name, placeholder: hint }))) : []
  const fieldRow = h('div', { class: 'composer-fields', hidden: !view.fields }, inputs)
  const form = h('form', {
    class: 'composer-box',
    onclick: (event) => { if (event.target === form) text.focus() },
    onsubmit: async (event) => {
      event.preventDefault()
      if (!text.value.trim()) return
      button.disabled = true
      error.hidden = true
      try {
        await onSend(text.value, Object.fromEntries(inputs.map((label) => [label.firstChild.textContent, label.lastChild.value.trim()])))
        text.value = ''
        for (const label of inputs) label.lastChild.value = ''
      } catch (failure) {
        error.textContent = failure.message
        error.hidden = false
      } finally {
        button.disabled = false
      }
    },
  },
    fields && fieldRow,
    text,
    error,
    h('div', { class: 'composer-footer' },
      fields && h('button', { type: 'button', class: `tool${view.fields ? ' on' : ''}`, title: 'set what it needs and who it is for', onclick: (event) => {
        view.fields = !view.fields
        fieldRow.hidden = !view.fields
        event.currentTarget.classList.toggle('on', view.fields)
      } }, h('span', { class: 'tool-label' }, 'needs, for')),
      extra,
      h('span', { class: 'hint' }, 'enter to send · shift+enter for a new line'),
      button))
  text.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault()
      form.requestSubmit()
    }
  })
  return h('div', { class: 'composer' }, form)
}

const taskComposer = Composer({
  placeholder: 'start a task…',
  submit: 'start task',
  fields: [['needs', '#5 7'], ['for', 'worker name']],
  onSend: (instruction, { needs, for: target }) => {
    const ids = needs.split(/[\s,]+/).map((id) => id.replace(/^#/, '')).filter(Boolean).map(Number)
    if (ids.some((id) => !Number.isInteger(id) || id < 1)) throw new Error('needs must list task IDs, such as #5 7')
    const repo = route().repo ?? chosen()[0]?.id ?? 0
    return call(repo, 'add', { instruction, needs: ids, target: target || null })
  },
})

const replyComposer = Composer({
  placeholder: 'reply to thread…',
  submit: 'send',
  onSend: (text) => {
    const task = byId()[route().task]
    if (task?.state === 'waiting_for_human') return call(task.repo, 'answer', { request: task.request.id, text, author: view.me })
    return call(task.repo, 'note', { task: task.id, text, author: view.me })
  },
})

function Pane(task, tasks) {
  const state = stateOf(task, tasks)
  const facts = [
    task.worker && ['owner', task.worker],
    state === 'claimed' && ['lease', Lease(task.deadline_ms)],
    task.target && ['for', task.target],
    task.needs.length > 0 && ['needs', Needs(task.needs)],
    task.request && ['asks', task.request.question],
    task.result && [task.state === 'failed' ? 'reason' : 'result', task.result],
  ].filter(Boolean)
  const textarea = replyComposer.querySelector('textarea')
  textarea.placeholder = task.state === 'waiting_for_human' ? `answer ${task.request.worker}…` : 'reply to thread…'
  replyComposer.querySelector('.send').textContent = task.state === 'waiting_for_human' ? 'answer' : 'send'
  const reopen = !view.board.readonly && (task.state === 'done' || task.state === 'failed') &&
    h('div', { class: 'card-acts' }, h('button', { class: 'act', title: 'return it to the queue', onclick: () => call(task.repo, 'reopen', { task: task.id, author: view.me }).catch((error) => alert(error.message)) }, 'reopen'))
  return [
    h('header', { class: 'header' },
      h('span', { class: 'title' }, `task #${task.id}`),
      h('span', { class: 'meta' }, [view.account.repos.length > 1 && repoName(task.repo), task.target ? `for @${task.target}` : 'shared queue'].filter(Boolean).join(' · ')),
      h('span', { class: 'spacer' }),
      h('a', { class: 'tool', href: link({ task: null }), title: 'close' }, icon('close'))),
    h('div', { class: 'task-card' },
      StateMark(state),
      facts.length > 0 && h('dl', { class: 'facts' }, facts.map(([name, value]) => [h('dt', {}, name), h('dd', {}, value)])),
      reopen),
    h('div', { class: 'thread' },
      h('div', { class: 'root-text' }, task.instruction),
      h('div', { class: 'divider' }, task.notes.length === 1 ? '1 reply' : `${task.notes.length} replies`),
      task.notes.map((note) =>
        h('div', { class: 'message' },
          h('div', { class: 'gutter' }, h('span', { class: 'avatar big' }, initial(note.author))),
          h('div', {},
            h('div', { class: 'meta-line' },
              h('span', { class: 'author' }, note.author),
              h('span', { class: 'faint' }, [note.actor_type, note.via && `via ${note.via}`].filter(Boolean).join(' ')),
              note.kind && h('span', { class: 'kind' }, `${note.kind} ${note.request_id}`),
              Ago(note.at_ms)),
            h('div', { class: 'text' }, note.text))))),
    view.board.readonly ? h('p', { class: 'empty' }, 'read-only view · reply with the taskboard CLI') : replyComposer,
  ]
}

let shown = { task: null, notes: 0 }

function render() {
  if (!view.board) return
  const r = route()
  const tasks = byId()
  const task = r.task ? tasks[r.task] : null
  const app = document.getElementById('app')
  app.className = `shell${task ? ' with-pane' : ''}`
  const main = h('main', { class: 'main' }, r.page === 'activity' ? ActivityPage(r) : [...TasksPage(r), !view.board.readonly && taskComposer])
  const pageScroll = app.querySelector('.main .page')?.scrollTop ?? 0
  const threadScroll = app.querySelector('.thread')
  const atBottom = !threadScroll || threadScroll.scrollHeight - threadScroll.scrollTop - threadScroll.clientHeight < 40
  const pane = task && h('section', { class: 'pane' }, Pane(task, tasks))
  const focused = document.activeElement
  const keep = focused?.closest('.composer') ? { node: focused, start: focused.selectionStart, end: focused.selectionEnd } : null
  app.replaceChildren(Sidebar(r), main, pane || '')
  if (keep && keep.node.isConnected) {
    keep.node.focus({ preventScroll: true })
    keep.node.setSelectionRange?.(keep.start, keep.end)
  }
  main.querySelector('.page').scrollTop = pageScroll
  const thread = app.querySelector('.thread')
  if (thread && (shown.task !== task.key || (atBottom && task.notes.length !== shown.notes))) thread.scrollTop = thread.scrollHeight
  else if (thread && threadScroll) thread.scrollTop = threadScroll.scrollTop
  shown = { task: task?.key ?? null, notes: task?.notes.length ?? 0 }
  if (r.task && !task) app.querySelector('.page').prepend(h('p', { class: 'empty error' }, `task ${r.task} is not on the shown boards`))
  view.signature = signature()
}

function renderHeaderLive() {
  for (const node of document.querySelectorAll('.live')) {
    node.className = `live ${view.live ? 'on' : 'off'}`
    node.title = view.error || 'polling the board'
    node.lastChild.textContent = view.live ? 'live' : 'offline'
  }
}

const signature = () => {
  const tasks = byId()
  return (view.board?.tasks ?? []).map((task) => stateOf(task, tasks)).join()
}

function tick() {
  for (const node of document.querySelectorAll('[data-until]')) node.textContent = left(Number(node.dataset.until))
  for (const node of document.querySelectorAll('[data-at]')) node.textContent = ago(Number(node.dataset.at))
  if (view.board && signature() !== view.signature) render()
}

window.addEventListener('hashchange', render)
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && route().task && !event.target.closest('textarea, input')) location.hash = link({ task: null })
})
setInterval(tick, 1000)
setInterval(poll, POLL_MS)
poll()
