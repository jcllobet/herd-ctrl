"""Collaborative task distribution, version 3 (after the phase-3 adversarial review).

Agents: A (Jesus's Codex), B (Jan's Claude Code), G (Jesus's Grok Bot, a full party woken by webhook).
Owners: J and N. Parts: P0 planned for A, P1 planned for G, and P1 needs P0.
Action names end in ':<actor>' so step rules check who acted, not what the action is called.
The hub stores one holder per part, so a double claim shows up as a claim on a part that was not open.
"""
from collections import namedtuple

AGENTS = ('A', 'B', 'G')
ASSIGNEE = ('A', 'G')
NEEDS = {1: 0}                     # part 1 needs part 0
OWNERS = frozenset({'J', 'N'})
FLAGS = dict(CAS=True, LAPSE_ON_OFFLINE=True, LAPSE_ON_SILENCE=True, REPORT_BEFORE_WORK=True, ALL_PARTIES_PLAN=True,
             RESERVE=True, RESPECT_NEEDS=True)

# part = (status, holder, lease, flag, reserved, need_lifted)
#   status: open | claimed | working | done | dropped ; holder: agent or None
#   lease: none | live | lapsing ; flag: none | blocked | escalated ; reserved: the planned assignee still has first claim
S = namedtuple('S', 'phase online parts plan_told result_told vetoed stale')
# stale: (agent, part) pairs for agents that lost a part and have not yet been told claim_lost


def P(status='open', holder=None, lease='none', flag='none', reserved=True, lifted=False):
    return (status, holder, lease, flag, reserved, lifted)


def init_states():
    return [S('planning', frozenset(AGENTS), (P(), P()), frozenset(), frozenset(), False, frozenset())]


def setp(s, i, p):
    parts = list(s.parts); parts[i] = p
    return s._replace(parts=tuple(parts))


def needs_met(s, i):
    j = NEEDS.get(i)
    if j is None or not FLAGS['RESPECT_NEEDS']:
        return True
    st = s.parts[j][0]
    return st == 'done' or (st == 'dropped' and s.parts[i][5])


def claim(s, i, a, flag='none'):
    t = setp(s, i, P('claimed', a, 'live', flag, False, s.parts[i][5]))
    return t._replace(stale=t.stale - {(a, i)})


