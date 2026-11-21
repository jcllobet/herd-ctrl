"""Conversation and negotiation model with pluggable resolution modes.

Two agents A and B (A claimed first, so A controls in first-come mode).
G is a hosted assistant (for example a Grok Bot) that may join as an observer or a party.
"""
from collections import namedtuple

R = 2        # debate rounds
B = 2        # counted messages (proposals or suggestions) each party may send; a per-party quota, so nobody's turn can be spent by others
S = namedtuple('S', 'phase mode parties present ctx prop acc msgs rnd argued sugg scores decided_by decider mode_changes vetoes outcome enforced grok standing spoke')
BASE = 'AB'   # parties present from the start; A claimed first

PRE = ('open', 'context', 'proposing')
TERMINAL = ('closed', 'timed_out')


def init_states(modes):
    b = frozenset(BASE)
    return [S('open', m, b, b, frozenset(), None, frozenset(), frozenset(), 0, frozenset(), None,
              None, None, None, 0, 0, None, False, 'out', b, frozenset()) for m in modes]


def used(s, p):
    return dict(s.msgs).get(p, 0)


def spend(s, p):
    d = dict(s.msgs); d[p] = d.get(p, 0) + 1
    return frozenset(d.items())


def reset_round(s, **kw):
    return s._replace(prop=None, acc=frozenset(), msgs=frozenset(), rnd=0, argued=frozenset(), sugg=None, standing=s.parties, **kw)


def agree(s, by, who):
    return s._replace(phase='agreed', decided_by=by, decider=who)


def nxt(s):
    out = []
    if s.phase in TERMINAL:
        return out
    here = s.parties & s.present
    ctrl = 'A'

    for p in sorted(s.parties):
        if p in s.present:
            out.append(('PeerGoesOffline:' + p, s._replace(present=s.present - {p})))
        else:
            out.append(('PeerComesBack:' + p, s._replace(present=s.present | {p})))

    if s.phase in ('open', 'context'):
        for p in sorted(here - s.ctx):
            ctx = s.ctx | {p}
            phase = 'proposing' if ctx == s.parties else 'context'
            scores = 'pending' if phase == 'proposing' and s.mode == 'pareto' and s.scores is None else s.scores
            out.append(('ShareContext:' + p, s._replace(ctx=ctx, phase=phase, scores=scores)))

    if s.grok == 'out' and s.phase in PRE:
        out.append(('GrokJoinsAsObserver:owners', s._replace(grok='observer')))
        parties = s.parties | {'G'}
        joined = s._replace(grok='party', parties=parties, present=s.present | {'G'}, phase='context' if s.phase == 'proposing' else s.phase)
        if s.phase != 'proposing':
            out.append(('GrokJoinsAsParty:owners', joined._replace(standing=s.standing | {'G'})))
        elif s.present >= s.parties:
            out.append(('AllPartiesAgreeToAddGrokAsParty:parties', reset_round(joined)))

    if s.phase == 'proposing':
        if s.mode == 'peers':
            for p in sorted(here):
                if used(s, p) < B and s.prop != p:
                    out.append(('Propose:' + p, s._replace(prop=p, acc=frozenset({p}), msgs=spend(s, p), spoke=s.spoke | {p})))
                if s.prop is not None and p not in s.acc:
                    acc = s.acc | {p}
                    t = s._replace(acc=acc)
                    out.append(('Accept:' + p, agree(t, 'agents', 'all') if acc == s.parties else t))
                out.append(('PartyEscalates:' + p, s._replace(phase='escalated')))
        elif s.mode == 'debate':
            for p in sorted(here & s.standing):
                if p not in s.argued and s.rnd < R:
                    argued = s.argued | {p}
                    t = s._replace(argued=frozenset(), rnd=s.rnd + 1) if argued >= s.standing else s._replace(argued=argued)
                    out.append(('ArguePosition:' + p, t._replace(spoke=s.spoke | {p})))
                if not (s.standing - {p}) <= s.spoke:
                    continue
                standing = s.standing - {p}
                t = s._replace(standing=standing, argued=s.argued - {p})
                if len(standing) == 1:
                    t = agree(t, 'agents', next(iter(standing)))
                elif t.argued >= standing and standing:
                    t = t._replace(argued=frozenset(), rnd=s.rnd + 1)
                out.append(('Concede:' + p, t))
            if s.rnd == R:
                out.append(('RoundsExhausted:hub', s._replace(phase='escalated')))
        elif s.mode == 'fcfs':
            for p in sorted(here - {ctrl}):
                if s.sugg != 'pending' and used(s, p) < B:
                    out.append(('Suggest:' + p, s._replace(sugg='pending', msgs=spend(s, p), spoke=s.spoke | {p})))
            if ctrl in s.present:
                if s.sugg == 'pending':
                    out.append(('ControllerRejectsSuggestion:' + ctrl, s._replace(sugg='rejected')))
                    out.append(('ControllerAdoptsSuggestion:' + ctrl, s._replace(sugg='adopted')))
                else:
                    out.append(('ControllerDecides:' + ctrl, agree(s, 'controller', ctrl)))
        elif s.mode == 'pareto':
            if s.scores == 'pending':
                out.append(('ScoresNameALeader:scorer', s._replace(mode='fcfs', scores='A')))
                out.append(('ScoresTie:scorer', s._replace(mode='peers', scores='tie')))
                out.append(('ScoresUnavailable:hub', s._replace(mode='peers', scores='none')))

        if s.mode_changes == 0 and s.present >= s.parties:
            for m in ('peers', 'debate', 'fcfs'):
                if m != s.mode and s.mode != 'pareto':
                    out.append(('AllPartiesAgreeToChangeMode:parties', reset_round(s, mode=m, mode_changes=1)))

    if s.phase in PRE:
        if s.present >= s.parties:
            if s.mode == 'fcfs' and s.phase == 'proposing' and s.sugg != 'pending':
                out.append(('DeadlinePasses:hub', agree(s, 'controller', ctrl)))
            else:
                out.append(('DeadlinePasses:hub', s._replace(phase='escalated')))
        else:
            out.append(('DeadlinePasses:hub', s._replace(phase='timed_out', outcome='timed_out')))
        out.append(('OwnersDecide:owners', agree(s, 'owner', 'owners')))

    if s.phase == 'escalated':
        out.append(('OwnersDecide:owners', agree(s, 'owner', 'owners')))
        out.append(('OwnersSilentRuleDecides:hub', agree(s, 'rule', 'rule')))

    if s.phase == 'agreed':
        out.append(('OwnerVetoes:owners', s._replace(phase='vetoed')))
        out.append(('RecordWrittenReportsSent:hub', s._replace(phase='closed', outcome='agreed', enforced=True)))

    if s.phase == 'vetoed':
        if s.vetoes == 0:
            out.append(('OwnerReopens:owners', reset_round(s, phase='proposing' if s.ctx >= s.parties else 'context', vetoes=1,
                                                    decided_by=None, decider=None)))
        out.append(('CloseAsVetoed:hub', s._replace(phase='closed', outcome='vetoed')))
    return out


