import ast
import hashlib
from typing import Dict, List, NamedTuple, Optional, Tuple

BODY, SIGNATURE, CREATE, DELETE_OR_RENAME = "body", "signature", "create", "delete_or_rename"
BREAKING = frozenset({SIGNATURE, DELETE_OR_RENAME})
WHOLE_FILE = ""


class Edit(NamedTuple):
    file: str
    symbol: str
    kind: str
    base_hash: str


class _Shape(NamedTuple):
    signature: str
    body: str


_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def blob_hash(text: Optional[str]) -> str:
    if text is None:
        return ""
    data = text.encode("utf-8", "surrogateescape")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _shape(node) -> _Shape:
    decorators = [ast.dump(d) for d in node.decorator_list]
    if isinstance(node, ast.ClassDef):
        signature = repr(("class", [ast.dump(b) for b in node.bases], [ast.dump(k) for k in node.keywords], decorators))
        body = repr([ast.dump(s) for s in node.body if not isinstance(s, _DEFS)])
    else:
        returns = ast.dump(node.returns) if node.returns else None
        signature = repr((type(node).__name__, ast.dump(node.args), returns, decorators))
        body = repr([ast.dump(s) for s in node.body])
    return _Shape(signature, body)


class _Symbol(NamedTuple):
    node: ast.AST
    text: str


def _index(source: str) -> Tuple[Dict[str, _Symbol], ast.Module]:
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    symbols: Dict[str, _Symbol] = {}

    def visit(node, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _DEFS):
                name = scope + child.name
                first = min([child.lineno] + [d.lineno for d in child.decorator_list])
                symbols[name] = _Symbol(child, "".join(lines[first - 1:child.end_lineno]))
                visit(child, name + ".")
            elif not isinstance(child, ast.expr):
                visit(child, scope)

    visit(tree, "")
    return symbols, tree


def _kind(old: _Symbol, new: _Symbol) -> Optional[str]:
    if old.text == new.text:
        return None
    before, after = _shape(old.node), _shape(new.node)
    return SIGNATURE if before.signature != after.signature else BODY if before.body != after.body else None


def _whole_file_kind(before: Optional[str], after: Optional[str]) -> str:
    return CREATE if before is None else DELETE_OR_RENAME if after is None else BODY


def changes(file: str, before: Optional[str], after: Optional[str]) -> List[Edit]:
    if before == after:
        return []
    base = blob_hash(before)
    if file.endswith(".py"):
        try:
            old, old_tree = _index(before or "")
            new, new_tree = _index(after or "")
        except (SyntaxError, ValueError, RecursionError):
            pass
        else:
            found = []
            for name, symbol in old.items():
                kind = DELETE_OR_RENAME if name not in new else _kind(symbol, new[name])
                if kind:
                    found.append(Edit(file, name, kind, base))
            found += [Edit(file, name, CREATE, base) for name in new if name not in old]
            if found or (before is not None and after is not None and ast.dump(old_tree) == ast.dump(new_tree)):
                return found
    return [Edit(file, WHOLE_FILE, _whole_file_kind(before, after), base)]
