"""Name -> position.

workspace/symbol has no relevance ranking (it sorts by file path — see test case
C9), so ambiguity is reported to the caller, never guessed at.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class Candidate:
    name: str
    container: str
    path: str
    line: int   # 0-based — fed straight back to LSP as a position
    char: int   # 0-based
    kind: int


def parse_workspace_symbols(raw, repo: str):
    repo = os.path.abspath(repo)
    out = []
    for item in raw or []:
        loc = item.get("location") or {}
        uri = loc.get("uri", "")
        if not uri.startswith("file://") or "/build/" in uri:
            continue
        path = uri[len("file://"):]
        start = (loc.get("range") or {}).get("start", {})
        out.append(Candidate(
            name=item.get("name", ""),
            container=item.get("containerName", "") or "",
            path=os.path.relpath(path, repo) if path.startswith(repo) else path,
            line=start.get("line", 0),
            char=start.get("character", 0),
            kind=item.get("kind", 0),
        ))
    return out


def pick(candidates, name: str, file_hint):
    """Return (chosen, alternatives). chosen is None when ambiguous."""
    pool = list(candidates)
    if not pool:
        return None, []
    exact = [c for c in pool if c.name == name]
    if exact:
        pool = exact
    if file_hint:
        pool = [c for c in pool if file_hint in c.path]
    if len(pool) == 1:
        return pool[0], []
    return None, pool


def render_candidates(candidates) -> str:
    if not candidates:
        return ("No symbol found by that name. Try grep, or `codegraph explore` "
                "if a .codegraph/ directory exists.")
    lines = ["Ambiguous — several symbols match. Re-run with --file to narrow:", ""]
    for c in candidates:
        container = f"  [{c.container}]" if c.container else ""
        lines.append(f"  {c.path}:{c.line + 1}:{c.char + 1}  {c.name}{container}")
    head = candidates[0].path
    hint = head.rsplit("/", 1)[0] + "/" if "/" in head else head
    lines.append("")
    lines.append(f'e.g. --file "{hint}"')
    return "\n".join(lines)
