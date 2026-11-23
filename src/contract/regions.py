import posixpath
import re

WHOLE_FILE = "*"
MODULE = "<module>"
SYMBOL = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
MAX_REGION = 200
MAX_FILE = 1000


def overlaps(a: str, b: str) -> bool:
    if WHOLE_FILE in (a, b):
        return True
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def is_region(region: str) -> bool:
    return region in (WHOLE_FILE, MODULE) or (len(region) <= MAX_REGION and bool(SYMBOL.match(region)))


def is_file(path: str) -> bool:
    if not path or len(path) > MAX_FILE or path.startswith("/") or "\\" in path or "\0" in path:
        return False
    return posixpath.normpath(path) == path and not path.startswith("../") and path != ".."


def label(file: str, region: str) -> str:
    return f"{file}#{region}"
