import json
import os
import re
from typing import Dict, List, NamedTuple, Optional

SWITCHES = {"-p", "--print", "--fork-session", "--no-session-persistence", "--strict-mcp-config", "--verbose"}
VALUES = {"--permission-mode", "--setting-sources", "--settings", "--max-turns", "--output-format", "--model"}
OPTIONAL = {"--resume", "-r"}
LISTS = {"--tools", "--allowedTools", "--allowed-tools", "--disallowedTools", "--disallowed-tools", "--add-dir"}
DEFAULT_TOOLS = ("Agent", "Bash", "Edit", "Glob", "Grep", "NotebookEdit", "Read", "WebFetch", "WebSearch", "Write")
READERS = ("Read", "Grep", "Glob")


class Cli(NamedTuple):
    options: Dict[str, List[str]]
    prompt: List[str]
    cwd: str

    def one(self, name: str) -> Optional[str]:
        values = self.options.get(name)
        return values[-1] if values else None

    def listed(self, *names: str) -> List[str]:
        return [item for name in names for value in self.options.get(name, [])
                for item in re.split(r"[,\s]+(?![^(]*\))", value) if item]

    def settings(self) -> dict:
        given = self.one("--settings")
        return json.loads(given) if given is not None else {}


def parse(argv: List[str], cwd: str) -> Cli:
    options: Dict[str, List[str]] = {}
    prompt: List[str] = []
    args, listing = list(argv), None
    while args:
        arg = args.pop(0)
        if listing and not arg.startswith("-"):
            options[listing].append(arg)
            continue
        listing = None
        if arg in SWITCHES:
            options.setdefault(arg, []).append("")
        elif arg in VALUES or arg in LISTS:
            if not args:
                raise ValueError(f"{arg} needs a value")
            options.setdefault(arg, []).append(args.pop(0))
            listing = arg if arg in LISTS else None
        elif arg in OPTIONAL:
            options.setdefault(arg, []).append(args.pop(0) if args and not args[0].startswith("-") else "")
        elif arg.startswith("-"):
            raise ValueError(f"unknown option {arg}")
        else:
            prompt.append(arg)
    return Cli(options, prompt, cwd)


def _pattern(rule: str) -> Optional[str]:
    found = re.fullmatch(r"Read\((.*)\)", rule.strip())
    return found.group(1) if found else None


def _regex(pattern: str, cwd: str) -> re.Pattern:
    if pattern.startswith("//"):
        pattern = pattern[1:]
    elif pattern.startswith("~/"):
        pattern = os.path.expanduser("~") + pattern[1:]
    elif not pattern.startswith("/"):
        pattern = cwd.rstrip("/") + "/" + pattern.removeprefix("./")
    out, i = "", 0
    while i < len(pattern):
        close = pattern.find("]", i + 2)
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        elif pattern[i] == "[" and close > 0:
            out, i = out + "[" + re.escape(pattern[i + 1:close]) + "]", close + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out)


def _matches(rules: List[str], path: str, cwd: str) -> bool:
    return any(p is not None and _regex(p, cwd).fullmatch(path) for p in map(_pattern, rules))


def tools(cli: Cli) -> List[str]:
    named = cli.listed("--tools")
    return list(DEFAULT_TOOLS) if "--tools" not in cli.options or named == ["default"] else named


def loads_person_settings(cli: Cli) -> bool:
    sources = cli.one("--setting-sources")
    return sources is None or bool(sources.strip())


def mode(cli: Cli) -> str:
    return cli.one("--permission-mode") or "default"


def reads(cli: Cli, path: str) -> bool:
    if "Read" not in tools(cli):
        return False
    rules = cli.settings().get("permissions", {})
    if _matches(cli.listed("--disallowedTools", "--disallowed-tools") + rules.get("deny", []), path, cli.cwd):
        return False
    own = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects",
                       re.sub(r"[/.]", "-", cli.cwd))
    if any(path == f or path.startswith(f.rstrip("/") + "/") for f in [cli.cwd, own, *cli.listed("--add-dir")]):
        return True
    return _matches(cli.listed("--allowedTools", "--allowed-tools") + rules.get("allow", []), path, cli.cwd) \
        or mode(cli) != "dontAsk"


def capabilities(argv: List[str], cwd: str) -> Dict[str, bool]:
    cli = parse(argv, cwd)
    return {
        "wait for a person at a terminal": not ({"-p", "--print"} & set(cli.options)),
        "take a prompt from the command line": bool(cli.prompt),
        "write a file or run a command": bool(set(tools(cli)) - set(READERS)),
        "write to the working session's transcript": "--fork-session" not in cli.options,
        "keep a transcript of the fork": "--no-session-persistence" not in cli.options,
        "reach Pastor or any MCP server": "--strict-mcp-config" not in cli.options,
        "load the person's settings, grants or extra folders": loads_person_settings(cli),
        "run hooks": not cli.settings().get("disableAllHooks"),
        "run without end": cli.one("--max-turns") is None,
        "be approved for a path outside the project": mode(cli) != "dontAsk",
    }
