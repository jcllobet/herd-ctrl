"""OpenAPI 3.1.0 document generated from the Board route table."""
from __future__ import annotations

import re
from typing import Dict, List

PARAM = re.compile(r"\(([^)]+)\)")


def openapi_path(regex_path: str, name: str) -> str:
    """Turn a regex route like `/messages/([^/]+)/edit` into `/messages/{id}/edit`."""
    raw = regex_path.lstrip("^").rstrip("$")
    if name == "task_verb":
        return "/tasks/{id}/{verb}"
    if name == "inbox_ack":
        return "/inbox/{key}/{id}/ack"
    if name in ("inbox_push", "inbox_next", "inbox"):
        return raw.replace("([^/]+)", "{key}")
    if name in ("read_source", "join_source"):
        return raw.replace("([^/]+)", "{key}")
    if name == "sync_thread":
        return "/sync/threads/{thread}"
    if name == "webhook":
        return "/webhooks/{key}"
    return raw.replace("([^/]+)", "{id}")


def build_openapi(version: str, url: str, table: List[tuple]) -> dict:
    """Build an OpenAPI 3.1.0 specification covering discovery, avatars, and every mounted Board route."""
    paths: Dict[str, dict] = {
        "/": {"get": {"operationId": "discovery", "summary": "Board discovery metadata",
                      "responses": {"200": {"description": "Board discovery document"}}}},
        "/avatars/{name}": {"get": {"operationId": "avatar", "summary": "Built-in agent avatar (SVG or PNG)",
                                    "parameters": [{"name": "name", "in": "path", "required": True, "schema": {"type": "string"}}],
                                    "responses": {"200": {"description": "Avatar image"}}}},
        "/openapi.json": {"get": {"operationId": "openapi", "summary": "OpenAPI 3.1.0 specification",
                                  "responses": {"200": {"description": "OpenAPI document"}}}},
    }
    for method, pattern, name in table:
        p = openapi_path(pattern.pattern, name)
        params = [{"name": m, "in": "path", "required": True, "schema": {"type": "string"}}
                  for m in re.findall(r"\{([^}]+)\}", p)]
        op: dict = {"operationId": name, "summary": name.replace("_", " "),
                    "responses": {"200": {"description": "OK"}, "400": {"description": "Invalid request"},
                                  "401": {"description": "Unauthorized"}, "403": {"description": "Forbidden"},
                                  "404": {"description": "Not found"}}}
        if params:
            op["parameters"] = params
        if method == "POST" and name not in ("upload", "webhook", "wake"):
            op["requestBody"] = {"content": {"application/json": {"schema": {"type": "object"}}}}
        if name not in ("webhook", "wake"):
            op["security"] = [{"bearerAuth": []}]
        paths.setdefault(p, {})[method.lower()] = op
    return {
        "openapi": "3.1.0",
        "info": {"title": "herdctrl Board API", "version": version,
                 "description": "Board protocol server for channels, threads, tasks, grants, schemas, schedules, watchers, and sync."},
        "servers": [{"url": url}],
        "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}},
        "paths": dict(sorted(paths.items())),
    }
