#!/usr/bin/env python3
"""
Minimal headless LSP client for JetBrains kotlin-lsp.

Built from the sketch in ../../KOTLIN_LSP_HEADLESS_CLIENT_EXAMPLE.md, with the bugs
that sketch warned about actually fixed:

  * a background reader thread that demuxes responses **by JSON-RPC id** instead of
    assuming one in-flight request (the sketch's `return self._read()` would happily
    hand you a `window/logMessage` notification as if it were your answer);
  * handling of **server -> client requests** (`client/registerCapability`,
    `workspace/configuration`, `window/workDoneProgress/create`). kotlin-lsp sends
    these during startup and blocks waiting for a reply; the sketch never answers
    them, which deadlocks the handshake;
  * a real `capabilities` payload — kotlin-lsp gates `references`, `callHierarchy`
    and `implementation` on the client declaring support for them;
  * `rootUri` + `rootPath` + `workspaceFolders` all supplied, since different
    versions read different ones;
  * proper URI encoding, and reading exactly Content-Length **bytes** (not chars).

Stdlib only, no third-party deps.
"""

from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

LOG = sys.stderr


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=LOG, flush=True)


def path_to_uri(path: str) -> str:
    return "file://" + urllib.parse.quote(os.path.abspath(path))


def uri_to_path(uri: str) -> str:
    if uri.startswith("file://"):
        return urllib.parse.unquote(uri[len("file://"):])
    return uri


class LspError(RuntimeError):
    pass


def frame_message(payload: dict) -> bytes:
    """Content-Length must count BYTES, not characters."""
    body = json.dumps(payload).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def parse_headers(lines) -> dict:
    headers = {}
    for line in lines:
        text = line.decode("utf-8", "replace").strip() if isinstance(line, bytes) else line.strip()
        if not text:
            continue
        key, _, value = text.partition(":")
        headers[key.strip().lower()] = value.strip()
    return headers