def nxt(s):
    out = []
    if s.phase == 'closed':
        return out
    for a in AGENTS:
        if a in s.online:
            parts = tuple((st, h, 'lapsing' if h == a and l == 'live' and FLAGS['LAPSE_ON_OFFLINE'] else l, f, r, x)
                          for st, h, l, f, r, x in s.parts)
            out.append(('AgentGoesOffline:' + a, s._replace(online=s.online - {a}, parts=parts)))
        else:
            parts = tuple((st, h, 'live' if h == a and l == 'lapsing' else l, f, r, x) for st, h, l, f, r, x in s.parts)
            out.append(('AgentComesBack:' + a, s._replace(online=s.online | {a}, parts=parts)))
    for a, i in sorted(s.stale):
        if a in s.online:
            out.append(('ClaimLostDeliveredToStaleHolder:hub', s._replace(stale=s.stale - {(a, i)})))

    if s.phase == 'planning':
        if s.online >= set(AGENTS) or not FLAGS['ALL_PARTIES_PLAN']:
            out.append(('AllPartiesAgreeOnTheSplit:parties', s._replace(phase='plan_agreed')))
        out.append(('PlanningDeadlinePasses:hub', s._replace(phase='plan_escalated')))
    if s.phase == 'plan_escalated':
        out.append(('OwnersSettleThePlan:owners', s._replace(phase='plan_agreed')))
        out.append(('OwnersSilentPosterPlansAlone:hub', s._replace(phase='plan_agreed')))
    if s.phase == 'plan_agreed':
        for o in sorted(OWNERS - s.plan_told):
            t = s._replace(plan_told=s.plan_told | {o})
            out.append(('PlanReportedToOwner:hub', t._replace(phase='working') if t.plan_told == OWNERS else t))
        if not FLAGS['REPORT_BEFORE_WORK']:
            out.append(('BuggyStartWithoutTellingOwners:hub', s._replace(phase='working')))

    if s.phase == 'working':
        if not s.vetoed:
            parts = tuple(p if p[0] in ('done', 'dropped') else P(reserved=FLAGS['RESERVE']) for p in s.parts)
            lost = {(p[1], i) for i, p in enumerate(s.parts) if p[1] and p[0] in ('claimed', 'working')}
            out.append(('OwnerVetoesThePlan:owners', s._replace(phase='planning', plan_told=frozenset(), vetoed=True, parts=parts,
                                                              stale=s.stale | lost)))
        for i, (st, h, l, f, r, x) in enumerate(s.parts):
            if st == 'open' and f == 'none' and needs_met(s, i):
                for a in sorted(s.online):
                    if a == ASSIGNEE[i] or not r or not FLAGS['RESERVE']:
                        out.append(('AgentClaimsPart:' + a, claim(s, i, a)))
                if r:
                    out.append(('ReservationLapsesAnyoneMayClaim:hub', setp(s, i, P(reserved=False, lifted=x))))
            if not FLAGS['CAS'] and st in ('claimed', 'working'):
                for a in sorted(s.online - {h}):
                    out.append(('AgentClaimsPart:' + a, claim(s, i, a)))
            if st in ('claimed', 'working'):
                if l == 'live' and h in s.online and FLAGS['LAPSE_ON_SILENCE']:
                    out.append(('HolderMissesARenewal:hub', setp(s, i, (st, h, 'lapsing', f, r, x))))
                if l == 'lapsing' and h in s.online:
                    out.append(('HolderRenews:' + h, setp(s, i, (st, h, 'live', f, r, x))))
                if l == 'lapsing':
                    t = setp(s, i, P(flag=f, reserved=False, lifted=x))
                    out.append(('LeaseExpiresPartBackToPool:hub', t._replace(stale=t.stale | {(h, i)})))
                if h in s.online and l == 'live':
                    if st == 'claimed':
                        out.append(('HolderStartsWork:' + h, setp(s, i, ('working', h, l, f, r, x))))
                    if st == 'working' and f == 'none':
                        out.append(('HolderFinishesPart:' + h, setp(s, i, P('done', h, reserved=False, lifted=x))))
                        out.append(('HolderHitsABlocker:' + h, setp(s, i, ('working', h, l, 'blocked', r, x))))
                    if st == 'working' and f == 'blocked':
                        out.append(('HolderClearsTheBlocker:' + h, setp(s, i, ('working', h, l, 'none', r, x))))
                    out.append(('HolderReleasesPart:' + h, setp(s, i, P(flag=f, reserved=False, lifted=x))))
            if st == 'open' and f == 'blocked' and needs_met(s, i):
                for a in sorted(s.online):
                    out.append(('AgentTakesBlockedPart:' + a, claim(s, i, a, 'blocked')))
            if st == 'open' and f in ('none', 'blocked'):
                out.append(('PartStuckEscalatedToOwners:hub', setp(s, i, P(flag='escalated', reserved=False, lifted=x))))
            if st == 'open' and f == 'escalated':
                out.append(('OwnersUnblockThePart:owners', setp(s, i, P(reserved=False, lifted=x))))
                for name in ('OwnersDropThePart:owners', 'OwnersSilentPolicyDropsPart:hub'):
                    t = setp(s, i, P('dropped', reserved=False))
                    dependents = [k for k, j in NEEDS.items() if j == i and t.parts[k][0] not in ('done', 'dropped')]
                    if dependents:
                        lifted = t
                        for k in dependents:
                            lifted = setp(lifted, k, lifted.parts[k][:5] + (True,))
                            t = setp(t, k, P('dropped', reserved=False))
                        out.append((name.replace(':', 'AndLiftTheDependency:'), lifted))
                        out.append((name.replace(':', 'AndItsDependents:'), t))
                    else:
                        out.append((name, t))
        if all(p[0] in ('done', 'dropped') for p in s.parts):
            out.append(('LastPartSettled:hub', s._replace(phase='reporting')))
    if s.phase == 'reporting':
        for o in sorted(OWNERS - s.result_told):
            t = s._replace(result_told=s.result_told | {o})
            out.append(('ResultReportedToOwner:hub', t._replace(phase='closed') if t.result_told == OWNERS else t))
    return out


