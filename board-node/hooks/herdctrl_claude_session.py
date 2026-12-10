import hashlib
import json
import mmap
import os
import re
import tempfile
from pathlib import Path


def clean_prompt(text):
    text = text.strip()
    while text.startswith("<system-reminder>"):
        _, end, text = text.partition("</system-reminder>")
        if not end:
            return ""
        text = text.lstrip()
    return text


def prompt_path(session):
    key = hashlib.sha256(session.encode()).hexdigest()[:16]
    return Path.home() / ".cache/herdctrl/sessions" / f"prompt-{key}.txt"


def remember_prompt(session, text):
    prompt = clean_prompt(text)
    path = prompt_path(session)
    if not prompt or path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8") as tmp:
        tmp.write(prompt)
        tmp.flush()
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            pass


def transcript_title(data):
    end = len(data)
    while True:
        index = data.rfind(b'"customTitle"', 0, end)
        if index < 0:
            return ""
        start = data.rfind(b"\n", 0, index) + 1
        stop = data.find(b"\n", index)
        try:
            record = json.loads(data[start:stop if stop >= 0 else len(data)])
        except ValueError:
            record = {}
        if record.get("type") == "custom-title":
            title = record.get("customTitle")
            if isinstance(title, str):
                return clean_prompt(title)
        end = start


def transcript_prompt(data):
    for line in iter(data.readline, b""):
        if b'"user"' not in line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("type") != "user" or record.get("isMeta") or record.get("isCompactSummary") or record.get("isSidechain"):
            continue
        content = record.get("message", {}).get("content", "")
        if isinstance(content, list):
            if any(block.get("type") == "tool_result" for block in content):
                continue
            content = "\n".join(block["text"] for block in content if block.get("type") == "text")
        if isinstance(content, str) and (prompt := clean_prompt(content)):
            return prompt
    return ""


def session_heading(prompt):
    section = re.search(r"(?im)^(?:#{1,6}\s+)?(?:task|request|objective):[ \t]*(?:\n\s*)?(\S[^\n]*)", prompt)
    first = section[1] if section else next(iter(prompt.splitlines()), "")
    return re.split(r"(?<=[.!?])\s+", first.strip(), maxsplit=1)[0]


def session_details(session, transcript, previous_prompt="", previous_title=""):
    path = prompt_path(session)
    cached = path.read_text() if path.exists() else ""
    prompt = clean_prompt(previous_prompt) if previous_prompt else cached
    title = ""
    if transcript:
        try:
            with open(transcript, "rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
                title = transcript_title(data)
                if not prompt or (previous_prompt and not clean_prompt(previous_prompt)):
                    prompt = transcript_prompt(data) or prompt
        except (OSError, ValueError):
            pass
    heading = clean_prompt(previous_title) or session_heading(prompt)
    if title and not (heading.casefold().startswith(title.casefold()) and len(title) < len(heading)):
        heading = title
    return heading, prompt[:3500]
