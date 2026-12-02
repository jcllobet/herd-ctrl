import { existsSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

const AVATARS_DIR = resolve(import.meta.dirname, '../../taskboard/board-ui/avatars')
const ALIASES = {
  'claude-code': 'claude', claudecode: 'claude', anthropic: 'claude',
  openai: 'codex', chatgpt: 'codex',
  gemini: 'google',
  't3-code': 't3', t3code: 't3', 't3-nightly': 't3',
  'pi-agent': 'pi', 'pi-coding-agent': 'pi',
}
const KNOWN = ['claude', 'codex', 'google', 'grok', 'pi', 't3', 'cursor', 'herdctrl']

export function knownAgent(profile) {
  if (!profile) return null
  const low = String(profile).toLowerCase().trim()
  if (Object.hasOwn(ALIASES, low)) return ALIASES[low]
  for (const [prefix, target] of Object.entries(ALIASES)) {
    if (low.startsWith(`${prefix}-`) || low.startsWith(`${prefix}_`)) return target
  }
  for (const key of KNOWN) {
    if (low === key || low.startsWith(`${key}-`) || low.startsWith(`${key}_`)) return key
  }
  return null
}

/** Serve our pre-rendered 128x128 PNGs (for Slack icon_url) for known agents, returning null to fall through to upstream SVGs. */
export function customAvatarResponse(rawName) {
  const clean = decodeURIComponent(rawName).trim().toLowerCase()
  if (!clean.endsWith('.png')) return null
  const key = knownAgent(clean.slice(0, -4)) || clean.slice(0, -4)
  const file = join(AVATARS_DIR, `${key}.png`)
  if (!existsSync(file)) return null
  return new Response(readFileSync(file), {
    status: 200,
    headers: { 'content-type': 'image/png', 'cache-control': 'public, max-age=86400' },
  })
}
