"""Exit-code contract for verbs.execute.

Every case here was observed in the field before it was a test — see
field use. The contract matters because SKILL.md tells the
agent what to DO with each code, so a wrong code sends the agent down a
wrong path silently.
"""
import os
import tempfile
import unittest

from scripts.verbs import (
    EXIT_AMBIGUOUS, EXIT_ERROR, EXIT_OK, EXIT_UNKNOWN, _hover_is_unresolved,
    _hover_summary, execute,
)


class FakeClient:
    """Minimal LSP stand-in. `symbols` drives resolution, `answers` the verb."""

    def __init__(self, symbols=None, hover="fun foo(): Unit", answers=None):
        self._symbols = symbols or []
        self._hover = hover
        self._answers = answers if answers is not None else []
        self.opened = []

    def did_open(self, path):
        self.opened.append(path)

    def request(self, method, params, timeout=None):
        if method == "workspace/symbol":
            return self._symbols
        if method == "textDocument/hover":
            return {"contents": {"value": self._hover}}
        if method == "textDocument/prepareCallHierarchy":
            return [{"name": "foo", "uri": "file:///repo/A.kt",
                     "range": {"start": {"line": 0, "character": 0},
                               "end": {"line": 0, "character": 1}}}] if self._answers else []
        return self._answers


def sym(name, path, line=0, char=0, container=""):
    return {"name": name, "containerName": container,
            "location": {"uri": f"file://{path}",
                         "range": {"start": {"line": line, "character": char},
                                   "end": {"line": line, "character": char + 1}}}}


class TestNotFoundIsNotAmbiguous(unittest.TestCase):
    """C1: zero candidates reported exit 2, telling the agent to narrow an
    empty list with --file."""

    def test_every_verb_reports_not_found_as_unknown(self):
        for verb in ("refs", "impls", "defn", "callers", "callees", "symbols"):
            with self.subTest(verb=verb):
                code, out = execute(FakeClient(symbols=[]), verb, "Nope", "/repo", None)
                self.assertEqual(code, EXIT_UNKNOWN)
                self.assertIn("No symbol found", out)

    def test_several_candidates_still_report_ambiguous(self):
        symbols = [sym("Result", "/repo/core/common/Result.kt"),
                   sym("Result", "/repo/core/model/Result.kt")]
        code, out = execute(FakeClient(symbols=symbols), "refs", "Result", "/repo", None)
        self.assertEqual(code, EXIT_AMBIGUOUS)
        self.assertIn("Ambiguous", out)

    def test_a_file_hint_resolving_to_one_candidate_succeeds(self):
        symbols = [sym("Result", "/repo/core/common/Result.kt"),
                   sym("Result", "/repo/core/model/Result.kt")]
        client = FakeClient(symbols=symbols, answers=[sym("x", "/repo/core/common/Use.kt")["location"]])
        code, _ = execute(client, "refs", "Result", "/repo", "core/common")
        self.assertEqual(code, EXIT_OK)


class TestBadAtPathIsCallerError(unittest.TestCase):
    """C2: a path typo returned exit 3, which SKILL.md defines as 'kotlin-lsp
    could not resolve this' — so a bad argument read as a fact about the code."""

    def test_missing_file_is_an_error_not_an_unknown(self):
        code, out = execute(FakeClient(), "impls", "AppGraph", "/repo", None,
                            at=("AppGraph.kt", 28, 17))
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("No such file", out)
        self.assertIn("relative to the repo root", out)

    def test_the_message_does_not_blame_the_symbol(self):
        _, out = execute(FakeClient(), "impls", "AppGraph", "/repo", None,
                         at=("AppGraph.kt", 28, 17))
        self.assertNotIn("could not resolve", out)

    def test_an_existing_at_path_is_used(self):
        with tempfile.TemporaryDirectory() as repo:
            rel = os.path.join("app", "src", "A.kt")
            os.makedirs(os.path.dirname(os.path.join(repo, rel)))
            open(os.path.join(repo, rel), "w").close()
            client = FakeClient(answers=[sym("x", os.path.join(repo, rel))["location"]])
            code, _ = execute(client, "refs", "foo", repo, None, at=(rel, 0, 0))
            self.assertEqual(code, EXIT_OK)
            self.assertEqual(len(client.opened), 1)


class TestUnresolvedVsEmpty(unittest.TestCase):
    """C3: both printed 'could not resolve', discarding the hover probe's
    verdict — the one distinction the probe exists to make."""

    def test_empty_hover_reports_unresolved(self):
        client = FakeClient(symbols=[sym("Foo", "/repo/A.kt")], hover="")
        code, out = execute(client, "refs", "Foo", "/repo", None)
        self.assertEqual(code, EXIT_UNKNOWN)
        self.assertIn("UNRESOLVED", out)

    def test_good_hover_with_no_results_reports_empty(self):
        client = FakeClient(symbols=[sym("Foo", "/repo/A.kt")], answers=[])
        code, out = execute(client, "refs", "Foo", "/repo", None)
        self.assertEqual(code, EXIT_UNKNOWN)
        self.assertIn("EMPTY", out)
        self.assertNotIn("UNRESOLVED", out)


if __name__ == "__main__":
    unittest.main()


class TestHoverParsing(unittest.TestCase):
    """kotlin-lsp emits FOUR-backtick fences, which broke a fixed '```' strip."""

    def test_four_backtick_fence_is_stripped(self):
        hover = "````kotlin\nsealed class BottomBarItem(route: String) : NavKey\n````"
        self.assertEqual(_hover_summary(hover),
                         "sealed class BottomBarItem(route: String) : NavKey")
        self.assertFalse(_hover_is_unresolved(hover))

    def test_three_backtick_fence_still_works(self):
        self.assertEqual(_hover_summary("```kotlin\nval id: String\n```"), "val id: String")

    def test_uninferred_error_type_counts_as_unresolved(self):
        """C6: `key: ERROR` is non-empty, so an emptiness check let it through."""
        self.assertTrue(_hover_is_unresolved("````kotlin\nkey: ERROR\n````"))
        self.assertTrue(_hover_is_unresolved("key: ERROR"))

    def test_a_real_type_named_like_an_error_is_not_confused(self):
        self.assertFalse(_hover_is_unresolved("```kotlin\nval s: Severity.ERROR\n```"))
        self.assertFalse(_hover_is_unresolved("```kotlin\nenum entry ERROR\n```"))

    def test_empty_hover_is_unresolved(self):
        self.assertTrue(_hover_is_unresolved(""))
        self.assertTrue(_hover_is_unresolved("````\n````"))
