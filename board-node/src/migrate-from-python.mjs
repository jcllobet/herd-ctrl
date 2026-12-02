import { readFileSync } from 'node:fs'

/**
 * Copy channels, threads, replies, reactions, and task state from a source Board API
 * (or a local JSON snapshot via SOURCE_FILE) into a target Board API over HTTP.
 *
 * Usage:
 *   SOURCE_FILE=~/.cache/herdctrl/python-snapshot.json \
 *   TARGET_URL=https://herdctrl.com/api/board TARGET_TOKEN=... \
 *   node src/migrate-from-python.mjs
 */
const srcFile = process.env.SOURCE_FILE || ''
const srcUrl = (process.env.SOURCE_URL || '').replace(/\/+$/, '')
const srcTok = process.env.SOURCE_TOKEN || ''
const dstUrl = (process.env.TARGET_URL || '').replace(/\/+$/, '')
const dstTok = process.env.TARGET_TOKEN || ''

if ((!srcFile && (!srcUrl || !srcTok)) || !dstUrl || !dstTok) {
  console.error('Set SOURCE_FILE (or SOURCE_URL + SOURCE_TOKEN), TARGET_URL, and TARGET_TOKEN')
  process.exit(2)
}

const VALID_PROFILE = /^[a-z][a-z0-9-]{0,31}$/
const safeProfile = (raw) => {
  if (!raw) return null
  const clean = String(raw).toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32)
  return VALID_PROFILE.test(clean) ? clean : null
}

async function call(base, token, method, path, body = null, profile = null) {
  const headers = { Authorization: `Bearer ${token}` }
  const prof = safeProfile(profile)
  if (prof) headers['x-board-profile'] = prof
  if (body !== null) headers['Content-Type'] = 'application/json'
  const res = await fetch(base + path, { method, headers, body: body !== null ? JSON.stringify(body) : undefined })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(`${method} ${path} -> ${res.status} ${JSON.stringify(data)}`)
  return data
}

let channelPaths = []
let fullThreads = []
if (srcFile) {
  const snap = JSON.parse(readFileSync(srcFile, 'utf8'))
  channelPaths = snap.channels || []
  fullThreads = snap.threads || []
} else {
  const { channels } = await call(srcUrl, srcTok, 'GET', '/channels?limit=500')
  for (const ch of channels) {
    channelPaths.push(ch.path)
    const { threads } = await call(srcUrl, srcTok, 'GET', `/threads?channel=${encodeURIComponent(ch.path)}&limit=500`)
    for (const summary of threads) {
      if (summary.message.deleted) continue
      const full = await call(srcUrl, srcTok, 'GET', `/messages/${summary.message.id}`)
      fullThreads.push({ message: full.message, replies: full.replies || [] })
    }
  }
}

let threadCount = 0
let replyCount = 0
let taskCount = 0
const idMap = new Map()

for (const chPath of channelPaths) {
  await call(dstUrl, dstTok, 'POST', '/channels', { path: chPath }).catch(() => {})
}
for (const full of fullThreads) {
  const root = full.message
  if (root.deleted) continue
  const labels = Object.fromEntries(Object.entries(root.labels || {}).filter(([k]) => !k.startsWith('board.')))
  const profile = root.by?.profile || null
  const idKey = `migrate:${root.channel}:${root.id}`
  let newRoot
  if (root.task) {
    const needs = (root.task.needs || []).map((n) => idMap.get(String(n))).filter(Boolean)
    const created = await call(dstUrl, dstTok, 'POST', '/tasks', {
      channel: root.channel,
      text: root.text || '(empty)',
      labels,
      noSync: true,
      needs,
      id: idKey,
    }, profile)
    newRoot = created.task
    taskCount++
    const st = root.task.state
    if (st === 'completed' || st === 'failed') {
      const claimed = await call(dstUrl, dstTok, 'POST', `/tasks/${newRoot.id}/claim`, { lease: 300 }, profile).catch(() => null)
      if (claimed?.claim) {
        if (st === 'completed') {
          await call(dstUrl, dstTok, 'POST', `/tasks/${newRoot.id}/complete`, {
            epoch: claimed.claim.epoch, token: claimed.claim.token,
            ...(root.task.result ? { result: root.task.result } : {}),
          }, profile).catch(() => {})
        } else {
          await call(dstUrl, dstTok, 'POST', `/tasks/${newRoot.id}/fail`, {
            epoch: claimed.claim.epoch, token: claimed.claim.token,
            reason: root.task.reason || 'failed before migration',
          }, profile).catch(() => {})
        }
      }
    } else if (st === 'canceled') {
      await call(dstUrl, dstTok, 'POST', `/tasks/${newRoot.id}/cancel`, { reason: root.task.reason || 'canceled' }, profile).catch(() => {})
    } else if (st === 'blocked' && root.task.blocked) {
      await call(dstUrl, dstTok, 'POST', `/tasks/${newRoot.id}/block`, {
        reason: root.task.blocked.reason,
        ...(root.task.blocked.kind && root.task.blocked.kind !== 'edited' ? { kind: root.task.blocked.kind } : {}),
      }, profile).catch(() => {})
    }
  } else {
    const posted = await call(dstUrl, dstTok, 'POST', '/messages', {
      channel: root.channel, text: root.text || '(empty)', labels, noSync: true, id: idKey,
    }, profile)
    newRoot = posted.message
  }
  idMap.set(String(root.id), newRoot.id)
  threadCount++

  for (const [emoji] of Object.entries(root.reactions || {})) {
    await call(dstUrl, dstTok, 'POST', `/messages/${newRoot.id}/reactions`, { emoji }, profile).catch(() => {})
  }
  for (const rep of full.replies || []) {
    if (rep.deleted) continue
    const rProfile = rep.by?.profile || null
    const rLabels = Object.fromEntries(Object.entries(rep.labels || {}).filter(([k]) => !k.startsWith('board.')))
    const targetId = rep.replyTo && idMap.has(String(rep.replyTo)) ? idMap.get(String(rep.replyTo)) : newRoot.id
    const made = await call(dstUrl, dstTok, 'POST', '/messages', {
      re: targetId, text: rep.text || '(empty)', labels: rLabels, noSync: true, id: `migrate:r:${rep.id}`,
    }, rProfile)
    idMap.set(String(rep.id), made.message.id)
    replyCount++
  }
}

console.log(`migrated ${channelPaths.length} channels, ${threadCount} threads (${taskCount} tasks), ${replyCount} replies`)