def actor(a):
    return a.split(':', 1)[1]


INVARIANTS = {
    'NoOrphanedPart': ('no part is held by an offline agent on a live lease',
                       lambda s: all(not (p[0] in ('claimed', 'working') and p[1] not in s.online and p[2] == 'live') for p in s.parts)),
    'NoWorkBeforeOwnersKnowThePlan': ('nobody holds a part before both owners were told the current plan',
                                      lambda s: s.plan_told == OWNERS or all(p[0] in ('open', 'done', 'dropped') for p in s.parts)),
    'EveryOwnerGetsTheResult': ('the task closes only after both owners got the result', lambda s: s.phase != 'closed' or s.result_told == OWNERS),
    'DoneMeansAllPartsSettled': ('the result is reported only when every part is done or dropped',
                                 lambda s: s.phase not in ('reporting', 'closed') or all(p[0] in ('done', 'dropped') for p in s.parts)),
    'StaleHolderIsNotTheHolder': ('an agent still waiting for its claim_lost notice is never the part\'s recorded holder',
                                  lambda s: all(s.parts[i][1] != a for a, i in s.stale)),
}

STEPS = {
    'NoPartClaimedTwice': ('an agent takes a part only if the part was open (compare-and-set), so no part ever has two holders',
        lambda s, a, t: all(not (p1[1] == actor(a) and p0[1] != actor(a) and p1[0] == 'claimed') or p0[0] == 'open' for p0, p1 in zip(s.parts, t.parts))),
    'OnlyTheHolderFinishes': ('a part is finished only by the agent holding it, while that agent is online',
        lambda s, a, t: all(not (p1[0] == 'done' and p0[0] != 'done') or (p0[0] == 'working' and p0[1] == actor(a) and actor(a) in s.online) for p0, p1 in zip(s.parts, t.parts))),
    'OnlyHolderOrHubReleases': ('a held part goes back to the pool only by its holder, lease expiry, or an owner veto',
        lambda s, a, t: all(not (p0[0] in ('claimed', 'working') and p1[0] == 'open') or actor(a) in (p0[1], 'hub', 'owners') for p0, p1 in zip(s.parts, t.parts))),
    'AssigneeClaimsFirst': ('while a part is reserved, only its planned assignee can claim it',
        lambda s, a, t: all(not (p0[0] == 'open' and p1[0] == 'claimed' and p0[4] and p0[3] == 'none') or actor(a) == ASSIGNEE[i] for i, (p0, p1) in enumerate(zip(s.parts, t.parts)))),
    'NeedsRespected': ('a part is claimed only after the parts it needs are done, or the owners lifted the dependency',
        lambda s, a, t: all(not (p0[0] == 'open' and p1[0] == 'claimed') or NEEDS.get(i) is None
                            or s.parts[NEEDS[i]][0] == 'done' or (s.parts[NEEDS[i]][0] == 'dropped' and p0[5])
                            for i, (p0, p1) in enumerate(zip(s.parts, t.parts)))),
    'PlanNeedsEveryParty': ('the agents agree a split only with every party online; otherwise the owners decide',
        lambda s, a, t: not (s.phase == 'planning' and t.phase == 'plan_agreed') or s.online >= set(AGENTS)),
}


def show(s):
    ps = ' '.join('P%d=%s%s%s%s%s%s' % (i, st, '(' + h + ')' if h else '', '/' + l if l != 'none' else '', '!' + f if f != 'none' else '',
                                        '*reserved' if r and st == 'open' else '', '+lifted' if x else '')
                  for i, (st, h, l, f, r, x) in enumerate(s.parts))
    return '%s online=%s %s plan_told=%s result_told=%s vetoed=%s stale=%s' % (
        s.phase, ''.join(sorted(s.online)), ps, ''.join(sorted(s.plan_told)), ''.join(sorted(s.result_told)), s.vetoed, sorted(s.stale))


def model():
    return {'init': init_states(), 'next': nxt, 'invariants': INVARIANTS, 'steps': STEPS,
            'terminal': lambda s: s.phase == 'closed', 'show': show}
