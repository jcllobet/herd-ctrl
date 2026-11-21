"""A party (the Grok Bot G) joins a task already under way. Version 2, after the phase-3 adversarial review.
A holds P1 on a lease. The owner added G to take new work, so the task cannot close until that request is settled:
either an amendment opens the new part P2 (reserved for G) and it is finished, or the amendment fails and both owners are told.
Owner reports are tied to one amendment attempt, so a report about a timed-out attempt never counts for the next one.
Action names end in ':<actor>'.
"""
from collections import namedtuple

OWNERS = frozenset({'J', 'N'})
FLAGS = dict(RESET_TOLD=True, RESERVE=True, P1_LEASE=True)
S = namedtuple('S', 'parties online p1 p1_lease p2 p2_reserved amend amend_acc told result_told request phase')
# p1, p2: (status, holder); amend: attempt number (0 = none yet); told: owners told about the current attempt
# request: 'none' | 'pending' (owner asked for G's work) | 'settled'


def init_states():
    return [S(frozenset('AB'), frozenset('AB'), ('working', 'A'), 'live', ('unplanned', None), True, 0, frozenset(), frozenset(),
              frozenset(), 'none', 'working')]


def told_now(s):
    return {o for o, k in s.told if k == s.amend}


def opened_ok(s):
    return (told_now(s) if FLAGS['RESET_TOLD'] else {o for o, k in s.told}) == OWNERS


def nxt(s):
    out = []
    if s.phase == 'closed':
        return out
    if 'G' not in s.parties:
        t = s._replace(parties=s.parties | {'G'}, online=s.online | {'G'}, request='pending')
        if s.phase == 'reporting':
            t = t._replace(phase='working', result_told=frozenset())
        out.append(('OwnerAddsGrokBotForNewWork:owners', t))
    for a in sorted(s.parties):
        if a in s.online:
            t = s._replace(online=s.online - {a})
            if s.p1[1] == a and s.p1_lease == 'live' and FLAGS['P1_LEASE']:
                t = t._replace(p1_lease='lapsing')
            out.append(('PartyGoesOffline:' + a, t))
        else:
            t = s._replace(online=s.online | {a})
            if s.p1[1] == a and s.p1_lease == 'lapsing':
                t = t._replace(p1_lease='live')
            out.append(('PartyComesBack:' + a, t))
    st1, h1 = s.p1
    if st1 == 'working' and h1 in s.online and s.p1_lease == 'live':
        out.append(('HolderFinishesExistingPart:' + h1, s._replace(p1=('done', h1), p1_lease='none')))
    if st1 == 'working' and s.p1_lease == 'lapsing':
        out.append(('LeaseExpiresExistingPartBackToPool:hub', s._replace(p1=('open', None), p1_lease='none')))
    if st1 == 'open':
        for a in sorted(s.online):
            out.append(('AgentClaimsExistingPart:' + a, s._replace(p1=('working', a), p1_lease='live')))

    st, h = s.p2
    if st == 'unplanned' and s.request == 'pending':
        for a in sorted((s.parties & s.online) - {'G'}):
            out.append(('PartyProposesNewPartForGrok:' + a, s._replace(p2=('proposed', None), amend=s.amend + 1 if s.amend < 2 else 2,
                                                                     amend_acc=frozenset({a}))))
    if st == 'proposed':
        for a in sorted((s.parties & s.online) - s.amend_acc):
            out.append(('PartyAcceptsAmendment:' + a, s._replace(amend_acc=s.amend_acc | {a})))
        if s.amend_acc >= s.parties:
            for o in sorted(OWNERS - told_now(s)):
                t = s._replace(told=s.told | {(o, s.amend)})
                out.append(('AmendmentReportedToOwner:hub', t._replace(p2=('open', None)) if opened_ok(t) else t))
        out.append(('AmendmentTimesOut:hub', s._replace(p2=('failed', None), amend_acc=frozenset())))
    if st == 'failed':
        if s.amend < 2:
            out.append(('PartyTriesTheAmendmentAgain:hub', s._replace(p2=('unplanned', None))))
        out.append(('OwnersToldTheAmendmentFailed:hub', s._replace(request='settled', p2=('abandoned', None))))
    if st == 'open':
        for a in sorted(s.online):
            if a == 'G' or not s.p2_reserved or not FLAGS['RESERVE']:
                out.append(('AgentClaimsNewPart:' + a, s._replace(p2=('claimed', a))))
        if s.p2_reserved:
            out.append(('ReservationLapses:hub', s._replace(p2_reserved=False)))
    if st == 'claimed' and h in s.online:
        out.append(('HolderFinishesNewPart:' + h, s._replace(p2=('done', h), request='settled')))
    if st == 'claimed' and h not in s.online:
        out.append(('LeaseExpiresNewPartBackToPool:hub', s._replace(p2=('open', None))))
    if s.p1[0] == 'done' and s.request in ('none', 'settled') and s.phase == 'working':
        out.append(('AllWorkSettled:hub', s._replace(phase='reporting')))
    if s.phase == 'reporting':
        for o in sorted(OWNERS - s.result_told):
            t = s._replace(result_told=s.result_told | {o})
            out.append(('ResultReportedToOwner:hub', t._replace(phase='closed') if t.result_told == OWNERS else t))
    return out


