"""An orchestrator O (for example a Codex session that spawns workers) with short-lived sub-agents W1 and W2,
negotiating in peers mode with X, another owner's agent. Version 2, after the phase-3 adversarial review.

- O is the only addressable party, and every message to the tree reaches O. A delegate gets a copy to act on.
- O may delegate the thread to one live sub-agent. The delegate's accept is the tree's single vote.
- Revoking the delegation, or the delegate exiting, retracts an accept it made that has not been decided yet.
- The tree's side accepts only after whoever accepts has read the message. O can withdraw its side's accept.
Action names end in ':<actor>'.
"""
from collections import namedtuple

WORKERS = ('W1', 'W2')
FLAGS = dict(RETRACT=True, READ_FIRST=True)
S = namedtuple('S', 'alive delegate delivered read_by acc_by x_acc touches phase')


def init_states():
    return [S(frozenset(), None, False, frozenset(), None, False, frozenset(), 'negotiating')]


def drop_worker_vote(s, w):
    return s._replace(acc_by=None) if s.acc_by == w and FLAGS['RETRACT'] else s


def nxt(s):
    out = []
    if s.phase == 'decided':
        return out
    for w in WORKERS:
        if w not in s.alive:
            out.append(('OrchestratorSpawnsWorker:O', s._replace(alive=s.alive | {w})))
        else:
            t = drop_worker_vote(s._replace(alive=s.alive - {w}, delegate=None if s.delegate == w else s.delegate), w)
            out.append(('WorkerFinishesAndExits:' + w, t))
            out.append(('WorkerEditsCode:' + w, s._replace(touches=s.touches | {'O'})))
            if s.delegate is None:
                out.append(('OrchestratorDelegatesThread:O', s._replace(delegate=w)))
    if s.delegate is not None:
        out.append(('OrchestratorRevokesDelegation:O', drop_worker_vote(s._replace(delegate=None), s.delegate)))
    if not s.delivered:
        out.append(('MessageDeliveredToTheTree:hub', s._replace(delivered=True)))
    else:
        if 'O' not in s.read_by:
            out.append(('OrchestratorReadsIt:O', s._replace(read_by=s.read_by | {'O'})))
        if s.delegate and s.delegate not in s.read_by:
            out.append(('DelegateReadsItsCopy:' + s.delegate, s._replace(read_by=s.read_by | {s.delegate})))
    if s.acc_by is None:
        if 'O' in s.read_by or not FLAGS['READ_FIRST']:
            out.append(('OrchestratorAccepts:O', s._replace(acc_by='O')))
        if s.delegate and (s.delegate in s.read_by or not FLAGS['READ_FIRST']):
            out.append(('DelegateAcceptsForTheTree:' + s.delegate, s._replace(acc_by=s.delegate)))
    else:
        out.append(('OrchestratorWithdrawsItsSidesAccept:O', s._replace(acc_by=None)))
    if not s.x_acc:
        out.append(('PeerXAccepts:X', s._replace(x_acc=True)))
    if s.acc_by is not None and s.x_acc:
        out.append(('DecisionMade:hub', s._replace(phase='decided')))
    return out


def actor(a):
    return a.split(':', 1)[1]


INVARIANTS = {
    'EditsAttributedToOrchestrator': ("every sub-agent edit is recorded as the orchestrator's, so X negotiates with O",
                                      lambda s: s.touches <= {'O'}),
    'NoRevokedVoteCounts': ("the tree's standing accept is the orchestrator's own or its current, live delegate's",
                            lambda s: s.phase == 'decided' or s.acc_by in (None, 'O') or (s.acc_by == s.delegate and s.acc_by in s.alive)),
    'DelegateIsLive': ('a delegation always points at a live sub-agent', lambda s: s.delegate is None or s.delegate in s.alive),
}
STEPS = {
    'DelegateSpeaksOnlyWhileDelegated': ("a sub-agent accepts for the tree only while it is the current, live delegate",
        lambda s, a, t: not (t.acc_by in WORKERS and s.acc_by != t.acc_by) or (actor(a) == t.acc_by == s.delegate and s.delegate in s.alive)),
    'AcceptOnlyAfterReading': ("the tree's side accepts only after the one accepting has read the message",
        lambda s, a, t: not (t.acc_by is not None and s.acc_by != t.acc_by) or t.acc_by in s.read_by),
    'OneVotePerTree': ('the decision counts exactly one accept from the tree and one from X',
        lambda s, a, t: not (t.phase == 'decided' and s.phase != 'decided') or (s.acc_by is not None and s.x_acc)),
}


def show(s):
    return 'phase=%s alive=%s delegate=%s delivered=%s read_by=%s acc_by=%s x_acc=%s touches=%s' % (
        s.phase, ''.join(sorted(s.alive)), s.delegate, s.delivered, ''.join(sorted(s.read_by)), s.acc_by, s.x_acc, ''.join(sorted(s.touches)))


def model():
    return {'init': init_states(), 'next': nxt, 'invariants': INVARIANTS, 'steps': STEPS,
            'terminal': lambda s: s.phase == 'decided', 'show': show}