class SocketTransport:
    """TCP transport, so many short-lived CLI calls can share one long-lived daemon.

    stdio cannot do this: it binds the server's lifetime to one parent process.
    """

    def __init__(self, host: str, port: int, timeout: float = 300.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self._buf = b""

    def read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("server closed connection")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def readline(self) -> bytes:
        while b"\r\n" not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                return b""
            self._buf += chunk
        line, self._buf = self._buf.split(b"\r\n", 1)
        return line + b"\r\n"

    def write(self, data: bytes) -> None:
        self.sock.sendall(data)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class PipeTransport:
    """stdio transport, kept so the original PoC harness still runs unchanged."""

    def __init__(self, proc):
        self.proc = proc

    def read_exact(self, n: int) -> bytes:
        chunks, remaining = [], n
        while remaining > 0:
            chunk = self.proc.stdout.read(remaining)
            if not chunk:
                raise ConnectionError("server closed stdout")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def readline(self) -> bytes:
        return self.proc.stdout.readline()

    def write(self, data: bytes) -> None:
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def close(self) -> None:
        pass


class LspClient:
    def __init__(self, transport, proc=None, stderr_file=None):
        self.transport = transport
        self.proc = proc
        self._stderr_file = stderr_file
        self._next_id = 1
        self._id_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self._pending_lock = threading.Lock()
        self.notifications: list[dict] = []
        # Progress tokens the server has opened and not yet ended. Used to tell
        # "still indexing" apart from "idle".
        self.active_progress: dict[str, str] = {}
        self.last_progress_change = time.time()
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    # ---------- wire protocol ----------

    def _write(self, payload: dict) -> None:
        data = frame_message(payload)
        with self._write_lock:
            self.transport.write(data)

    def _read_message(self) -> dict | None:
        raw_lines = []
        while True:
            line = self.transport.readline()
            if not line:
                return None  # EOF
            if line.strip() == b"":
                break
            raw_lines.append(line)
        headers = parse_headers(raw_lines)
        if "content-length" not in headers:
            return None
        try:
            return json.loads(self.transport.read_exact(int(headers["content-length"])).decode("utf-8"))
        except ConnectionError:
            return None

    def _read_loop(self) -> None:
        while not self._closed:
            try:
                msg = self._read_message()
            except Exception as exc:  # noqa: BLE001
                log(f"reader thread error: {exc!r}")
                break
            if msg is None:
                log("server stdout closed (EOF)")
                break
            if "id" in msg and "method" not in msg:
                self._deliver_response(msg)
            elif "id" in msg and "method" in msg:
                self._handle_server_request(msg)
            else:
                self._handle_notification(msg)
        # Unblock anyone still waiting.
        with self._pending_lock:
            for q in self._pending.values():
                q.put({"error": {"code": -1, "message": "server closed connection"}})

    def _deliver_response(self, msg: dict) -> None:
        with self._pending_lock:
            q = self._pending.pop(msg["id"], None)
        if q is not None:
            q.put(msg)
        else:
            log(f"unmatched response for id={msg['id']}")

    def _handle_server_request(self, msg: dict) -> None:
        """kotlin-lsp blocks on these during startup; a client that ignores them hangs."""
        method = msg["method"]
        if method == "workspace/configuration":
            items = msg.get("params", {}).get("items", [])
            result = [None] * len(items)
        elif method in (
            "client/registerCapability",
            "client/unregisterCapability",
            "window/workDoneProgress/create",
        ):
            result = None
        elif method == "workspace/applyEdit":
            result = {"applied": False}
        elif method == "window/showMessageRequest":
            result = None
        else:
            log(f"unhandled server->client request: {method} (replying null)")
            result = None
        self._write({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def _handle_notification(self, msg: dict) -> None:
        method = msg.get("method", "")
        self.notifications.append(msg)
        if method == "$/progress":
            params = msg.get("params", {})
            token = str(params.get("token"))
            value = params.get("value", {}) or {}
            kind = value.get("kind")
            if kind == "begin":
                self.active_progress[token] = value.get("title", "")
                self.last_progress_change = time.time()
                log(f"  progress begin: {value.get('title', '')}")
            elif kind == "end":
                title = self.active_progress.pop(token, "")
                self.last_progress_change = time.time()
                log(f"  progress end:   {title}")
            else:
                self.last_progress_change = time.time()
        elif method == "window/logMessage":
            text = msg.get("params", {}).get("message", "")
            if any(w in text.lower() for w in ("error", "exception", "fail")):
                log(f"  server log: {text[:300]}")

    # ---------- public API ----------

    def request(self, method: str, params: dict, timeout: float = 120.0) -> dict:
        with self._id_lock:
            msg_id = self._next_id
            self._next_id += 1
        q: queue.Queue = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending[msg_id] = q
        self._write({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            with self._pending_lock:
                self._pending.pop(msg_id, None)
            raise LspError(f"timeout after {timeout}s waiting for {method}") from None
        if "error" in msg:
            raise LspError(f"{method} -> error {json.dumps(msg['error'])[:500]}")
        return msg.get("result")

    def notify(self, method: str, params: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def wait_until_quiet(self, quiet_for: float = 20.0, max_wait: float = 900.0) -> float:
        """Block until no $/progress activity for `quiet_for` seconds."""
        start = time.time()
        while time.time() - start < max_wait:
            idle = time.time() - self.last_progress_change
            if not self.active_progress and idle >= quiet_for:
                return time.time() - start
            if self.proc is not None and self.proc.poll() is not None:
                raise LspError("server died while indexing")
            time.sleep(1.0)
        log(f"  !! still busy after {max_wait}s: {list(self.active_progress.values())[:5]}")
        return time.time() - start

    def did_open(self, path: str) -> None:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.notify(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": path_to_uri(path),
                    "languageId": "kotlin",
                    "version": 1,
                    "text": text,
                }
            },
        )

    def shutdown(self) -> None:
        self._closed = True
        try:
            self.request("shutdown", {}, timeout=20)
            self.notify("exit", {})
        except Exception:  # noqa: BLE001
            pass
        self.transport.close()
        if self.proc is not None:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self._stderr_file is not None:
            self._stderr_file.close()


def client_capabilities() -> dict:
    """kotlin-lsp gates features on what the client says it supports."""
    return {
        "workspace": {
            "workspaceFolders": True,
            "configuration": True,
            "symbol": {
                "symbolKind": {"valueSet": list(range(1, 27))},
                "dynamicRegistration": True,
            },
            "didChangeWatchedFiles": {"dynamicRegistration": True},
            "applyEdit": True,
        },
        "textDocument": {
            "synchronization": {
                "dynamicRegistration": True,
                "didSave": True,
                "willSave": False,
            },
            "definition": {"dynamicRegistration": True, "linkSupport": True},
            "typeDefinition": {"dynamicRegistration": True, "linkSupport": True},
            "implementation": {"dynamicRegistration": True, "linkSupport": True},
            "references": {"dynamicRegistration": True},
            "documentSymbol": {
                "dynamicRegistration": True,
                "hierarchicalDocumentSymbolSupport": True,
                "symbolKind": {"valueSet": list(range(1, 27))},
            },
            "callHierarchy": {"dynamicRegistration": True},
            "typeHierarchy": {"dynamicRegistration": True},
            "hover": {"dynamicRegistration": True, "contentFormat": ["markdown", "plaintext"]},
            "rename": {"dynamicRegistration": True, "prepareSupport": True},
            "publishDiagnostics": {"relatedInformation": True},
        },
        "window": {
            "workDoneProgress": True,
            "showMessage": {},
        },
        "general": {
            "positionEncodings": ["utf-16"],
        },
    }


# kotlin-lsp bundles a *stripped* JetBrains Runtime (`-nomod`) that has no `jlink`.
# AGP's JdkImageTransform shells out to jlink to build the android JDK image, so the
# Gradle import of any AGP project dies with
#   IllegalArgumentException: jlink executable .../libexec/jbr/Contents/Home/bin/jlink does not exist
# unless we hand the Gradle Tooling API a full JDK via JAVA_HOME. Android Studio's own
# JBR is a full one and is the JDK this project is normally built with.
GRADLE_JDK_CANDIDATES = [
    "/Applications/Android Studio.app/Contents/jbr/Contents/Home",
    "/opt/homebrew/opt/openjdk/libexec/openjdk.jdk/Contents/Home",
]


def find_gradle_jdk() -> str | None:
    override = os.environ.get("LSP_GRADLE_JAVA_HOME")
    candidates = [override] if override else GRADLE_JDK_CANDIDATES
    for home in candidates:
        if home and os.path.exists(os.path.join(home, "bin", "jlink")):
            return home
    return None


def start_server(repo_root: str, system_path: str, stderr_path: str) -> LspClient:
    cmd = ["kotlin-lsp", "--stdio", "--system-path", system_path, "--log-level", "INFO"]
    env = dict(os.environ)
    jdk = find_gradle_jdk()
    if jdk:
        env["JAVA_HOME"] = jdk
        env["PATH"] = os.path.join(jdk, "bin") + os.pathsep + env.get("PATH", "")
        log(f"JAVA_HOME for Gradle import -> {jdk}")
    else:
        log("!! no JDK with jlink found; AGP import will likely fail")
    log(f"spawning: {' '.join(cmd)}")
    stderr_file = open(stderr_path, "wb")
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=stderr_file, cwd=repo_root, env=env,
    )
    return LspClient(PipeTransport(proc), proc=proc, stderr_file=stderr_file)


def initialize(client: LspClient, repo_root: str, timeout: float) -> tuple[dict, float]:
    root_uri = path_to_uri(repo_root)
    t0 = time.time()
    result = client.request(
        "initialize",
        {
            "processId": os.getpid(),
            "clientInfo": {"name": "nia-lsp-poc", "version": "0.1"},
            "locale": "en",
            "rootPath": repo_root,
            "rootUri": root_uri,
            "workspaceFolders": [{"uri": root_uri, "name": os.path.basename(repo_root)}],
            "capabilities": client_capabilities(),
            "initializationOptions": {},
            "trace": "off",
        },
        timeout=timeout,
    )
    elapsed = time.time() - t0
    client.notify("initialized", {})
    return result, elapsed
