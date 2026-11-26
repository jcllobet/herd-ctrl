import posixpath

WHOLE_FILE = "*"
MODULE = "<module>"
MAX_REGION = 200
MAX_REGIONS = 50
MAX_FILE = 1000


def overlaps(a: str, b: str) -> bool:
    if WHOLE_FILE in (a, b):
        return True
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def is_region(region: str) -> bool:
    if region in (WHOLE_FILE, MODULE):
        return True
    return len(region) <= MAX_REGION and all(part.isidentifier() for part in region.split("."))


def is_file(path: str) -> bool:
    if not path or len(path) > MAX_FILE or path.startswith("/") or "\\" in path or "\0" in path:
        return False
    return posixpath.normpath(path) == path and not path.startswith("../") and path != ".."


def label(file: str, region: str) -> str:
    return f"{file}#{region}"
