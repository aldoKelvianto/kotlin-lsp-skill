"""Health gate — the single most important module in this project.

The shipped kotlin-lsp bundles a stripped JetBrains Runtime with no `jlink`.
AGP's JdkImageTransform needs it, so the Gradle import of any Android project
fails — and it fails SILENTLY: initialize still returns success, capabilities
still advertise referencesProvider, and syntactic queries still work, while
every semantic answer is unreliable.

Nothing serves a query until these checks pass.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

JDK_CANDIDATES = [
    "/Applications/Android Studio.app/Contents/jbr/Contents/Home",
    "/opt/homebrew/opt/openjdk/libexec/openjdk.jdk/Contents/Home",
]

REMEDY_KMP = (
    "This looks like a Kotlin Multiplatform project.\n"
    "kotlin-lsp does NOT index KMP source sets (commonMain, androidMain, iosMain,\n"
    "...). Only plain src/main modules are covered. The failure is silent: by-name\n"
    "queries return 'not found', and cross-module references are omitted from an\n"
    "otherwise confident, exit-0 answer — a believable undercount.\n"
    "Verified on skydoves/pokedex-kmp: a cross-module reference query returned 1 of 4\n"
    "real references, with exit 0.\n"
    "Use grep or codegraph on this repo. To override anyway: export LSP_ALLOW_KMP=1"
)

REMEDY_JDK = (
    "No JDK containing `jlink` was found. kotlin-lsp bundles a stripped JBR\n"
    "without it, and AGP's JdkImageTransform needs it — without this the Gradle\n"
    "import fails SILENTLY and every semantic answer is wrong.\n"
    "Fix: export LSP_GRADLE_JAVA_HOME=/path/to/a/full/jdk"
)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def find_jdk_with_jlink():
    override = os.environ.get("LSP_GRADLE_JAVA_HOME")
    candidates = [override] if override else list(JDK_CANDIDATES)
    if not override:
        try:
            found = subprocess.run(["/usr/libexec/java_home"], capture_output=True,
                                   text=True, timeout=10)
            if found.returncode == 0:
                candidates.append(found.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    for home in candidates:
        if home and os.path.exists(os.path.join(home, "bin", "jlink")):
            return home
    return None


def find_kmp_source_sets(repo: str, limit: int = 4):
    """Return up to `limit` KMP source-set dirs found under `repo`.

    Cheap directory walk — presence of any `src/commonMain` (or a platform
    source set) is enough to know the workspace symbol index will be blind
    to most of the code.
    """
    names = ("commonMain", "commonTest", "androidMain", "iosMain",
             "desktopMain", "jvmMain", "jsMain", "wasmJsMain", "nativeMain")
    found = []
    skip = {".git", "build", ".gradle", ".idea", ".codegraph", "node_modules"}
    for dirpath, dirs, _files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in skip]
        if os.path.basename(dirpath) == "src":
            for d in sorted(dirs):
                if d in names:
                    found.append(os.path.relpath(os.path.join(dirpath, d), repo))
                    if len(found) >= limit:
                        return found
    return found


def check_kmp(repo: str) -> Check:
    if os.environ.get("LSP_ALLOW_KMP") == "1":
        return Check("kmp", True, "KMP check overridden by LSP_ALLOW_KMP=1 — answers may undercount.")
    found = find_kmp_source_sets(repo)
    if not found:
        return Check("kmp", True, "no Kotlin Multiplatform source sets found.")
    return Check("kmp", False, f"found {', '.join(found)}\n{REMEDY_KMP}")


def parse_import_log(text: str):
    """Returns (healthy, reason). A failure marker always wins over a success marker."""
    if "jlink executable" in text and "does not exist" in text:
        return False, ("Gradle import failed: jlink missing from the JDK given to Gradle.\n"
                       + REMEDY_JDK)
    if "FAILURE: Build completed" in text or "BUILD FAILED" in text:
        return False, "Gradle import failed — see intellij-server.log for the stack trace."
    if "BUILD SUCCESSFUL" in text:
        return True, "BUILD SUCCESSFUL found in import log."
    return False, "No 'BUILD SUCCESSFUL' marker in the import log — import may be incomplete."


def _read_log(system_path: str) -> str:
    log = Path(system_path) / "system" / "log" / "intellij-server.log"
    try:
        return log.read_text(errors="replace")
    except OSError:
        return ""


def run_checks(repo: str, system_path: str, probe_fn):
    checks = []

    jdk = find_jdk_with_jlink()
    checks.append(Check("jdk", jdk is not None, jdk or REMEDY_JDK))

    checks.append(check_kmp(repo))

    healthy, reason = parse_import_log(_read_log(system_path))
    checks.append(Check("import", healthy, reason))

    try:
        hover = probe_fn() or ""
    except Exception as exc:  # noqa: BLE001
        hover = ""
        _ = exc
    text = hover.strip()
    checks.append(Check(
        "probe",
        bool(text),
        text[:120] if text else "Probe symbol did not resolve — semantic resolution is not live.",
    ))
    return checks


def all_ok(checks) -> bool:
    return all(c.ok for c in checks)


def render_checks(checks) -> str:
    return "\n".join(f"[{'ok  ' if c.ok else 'FAIL'}] {c.name}: {c.detail}" for c in checks)
