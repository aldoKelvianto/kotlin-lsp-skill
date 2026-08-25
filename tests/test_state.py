import os
import tempfile
import unittest
from unittest import mock

from scripts import state


class TestState(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(state, "CACHE_DIR", os.path.join(self.tmp.name, "cache"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_repo_key_is_stable_and_path_independent_of_trailing_slash(self):
        self.assertEqual(state.repo_key("/a/b"), state.repo_key("/a/b/"))
        self.assertEqual(len(state.repo_key("/a/b")), 12)

    def test_repo_key_differs_per_repo(self):
        self.assertNotEqual(state.repo_key("/a/b"), state.repo_key("/a/c"))

    def test_write_then_read_roundtrips(self):
        state.write_state("/a/b", pid=123, port=5000, health="ok", version="LS-1")
        got = state.read_state("/a/b")
        self.assertEqual(got["pid"], 123)
        self.assertEqual(got["port"], 5000)
        self.assertEqual(got["health"], "ok")

    def test_read_state_returns_none_when_absent(self):
        self.assertIsNone(state.read_state("/nope"))

    def test_read_state_returns_none_on_corrupt_file(self):
        path = state.state_path("/a/b")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json")
        self.assertIsNone(state.read_state("/a/b"))

    def test_clear_state_removes_file(self):
        state.write_state("/a/b", pid=1, port=2, health="ok", version="v")
        state.clear_state("/a/b")
        self.assertIsNone(state.read_state("/a/b"))

    def test_is_alive_true_for_self_false_for_impossible_pid(self):
        self.assertTrue(state.is_alive(os.getpid()))
        self.assertFalse(state.is_alive(999_999_999))
