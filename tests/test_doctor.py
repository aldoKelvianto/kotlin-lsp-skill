import unittest

from scripts.doctor import (
    Check, all_ok, check_kmp, parse_import_log, render_checks, run_checks,
)

JLINK_FAILURE = """
2026-08-25 09:47:11,449 WARN - [IMPORT ERR]: Caused by: java.lang.IllegalArgumentException:
  jlink executable /opt/homebrew/Cellar/kotlin-lsp/262.9593.0/libexec/jbr/Contents/Home/bin/jlink does not exist.
2026-08-25 09:47:11,446 WARN - [IMPORT ERR]: FAILURE: Build completed with 2 failures.
"""

SUCCESS = "2026-08-25 09:50:20,170 INFO - [IMPORT STD]: BUILD SUCCESSFUL in 58s"


class TestParseImportLog(unittest.TestCase):
    def test_detects_the_jlink_trap_specifically(self):
        healthy, reason = parse_import_log(JLINK_FAILURE)
        self.assertFalse(healthy)
        self.assertIn("jlink", reason.lower())

    def test_build_successful_is_healthy(self):
        healthy, _ = parse_import_log(SUCCESS)
        self.assertTrue(healthy)

    def test_absent_marker_is_not_healthy(self):
        healthy, reason = parse_import_log("nothing relevant here")
        self.assertFalse(healthy)
        self.assertIn("BUILD SUCCESSFUL", reason)

    def test_failure_wins_even_if_success_appears_earlier(self):
        healthy, _ = parse_import_log(SUCCESS + "\n" + JLINK_FAILURE)
        self.assertFalse(healthy)


class TestGate(unittest.TestCase):
    def test_all_ok_is_false_if_any_check_fails(self):
        self.assertFalse(all_ok([Check("a", True, ""), Check("b", False, "boom")]))
        self.assertTrue(all_ok([Check("a", True, ""), Check("b", True, "")]))

    def test_render_shows_remedy_for_failures(self):
        out = render_checks([Check("jdk", False, "no jlink found")])
        self.assertIn("jdk", out)
        self.assertIn("no jlink found", out)
        self.assertIn("FAIL", out)

    def test_empty_probe_hover_fails_the_probe_check(self):
        checks = run_checks("/repo", "/tmp/nonexistent-system", probe_fn=lambda: "")
        probe = [c for c in checks if c.name == "probe"][0]
        self.assertFalse(probe.ok)

    def test_probe_that_raises_does_not_crash_the_gate(self):
        def boom():
            raise RuntimeError("connection lost")
        checks = run_checks("/repo", "/tmp/nonexistent-system", probe_fn=boom)
        probe = [c for c in checks if c.name == "probe"][0]
        self.assertFalse(probe.ok)

    def test_missing_log_is_reported_as_unhealthy_not_crash(self):
        checks = run_checks("/repo", "/tmp/nonexistent-system", probe_fn=lambda: "x")
        imp = [c for c in checks if c.name == "import"][0]
        self.assertFalse(imp.ok)


class TestKmpDetection(unittest.TestCase):
    """Regression for the KMP silent-failure case (skydoves/pokedex-kmp).

    kotlin-lsp does not index KMP source sets, and the failure is silent: a
    cross-module `refs` returned 1 of 4 with exit 0. Detect and refuse.
    """

    def setUp(self):
        import os
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.os = os
        os.environ.pop("LSP_ALLOW_KMP", None)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.os.environ.pop("LSP_ALLOW_KMP", None)

    def _mk(self, rel):
        self.os.makedirs(self.os.path.join(self.tmp, rel), exist_ok=True)

    def test_plain_android_layout_passes(self):
        self._mk("app/src/main/java/com/example")
        self._mk("app/src/test/java/com/example")
        self.assertTrue(check_kmp(self.tmp).ok)

    def test_common_main_is_detected(self):
        self._mk("app/src/main/java/com/example")
        self._mk("shared/src/commonMain/kotlin/com/example")
        check = check_kmp(self.tmp)
        self.assertFalse(check.ok)
        self.assertIn("commonMain", check.detail)

    def test_platform_source_set_alone_is_detected(self):
        self._mk("shared/src/iosMain/kotlin")
        self.assertFalse(check_kmp(self.tmp).ok)

    def test_a_dir_named_commonMain_outside_src_is_ignored(self):
        self._mk("docs/commonMain")
        self.assertTrue(check_kmp(self.tmp).ok)

    def test_build_output_is_not_scanned(self):
        self._mk("app/build/generated/src/commonMain")
        self.assertTrue(check_kmp(self.tmp).ok)

    def test_override_env_var_forces_a_pass(self):
        self._mk("shared/src/commonMain/kotlin")
        self.os.environ["LSP_ALLOW_KMP"] = "1"
        check = check_kmp(self.tmp)
        self.assertTrue(check.ok)
        self.assertIn("undercount", check.detail)

    def test_kmp_failure_makes_the_whole_gate_fail(self):
        self._mk("shared/src/commonMain/kotlin")
        checks = run_checks(self.tmp, self.tmp, lambda: "fun foo()")
        self.assertFalse(all_ok(checks))
        self.assertIn("kmp", [c.name for c in checks])
