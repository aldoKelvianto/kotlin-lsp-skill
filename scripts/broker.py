"""The broker: owns kotlin-lsp and its ONE persistent LSP connection.

Why this exists: kotlin-lsp tears down its project kernel whenever a client
disconnects ("shutting down kernel ... Client disconnected"), even with
--multi-client. The process survives; its usable state does not. So the first
query works and every later one fails with 'server closed connection'.

The fix is to never disconnect. This process connects once, initializes once,
and holds that session open. Short-lived `query.py` calls talk to it over a
Unix socket instead.

The accept loop is single-threaded on purpose: one daemon, one execution at a
time. Concurrent callers queue rather than racing.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts import doctor, state, verbs
from scripts.lsp_client import LspClient, SocketTransport, client_capabilities, log


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _spawn_lsp(repo: str, port: int, system: str) -> subprocess.Popen:
    env = dict(os.environ)
    jdk = doctor.find_jdk_with_jlink()
    if jdk:
        env["JAVA_HOME"] = jdk
        env["PATH"] = os.path.join(jdk, "bin") + os.pathsep + env.get("PATH", "")
    os.makedirs(system, exist_ok=True)
    out = open(os.path.join(system, "daemon-stdout.log"), "wb")
    return subprocess.Popen(
        ["kotlin-lsp", "--socket", f"127.0.0.1:{port}", "--multi-client",
         "--system-path", system, "--log-level", "INFO"],
        cwd=repo, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
        env=env, start_new_session=True,
    )


def _connect(port: int, timeout: float = 180.0) -> LspClient:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            return LspClient(SocketTransport("127.0.0.1", port))
        except OSError as exc:
            last = exc
            time.sleep(1.0)
    raise RuntimeError(f"could not connect to kotlin-lsp on port {port}: {last!r}")


def _probe_kotlin_file(repo: str):
    """Pick a .kt file from the LARGEST source directory.

    The old version took the alphabetically first .kt file anywhere, which on
    pokedex-kmp landed in `baselineprofile` — a trivial module that resolves
    fine while the rest of the project does not. The probe then certified a
    workspace whose real code was invisible.
    """
    by_dir = {}
    for dirpath, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in (".git", "build", ".gradle", ".idea")]
        kts = [f for f in sorted(files) if f.endswith(".kt")]
        if kts:
            by_dir[dirpath] = kts
    if not by_dir:
        return None

    def rank(d):
        # Prefer real application code: not tests, not the build's own plugins.
        norm = d.replace(os.sep, "/")
        is_test = "/src/test/" in norm or "/src/androidTest/" in norm or "Test/" in norm
        is_build = "/build-logic/" in norm or "/buildSrc/" in norm
        return (0 if is_build else 1, 0 if is_test else 1, len(by_dir[d]))

    best = max(by_dir, key=rank)
    return os.path.join(best, by_dir[best][0])


def _make_probe(client: LspClient, repo: str):
    def probe() -> str:
        path = _probe_kotlin_file(repo)
        if not path:
            return ""
        uri = "file://" + path
        client.did_open(path)
        time.sleep(2)
        syms = client.request("textDocument/documentSymbol",
                              {"textDocument": {"uri": uri}}, timeout=120)
        if not syms:
            return ""
        rng = syms[0].get("selectionRange") or syms[0].get("range") or {}
        pos = rng.get("start", {"line": 0, "character": 0})
        hov = client.request("textDocument/hover",
                             {"textDocument": {"uri": uri}, "position": pos}, timeout=120)
        contents = (hov or {}).get("contents") or {}
        return contents.get("value", "") if isinstance(contents, dict) else str(contents)
    return probe


def _send(conn: socket.socket, payload: dict) -> None:
    body = json.dumps(payload).encode("utf-8")
    conn.sendall(len(body).to_bytes(4, "big") + body)


def _recv(conn: socket.socket):
    header = b""
    while len(header) < 4:
        chunk = conn.recv(4 - len(header))
        if not chunk:
            return None
        header += chunk
    length = int.from_bytes(header, "big")
    body = b""
    while len(body) < length:
        chunk = conn.recv(length - len(body))
        if not chunk:
            return None
        body += chunk
    return json.loads(body.decode("utf-8"))


def serve(repo: str) -> int:
    system = str(state.system_path(repo))
    sock_path = str(state.state_path(repo).with_suffix(".sock"))
    if os.path.exists(sock_path):
        os.unlink(sock_path)

    port = _free_port()
    log(f"spawning kotlin-lsp on port {port}")
    lsp_proc = _spawn_lsp(repo, port, system)
    client = _connect(port)

    root = "file://" + repo
    result = client.request("initialize", {
        "processId": os.getpid(),
        "clientInfo": {"name": "kotlin-lsp-skill", "version": "0.1"},
        "rootPath": repo, "rootUri": root,
        "workspaceFolders": [{"uri": root, "name": os.path.basename(repo)}],
        "capabilities": client_capabilities(), "initializationOptions": {}, "trace": "off",
    }, timeout=900)
    client.notify("initialized", {})
    version = (result.get("serverInfo") or {}).get("version", "unknown")

    log("waiting for project import to settle...")
    client.wait_until_quiet(quiet_for=30, max_wait=900)

    checks = doctor.run_checks(repo, system, _make_probe(client, repo))
    print(doctor.render_checks(checks), flush=True)
    health = "ok" if doctor.all_ok(checks) else "unhealthy"

    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(sock_path)
    listener.listen(16)

    st = state.write_state(repo, os.getpid(), port, health, version)
    # record the LSP child so `stop` can reap it too
    payload = json.loads(st.read_text())
    payload["lsp_pid"] = lsp_proc.pid
    payload["socket"] = sock_path
    st.write_text(json.dumps(payload, indent=2))

    log(f"broker ready — {version}, health {health}, socket {sock_path}")

    def shutdown(_signum=None, _frame=None):
        log("broker shutting down")
        try:
            listener.close()
            os.unlink(sock_path)
        except OSError:
            pass
        try:
            client.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            os.killpg(os.getpgid(lsp_proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        state.clear_state(repo)
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    # Single-threaded on purpose: one execution at a time.
    while True:
        conn, _ = listener.accept()
        try:
            req = _recv(conn)
            if req is None:
                continue
            if req.get("action") == "ping":
                _send(conn, {"exit": 0, "output": "pong", "health": health})
                continue
            at = req.get("at")
            code, text = verbs.execute(client, req["verb"], req["symbol"],
                                       repo, req.get("file_hint"),
                                       at=tuple(at) if at else None)
            _send(conn, {"exit": code, "output": text})
        except Exception as exc:  # noqa: BLE001
            try:
                _send(conn, {"exit": verbs.EXIT_ERROR, "output": f"broker error: {exc!r}"})
            except OSError:
                pass
        finally:
            conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    args = ap.parse_args()
    return serve(os.path.abspath(args.repo))


if __name__ == "__main__":
    sys.exit(main())
