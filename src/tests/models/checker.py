"""Exhaustive explicit-state checker and Mermaid chart builder.

Stands in for TLC because no Java runtime is available on this machine.
A model is a dict with:
  init: list of states (hashable, use tuples or frozen dataclasses)
  next: state -> list of (action_name, next_state)
  invariants: {name: (reader_sentence, state -> bool)}
  terminal: state -> bool            (correct end states; exempt from deadlock)
  progress: optional {name: (sentence, (state, successors) -> bool)}
Views: label(state) -> str, step(action, s, t) -> str | None, group(state) -> str
"""
from collections import deque
import json, sys


def check(model, max_states=2_000_000):
    init, nxt = model['init'], model['next']
    parent, edges = {}, []
    seen = set()
    q = deque()
    for s in init:
        if s not in seen:
            seen.add(s); parent[s] = None; q.append(s)
    succ = {}
    while q:
        s = q.popleft()
        out = nxt(s)
        succ[s] = out
        for a, t in out:
            edges.append((s, a, t))
            if t not in seen:
                if len(seen) >= max_states:
                    raise RuntimeError('state bound reached')
                seen.add(t); parent[t] = (s, a); q.append(t)

    def path(s):
        p = []
        while parent[s] is not None:
            prev, a = parent[s]; p.append((a, s)); s = prev
        p.append(('Init', s)); return list(reversed(p))

    report = {'states': len(seen), 'edges': len(edges), 'violations': {}, 'deadlocks': None, 'no_way_out': None}
    for name, (_, pred) in model['invariants'].items():
        bad = [s for s in seen if not pred(s)]
        if bad:
            first = min(bad, key=lambda s: len(path(s)))
            report['violations'][name] = {'count': len(bad), 'path': path(first), 'bad': set(bad)}
    for name, (_, pred) in model.get('progress', {}).items():
        bad = [s for s in seen if not pred(s, succ[s])]
        if bad:
            first = min(bad, key=lambda s: len(path(s)))
            report['violations'][name] = {'count': len(bad), 'path': path(first), 'bad': set(bad)}
    for name, (_, pred) in model.get('steps', {}).items():
        bad = [(x, a, t) for x, a, t in edges if not pred(x, a, t)]
        if bad:
            x, a, t = min(bad, key=lambda e: len(path(e[0])))
            report['violations'][name] = {'count': len(bad), 'path': path(x) + [(a, t)], 'bad': {t for _, _, t in bad}}
    term = model['terminal']
    dead = [s for s in seen if not succ[s] and not term(s)]
    if dead:
        first = min(dead, key=lambda s: len(path(s)))
        report['deadlocks'] = {'count': len(dead), 'path': path(first), 'bad': set(dead)}
    rev = {}
    for s, a, t in edges:
        rev.setdefault(t, []).append(s)
    can_end = {s for s in seen if term(s)}
    q = deque(can_end)
    while q:
        t = q.popleft()
        for s in rev.get(t, []):
            if s not in can_end:
                can_end.add(s); q.append(s)
    stuck = [s for s in seen if s not in can_end]
    if stuck:
        first = min(stuck, key=lambda s: len(path(s)))
        report['no_way_out'] = {'count': len(stuck), 'path': path(first), 'bad': set(stuck)}
    report['_edges'] = edges
    report['_seen'] = seen
    return report


