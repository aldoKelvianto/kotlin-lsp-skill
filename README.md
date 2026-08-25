# kotlin-lsp-skill

A Claude Code Skill that gives an AI agent **type-aware code search** for Kotlin/Android
projects, backed by JetBrains [`kotlin-lsp`](https://github.com/Kotlin/kotlin-lsp) — for the
specific questions where `grep` is not merely imprecise but *structurally incapable* of a
correct answer.

> **Status: proof of concept.** Tested on macOS against one repo (Now in Android, 60 Gradle
> modules). Not production software. See [Limitations](#limitations).

## Why

Grep cannot tell two overloads apart, has no scope awareness, matches commented-out code, and
cannot follow dynamic dispatch. Measured on Now in Android:

| Question | grep | this tool | Tree-sitter graph |
|---|---|---|---|
| Reads of the property `isOffline` | 7 hits — 2 different symbols + a comment | **3** ✅ | 0 |
| Usages of a local `val navigator` | n/a — no scope | **8** ✅ | no node at all |
| Is `TestTopicsRepository` safe to delete? | 9 (incl. declaration) | **8** ✅ | 4 ❌ |
| Usages of `DarkThemeConfig.DARK` | 12 — misses `when` branches | **22** ✅ | 0 |
| Where is the Room-generated DAO impl? | not in source | **`TopicDao_Impl.kt`** ✅ | not indexed |

That last Tree-sitter row is the dangerous one: for a delete decision it returned a plausible
**non-zero undercount**, which is far more likely to be believed than a zero.

These numbers come from 23 cases run by hand against Now in Android during development, with
every expected count established before either tool ran. The raw capture is not included in
this repo — it is research notes, not something an installer needs.

## Requirements

| | |
|---|---|
| Python | 3.9+ (stdlib only — works with macOS system `python3`) |
| `kotlin-lsp` | `brew install JetBrains/utils/kotlin-lsp` — tested against `LS-262.9593.0` |
| A JDK **containing `jlink`** | see below — not optional for Android projects |

### ⚠️ The `jlink` trap

The Homebrew formula bundles a *stripped* JetBrains Runtime with **no `jlink` binary**. AGP's
`JdkImageTransform` needs it, so the Gradle import of **any** Android project fails — and it
fails **silently**: `initialize` still returns success, capabilities still advertise
`referencesProvider: true`, and syntactic queries still work, while every semantic answer is
unreliable. Only the server's own log reveals it.

`doctor.py` probes for a JDK with `jlink` (Android Studio's bundled JBR, then Homebrew's
`openjdk`) and **refuses to serve queries** if the import did not reach `BUILD SUCCESSFUL`.
Override with:

```bash
export LSP_GRADLE_JAVA_HOME=/path/to/a/full/jdk
```

## Install

```bash
git clone <this repo> ~/.claude/skills/kotlin-lsp-skill
```

Restart Claude Code. The skill appears as `kotlin-lsp-skill`.

## Usage — through Claude

Normally you do not run anything yourself. From inside an Android project, just ask:

> "Index this project with kotlin-lsp"
> "Who actually calls `syncWith`?"
> "Is `LegacyMapper` safe to delete?"
> "Stop the kotlin-lsp daemon"

Claude reads [`SKILL.md`](SKILL.md), decides whether the question is one grep would get wrong,
and runs the right command. The routing judgment — when to use this versus grep — is most of
the value and lives in `SKILL.md`.

## Usage — directly

Run from the project directory; `--repo` defaults to the working directory.

```bash
KLSP=~/.claude/skills/kotlin-lsp-skill/scripts

python3 $KLSP/daemon.py start         # once per project — blocks during Gradle import
python3 $KLSP/query.py refs  TestTopicsRepository
python3 $KLSP/query.py impls Result --file core/common
python3 $KLSP/query.py refs  navigator --at app/src/main/.../NiaApp.kt:160:9
python3 $KLSP/daemon.py status        # health, memory
python3 $KLSP/daemon.py stop          # frees 2-4 GB
```

Six verbs: `symbols` `refs` `impls` `defn` `callers` `callees`.
Exit codes: `0` results, `2` ambiguous, `3` no trustworthy answer, `4` daemon not running,
`5` bad argument.

## How it works

```
query.py  ──unix socket──▶  broker.py  ──tcp──▶  kotlin-lsp
 (thin CLI)                (owns the ONE           (JVM, 2-4 GB)
                            LSP connection)
```

The broker exists because **kotlin-lsp tears down its project kernel on every client
disconnect**, even with `--multi-client`. The process survives; its usable state does not, so
the first query works and every later one fails with `server closed connection`. Serialising
does not help — the disconnect itself is the problem. The broker connects once, initializes
once, and never disconnects. Its accept loop is single-threaded: one daemon, one query at a
time, concurrent callers queue.

| Module | Responsibility |
|---|---|
| `scripts/lsp_client.py` | JSON-RPC framing, id-demuxing reader thread, socket + pipe transports |
| `scripts/broker.py` | Owns kotlin-lsp and the single LSP session; serves a Unix socket |
| `scripts/daemon.py` | `start` / `stop` / `status` |
| `scripts/doctor.py` | Health gate — the `jlink` check lives here |
| `scripts/verbs.py` | The six verbs |
| `scripts/resolve.py` | Name→position; reports ambiguity instead of guessing |
| `scripts/format.py` | Compact output, `jar://` filtering, `UNRESOLVED`/`EMPTY` sentinels |

## Testing

```bash
python3 -m unittest discover -s tests -t .     # 65 unit tests, no daemon needed
```

Pure logic only — no daemon, no Gradle, no network. Runs in well under a second.

## Limitations

- **PoC quality.** One repo, macOS only, one `kotlin-lsp` version.
- **2–4 GB resident** while the daemon runs.
- **Blocking cold start** per project, scaling with project size — under a minute for a small
  app, several minutes for a large multi-module one. There is no persistent index to reuse:
  kotlin-lsp's `--system-path` turned out to hold logs, not an index (4 KB), so every start
  re-imports from scratch.
- **Search only.** No rename, no diagnostics — both are real `kotlin-lsp` strengths this
  deliberately omits, and the obvious v2.
- **Local variables need `--at`**; `workspace/symbol` does not index them.
- **No Kotlin Multiplatform.** `daemon.py start` refuses any repo containing `src/commonMain`
  and friends. kotlin-lsp does not index KMP source sets and fails *silently*: on
  `skydoves/pokedex-kmp` a cross-module `refs` returned **1 of 4** real references with exit 0.
  Override with `LSP_ALLOW_KMP=1` if you know what you are doing.
- **Known blind spot:** lambda parameters typed by a generic DSL builder
  (`entry<TopicNavKey> { key -> }`) do not resolve. The server reports `key: ERROR`. Common in
  Compose and Navigation3 code.
- **An empty answer is never printed as a bare zero.** It comes back labelled `UNRESOLVED`
  (position does not resolve) or `EMPTY` (resolved, but nothing returned) — and `EMPTY` is
  still not a confirmed zero. Both exit 3 and both say to confirm with grep.

## License

Apache 2.0.
