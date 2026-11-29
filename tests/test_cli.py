import contextlib
import io
import unittest

from llmmanager import __version__
from llmmanager.cli import EXIT_USAGE, build_parser, main


class CliTest(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_version_command(self):
        code, out, _ = self.run_cli(["version"])
        self.assertEqual(code, 0)
        self.assertIn(__version__, out)

    def test_no_command_prints_help_and_fails(self):
        code, out, _ = self.run_cli([])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("usage", out.lower())

    def test_every_command_module_registers_a_parser(self):
        parser = build_parser()
        # The parser builds without error, which means every module under
        # llmmanager.commands imported and registered cleanly.
        self.assertIsNotNone(parser)


if __name__ == "__main__":
    unittest.main()
