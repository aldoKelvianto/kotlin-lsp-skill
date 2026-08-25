"""The six search verbs. Takes an already-connected LSP client.

Split out of query.py so the broker owns the connection and this stays a pure
request/format step.
"""
from __future__ import annotations

import os
import re
import time

from scripts import format as fmt
from scripts import resolve

VERBS = ["symbols", "refs", "impls", "defn", "callers", "callees"]

EXIT_OK, EXIT_AMBIGUOUS, EXIT_UNKNOWN, EXIT_NO_DAEMON, EXIT_ERROR = 0, 2, 3, 4, 5


# IntelliJ renders a type it could not infer as literally `name: ERROR`. That
# string is non-empty, so the hover probe used to accept it as proof the
# position resolved — the C6 case slipped through and was reported as an empty
# result set. A real Kotlin type is never spelled `ERROR`.
_ERROR_TYPE = re.compile(r"^\S+:\s*ERROR$")


def _hover_is_unresolved(text: str) -> bool:
    """True when hover came back empty, or as an uninferred `x: ERROR` type."""
    lines = [ln for ln in _strip_fences(text) if ln]
    if not lines:
        return True
    return any(_ERROR_TYPE.match(ln) for ln in lines)


def _strip_fences(text: str):
    """Yield hover's content lines, dropping markdown fences.

    kotlin-lsp emits FOUR backticks, not three, so a fixed "```" replace left a
    stray backtick behind.
    """
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or set(stripped) == {"`"} or stripped.lstrip("`").strip() == "kotlin":
            continue
        yield stripped.strip("`").strip()


def _hover_summary(text: str) -> str:
    """First meaningful line of hover, for the EMPTY message."""
    for line in _strip_fences(text):
        if line:
            return line[:140]
    return ""


def _hover_text(client, uri, pos) -> str:
    hov = client.request("textDocument/hover",
                         {"textDocument": {"uri": uri}, "position": pos}, timeout=120)
    contents = (hov or {}).get("contents") or {}
    if isinstance(contents, dict):
        return contents.get("value", "")
    if isinstance(contents, list):
        return " ".join(str(c) for c in contents)
    return str(contents)


def execute(client, verb: str, symbol: str, repo: str, file_hint, at=None):
    """Returns (exit_code, output_text).

    `at` is (rel_path, line0, char0) and bypasses name resolution entirely.
    Needed because workspace/symbol does NOT index local variables, so a local
    like `val navigator` is unreachable by name and must be addressed by position.
    """
    t0 = time.time()

    if at is not None:
        rel_path, line0, char0 = at
        abs_path = os.path.join(repo, rel_path)
        if not os.path.exists(abs_path):
            # Caller error, NOT a fact about the code. Reporting this as
            # EXIT_UNKNOWN made a path typo read as "kotlin-lsp cannot resolve
            # this symbol".
            return EXIT_ERROR, (
                f"No such file: {rel_path}\n"
                f"--at takes a path relative to the repo root ({repo}).\n"
                "This is a bad argument, not a statement about the symbol.")
        return _at_position(client, verb, symbol, repo, abs_path, line0, char0, t0)

    raw = client.request("workspace/symbol", {"query": symbol}, timeout=180)
    candidates = resolve.parse_workspace_symbols(raw, repo)

    if verb == "symbols":
        if not candidates:
            return EXIT_UNKNOWN, resolve.render_candidates([])
        results = [
            fmt.Result(c.path, c.line + 1, c.char + 1,
                       c.name + (f"  [{c.container}]" if c.container else ""), False)
            for c in candidates
        ]
        return EXIT_OK, fmt.render(results, time.time() - t0, repo)

    chosen, alternatives = resolve.pick(candidates, symbol, file_hint)
    if chosen is None:
        # No candidates at all is "not found" (3), not "ambiguous" (2). Exit 2
        # tells the caller to narrow with --file, which is nonsense for an
        # empty list.
        if not alternatives:
            return EXIT_UNKNOWN, resolve.render_candidates([])
        return EXIT_AMBIGUOUS, resolve.render_candidates(alternatives)

    return _at_position(client, verb, symbol, repo,
                        os.path.join(repo, chosen.path), chosen.line, chosen.char, t0)


def _at_position(client, verb, symbol, repo, abs_path, line0, char0, t0):
    uri = "file://" + abs_path
    pos = {"line": line0, "character": char0}
    client.did_open(abs_path)

    # Prove the position resolves before trusting an empty answer (test case C6).
    hover = _hover_text(client, uri, pos)
    if _hover_is_unresolved(hover):
        return EXIT_UNKNOWN, fmt.render_unresolved(symbol)

    if verb == "refs":
        raws = client.request("textDocument/references",
                              {"textDocument": {"uri": uri}, "position": pos,
                               "context": {"includeDeclaration": False}}, timeout=180) or []
    elif verb == "impls":
        raws = client.request("textDocument/implementation",
                              {"textDocument": {"uri": uri}, "position": pos}, timeout=180) or []
    elif verb == "defn":
        # definition gives the contract, implementation gives the code that runs (C18).
        defs = client.request("textDocument/definition",
                              {"textDocument": {"uri": uri}, "position": pos}, timeout=180) or []
        impls = client.request("textDocument/implementation",
                               {"textDocument": {"uri": uri}, "position": pos}, timeout=180) or []
        raws = list(defs) + list(impls)
    else:
        prep = client.request("textDocument/prepareCallHierarchy",
                              {"textDocument": {"uri": uri}, "position": pos}, timeout=180) or []
        if not prep:
            return EXIT_UNKNOWN, fmt.render_unresolved(symbol)
        method = ("callHierarchy/incomingCalls" if verb == "callers"
                  else "callHierarchy/outgoingCalls")
        raws = client.request(method, {"item": prep[0]}, timeout=180) or []

    if not raws:
        # Hover succeeded above, so the position IS understood. Reporting this
        # as "could not resolve" threw away the one distinction the probe
        # exists to make.
        return EXIT_UNKNOWN, fmt.render_empty(symbol, verb, _hover_summary(hover))

    return EXIT_OK, fmt.render(fmt.locations_to_results(raws, repo), time.time() - t0, repo)
