import unittest

from scripts.format import (
    Result, is_generated, is_jar, locations_to_results, render, render_empty,
    render_unresolved, uri_to_path,
)

REPO = "/repo"


def loc(path, line, char=0):
    return {"uri": f"file://{path}",
            "range": {"start": {"line": line, "character": char},
                      "end": {"line": line, "character": char + 3}}}


class TestFilters(unittest.TestCase):
    def test_jar_uris_are_detected(self):
        self.assertTrue(is_jar("jar:///x/full.jar!/com/Foo.class"))
        self.assertFalse(is_jar("file:///x/Foo.kt"))

    def test_generated_paths_are_detected(self):
        self.assertTrue(is_generated("core/database/build/generated/ksp/x/TopicDao_Impl.kt"))
        self.assertFalse(is_generated("core/database/src/main/kotlin/TopicDao.kt"))

    def test_jar_results_are_dropped_but_generated_are_kept(self):
        raw = [loc("/repo/src/A.kt", 0),
               {"uri": "jar:///repo/build/full.jar!/A.class",
                "range": {"start": {"line": 5, "character": 0}, "end": {"line": 5, "character": 1}}},
               loc("/repo/build/generated/ksp/B.kt", 10)]
        results = locations_to_results(raw, REPO)
        self.assertEqual(len(results), 2)
        self.assertTrue(any(r.generated for r in results))


class TestCoordinates(unittest.TestCase):
    def test_lsp_zero_based_becomes_one_based_for_display(self):
        results = locations_to_results([loc("/repo/src/A.kt", 0, 8)], REPO)
        self.assertEqual((results[0].line, results[0].col), (1, 9))


class TestCallHierarchyShapes(unittest.TestCase):
    def test_outgoing_call_to_field_is_unwrapped(self):
        raw = [{"to": {"name": "Nav.goToKey(NavKey)",
                       "uri": "file:///repo/src/Nav.kt",
                       "selectionRange": {"start": {"line": 58, "character": 16},
                                          "end": {"line": 58, "character": 23}}},
                "fromRanges": [{"start": {"line": 36, "character": 8},
                                "end": {"line": 36, "character": 15}}]}]
        results = locations_to_results(raw, REPO)
        self.assertEqual(results[0].line, 59)
        self.assertIn("goToKey", results[0].detail)

    def test_incoming_call_from_field_is_unwrapped(self):
        raw = [{"from": {"name": "NiaApp(...)", "uri": "file:///repo/app/NiaApp.kt",
                         "selectionRange": {"start": {"line": 140, "character": 13},
                                            "end": {"line": 140, "character": 19}}},
                "fromRanges": []}]
        results = locations_to_results(raw, REPO)
        self.assertEqual(results[0].line, 141)
        self.assertIn("NiaApp", results[0].detail)


class TestRender(unittest.TestCase):
    def test_render_is_compact_text_not_json(self):
        out = render([Result("src/A.kt", 12, 5, "A.foo()", False)], 0.13, REPO)
        self.assertIn("src/A.kt:12:5", out)
        self.assertNotIn("{", out)
        self.assertIn("1 result", out)

    def test_render_labels_generated_results(self):
        out = render([Result("build/generated/ksp/B.kt", 1, 1, "B.bar()", True)], 0.1, REPO)
        self.assertIn("[generated]", out)

    def test_render_unresolved_is_not_an_empty_list(self):
        out = render_unresolved("TopicNavKey.id")
        self.assertIn("UNRESOLVED", out)
        self.assertNotIn("0 results", out)

    def test_render_count_line_is_machine_parseable(self):
        import re
        out = render([Result("src/A.kt", 1, 1, "", False),
                      Result("src/B.kt", 2, 2, "", False)], 0.5, REPO)
        self.assertRegex(out, re.compile(r"^2 results in ", re.M))


class TestUnresolvedVsEmpty(unittest.TestCase):
    """Regression for the empty-vs-unresolved case.

    The hover probe exists solely to tell 'position does not resolve' apart
    from 'resolved, server returned nothing'. Both used to print the same
    'could not resolve' text, which is what turned an empty KMP answer into a
    false claim about the code.
    """

    def test_the_two_messages_are_distinguishable(self):
        unres = render_unresolved("AppGraph")
        empty = render_empty("AppGraph", "refs")
        self.assertIn("UNRESOLVED", unres)
        self.assertIn("EMPTY", empty)
        self.assertNotEqual(unres, empty)

    def test_empty_does_not_claim_the_symbol_was_unresolvable(self):
        empty = render_empty("AppGraph", "refs")
        self.assertNotIn("could not resolve", empty)
        self.assertIn("resolved", empty)

    def test_empty_never_presents_itself_as_a_confirmed_zero(self):
        """C6 is a clean resolve with a wrong zero, so EMPTY must not reassure."""
        empty = render_empty("id", "refs")
        self.assertIn("NOT a confirmed zero", empty)
        self.assertIn("grep", empty)

    def test_empty_shows_what_the_symbol_resolved_to_when_known(self):
        empty = render_empty("id", "refs", "val id: String")
        self.assertIn("Resolved as: val id: String", empty)

    def test_empty_names_the_verb_that_returned_nothing(self):
        self.assertIn("`impls`", render_empty("AppGraph", "impls"))

    def test_both_still_tell_the_caller_to_verify_with_grep(self):
        self.assertIn("grep", render_unresolved("X"))
        self.assertIn("grep", render_empty("X", "refs"))
