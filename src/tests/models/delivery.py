"""Participant lifecycle and the delivery of one message to one recipient.

kind 'local': a coding harness behind the per-machine daemon (hooks, tool boundaries, idle waiter).
kind 'hosted': a hosted agent with no hooks (Grok Bot, cloud agent): woken by a webhook, replies over HTTP or MCP.
"""
from collections import namedtuple

TTL = 3   # ticks before an undelivered message expires
S = namedtuple('S', 'kind life daemon msg age attempts sender_told injected_twice blocked nudged')
# life: offline | idle | thinking | in_tool | sleeping
# msg:  sent | delivered | read | acked | expired
# daemon: up | down | n/a


def init_states():
    return [S('local', 'idle', 'up', 'sent', 0, 0, False, False, False, False),
            S('local', 'in_tool', 'up', 'sent', 0, 0, False, False, False, False),
            S('local', 'offline', 'up', 'sent', 0, 0, False, False, False, False),
            S('hosted', 'sleeping', 'n/a', 'sent', 0, 0, False, False, False, False),
            S('hosted', 'offline', 'n/a', 'sent', 0, 0, False, False, False, False)]


def nxt(s):
    out = []
    done = s.msg in ('acked', 'expired', 'unanswered')
    if s.kind == 'local':
        life = {'idle': [('OwnerSendsPrompt', 'thinking'), ('SessionEnds', 'offline')],
                'thinking': [('ToolStarts', 'in_tool'), ('TurnEnds', 'idle')],
                'in_tool': [('ToolFinishes', 'thinking')],
                'offline': [('SessionStarts', 'idle')]}[s.life]
        if s.daemon == 'up':
            out.append(('DaemonCrashes', s._replace(daemon='down')))
        else:
            out.append(('SupervisorRestartsDaemon', s._replace(daemon='up')))
    else:
        life = {'sleeping': [('AgentGoesOffline', 'offline')], 'offline': [('AgentComesOnline', 'sleeping')],
                'thinking': [('AgentFinishesRun', 'sleeping')]}[s.life]
    if not done or s.life != 'offline':
        for a, l in life:
            out.append((a, s._replace(life=l)))

    if s.msg == 'sent':
        if s.kind == 'local' and s.daemon == 'up':
            if s.life == 'thinking':
                out.append(('InjectedAtToolBoundary', s._replace(msg='delivered', attempts=s.attempts + 1)))
                if s.attempts == 0:
                    out.append(('HookTimesOutAnswerLost', s._replace(attempts=s.attempts + 1)))
            if s.life == 'idle':
                out.append(('IdleWaiterWakesSession', s._replace(msg='delivered', life='thinking', attempts=s.attempts + 1)))
        if s.kind == 'hosted' and s.life == 'sleeping':
            out.append(('WebhookWakesAgent', s._replace(msg='delivered', life='thinking', attempts=s.attempts + 1)))
            if s.attempts == 0:
                out.append(('WebhookFailsRetryLater', s._replace(attempts=s.attempts + 1)))
        if s.age < TTL:
            out.append(('TimePasses', s._replace(age=s.age + 1)))
        else:
            out.append(('TtlExpiresSenderTold', s._replace(msg='expired', sender_told=True)))
    if s.msg == 'delivered':
        if s.kind == 'local' and s.daemon == 'up' and s.life == 'thinking':
            out.append(('ResentBeforeSeenSameId', s._replace(injected_twice=True)))
        if s.life == 'thinking':
            out.append(('ModelReadsIt', s._replace(msg='read')))
    if s.msg == 'read' and s.life == 'thinking':
        out.append(('RecipientReplies', s._replace(msg='acked')))
    if s.msg in ('delivered', 'read') and s.life in ('idle', 'sleeping'):
        if not s.nudged:
            out.append(('ReplyDeadlineNudgeWakesAgain', s._replace(life='thinking', nudged=True)))
        else:
            out.append(('ReplyDeadlinePassesSenderTold', s._replace(msg='unanswered', sender_told=True)))
    return out


INVARIANTS = {
    'NeverLostSilently': ('a message ends acked, or expired or unanswered with the sender told; it is never dropped',
                          lambda s: s.msg not in ('expired', 'unanswered') or s.sender_told),
}
STEPS = {
    'NoDeliveryWhileOffline': ('no step delivers a message to a participant that is offline, or through a crashed daemon',
        lambda s, a, t: not (s.msg == 'sent' and t.msg == 'delivered' and (s.life == 'offline' or s.daemon == 'down'))),
}
PROGRESS = {
    'AgentKeepsWorkingWhenDaemonDown': ('with the daemon down, a busy local agent can still finish its tool and turn',
        lambda s, succ: not (s.kind == 'local' and s.daemon == 'down' and s.life in ('in_tool', 'thinking'))
        or any(a in ('ToolFinishes', 'ToolStarts', 'TurnEnds') for a, _ in succ)),
}


def terminal(s):
    return s.msg in ('acked', 'expired', 'unanswered') and s.life in ('idle', 'sleeping', 'offline') and s.daemon in ('up', 'n/a')


def show(s):
    return '%s life=%s daemon=%s msg=%s age=%d attempts=%d told=%s dup=%s nudged=%s' % (
        s.kind, s.life, s.daemon, s.msg, s.age, s.attempts, s.sender_told, s.injected_twice, s.nudged)


def model():
    return {'init': init_states(), 'next': nxt, 'invariants': INVARIANTS, 'progress': PROGRESS, 'steps': STEPS,
            'terminal': terminal, 'show': show}
