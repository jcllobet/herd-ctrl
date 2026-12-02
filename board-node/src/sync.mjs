import { createGitHubAdapter } from '@chat-adapter/github'
import { createLinearAdapter } from '@chat-adapter/linear'
import { createSlackAdapter } from '@chat-adapter/slack'
import { github, repos } from '@vercel/board/sync-github'
import { linear, teams } from '@vercel/board/sync-linear'
import { slack } from '@vercel/board/sync-slack'
import { knownAgent } from './avatars.mjs'

const REPO_TAG = /^\s*(?:`([^`\n]+)`|\[([^\]\n]+)\]|([a-z0-9][a-z0-9._/-]*):)\s*/i

function shortRepoLabel(boardChannel) {
  const parts = String(boardChannel || '').split('/')
  return parts.at(-1) || boardChannel
}

/**
 * Build upstream Slack/GitHub/Linear sync adapters from environment configuration.
 * Supports many-to-1 Slack channels (e.g. `#skunkworks-agents` mirroring multiple `repo/*` channels with
 * `` `repo` `` root prefixes, plus `#skunkworks-sessions` for `sessions/*`) while inheriting all upstream
 * retry, file-upload, unfurl, email-mention, read, and join behavior.
 */
export function buildSyncConfig(env, boardOrigin) {
  const sync = {}

  if (env.SLACK_BOT_TOKEN && env.SLACK_SIGNING_SECRET && env.HERDCTRL_SLACK_MIRRORS) {
    const rawMirrors = JSON.parse(env.HERDCTRL_SLACK_MIRRORS)
    const slackAdapter = createSlackAdapter({
      botToken: env.SLACK_BOT_TOKEN,
      signingSecret: env.SLACK_SIGNING_SECRET,
    })
    if (slackAdapter.client?.chat?.postMessage) {
      const herdctrlIcon = `${boardOrigin}/api/board/avatars/herdctrl.png?v=2`
      const origPost = slackAdapter.client.chat.postMessage.bind(slackAdapter.client.chat)
      slackAdapter.client.chat.postMessage = (args) => {
        if (!args || args.icon_url || args.icon_emoji) return origPost(args)
        // 1. App/board/GitHub messages (no username): pass username + icon_url together so Slack honors icon_url
        if (!args.username || args.username === 'herdctrl-board') {
          return origPost({ ...args, username: 'herdctrl-board', icon_url: herdctrlIcon })
        }
        // 2. Human users posting as themselves (single GitHub handle): use their GitHub avatar
        if (/^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/.test(args.username)) {
          return origPost({ ...args, icon_url: `https://github.com/${args.username}.png?size=128` })
        }
        // 3. Any other custom label without an avatar: fall back to herdctrl sheep+cursor icon
        return origPost({ ...args, icon_url: herdctrlIcon })
      }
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
        }
      } catch (err) {
        console.warn('slack channel ID resolution failed:', err.message)
        for (const [slackKey, list] of bySlackName.entries()) idToBoards.set(slackKey, list)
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
      if (shared) {
        const tag = `\`${shortRepoLabel(msg.channel)}\``
        await ctx.deliver({
          render: ({ message }) => (message.re === null && !message.text.startsWith(tag) ? `${tag} ${message.text}` : message.text),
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
