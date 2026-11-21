"""Coding-conflict application on top of the conversation core.

X changed refund()'s signature first. Y is the second mover. H is the hold cap in ticks (stands for 60 minutes).
"""
from collections import namedtuple

H = 3
S = namedtuple('S', 'phase trigger age dx dy plan step vetoes y_gone rule_version')
# phase: working | detected | negotiating | escalated | decided | enforced | resolved | expired | stale | discussed
FIRST, SECOND = 'X', 'Y'


def would_deny(s, agent):
    """Pre-edit hook verdict for a signature change to the contested symbol."""
    daemon = s.dx if agent == 'X' else s.dy
    if daemon == 'down':
        return False
    if s.rule_version == 'draft1':
        if s.phase in ('negotiating', 'decided') and s.trigger == 'auto':
            return True
        return False
    if s.trigger != 'auto' or s.age >= H:
        return False
    if s.phase in ('detected', 'negotiating', 'escalated'):
        return agent != FIRST
    if s.phase in ('decided', 'enforced'):
        return agent != s.plan[s.step] if s.step < 2 else False
    return False


def init_states(rule='final'):
    return [S('working', None, 0, 'up', 'up', None, 0, 0, False, rule)]


def nxt(s):
    out = []
    if s.phase in ('resolved', 'expired', 'stale', 'discussed'):
        return out
    for who, f in (('X', 'dx'), ('Y', 'dy')):
        d = getattr(s, f)
        out.append(('DaemonCrashes' if d == 'up' else 'SupervisorRestartsDaemon', s._replace(**{f: 'down' if d == 'up' else 'up'})))
    if s.phase == 'working':
        out.append(('SecondMoverTriesSameSignatureEditDeniedAndConflictOpens', s._replace(phase='detected', trigger='auto')))
        out.append(('OwnerSaysGoDiscussWithJansAgent', s._replace(phase='negotiating', trigger='owner')))
        return out
    open_phases = ('detected', 'negotiating', 'escalated', 'decided', 'enforced')
    if s.phase in open_phases and s.trigger == 'auto' and s.age < H:
        out.append(('TimePasses', s._replace(age=s.age + 1)))
    if s.phase in open_phases and s.trigger == 'auto' and s.age >= H:
        out.append(('HoldCapReachedBothOwnersNotified', s._replace(phase='stale')))
    if s.phase == 'detected':
        out.append(('BothAgentsNotifiedNegotiatorsStart', s._replace(phase='negotiating')))
    if s.phase in ('negotiating', 'escalated') and not s.y_gone:
        out.append(('PeerSessionEnds', s._replace(y_gone=True)))
    if s.phase in ('negotiating', 'escalated') and s.y_gone:
        out.append(('ConflictExpiresPeerGone', s._replace(phase='expired')))
    if s.phase == 'negotiating' and not s.y_gone:
        for plan in (('X', 'Y'), ('Y', 'X')):
            out.append(('NegotiatorsAgreeInMode', s._replace(phase='decided', plan=plan, step=0)))
        out.append(('ModeEndsWithoutAgreement', s._replace(phase='escalated')))
    if s.phase == 'escalated':
        out.append(('OwnersDecide', s._replace(phase='decided', plan=('Y', 'X'), step=0)))
        out.append(('OwnersSilentRuleFirstMover', s._replace(phase='decided', plan=('X', 'Y'), step=0)))
    if s.phase == 'decided':
        if s.vetoes == 0:
            out.append(('OwnerVetoesBackToNegotiation', s._replace(phase='negotiating', plan=None, vetoes=1)))
        if s.trigger == 'owner':
            out.append(('ReportsSentNothingToEnforce', s._replace(phase='discussed')))
        else:
            out.append(('ReportsSentPlanEnforced', s._replace(phase='enforced')))
    if s.phase == 'enforced':
        out.append(('StepAgentCommitsStepDone', s._replace(step=s.step + 1, phase='resolved' if s.step == 1 else 'enforced')))
    return out


INVARIANTS = {
    'FirstMoverNeverDenied': ('before a decision, the agent that changed the signature first is never blocked',
                              lambda s: not (s.phase in ('detected', 'negotiating', 'escalated') and would_deny(s, FIRST))),
    'NeverBothBlocked': ('the two agents are never both blocked at once', lambda s: not (would_deny(s, 'X') and would_deny(s, 'Y'))),
    'HoldHasACap': ('no one is blocked once the hold cap is reached', lambda s: s.age < H or not (would_deny(s, 'X') or would_deny(s, 'Y'))),
    'DaemonDownNeverBlocks': ('an agent whose daemon is down is never blocked',
                              lambda s: not ((s.dx == 'down' and would_deny(s, 'X')) or (s.dy == 'down' and would_deny(s, 'Y')))),
    'SecondMoverHeldUntilDecision': ('while negotiating or escalated, the second mover stays held (daemon up, under the cap)',
                              lambda s: not (s.trigger == 'auto' and s.phase in ('negotiating', 'escalated') and s.dy == 'up' and s.age < H) or would_deny(s, SECOND)),
    'PlanOrderEnforced': ('while a plan runs, only the agent whose step it is may change the signature',
                          lambda s: not (s.phase == 'enforced' and s.age < H and s.dx == 'up' and s.dy == 'up') or
                          (not would_deny(s, s.plan[s.step]) and would_deny(s, s.plan[1 - s.step]))),
    'OwnerTalkNeverBlocks': ('a discussion the owner asked for never blocks anyone', lambda s: s.trigger != 'owner' or not (would_deny(s, 'X') or would_deny(s, 'Y'))),
}


def show(s):
    return '%s trigger=%s age=%d daemons=%s/%s plan=%s step=%d vetoes=%d y_gone=%s deny(X)=%s deny(Y)=%s' % (
        s.phase, s.trigger, s.age, s.dx, s.dy, s.plan, s.step, s.vetoes, s.y_gone, would_deny(s, 'X'), would_deny(s, 'Y'))


def model(rule='final'):
    return {'init': init_states(rule), 'next': nxt, 'invariants': INVARIANTS,
            'terminal': lambda s: s.phase in ('resolved', 'expired', 'stale', 'discussed'), 'show': show}
