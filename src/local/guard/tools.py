from typing import Callable, Dict, List, NamedTuple, Optional

ReadFile = Callable[[str], Optional[str]]

BEGIN, END = "*** Begin Patch", "*** End Patch"
ADD, DELETE, UPDATE, MOVE = "*** Add File: ", "*** Delete File: ", "*** Update File: ", "*** Move to: "
END_OF_FILE = "*** End of File"


class FileChange(NamedTuple):
    path: str
    before: Optional[str]
    after: Optional[str]


class NotApplied(Exception):
    pass


def _text(tool_input: dict, key: str, default: Optional[str] = None) -> str:
    value = tool_input.get(key, default)
    if not isinstance(value, str):
        raise NotApplied(f"{key} is not a string")
    return value


def _replace(text: Optional[str], old: str, new: str, replace_all: bool) -> str:
    if text is None:
        if old:
            raise NotApplied("the file does not exist")
        return new
    if not old:
        raise NotApplied("old_string is empty")
    count = text.count(old)
    if count == 0 or (count > 1 and not replace_all):
        raise NotApplied("old_string is missing or not unique")
    return text.replace(old, new) if replace_all else text.replace(old, new, 1)


def _edit(tool_input: dict, read: ReadFile) -> List[FileChange]:
    path = _text(tool_input, "file_path")
    before = read(path)
    after = _replace(before, _text(tool_input, "old_string"), _text(tool_input, "new_string"),
                     tool_input.get("replace_all") is True)
    return [FileChange(path, before, after)]


def _multi_edit(tool_input: dict, read: ReadFile) -> List[FileChange]:
    path, edits = _text(tool_input, "file_path"), tool_input.get("edits")
    if not isinstance(edits, list) or not all(isinstance(e, dict) for e in edits):
        raise NotApplied("edits is not a list of edits")
    before = after = read(path)
    for edit in edits:
        after = _replace(after, _text(edit, "old_string"), _text(edit, "new_string"), edit.get("replace_all") is True)
    return [FileChange(path, before, after)]


def _write(tool_input: dict, read: ReadFile) -> List[FileChange]:
    path = _text(tool_input, "file_path")
    return [FileChange(path, read(path), _text(tool_input, "content"))]


def _notebook(tool_input: dict, read: ReadFile) -> List[FileChange]:
    path = _text(tool_input, "notebook_path")
    return [FileChange(path, read(path) or "", None)]


def _find(lines: List[str], wanted: List[str], start: int, at_end: bool) -> int:
    if not wanted:
        return len(lines)
    last = len(lines) - len(wanted)
    starts = ([last] if last >= 0 else []) if at_end else range(start, last + 1)
    for norm in (lambda s: s, str.rstrip, str.strip):
        target = [norm(w) for w in wanted]
        for i in starts:
            if i >= start and [norm(x) for x in lines[i:i + len(wanted)]] == target:
                return i
    raise NotApplied("a hunk does not match the file")


def _update(text: str, body: List[str]) -> str:
    lines, cursor, i = text.splitlines(), 0, 0
    while i < len(body):
        anchor = body[i][2:].strip() if body[i].startswith("@@") else ""
        if body[i].startswith("@@"):
            i += 1
        if anchor:
            cursor = _find(lines, [anchor], cursor, False) + 1
        old: List[str] = []
        new: List[str] = []
        while i < len(body) and not body[i].startswith("@@") and body[i] != END_OF_FILE:
            line = body[i] or " "
            if line[0] not in " -+":
                raise NotApplied(f"a hunk line starts with {line[0]!r}")
            if line[0] in " -":
                old.append(line[1:])
            if line[0] in " +":
                new.append(line[1:])
            i += 1
        at_end = i < len(body) and body[i] == END_OF_FILE
        i += at_end
        where = _find(lines, old, cursor, at_end)
        lines[where:where + len(old)] = new
        cursor = where + len(new)
    return "\n".join(lines) + "\n"


def _patch(tool_input: dict, read: ReadFile) -> List[FileChange]:
    text = _text(tool_input, "command") if "command" in tool_input else _text(tool_input, "input")
    lines = text.splitlines()
    try:
        begin = next(i for i, line in enumerate(lines) if line.strip() == BEGIN)
        end = next(i for i in range(len(lines) - 1, begin, -1) if lines[i].strip() == END)
    except StopIteration:
        raise NotApplied("no *** Begin Patch ... *** End Patch envelope") from None
    ops, i = lines[begin + 1:end], 0
    out: List[FileChange] = []
    while i < len(ops):
        header, i = ops[i], i + 1
        body: List[str] = []
        while i < len(ops) and not ops[i].startswith((ADD, DELETE, UPDATE)):
            body.append(ops[i])
            i += 1
        if header.startswith(ADD):
            if any(not line.startswith("+") for line in body):
                raise NotApplied("an added file has a line without +")
            path = header[len(ADD):].strip()
            out.append(FileChange(path, read(path), "".join(line[1:] + "\n" for line in body)))
        elif header.startswith(DELETE):
            path = header[len(DELETE):].strip()
            before = read(path)
            if before is None:
                raise NotApplied("deleting a file that does not exist")
            out.append(FileChange(path, before, None))
        elif header.startswith(UPDATE):
            path = header[len(UPDATE):].strip()
            before = read(path)
            if before is None:
                raise NotApplied("updating a file that does not exist")
            moved = body[0][len(MOVE):].strip() if body and body[0].startswith(MOVE) else None
            after = _update(before, body[1:] if moved else body)
            out += [FileChange(path, before, None), FileChange(moved, read(moved), after)] if moved else \
                [FileChange(path, before, after)]
        elif header.strip():
            raise NotApplied(f"unknown patch line {header[:40]!r}")
    return out


APPLY: Dict[str, Callable[[dict, ReadFile], List[FileChange]]] = {
    "Edit": _edit, "MultiEdit": _multi_edit, "Write": _write, "NotebookEdit": _notebook, "apply_patch": _patch,
}
