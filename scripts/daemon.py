"""Daemon lifecycle: supervises the broker, which owns kotlin-lsp.

  daemon.py start   spawn the broker detached, block until it reports ready
  daemon.py status  liveness, health, memory
  daemon.py stop    terminate broker and kotlin-lsp, clean up state
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts import doctor, state

# Absolute path to this file, so the hints below work from the user's project
# directory (where queries run) rather than only from the skill directory.
DAEMON_PY = os.path.abspath(__file__)

BROKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "broker.py")


class DaemonNotRunning(RuntimeError):
    pass


def _rss_gb(pid: int):
    """Largest RSS in the process tree rooted at `pid`, in GB.

    The JVM that actually holds the analysis kernel is a GRANDCHILD of the
    recorded lsp_pid (kotlin-lsp is a launcher). Reading RSS off the launcher
    alone always reported ~0.0 GB, which hid the single best signal that an
    import never really loaded the project.
    """
    try:
        out = subprocess.run(["ps", "-eo", "pid=,ppid=,rss="],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    children, rss = {}, {}
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        try:
            cpid, ppid, kb = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        children.setdefault(ppid, []).append(cpid)
        rss[cpid] = kb
    if pid not in rss:
        return None
    best, stack, seen = 0, [pid], set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        best = max(best, rss.get(cur, 0))
        stack.extend(children.get(cur, []))
    return best / 1024 / 1024


def start(repo: str) -> int:
    existing = state.read_state(repo)
    if existing and state.is_alive(existing["pid"]):
        print(f"already running (broker pid {existing['pid']}, health {existing['health']})")
        return 0 if existing.get("health") == "ok" else 1

    kmp = doctor.check_kmp(repo)
    if not kmp.ok:
        print(doctor.render_checks([kmp]), file=sys.stderr)
        return 1

    state.clear_state(repo)
    system = state.system_path(repo)
    system.mkdir(parents=True, exist_ok=True)
    broker_log = open(system / "broker.log", "wb")

    print("starting kotlin-lsp broker")
    print("this blocks while Gradle imports the project — expect anything from "
          "under a minute to several minutes, depending on project size...")
    proc = subprocess.Popen(
        [sys.executable, BROKER, "--repo", repo],
        stdin=subprocess.DEVNULL, stdout=broker_log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )

    deadline = time.time() + 960
    while time.time() < deadline:
        if proc.poll() is not None:
            print("broker exited during startup; last lines of its log:\n", file=sys.stderr)
            print((system / "broker.log").read_text(errors="replace")[-2500:], file=sys.stderr)
            return 1
        st = state.read_state(repo)
        if st and st.get("socket") and os.path.exists(st["socket"]):
            print()
            print((system / "broker.log").read_text(errors="replace")
                  .split("waiting for project import")[-1].split("broker ready")[0].strip()
                  or "(see broker.log)")
            if st.get("health") != "ok":
                print("\nBroker started but UNHEALTHY — queries will refuse to run.")
                return 1
            print(f"\nready. {st.get('kotlin_lsp_version')}, broker pid {st['pid']}")
            print(f"stop with: python3 {DAEMON_PY} stop")
            return 0
        time.sleep(1.0)
    print("timed out waiting for the broker to become ready", file=sys.stderr)
    return 1


def stop(repo: str) -> int:
    st = state.read_state(repo)
    if not st:
        print("no daemon recorded for this repo")
        return 0
    for key in ("pid", "lsp_pid"):
        pid = st.get(key)
        if not pid or not state.is_alive(pid):
            continue
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for _ in range(20):
            if not state.is_alive(pid):
                break
            time.sleep(0.5)
        if state.is_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    sock = st.get("socket")
    if sock and os.path.exists(sock):
        try:
            os.unlink(sock)
        except OSError:
            pass
    state.clear_state(repo)
    print(f"stopped (broker {st.get('pid')}, kotlin-lsp {st.get('lsp_pid')})")
    return 0


def status(repo: str) -> int:
    st = state.read_state(repo)
    if not st:
        print("not running")
        return 1
    if not state.is_alive(st["pid"]):
        print(f"DEAD (stale state) — broker pid {st['pid']}. Run `daemon.py stop` to clean up.")
        return 1
    mem = _rss_gb(st.get("lsp_pid") or st["pid"])
    # No threshold warning here: resident size tracks project size, so a small
    # single-module app legitimately sits far below a 60-module one. The number
    # is reported accurately; interpreting it is the reader's job.
    memtxt = f", {mem:.2f} GB resident" if mem is not None else ""
    print(f"running — {st.get('kotlin_lsp_version', '?')}, broker pid {st['pid']}, "
          f"kotlin-lsp pid {st.get('lsp_pid')}, health {st['health']}, "
          f"since {st['started_at']}{memtxt}")
    return 0 if st.get("health") == "ok" else 1


def socket_path(repo: str) -> str:
    st = state.read_state(repo)
    if not st or not state.is_alive(st["pid"]) or not st.get("socket"):
        raise DaemonNotRunning(
            "No kotlin-lsp daemon for this repo.\n"
            f"  python3 {DAEMON_PY} start\n"
            "Run it from the project directory. The Gradle import can take several\n"
            "minutes on a large project. For a one-off lookup, use grep instead."
        )
    if st.get("health") != "ok":
        raise DaemonNotRunning(
            "Daemon is UNHEALTHY — answers would be unreliable.\n"
            f"  python3 {DAEMON_PY} status"
        )
    return st["socket"]


def main() -> int:
    ap = argparse.ArgumentParser(description="kotlin-lsp daemon lifecycle")
    ap.add_argument("action", choices=["start", "stop", "status"])
    ap.add_argument("--repo", default=os.getcwd())
    args = ap.parse_args()
    repo = os.path.abspath(args.repo)
    return {"start": start, "stop": stop, "status": status}[args.action](repo)


if __name__ == "__main__":
    sys.exit(main())