def actor(a):
    return a.split(':', 1)[1]


INVARIANTS = {
    'NewPartNeedsEveryParty': ('the new part opens only after every party, the Grok Bot included, accepted the amendment',
                               lambda s: s.p2[0] in ('unplanned', 'proposed', 'failed', 'abandoned') or s.amend_acc >= s.parties),
    'OwnersToldThisAmendment': ('nobody claims the new part before both owners were told about this amendment attempt',
                                lambda s: s.p2[0] not in ('claimed', 'done') or told_now(s) == OWNERS),
    'RequestNeverDropped': ('the task closes only after the owner\'s request for the Grok Bot\'s work is done, or its failure reported',
                            lambda s: s.phase != 'closed' or s.request in ('none', 'settled')),
    'EveryOwnerGetsTheResult': ('the task closes only after both owners got the result', lambda s: s.phase != 'closed' or s.result_told == OWNERS),
}
STEPS = {
    'ExistingWorkUndisturbed': ('the existing part changes hands only when its holder finishes it or its lease expires',
        lambda s, a, t: s.p1[1] == t.p1[1] or s.p1[1] is None or a.startswith('LeaseExpiresExistingPartBackToPool')),
    'NewPartGoesToGrokFirst': ('while the new part is reserved, only the Grok Bot can claim it',
        lambda s, a, t: not (s.p2[0] == 'open' and t.p2[0] == 'claimed' and s.p2_reserved) or actor(a) == 'G'),
    'OnlyPresentPartiesAccept': ('an amendment accept comes only from a party that is online, acting for itself',
        lambda s, a, t: t.amend_acc <= s.amend_acc or (t.amend_acc - s.amend_acc == {actor(a)} and actor(a) in s.online and actor(a) in s.parties)),
}


def show(s):
    return 'phase=%s parties=%s online=%s P1=%s/%s P2=%s%s amend#%d acc=%s told=%s request=%s result_told=%s' % (
        s.phase, ''.join(sorted(s.parties)), ''.join(sorted(s.online)), s.p1, s.p1_lease, s.p2, '*reserved' if s.p2_reserved else '',
        s.amend, ''.join(sorted(s.amend_acc)), ','.join('%s%d' % x for x in sorted(s.told)), s.request, ''.join(sorted(s.result_told)))


def model():
    return {'init': init_states(), 'next': nxt, 'invariants': INVARIANTS, 'steps': STEPS,
            'terminal': lambda s: s.phase == 'closed', 'show': show}
