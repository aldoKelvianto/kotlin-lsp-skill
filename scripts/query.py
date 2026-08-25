"""Type-aware Kotlin code search. Thin client — the broker does the work.

Exit codes: 0 results  2 ambiguous  3 unknown/unresolved  4 daemon not running
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.daemon import DaemonNotRunning, socket_path
from scripts.verbs import EXIT_NO_DAEMON, VERBS


def _send(conn, payload: dict) -> None:
    body = json.dumps(payload).encode("utf-8")
    conn.sendall(len(body).to_bytes(4, "big") + body)


def _recv(conn):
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


def ask(repo: str, payload: dict, timeout: float = 600.0):
    path = socket_path(repo)
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.settimeout(timeout)
    conn.connect(path)
    try:
        _send(conn, payload)
        return _recv(conn)
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="type-aware Kotlin code search")
    ap.add_argument("verb", choices=VERBS)
    ap.add_argument("symbol")
    ap.add_argument("--file", dest="file_hint", default=None,
                    help="path fragment to disambiguate a name with several matches")
    ap.add_argument("--at", default=None, metavar="FILE:LINE:COL",
                    help="address by position instead of name (1-based, as your editor "
                         "shows it). Required for LOCAL VARIABLES, which workspace/symbol "
                         "does not index.")
    ap.add_argument("--repo", default=os.getcwd())
    args = ap.parse_args()
    at = None
    if args.at:
        try:
            path, line, col = args.at.rsplit(":", 2)
            at = [path, int(line) - 1, int(col) - 1]
        except ValueError:
            print("--at must look like path/to/File.kt:LINE:COL", file=sys.stderr)
            return 5
    try:
        reply = ask(os.path.abspath(args.repo),
                    {"verb": args.verb, "symbol": args.symbol,
                     "file_hint": args.file_hint, "at": at})
    except DaemonNotRunning as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_NO_DAEMON
    if reply is None:
        print("broker closed the connection without replying", file=sys.stderr)
        return 5
    print(reply["output"])
    return reply["exit"]


if __name__ == "__main__":
    sys.exit(main())
