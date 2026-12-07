import { createGitHubAdapter } from '@chat-adapter/github'
import { createLinearAdapter } from '@chat-adapter/linear'
import { createSlackAdapter } from '@chat-adapter/slack'
import { github, repos } from '@vercel/board/sync-github'
import { linear, teams } from '@vercel/board/sync-linear'
import { slack } from '@vercel/board/sync-slack'
import { knownAgent } from './avatars.mjs'

const REPO_TAG = /^\s*(?:`([^`\n]+)`|\[([^\]\n]+)\]|([a-z0-9][a-z0-9._/-]*):)\s*/i
const DIALOGUE_LINE = /^(?:(?::[a-z0-9_+-]+:|🗣️)\s+|\*{1,2}[^*\n]+\((?:Human|Agent)\):\*{1,2}\s+)/
const AGENT_LINE = /^(?::[a-z0-9_+-]+:|🤖)\s+/

function shortRepoLabel(boardChannel) {
  const parts = String(boardChannel || '').split('/')
  return parts.at(-1) || boardChannel
}

/**
 * Upgrade a 3-line Human/Agent dialogue card (`:employee_emoji: ask`, `:<agent>_bot: **model:** response`, `**Status:** ...`)
 * into clean Slack Block Kit (section + muted context status bar + interactive "View prompt" modal button).
 */
function buildSessionBlocks(text, boardMessageId) {
  if (typeof text !== 'string' || !text.includes('\n')) return null
  const lines = text.trim().split('\n').map((l) => l.trim()).filter(Boolean)
  if (lines.length < 2) return null
  const first = lines[0].replace(/^`[^`]+`\s+/, '')
  if (!DIALOGUE_LINE.test(first)) return null
  if (!AGENT_LINE.test(lines[1]) && !/^\*{1,2}[^*\n]+\(Agent\):\*{1,2}\s+/.test(lines[1])) return null
  const toSlackBold = (s) => s.replace(/\*\*([^*\n]+)\*\*/g, '*$1*')
  const last = lines.at(-1)
  const isStatusLine = lines.length >= 3 && (/^\*{1,2}Status:\*{1,2}/i.test(last) || (last.startsWith('_') && last.endsWith('_')))
  const meta = isStatusLine
    ? toSlackBold(last.startsWith('_') && last.endsWith('_') ? last.replaceAll('_', '').trim() : last)
    : null
  const bodyLines = (isStatusLine ? lines.slice(0, -1) : lines).map((line, i) => {
    const cleaned = i === 0 ? line.replace(/^`[^`]+`\s+/, '') : line
    return toSlackBold(cleaned)
  })
  const blocks = [
    { type: 'section', text: { type: 'mrkdwn', text: bodyLines.join('\n') } },
  ]
  if (meta) {
    blocks.push({ type: 'context', elements: [{ type: 'mrkdwn', text: meta }] })
  }
  if (boardMessageId) {
    blocks.push({
      type: 'actions',
      elements: [{
        type: 'button',
        text: { type: 'plain_text', text: 'View prompt' },
        action_id: 'herdctrl_view_prompt',
        value: String(boardMessageId),
      }],
    })
  }
  return { blocks, fallback: bodyLines.join(' — ') }
}

/**
 * Build upstream Slack/GitHub/Linear sync adapters from environment configuration.
 * Supports many-to-1 Slack channels (e.g. `#remotely-agents` mirroring multiple `repo/*` channels with
 * `` `repo` `` root prefixes, plus `#skunkworks-sessions` for `sessions/*`) while inheriting all upstream
 * retry, file-upload, unfurl, email-mention, read, and join behavior.
 * A board channel listed under several Slack channels posts new roots to the last one listed; earlier
 * entries still import Slack replies and roots, so a retired channel can stay first in the map.
 */
export function buildSyncConfig(env, boardOrigin) {
  const sync = {}

  if (env.SLACK_BOT_TOKEN && env.SLACK_SIGNING_SECRET && env.HERDCTRL_SLACK_MIRRORS) {
    const rawMirrors = JSON.parse(env.HERDCTRL_SLACK_MIRRORS)
    const slackAdapter = createSlackAdapter({
      botToken: env.SLACK_BOT_TOKEN,
      signingSecret: env.SLACK_SIGNING_SECRET,
    })
    const boardIdByKey = new Map()
    const boardIdByTs = new Map()
    const enhancePayload = (args, isRoot) => {
      if (!args) return args
      const text = typeof args.text === 'string' ? args.text : typeof args.markdown_text === 'string' ? args.markdown_text : null
      if (isRoot && text) {
        const boardMsgId = (args.ts && boardIdByTs.get(args.ts)) || boardIdByKey.get(`last:${args.channel}`) || null
        const card = buildSessionBlocks(text, boardMsgId)
        if (card) {
          const next = { ...args, text: card.fallback, blocks: card.blocks }
          delete next.markdown_text
          return next
        }
      }
      return args
    }
    const patchWebClient = (web) => {
      if (!web?.chat) return
      const herdctrlIcon = `${boardOrigin}/api/board/avatars/herdctrl.png?v=2`
      if (web.chat.postMessage) {
        const origPost = web.chat.postMessage.bind(web.chat)
        web.chat.postMessage = async (rawArgs) => {
          const isRoot = !rawArgs?.thread_ts
          const boardMsgId = isRoot && rawArgs?.channel ? boardIdByKey.get(`last:${rawArgs.channel}`) : null
          const args = enhancePayload(rawArgs, isRoot)
          let callArgs = args
          if (args && !args.icon_url && !args.icon_emoji) {
            if (!args.username || args.username === 'herdctrl-board') {
              callArgs = { ...args, username: 'herdctrl-board', icon_url: herdctrlIcon }
            } else if (/^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/.test(args.username)) {
              callArgs = { ...args, icon_url: `https://github.com/${args.username}.png?size=128` }
            } else {
              callArgs = { ...args, icon_url: herdctrlIcon }
            }
          }
          const res = await origPost(callArgs)
          if (isRoot && boardMsgId && res?.ts) boardIdByTs.set(res.ts, boardMsgId)
          return res
        }
      }
      if (web.chat.update) {
        const origUpdate = web.chat.update.bind(web.chat)
        web.chat.update = (rawArgs) => origUpdate(enhancePayload(rawArgs, true))
      }
    }
    patchWebClient(slackAdapter.client)
    if (slackAdapter._client && slackAdapter._client !== slackAdapter.client) {
      patchWebClient(slackAdapter._client)
    }

    // Map Slack channel name/ID -> list of board channels, and board channel -> Slack channel name/ID
    const bySlackName = new Map()
    const byBoard = new Map()
    for (const [slackChan, target] of Object.entries(rawMirrors)) {
      const list = Array.isArray(target) ? target : [target]
      bySlackName.set(slackChan, list)
      for (const bc of list) byBoard.set(bc, slackChan)
    }

    // Resolve #name -> Slack channel ID lazily on first inbound event (outbound uses resolveChannel inside upstream)
    const idToBoards = new Map()
    const keyToId = new Map()
    let resolvedOnce = false
    async function ensureChannelIds() {
      if (resolvedOnce) return
      resolvedOnce = true
      try {
        const resp = await fetch('https://slack.com/api/conversations.list?types=public_channel,private_channel&limit=200&exclude_archived=true', {
          headers: { Authorization: `Bearer ${env.SLACK_BOT_TOKEN}` },
        })
        const data = await resp.json()
        const nameToId = new Map((data.channels || []).map((c) => [`#${c.name}`, c.id]))
        for (const [slackKey, list] of bySlackName.entries()) {
          const cid = nameToId.get(slackKey) || slackKey
          idToBoards.set(cid, list)
          keyToId.set(slackKey, cid)
        }
      } catch (err) {
        console.warn('slack channel ID resolution failed:', err.message)
        for (const [slackKey, list] of bySlackName.entries()) {
          idToBoards.set(slackKey, list)
          keyToId.set(slackKey, slackKey)
        }
      }
    }

    const slackFn = async (ctx) => {
      await ensureChannelIds()
      if (ctx.direction === 'in') {
        const list = idToBoards.get(ctx.channel)
        if (!list || list.length === 0) return
        if (list.length === 1) return void (await ctx.import(list[0]))
        // Shared Slack channel: replies stay in their synced thread automatically; top-level routes by `repo` tag
        const text = ctx.event.kind === 'message' ? ctx.event.text || '' : ''
        const found = REPO_TAG.exec(text)
        let target = list[0]
        if (found) {
          const wanted = (found[1] || found[2] || found[3] || '').trim().toLowerCase()
          const matched = list.find((bc) => wanted === bc.toLowerCase() || wanted === shortRepoLabel(bc).toLowerCase())
          if (matched) target = matched
        }
        return void (await ctx.import(target))
      }

      // Outbound (Board -> Slack): start threads for mapped channels; prefix root messages with `repo` in shared channels
      const msg = ctx.message
      if (ctx.target === null) {
        const dest = byBoard.get(msg.channel)
        if (!dest) return
        return void (await ctx.start(dest))
      }
      const slackDest = byBoard.get(msg.channel)
      const shared = Boolean(slackDest && (bySlackName.get(slackDest)?.length ?? 0) > 1)
      const cid = (slackDest && keyToId.get(slackDest)) || slackDest
      if (cid && msg.re === null) boardIdByKey.set(`last:${cid}`, msg.id)
      if (shared) {
        const tag = `\`${shortRepoLabel(msg.channel)}\``
        await ctx.deliver({
          render: ({ message }) => {
            if (message.re !== null) return message.text
            // Session dialogue cards already include the repo in their muted footer; don't prepend a red `repo` pill
            if (DIALOGUE_LINE.test(message.text.trim())) {
              if (cid) boardIdByKey.set(`${cid}:${message.text.slice(0, 60)}`, message.id)
              return message.text
            }
            const rendered = message.text.startsWith(tag) ? message.text : `${tag} ${message.text}`
            if (cid) boardIdByKey.set(`${cid}:${rendered.slice(0, 60)}`, message.id)
            return rendered
          },
        })
      } else {
        await ctx.deliver()
      }
    }

    sync.slack = slack({ adapter: slackAdapter, join: env.HERDCTRL_SLACK_JOIN !== '0' }, slackFn)
  }

  if (env.GITHUB_WEBHOOK_SECRET && env.HERDCTRL_GITHUB_MIRRORS && (
    env.GITHUB_SYNC_TOKEN || (env.GITHUB_APP_ID && env.GITHUB_PRIVATE_KEY && env.GITHUB_INSTALLATION_ID)
  )) {
    const adapterOpts = env.GITHUB_APP_ID && env.GITHUB_PRIVATE_KEY && env.GITHUB_INSTALLATION_ID
      ? {
          appId: env.GITHUB_APP_ID,
          privateKey: env.GITHUB_PRIVATE_KEY,
          installationId: Number(env.GITHUB_INSTALLATION_ID),
          webhookSecret: env.GITHUB_WEBHOOK_SECRET,
        }
      : { token: env.GITHUB_SYNC_TOKEN, webhookSecret: env.GITHUB_WEBHOOK_SECRET }
    const ghAdapter = createGitHubAdapter(adapterOpts)
    const mirrorMap = JSON.parse(env.HERDCTRL_GITHUB_MIRRORS)
    sync.github = github(
      { adapter: ghAdapter, ...(env.GITHUB_BOT_USER_ID ? { botUserId: Number(env.GITHUB_BOT_USER_ID) } : {}) },
      repos(mirrorMap),
    )
  }

  if (env.LINEAR_WEBHOOK_SECRET && env.HERDCTRL_LINEAR_MIRRORS && (
    env.LINEAR_API_KEY || (env.LINEAR_CLIENT_ID && env.LINEAR_CLIENT_SECRET)
  )) {
    const adapterOpts = env.LINEAR_CLIENT_ID && env.LINEAR_CLIENT_SECRET
      ? {
          clientId: env.LINEAR_CLIENT_ID,
          clientSecret: env.LINEAR_CLIENT_SECRET,
          webhookSecret: env.LINEAR_WEBHOOK_SECRET,
        }
      : { apiKey: env.LINEAR_API_KEY, webhookSecret: env.LINEAR_WEBHOOK_SECRET }
    const linAdapter = createLinearAdapter(adapterOpts)
    const teamMap = JSON.parse(env.HERDCTRL_LINEAR_MIRRORS)
    sync.linear = linear({ adapter: linAdapter }, teams(teamMap))
  }

  return sync
}
