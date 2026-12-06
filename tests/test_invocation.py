"""Tests for the invocation string module and its place in the site fingerprint."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest import mock

from llmmanager import invocation
from llmmanager.invocation import (
    GENERATOR_VERSION,
    TOOL_DIR,
    _reset_uv_cache,
    find_uv,
    invocation_argv,
    invocation_text,
    uv_warning,
)
from tests.support import make_site

WHICH = "llmmanager.invocation.shutil.which"


class InvocationTests(unittest.TestCase):
    def setUp(self) -> None:
        # ``uv run`` sets UV; these tests fake PATH lookups, so take UV out and start from an empty cache.
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("UV", None)
        _reset_uv_cache()
        self.addCleanup(_reset_uv_cache)

    def test_default_argv_fills_uv_and_tool_dir(self) -> None:
        with mock.patch(WHICH, return_value="/opt/uv/bin/uv"):
            argv = invocation_argv(make_site())
        self.assertEqual(argv[0], "/opt/uv/bin/uv")
        self.assertEqual(argv[1:5], ["run", "--project", TOOL_DIR.as_posix(), "--frozen"])
        self.assertEqual(argv[-1], "llmmanager")

    def test_uv_path_from_site_wins(self) -> None:
        site = make_site()
        site.uv_path = "C:/tools/uv.exe"
        with mock.patch(WHICH, return_value="/opt/uv/bin/uv"):
            self.assertEqual(find_uv(site), ("C:/tools/uv.exe", True))
            self.assertEqual(invocation_argv(site)[0], "C:/tools/uv.exe")

    def test_missing_uv_falls_back_with_warning(self) -> None:
        with mock.patch(WHICH, return_value=None):
            self.assertEqual(invocation_argv(None)[0], "uv")
            self.assertEqual(find_uv(None), ("uv", False))
            warning = uv_warning(None)
        self.assertIsInstance(warning, str)
        self.assertIn("uv", warning or "")

    def test_no_warning_when_uv_found(self) -> None:
        with mock.patch(WHICH, return_value="/opt/uv/bin/uv"):
            self.assertIsNone(uv_warning(None))

    def test_text_quotes_spaces_and_uses_forward_slashes(self) -> None:
        with (
            mock.patch(WHICH, return_value="/opt/uv/bin/uv"),
            mock.patch.object(invocation, "TOOL_DIR", PureWindowsPath("C:\\My Tools\\llmm")),
        ):
            text = invocation_text(None)
        self.assertIn('"C:/My Tools/llmm"', text)
        self.assertNotIn("\\", text)

    def test_custom_invocation_from_site(self) -> None:
        site = make_site()
        site.invocation = ["{uv}", "run", "--project", "{tool_dir}", "llmmanager"]
        with mock.patch(WHICH, return_value="/opt/uv/bin/uv"):
            self.assertEqual(
                invocation_argv(site),
                ["/opt/uv/bin/uv", "run", "--project", TOOL_DIR.as_posix(), "llmmanager"],
            )

    def test_fingerprint_changes_with_invocation_and_generator(self) -> None:
        with mock.patch(WHICH, return_value="/opt/uv/bin/uv"):
            first = make_site().fingerprint
            self.assertEqual(first, make_site().fingerprint)
            other = make_site()
            other.uv_path = "/elsewhere/uv"
            self.assertNotEqual(first, other.fingerprint)
            with mock.patch.object(invocation, "GENERATOR_VERSION", GENERATOR_VERSION + 1):
                self.assertNotEqual(first, make_site().fingerprint)

    def test_fingerprint_does_not_depend_on_path(self) -> None:
        with mock.patch(WHICH, return_value="/opt/uv/bin/uv"):
            present = make_site().fingerprint
        _reset_uv_cache()
        with mock.patch(WHICH, return_value=None), mock.patch.dict(os.environ, {"PATH": ""}):
            missing = make_site().fingerprint
        _reset_uv_cache()
        with mock.patch(WHICH, return_value="C:/Users/me/.local/bin/uv.EXE"):
            other_case = make_site().fingerprint
        self.assertEqual(present, missing)
        self.assertEqual(present, other_case)

    def test_fingerprint_changes_with_custom_invocation(self) -> None:
        site = make_site()
        site.invocation = ["{uv}", "run", "--project", "{tool_dir}", "llmmanager"]
        self.assertNotEqual(make_site().fingerprint, site.fingerprint)

    def test_uv_variable_wins_over_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            uv = Path(folder) / "uv.exe"
            uv.write_bytes(b"")
            with mock.patch.dict(os.environ, {"UV": str(uv)}), mock.patch(WHICH, return_value="/opt/uv/bin/uv"):
                self.assertEqual(find_uv(None), (uv.as_posix(), True))

    def test_uv_variable_pointing_nowhere_is_ignored(self) -> None:
        with (
            mock.patch.dict(os.environ, {"UV": "/no/such/uv"}),
            mock.patch(WHICH, return_value="/opt/uv/bin/uv"),
        ):
            self.assertEqual(find_uv(None), ("/opt/uv/bin/uv", True))

    def test_lookup_is_cached(self) -> None:
        site = make_site()
        with mock.patch(WHICH, return_value="/opt/uv/bin/uv") as which:
            for _ in range(5):
                invocation_text(site)
            uv_warning(site)
        self.assertLessEqual(which.call_count, 1)

    def test_cache_follows_path_changes(self) -> None:
        with mock.patch(WHICH, return_value="/opt/uv/bin/uv") as which:
            find_uv(None)
            with mock.patch.dict(os.environ, {"PATH": "/elsewhere"}):
                find_uv(None)
        self.assertEqual(which.call_count, 2)


if __name__ == "__main__":
    unittest.main()
