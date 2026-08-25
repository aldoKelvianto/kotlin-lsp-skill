---
name: kotlin-lsp-skill
description: Type-aware code search for Kotlin/Android projects, backed by JetBrains kotlin-lsp. Use instead of Grep when grep is structurally wrong - overloaded functions, local variables, property or enum reads, method overrides, dynamic dispatch through an interface, safe-delete checks, or finding KSP/Room/Hilt generated implementations. Requires starting a daemon first (a blocking Gradle import, once per project, which can take several minutes on a large project).
---

# kotlin-lsp-skill

Type-aware code search for Kotlin/Android. Answers questions grep cannot answer correctly.

## Invocation

Run every command **from the user's project directory** — `--repo` defaults to the current
working directory, so it never needs to be passed. `$KLSP` below is the skill's own path:

```bash
KLSP=~/.claude/skills/kotlin-lsp-skill/scripts
```

## First: start the daemon

**Do this once when you pick up this skill**, before any query:

```bash
python3 $KLSP/daemon.py status    # exit 0 = ready, 1 = not running
python3 $KLSP/daemon.py start     # if not running; BLOCKS — tell the user first
```

`start` runs a full Gradle import and **blocks until it finishes**. How long depends on the
project: well under a minute for a small single-module app, several minutes for a large
multi-module one. Tell the user it may take a few minutes *before* you run it, rather than
appearing to hang — and do not promise a specific number.

Queries never start the daemon themselves — they exit 4 with a reminder, so a search never
turns into a silent multi-minute hang.

The daemon persists until stopped and holds 2-4 GB. Offer `python3 $KLSP/daemon.py stop`
when the user is done with a project.

One daemon, one query at a time. Concurrent callers queue.

## When to use this instead of Grep

Grep cannot answer these correctly, no matter how good the pattern:

| Question | Why grep fails | Verb |
|---|---|---|
| Which of two overloads does this call site use? | no concept of a signature | `refs --at` |
| Where is this local variable used? | no scope awareness | `refs --at` |
| Who reads this property / enum member? | matches comments and same-named symbols | `refs` |
| Who overrides this interface method? | no type hierarchy | `impls` |
| What are all subtypes of this sealed type? | no type hierarchy | `impls` |
| Which implementation actually runs here? | no dynamic dispatch | `defn` |
| Is this class safe to delete? | over/undercounts | `refs` |
| Where is the Room/Hilt generated impl? | not in source | `impls` |

Measured on Now in Android: `isOffline` returns **7 grep hits spanning two different
symbols plus a commented-out line**. The correct answers are 3 and 2. For
`TestTopicsRepository`, this tool and grep agree on 8; a Tree-sitter graph found 4.

## When NOT to use this — use Grep

- `libs.versions.toml`, `build.gradle.kts`, any build config. This returns nothing; grep is correct.
- Comments, string literals, non-Kotlin files (XML, TOML, Proto).
- You already know the exact text you are looking for.
- The daemon is not running and you need one quick lookup — a multi-minute import to save 0.2s is a bad trade.

If this cannot find something and a `.codegraph/` directory exists, try
`codegraph explore "<question>"` — it is better at "I don't know what it's called yet".

## Usage

```bash
python3 $KLSP/query.py symbols <name>    # find symbols by name
python3 $KLSP/query.py refs    <symbol>  # who references this
python3 $KLSP/query.py impls   <symbol>  # who implements / overrides / subtypes
python3 $KLSP/query.py defn    <symbol>  # declaration + concrete implementations
python3 $KLSP/query.py callers <symbol>  # incoming calls
python3 $KLSP/query.py callees <symbol>  # outgoing calls
```

Pass `--repo <path>` only when working outside the project directory.

**Disambiguating.** If a name has several matches the tool prints the candidates and stops
rather than guessing. Narrow with `--file`:

```bash
python3 $KLSP/query.py impls Result --file core/common
```

**Local variables need `--at`.** `workspace/symbol` does not index locals, so they are
unreachable by name. Address them by position (1-based, as your editor shows it):

```bash
python3 $KLSP/query.py refs navigator --at app/src/main/kotlin/.../NiaApp.kt:160:9
```

Use `--at` for any specific overload too, since a bare name will just report ambiguity.

## Reading the output

```
core/data/.../OfflineFirstTopicsRepository.kt:42:17  OfflineFirstTopicsRepository.getTopics()
core/database/build/generated/ksp/.../TopicDao_Impl.kt:129:5  [generated]

2 results in 2 top-level dirs (0.31s)
```

**Never read an empty answer as "no usages."** kotlin-lsp returns an empty list both when a
symbol genuinely has no references and when it could not see them. This tool never prints a
bare zero; it prints one of two labels, and both exit 3:

| Label | Means | What to do |
|---|---|---|
| `UNRESOLVED` | the position does not resolve at all — hover is empty or the type came back as `ERROR` | grep; the tool is blind here |
| `EMPTY` | the symbol resolved cleanly, but the query returned nothing | check the `Resolved as:` line, then confirm with grep |

**`EMPTY` is not a confirmed zero.** Test case C6 is a declaration that resolves perfectly
whose usages are invisible, because they sit inside a DSL lambda the compiler typed as
`ERROR`. Do not conclude "unused" from either label without grep.

Known blind spots:
- **Generic DSL lambda parameters** (`entry<TopicNavKey> { key -> }`) — the server types them
  as `ERROR` and every member access on them becomes invisible. Common in Compose and
  Navigation3 code.
- **Kotlin Multiplatform.** `daemon.py start` refuses a repo containing `src/commonMain` and
  friends. kotlin-lsp does not index KMP source sets, and it fails silently: a cross-module
  `refs` returned 1 of 4 real references with exit 0. Use grep or codegraph on KMP repos.

Results in `build/generated/` are labelled `[generated]` — that is KSP/Room/Hilt output and
is often exactly what you want.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | results printed |
| 2 | ambiguous — several candidates printed, narrow with `--file` or `--at` |
| 3 | no trustworthy answer — `UNRESOLVED`, `EMPTY`, or the name matched nothing. Verify with grep |
| 4 | daemon not running — start it |
| 5 | bad argument or internal error — **your** mistake, not a fact about the code |

Exit 5 most often means a bad `--at` path: it must be **relative to the repo root**
(`app/src/main/java/com/example/Foo.kt:60:9`), not a bare filename.

## Troubleshooting

`daemon.py start` refuses with a `kmp` failure: the repo is Kotlin Multiplatform and answers
would silently undercount. Use grep instead. To override anyway: `export LSP_ALLOW_KMP=1`.

`daemon.py start` fails on the JDK check: kotlin-lsp bundles a stripped JVM with no `jlink`,
which AGP needs. Point it at a full JDK:

```bash
export LSP_GRADLE_JAVA_HOME=/Applications/Android\ Studio.app/Contents/jbr/Contents/Home
```

This matters more than it looks: without it the Gradle import fails **silently** — the
handshake still succeeds and syntactic queries still work, while every semantic answer is
wrong. The health gate exists to catch exactly this.
