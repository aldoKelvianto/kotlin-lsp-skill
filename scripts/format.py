"""Pure rendering and filtering. No LSP, no I/O — trivially testable."""
from __future__ import annotations

import os
import urllib.parse
from dataclasses import dataclass


@dataclass
class Result:
    path: str
    line: int   # 1-based, for display
    col: int    # 1-based, for display
    detail: str
    generated: bool


def uri_to_path(uri: str) -> str:
    if uri.startswith("file://"):
        return urllib.parse.unquote(uri[len("file://"):])
    return uri


def is_jar(uri: str) -> bool:
    return uri.startswith("jar:")


def is_generated(path: str) -> bool:
    return "/build/generated/" in path.replace(os.sep, "/")


def _rel(path: str, repo: str) -> str:
    repo = os.path.abspath(repo)
    return os.path.relpath(path, repo) if path.startswith(repo) else path


def locations_to_results(raw, repo: str):
    """Accepts Location, LocationLink, and CallHierarchy {to|from} shapes."""
    out = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        node = item.get("to") or item.get("from")
        detail = ""
        if node is not None:
            detail = node.get("name", "")
            uri = node.get("uri", "")
            rng = node.get("selectionRange") or node.get("range") or {}
        else:
            uri = item.get("uri") or item.get("targetUri") or ""
            rng = (item.get("range") or item.get("targetSelectionRange")
                   or item.get("targetRange") or {})
        if is_jar(uri):
            continue
        path = uri_to_path(uri)
        start = rng.get("start", {})
        out.append(Result(
            path=_rel(path, repo),
            line=start.get("line", -1) + 1,
            col=start.get("character", -1) + 1,
            detail=detail,
            generated=is_generated(path),
        ))
    out.sort(key=lambda r: (r.path, r.line, r.col))
    return out


def render(results, seconds: float, repo: str) -> str:
    lines = []
    for r in results:
        tag = "  [generated]" if r.generated else ""
        detail = f"  {r.detail}" if r.detail else ""
        lines.append(f"{r.path}:{r.line}:{r.col}{detail}{tag}")
    modules = {r.path.split("/")[0] for r in results if not r.path.startswith("/")}
    noun = "result" if len(results) == 1 else "results"
    lines.append("")
    lines.append(f"{len(results)} {noun} in {len(modules)} top-level dirs ({seconds:.2f}s)")
    return "\n".join(lines)


def render_unresolved(symbol: str) -> str:
    """The position does not resolve at all — hover came back empty."""
    return (
        f"UNRESOLVED — kotlin-lsp could not resolve '{symbol}' at the position found.\n"
        "This is NOT the same as 'no usages'. Known causes: an inferred lambda\n"
        "parameter from a generic DSL builder (test case C6), where the server\n"
        "reports the type as ERROR; or a Kotlin Multiplatform source set, which\n"
        "kotlin-lsp does not index at all.\n"
        "Fall back to grep for this symbol."
    )


def render_empty(symbol: str, verb: str, resolved_as: str = "") -> str:
    """The symbol resolved cleanly, but the server returned nothing.

    Distinct from UNRESOLVED on purpose: the hover probe in verbs.py exists
    precisely to tell these apart, and collapsing them was what made an empty
    KMP answer read as a fact about the code.

    Deliberately NOT reassuring. Test case C6 is a resolved declaration whose
    usages are invisible because they sit inside a DSL lambda the compiler
    typed as ERROR — a clean resolve and a zero that is simply wrong.
    """
    lines = [f"EMPTY — '{symbol}' resolved, but `{verb}` returned no results."]
    if resolved_as:
        lines.append(f"Resolved as: {resolved_as}")
    lines.extend([
        "This is NOT a confirmed zero. kotlin-lsp returns an empty list both",
        "for a genuinely unused symbol and for one whose usages it cannot see —",
        "usages inside a DSL lambda it typed as ERROR (test case C6), or",
        "cross-module references in layouts it indexes only partially.",
        "Check the 'Resolved as' line looks right, then confirm with grep",
        "before acting on this as 'unused'.",
    ])
    return "\n".join(lines)
