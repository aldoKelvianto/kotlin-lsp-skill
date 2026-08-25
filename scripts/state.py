"""Daemon state file. Pure I/O — knows nothing about LSP."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

CACHE_DIR = os.path.expanduser("~/.cache/kotlin-lsp-skill")


def repo_key(repo: str) -> str:
    canonical = os.path.abspath(repo).rstrip(os.sep) or os.sep
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def state_path(repo: str) -> Path:
    return Path(CACHE_DIR) / f"{repo_key(repo)}.json"


def system_path(repo: str) -> Path:
    return Path(CACHE_DIR) / repo_key(repo) / "system"


def write_state(repo: str, pid: int, port: int, health: str, version: str) -> Path:
    path = state_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": pid,
        "port": port,
        "repo": os.path.abspath(repo),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "health": health,
        "kotlin_lsp_version": version,
    }
    path.write_text(json.dumps(payload, indent=2))
    return path


def read_state(repo: str):
    path = state_path(repo)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def clear_state(repo: str) -> None:
    state_path(repo).unlink(missing_ok=True)


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