INVARIANTS = {
    'PeersNeedEveryone': ('in peers mode an agent agreement means every party accepted the same proposal',
                          lambda s: not (s.decided_by == 'agents' and s.mode == 'peers') or s.acc == s.parties),
    'FirstComeLastWord': ('in first-come mode only the first claimant decides, never the other side',
                          lambda s: not (s.mode == 'fcfs' and s.decided_by in ('agents', 'controller')) or s.decider == 'A'),
    'SuggestionAnswered': ('the controller never decides while a suggestion is unanswered',
                           lambda s: not (s.decided_by == 'controller' and s.phase == 'agreed') or s.sugg != 'pending'),
    'DebateBounded': ('a debate never runs past its round limit', lambda s: s.rnd <= R),
    'VetoedNeverEnforced': ('a vetoed decision is never enforced', lambda s: not (s.outcome == 'vetoed' and s.enforced)),
    'EveryoneHeardFirst': ('agents decide only after every party, Grok included, shared its context',
                           lambda s: s.decided_by not in ('agents', 'controller') or s.ctx >= s.parties),
    'ObserverNeverDecides': ('an observer never decides', lambda s: not (s.grok == 'observer' and s.decider == 'G')),
    'NewcomerGetsATurn': ('a Grok Bot that joins as a party is never left with no turn to speak in the current mode',
                          lambda s: not (s.grok == 'party' and s.phase == 'proposing' and 'G' not in s.spoke and 'G' in s.standing and
                                         ((s.mode == 'debate' and s.rnd >= R) or (s.mode in ('peers', 'fcfs') and used(s, 'G') >= B)))),
    'DebateWinnerStatedAPosition': ('a debate is won only by a party that stated its position at least once',
                                    lambda s: not (s.mode == 'debate' and s.decided_by == 'agents') or s.decider in s.spoke),
    'DebateWinnerStillStanding': ('a debate is won only by the last position nobody conceded, and every other party conceded',
                                  lambda s: not (s.mode == 'debate' and s.decided_by == 'agents') or (s.standing == frozenset({s.decider}))),
}


PARTY_ACTS = ('ShareContext', 'Propose', 'Accept', 'PartyEscalates', 'ArguePosition', 'Concede', 'Suggest')


def act_parts(a):
    name, _, who = a.partition(':')
    return name, who


STEPS = {
    'OnlyPresentPartiesAct': ('every party action comes from a party that is present, acting for itself',
        lambda s, a, t: act_parts(a)[0] not in PARTY_ACTS or (act_parts(a)[1] in s.parties and act_parts(a)[1] in s.present)),
    'OnlyStandingPartiesDebate': ('in a debate, only parties still standing argue or concede, and each argues once per round',
        lambda s, a, t: act_parts(a)[0] not in ('ArguePosition', 'Concede') or (act_parts(a)[1] in s.standing and (act_parts(a)[0] == 'Concede' or act_parts(a)[1] not in s.argued))),
    'JoinMidDecisionNeedsConsent': ('a party joins a decision already being resolved only if every party agrees',
        lambda s, a, t: not (s.phase == 'proposing' and t.parties > s.parties) or (act_parts(a)[1] == 'parties' and s.present >= s.parties)),
}


def show(s):
    return '%s mode=%s parties=%s present=%s ctx=%s prop=%s acc=%s msgs=%s rnd=%d sugg=%s by=%s/%s grok=%s' % (
        s.phase, s.mode, ''.join(sorted(s.parties)), ''.join(sorted(s.present)), ''.join(sorted(s.ctx)), s.prop,
        ''.join(sorted(s.acc)), ','.join('%s%d' % kv for kv in sorted(s.msgs)), s.rnd, s.sugg, s.decided_by, s.decider, s.grok)


def model(modes):
    return {'init': init_states(modes), 'next': nxt, 'invariants': INVARIANTS, 'steps': STEPS,
            'terminal': lambda s: s.phase in TERMINAL, 'show': show}