def mermaid(report, view, title):
    label, step = view['label'], view['step']
    group = view.get('group', lambda s: None)
    labels = {}
    for s in report['_seen']:
        labels[s] = label(s)
    ids = {}
    def sid(l):
        if l not in ids: ids[l] = 's%d' % len(ids)
        return ids[l]
    arrows = {}
    for s, a, t in report['_edges']:
        lab = step(a, s, t)
        if lab is None: continue
        f, g = labels[s], labels[t]
        if f == g: continue
        arrows.setdefault((f, g), set()).add(lab)
    init_labels = {labels[s] for s in report['_seen'] if s in view['init_set']}
    end_labels = {labels[s] for s in report['_seen'] if view['terminal'](s)}
    marks = {}
    for kind in ('violations',):
        for name, v in report[kind].items():
            for s in v['bad']:
                marks.setdefault(labels[s], set()).add(name)
    for key, nm in (('deadlocks', 'NoDeadlock'), ('no_way_out', 'CanAlwaysFinish')):
        if report[key]:
            for s in report[key]['bad']:
                marks.setdefault(labels[s], set()).add(nm)
    groups = {}
    for s in report['_seen']:
        groups.setdefault(labels[s], set()).add(group(s))
    lines = ['---', 'title: ' + title, '---', 'stateDiagram-v2', '  direction TB']
    for l in sorted({*labels.values()}, key=lambda x: ids.get(x, x) if False else x):
        lines.append('  %s : %s' % (sid(l), l.replace(':', ' -')))
    for l in sorted(init_labels):
        lines.append('  [*] --> %s' % sid(l))
    for (f, g), labs in sorted(arrows.items()):
        lines.append('  %s --> %s : %s' % (sid(f), sid(g), ' / '.join(sorted(labs)).replace(':', ' -')))
    for l in sorted(end_labels):
        lines.append('  %s --> [*]' % sid(l))
    lines.append('  classDef breaks fill:#ffecee,stroke:#e72e3b,stroke-width:2.5px,color:#cd2834')
    palette = {'blue': '#c3e0ff', 'teal': '#bfe3df', 'yellow': '#f0dcbf', 'purple': '#e3d5ff', 'pink': '#ffcbe6', 'tan': '#e5d9ce', 'orange': '#f0d3bf'}
    for name, color in palette.items():
        lines.append('  classDef %s fill:%s' % (name, color))
    for l, gs in groups.items():
        if len(gs) == 1 and None not in gs and l not in marks:
            lines.append('  class %s %s' % (sid(l), view['colors'][next(iter(gs))]))
    for l in marks:
        lines.append('  class %s breaks' % sid(l))
    return '\n'.join(lines) + '\n', marks, len(arrows)


def summary(name, model, report):
    out = ['## %s' % name, 'states=%d edges=%d' % (report['states'], report['edges'])]
    for n, (sentence, _) in {**model['invariants'], **model.get('progress', {}), **model.get('steps', {})}.items():
        v = report['violations'].get(n)
        out.append('  %-26s %s  (%s)' % (n, 'BROKEN x%d' % v['count'] if v else 'holds', sentence))
    for key, nm, sentence in (('deadlocks', 'NoDeadlock', 'every unfinished state has a next step'), ('no_way_out', 'CanAlwaysFinish', 'from every state an end state is still reachable')):
        v = report[key]
        out.append('  %-26s %s  (%s)' % (nm, 'BROKEN x%d' % v['count'] if v else 'holds', sentence))
    for n, v in list(report['violations'].items()) + [(k, report[k]) for k in ('deadlocks', 'no_way_out') if report[k]]:
        out.append('  shortest path to %s:' % n)
        for i, (a, s) in enumerate(v['path']):
            out.append('    %d. %s -> %s' % (i, a, model['show'](s)))
    return '\n'.join(out)


def witness(model, report, pred):
    """Shortest path whose last step (s, action, t) satisfies pred. Proves a scenario is reachable."""
    from collections import deque
    parent = {s: None for s in model['init']}
    q = deque(model['init'])
    while q:
        s = q.popleft()
        for a, t in model['next'](s):
            if pred(s, a, t):
                p = [(a, t)]
                x = s
                while parent[x] is not None:
                    prev, pa = parent[x]; p.append((pa, x)); x = prev
                p.append(('Init', x))
                return list(reversed(p))
            if t not in parent:
                parent[t] = (s, a); q.append(t)
    return None


def show_path(model, p):
    if p is None:
        return '    NOT REACHABLE'
    return '\n'.join('    %d. %s -> %s' % (i, a, model['show'](s)) for i, (a, s) in enumerate(p))


def witness_seq(model, preds):
    """Shortest path that passes steps matching preds[0], then preds[1], ... in order."""
    from collections import deque
    start = [(s, 0) for s in model['init']]
    parent = {n: None for n in start}
    q = deque(start)
    while q:
        node = q.popleft(); s, k = node
        for a, t in model['next'](s):
            k2 = k + 1 if preds[k](s, a, t) else k
            n2 = (t, k2)
            if n2 in parent:
                continue
            parent[n2] = (node, a)
            if k2 == len(preds):
                p, x = [], n2
                while parent[x] is not None:
                    prev, pa = parent[x]; p.append((pa, x[0])); x = prev
                p.append(('Init', x[0]))
                return list(reversed(p))
            q.append(n2)
    return None
