from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmmanager.invocation import invocation_text
from llmmanager.preflight import PreflightResult, check_installed
from llmmanager.site import FINGERPRINT_MARKER, HOME_ENV
from tests.support import make_site


class CheckInstalledTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = {HOME_ENV: str(self.home)}
        self.site = make_site()
        self.config = self.home / ".config" / "opencode" / "opencode.jsonc"

    def write_config(self, text, encoding="utf-8"):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text, encoding=encoding)

    def test_missing_file_is_not_ok_and_points_to_install(self):
        result = check_installed(self.site, self.env)
        self.assertIsInstance(result, PreflightResult)
        self.assertFalse(result.ok)
        self.assertIn("OpenCode config not found", result.message)
        self.assertIn(str(self.config), result.message)
        self.assertIn("run: %s install" % invocation_text(self.site), result.message)

    def test_file_without_marker_is_not_ok(self):
        self.write_config('{\n  "model": "corp/strong"\n}\n')
        result = check_installed(self.site, self.env)
        self.assertFalse(result.ok)
        self.assertIn("config was not installed by llmmanager", result.message)
        self.assertIn("%s install" % invocation_text(self.site), result.message)

    def test_marker_without_a_fingerprint_counts_as_no_marker(self):
        self.write_config("// %s\n{}\n" % FINGERPRINT_MARKER)
        result = check_installed(self.site, self.env)
        self.assertFalse(result.ok)
        self.assertIn("config was not installed by llmmanager", result.message)

    def test_different_fingerprint_is_not_ok(self):
        installed = make_site({"limits": {"max_attempts": 2}})
        self.assertNotEqual(installed.fingerprint, self.site.fingerprint)
        self.write_config("// llmmanager generated file\n// %s\n{}\n" % installed.fingerprint_line())
        result = check_installed(self.site, self.env)
        self.assertFalse(result.ok)
        self.assertIn("site file changed since the last install", result.message)
        self.assertIn("run install again", result.message)

    def test_longer_fingerprint_with_the_same_prefix_is_different(self):
        self.write_config("// %s0\n{}\n" % self.site.fingerprint_line())
        result = check_installed(self.site, self.env)
        self.assertFalse(result.ok)
        self.assertIn("site file changed since the last install", result.message)

    def test_fingerprint_followed_by_other_characters_is_different(self):
        for tail in ("xyz", "-old", "_", "."):
            self.write_config("// %s%s\n{}\n" % (self.site.fingerprint_line(), tail))
            result = check_installed(self.site, self.env)
            self.assertFalse(result.ok, tail)
            self.assertIn("site file changed since the last install", result.message)

    def test_only_the_first_marker_in_the_file_counts(self):
        installed = make_site({"limits": {"max_attempts": 2}})
        self.write_config(
            "// %s\n{\n  // old header: %s\n}\n" % (installed.fingerprint_line(), self.site.fingerprint_line())
        )
        result = check_installed(self.site, self.env)
        self.assertFalse(result.ok)
        self.assertIn("site file changed since the last install", result.message)

    def test_first_marker_without_a_fingerprint_is_not_rescued_by_a_later_one(self):
        self.write_config("// %s\n// %s\n{}\n" % (FINGERPRINT_MARKER, self.site.fingerprint_line()))
        result = check_installed(self.site, self.env)
        self.assertFalse(result.ok)
        self.assertIn("config was not installed by llmmanager", result.message)

    def test_equal_fingerprint_is_ok(self):
        self.write_config("// llmmanager generated file\n// %s\n{\n}\n" % self.site.fingerprint_line())
        result = check_installed(self.site, self.env)
        self.assertTrue(result.ok)
        self.assertTrue(result.message)

    def test_equal_fingerprint_in_a_file_with_bom_is_ok(self):
        self.write_config("// %s\n{}\n" % self.site.fingerprint_line(), encoding="utf-8-sig")
        self.assertTrue(check_installed(self.site, self.env).ok)

    def test_equal_fingerprint_in_a_file_with_crlf_line_ends_is_ok(self):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_bytes(("// %s\r\n{}\r\n" % self.site.fingerprint_line()).encode("utf-8"))
        self.assertTrue(check_installed(self.site, self.env).ok)

    def test_unreadable_config_is_not_ok_instead_of_a_traceback(self):
        self.config.mkdir(parents=True)  # a folder where the file should be
        result = check_installed(self.site, self.env)
        self.assertFalse(result.ok)
        self.assertIn(str(self.config), result.message)

    def test_config_path_comes_from_the_site_file(self):
        site = make_site({"paths": {"opencode_config": "~/elsewhere/oc.jsonc"}})
        other = self.home / "elsewhere" / "oc.jsonc"
        other.parent.mkdir(parents=True)
        other.write_text("// %s\n{}\n" % site.fingerprint_line(), encoding="utf-8")
        self.assertTrue(check_installed(site, self.env).ok)

    def test_env_defaults_to_the_process_environment(self):
        self.write_config("// %s\n{}\n" % self.site.fingerprint_line())
        with mock.patch.dict(os.environ, self.env):
            self.assertTrue(check_installed(self.site).ok)


if __name__ == "__main__":
    unittest.main()
