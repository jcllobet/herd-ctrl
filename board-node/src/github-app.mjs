const RECENT_DAYS = 90

/** Normalize `Acme/Pay.ments` -> `repo/acme/pay-ments`, matching Pastor and herdctrl's Python board. */
export function repoChannel(fullName) {
  const segments = fullName
    .split('/')
    .map((part) => part.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'x')
    .map((s) => (/^[a-z0-9]/.test(s) ? s : `x${s}`))
  return `repo/${segments.join('/')}`
}

async function githubFetch(url, { token = null, form = null } = {}) {
  const headers = { Accept: 'application/json', 'User-Agent': 'herdctrl-board' }
  if (token) headers.Authorization = `Bearer ${token}`
  const init = { method: form ? 'POST' : 'GET', headers }
  if (form) {
    headers['Content-Type'] = 'application/x-www-form-urlencoded'
    init.body = new URLSearchParams(form).toString()
  }
  const resp = await fetch(url, init)
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) {
    const err = new Error(data.message || `GitHub answered ${resp.status}`)
    err.status = resp.status === 401 ? 401 : 502
    err.code = resp.status === 401 ? 'unauthorized' : 'upstream_error'
    throw err
  }
  return data
}

/** GitHub App web OAuth, device login, and installation repository discovery. */
export class GitHubApp {
  constructor({ slug = 'herd-ctrl', clientId, clientSecret }) {
    this.slug = slug
    this.clientId = clientId
    this.clientSecret = clientSecret
  }

  authorizeUrl(redirectUri, state) {
    const q = new URLSearchParams({ client_id: this.clientId, redirect_uri: redirectUri, state })
    return `https://github.com/login/oauth/authorize?${q}`
  }

  async device() {
    const data = await githubFetch('https://github.com/login/device/code', { form: { client_id: this.clientId } })
    if (!data.device_code) throw new Error('enable Device Flow on the GitHub App')
    return data
  }

  async exchange(fields) {
    const data = await githubFetch('https://github.com/login/oauth/access_token', {
      form: { client_id: this.clientId, client_secret: this.clientSecret, ...fields },
    })
    if (!data.access_token) {
      const err = new Error(data.error_description || data.error || 'GitHub authorization failed')
      err.status = data.error === 'authorization_pending' || data.error === 'slow_down' ? 428 : 401
      err.code = data.error || 'unauthorized'
      throw err
    }
    return data
  }

  async *pages(path, field, token) {
    const sep = path.includes('?') ? '&' : '?'
    for (let page = 1; page <= 200; page++) {
      const data = await githubFetch(`https://api.github.com${path}${sep}per_page=100&page=${page}`, { token })
      const batch = field ? data[field] ?? [] : data
      for (const item of batch) yield item
      if (batch.length < 100) return
    }
  }

  async repositories(token, recentDays = RECENT_DAYS) {
    const since = new Date(Date.now() - recentDays * 86_400_000).toISOString().replace(/\.\d+Z$/, 'Z')
    const user = await githubFetch('https://api.github.com/user', { token })
    const found = new Map()
    const pub = new Map()
    for await (const inst of this.pages('/user/installations', 'installations', token)) {
      if (inst.app_slug !== this.slug || inst.suspended_at) continue
      for await (const repo of this.pages(`/user/installations/${inst.id}/repositories`, 'repositories', token)) {
        if (repo.owner?.id !== inst.account?.id) continue
        if (since && (repo.pushed_at || '') < since) continue
        ;(repo.private ? found : pub).set(repo.id, repo.full_name)
      }
    }
    if (pub.size > 0) {
      for await (const repo of this.pages('/user/repos?sort=pushed&direction=desc', null, token)) {
        if (since && (repo.pushed_at || '') < since) break
        if (pub.has(repo.id)) found.set(repo.id, pub.get(repo.id))
      }
    }
    const repos = [...found.entries()]
      .map(([id, name]) => ({ id, name, channel: repoChannel(name) }))
      .sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()))
    return { user, repos }
  }
}
