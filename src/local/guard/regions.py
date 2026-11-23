import ast
from typing import Dict, List, Optional, Tuple

from contract.regions import MAX_REGIONS, MODULE, WHOLE_FILE, is_region

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
Span = Tuple[int, int]


class _Parsed:
    def __init__(self, source: str):
        self.lines = source.splitlines()
        self.spans: Dict[str, List[Span]] = {}
        self._visit(ast.parse(source), "")

    def _visit(self, node, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _DEFS):
                name = scope + child.name
                first = min([child.lineno] + [d.lineno for d in child.decorator_list])
                self.spans.setdefault(name, []).append((first, child.end_lineno))
                self._visit(child, name + ".")
            elif not isinstance(child, ast.expr):
                self._visit(child, scope)

    def _own(self, spans: List[Span], children: List[Span]) -> List[str]:
        return [self.lines[i - 1] for first, last in spans for i in range(first, last + 1)
                if not any(a <= i <= b for a, b in children)]

    def own(self, name: str) -> List[str]:
        depth = name.count(".") + 1
        children = [span for other, spans in self.spans.items()
                    if other.startswith(name + ".") and other.count(".") == depth for span in spans]
        return self._own(self.spans[name], children)

    def module(self) -> List[str]:
        tops = [span for name, spans in self.spans.items() if "." not in name for span in spans]
        return self._own([(1, len(self.lines))], tops)


def regions(file: str, before: Optional[str], after: Optional[str]) -> List[str]:
    if before == after:
        return []
    if before is None or after is None or not file.endswith(".py"):
        return [WHOLE_FILE]
    try:
        old, new = _Parsed(before), _Parsed(after)
    except (SyntaxError, ValueError, RecursionError):
        return [WHOLE_FILE]
    changed = sorted(name for name in set(old.spans) | set(new.spans)
                     if name not in old.spans or name not in new.spans or old.own(name) != new.own(name))
    if old.module() != new.module():
        changed.append(MODULE)
    if len(changed) > MAX_REGIONS or not all(is_region(name) for name in changed):
        return [WHOLE_FILE]
    return changed or [MODULE]
