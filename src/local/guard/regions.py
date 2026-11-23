import ast
import difflib
from typing import List, Optional, Set, Tuple

from contract.regions import MAX_REGIONS, MODULE, WHOLE_FILE, is_region, overlaps

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _lines(source: str) -> List[str]:
    lines = source.split("\n")
    tail = lines.pop()
    return [line + "\n" for line in lines] + ([tail] if tail else [])


class _Parsed:
    def __init__(self, source: str):
        if "\r" in source.replace("\r\n", ""):
            raise ValueError("a carriage return that ends no line")
        self.lines = _lines(source)
        self.owner = [MODULE] * len(self.lines)
        self._visit(ast.parse(source), "")

    def _visit(self, node, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _DEFS):
                name = scope + child.name
                first = min([child.lineno] + [d.lineno for d in child.decorator_list])
                self.owner[first - 1:child.end_lineno] = [name] * (child.end_lineno - first + 1)
                self._visit(child, name + ".")
            elif not isinstance(child, ast.expr):
                self._visit(child, scope)


def _slide(lines: List[str], start: int, end: int) -> Tuple[int, int]:
    up = 0
    while start - up > 0 and lines[start - up - 1] == lines[end - up - 1]:
        up += 1
    down = 0
    while end + down < len(lines) and lines[start + down] == lines[end + down]:
        down += 1
    return up, down


def _changed(old: _Parsed, new: _Parsed) -> Set[str]:
    touched: Set[str] = set()
    matcher = difflib.SequenceMatcher(None, old.lines, new.lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            up, down = _slide(old.lines, i1, i2)
        elif tag == "insert":
            up, down = _slide(new.lines, j1, j2)
        else:
            up = down = 0
        owners = set(old.owner[i1 - up:i2 + down]) | set(new.owner[j1 - up:j2 + down])
        next_to = {old.owner[i] for i in (i1 - up - 1, i2 + down) if 0 <= i < len(old.lines)} - {MODULE}
        touched |= owners | {name for name in next_to if not any(overlaps(name, own) for own in owners)}
    return touched


def regions(file: str, before: Optional[str], after: Optional[str]) -> List[str]:
    if before == after:
        return []
    if before is None or after is None or not file.endswith(".py"):
        return [WHOLE_FILE]
    try:
        old, new = _Parsed(before), _Parsed(after)
    except (SyntaxError, ValueError, RecursionError):
        return [WHOLE_FILE]
    touched = _changed(old, new)
    if len(touched) > MAX_REGIONS or not all(is_region(name) for name in touched):
        return [WHOLE_FILE]
    return sorted(touched)
