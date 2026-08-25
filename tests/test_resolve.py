import unittest

from scripts.resolve import parse_workspace_symbols, pick, render_candidates

REPO = "/repo"


def sym(name, path, line=0, container=""):
    return {"name": name, "containerName": container,
            "location": {"uri": f"file://{path}",
                         "range": {"start": {"line": line, "character": 4},
                                   "end": {"line": line, "character": 4 + len(name)}}}}


class TestParse(unittest.TestCase):
    def test_parses_workspace_symbol_shape(self):
        got = parse_workspace_symbols([sym("Foo", "/repo/src/Foo.kt", 10)], REPO)
        self.assertEqual(got[0].name, "Foo")
        self.assertEqual(got[0].path, "src/Foo.kt")
        self.assertEqual(got[0].line, 10)

    def test_build_output_candidates_are_excluded(self):
        got = parse_workspace_symbols([sym("Foo", "/repo/build/generated/Foo.kt")], REPO)
        self.assertEqual(got, [])


class TestPick(unittest.TestCase):
    def test_single_exact_match_is_chosen(self):
        cands = parse_workspace_symbols([sym("Foo", "/repo/src/Foo.kt")], REPO)
        chosen, alts = pick(cands, "Foo", None)
        self.assertIsNotNone(chosen)
        self.assertEqual(alts, [])

    def test_exact_match_beats_substring_match(self):
        cands = parse_workspace_symbols(
            [sym("FooBarTest", "/repo/test/FooBarTest.kt"), sym("Foo", "/repo/src/Foo.kt")], REPO)
        chosen, _ = pick(cands, "Foo", None)
        self.assertEqual(chosen.name, "Foo")

    def test_ambiguity_returns_none_and_never_guesses(self):
        cands = parse_workspace_symbols(
            [sym("Foo", "/repo/a/Foo.kt"), sym("Foo", "/repo/b/Foo.kt")], REPO)
        chosen, alts = pick(cands, "Foo", None)
        self.assertIsNone(chosen)
        self.assertEqual(len(alts), 2)

    def test_file_hint_disambiguates(self):
        cands = parse_workspace_symbols(
            [sym("Foo", "/repo/a/Foo.kt"), sym("Foo", "/repo/b/Foo.kt")], REPO)
        chosen, _ = pick(cands, "Foo", "b/")
        self.assertEqual(chosen.path, "b/Foo.kt")

    def test_no_candidates_returns_none_and_empty(self):
        self.assertEqual(pick([], "Nope", None), (None, []))

    def test_file_hint_matching_nothing_is_ambiguous_not_a_wrong_guess(self):
        cands = parse_workspace_symbols(
            [sym("Foo", "/repo/a/Foo.kt"), sym("Foo", "/repo/b/Foo.kt")], REPO)
        chosen, alts = pick(cands, "Foo", "zzz/")
        self.assertIsNone(chosen)
        self.assertEqual(alts, [])


class TestRenderCandidates(unittest.TestCase):
    def test_render_candidates_is_actionable(self):
        cands = parse_workspace_symbols(
            [sym("Foo", "/repo/a/Foo.kt"), sym("Foo", "/repo/b/Foo.kt")], REPO)
        out = render_candidates(cands)
        self.assertIn("--file", out)
        self.assertIn("a/Foo.kt", out)

    def test_empty_candidates_suggests_a_fallback(self):
        out = render_candidates([])
        self.assertIn("grep", out)
