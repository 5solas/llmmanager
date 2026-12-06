import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmmanager import __version__, cli
from llmmanager.cli import EXIT_USAGE, build_parser, find_site_path, main, site_from_args
from llmmanager.errors import SiteError
from llmmanager.invocation import invocation_text
from llmmanager.site import HOME_ENV, SITE_ENV
from tests.support import example_site_dict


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


class PythonVersionTest(unittest.TestCase):
    def test_supported_interpreter_has_no_problem(self):
        self.assertIsNone(cli.python_problem((3, 14, 0), True))
        self.assertIsNone(cli.python_problem((3, 15, 2), True))

    def test_older_python_is_fatal(self):
        problem = cli.python_problem((3, 12, 7), True)
        self.assertIsNotNone(problem)
        assert problem is not None
        message, fatal = problem
        self.assertTrue(fatal)
        self.assertIn("3.14", message)
        self.assertIn("3.12.7", message)

    def test_free_threaded_build_is_a_warning(self):
        problem = cli.python_problem((3, 14, 0), False)
        self.assertIsNotNone(problem)
        assert problem is not None
        message, fatal = problem
        self.assertFalse(fatal)
        self.assertIn("free-threaded", message)


class VenvProblemTest(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tool_dir = Path(holder.name)
        (self.tool_dir / "pyproject.toml").write_text("[project]", encoding="utf-8")
        self.venv = str(self.tool_dir / ".venv")

    def check(self, command, *, inside=True, env=None, requires=(), has_module=None, prefix=None):
        return cli.venv_problem(
            command,
            prefix=(prefix or self.venv) if inside else "/usr",
            base_prefix="/usr",
            env=env or {},
            tool_dir=self.tool_dir,
            requires=requires,
            has_module=has_module or (lambda name: True),
        )

    def test_inside_venv_has_no_problem(self) -> None:
        self.assertIsNone(self.check("run"))

    def test_outside_venv_is_fatal(self) -> None:
        problem = self.check("run", inside=False)
        assert problem is not None
        message, fatal = problem
        self.assertTrue(fatal)
        self.assertIn("uv sync --frozen", message)
        self.assertIn(invocation_text(), message)
        self.assertIn("LLMM_ALLOW_NO_VENV=1", message)
        self.assertIn("restore", message)

    def test_allow_env_only_for_restore_and_version(self) -> None:
        for command, value, allowed in [
            ("restore", "1", True),
            ("version", "1", True),
            ("restore", "", False),
            ("restore", "0", False),
            ("restore", "true", False),
            ("run", "1", False),
            ("proxy", "1", False),
        ]:
            with self.subTest(command=command, value=value):
                problem = self.check(command, inside=False, env={"LLMM_ALLOW_NO_VENV": value})
                if allowed:
                    self.assertIsNone(problem)
                else:
                    assert problem is not None
                    self.assertTrue(problem[1])

    def test_missing_required_package(self) -> None:
        problem = self.check("proxy", requires=("httpx",), has_module=lambda name: False)
        assert problem is not None
        self.assertTrue(problem[1])
        self.assertIn("httpx", problem[0])

    def test_other_commands_skip_package_check(self) -> None:
        has_module = mock.Mock(side_effect=AssertionError("must not be called"))
        self.assertIsNone(self.check("run", requires=(), has_module=has_module))
        has_module.assert_not_called()

    def test_other_venv_warns_only(self) -> None:
        problem = self.check("run", prefix=str(self.tool_dir / "elsewhere"))
        assert problem is not None
        self.assertFalse(problem[1])

    def test_uv_project_environment_suppresses_warning(self) -> None:
        elsewhere = str(self.tool_dir / "elsewhere")
        self.assertIsNone(self.check("run", prefix=elsewhere, env={"UV_PROJECT_ENVIRONMENT": elsewhere}))

    def test_uv_project_environment_must_match_prefix(self) -> None:
        elsewhere = str(self.tool_dir / "elsewhere")
        for value in ("", str(self.tool_dir / "other")):
            with self.subTest(value=value):
                problem = self.check("run", prefix=elsewhere, env={"UV_PROJECT_ENVIRONMENT": value})
                assert problem is not None
                self.assertFalse(problem[1])

    def test_relative_uv_project_environment_is_relative_to_tool_dir(self) -> None:
        env = {"UV_PROJECT_ENVIRONMENT": "envs/main"}
        self.assertIsNone(self.check("run", prefix=str(self.tool_dir / "envs" / "main"), env=env))

    def test_command_from_argv(self) -> None:
        for argv, expected in [
            (["plan", "--", "--version"], "plan"),
            (["run", "--version"], "run"),
            (["--version"], "version"),
            (["--version", "run"], "version"),
            (["version"], "version"),
            (["-h", "--version"], None),
            (["--help"], None),
            ([], None),
        ]:
            with self.subTest(argv=argv):
                self.assertEqual(cli._command_from_argv(argv), expected)

    def test_help_outside_venv_is_fatal_even_when_allowed(self) -> None:
        for argv in (["-h", "--version"], ["--help"], []):
            with self.subTest(argv=argv):
                problem = self.check(cli._command_from_argv(argv), inside=False, env={"LLMM_ALLOW_NO_VENV": "1"})
                assert problem is not None
                self.assertTrue(problem[1])

    def test_main_checks_requires_after_parsing(self) -> None:
        seen = []

        def fake(command, **kwargs):
            seen.append((command, kwargs["requires"]))
            return None

        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command")
        sub.add_parser("needy").set_defaults(requires=("httpx",), func=lambda args: 0)
        with (
            mock.patch.object(cli, "build_parser", return_value=parser),
            mock.patch.object(cli, "venv_problem", side_effect=fake),
        ):
            self.assertEqual(main(["needy"]), 0)
        self.assertEqual(seen, [("needy", ()), ("needy", ("httpx",))])
        with (
            mock.patch.object(cli, "build_parser", return_value=parser),
            mock.patch.object(cli, "venv_problem", side_effect=[None, ("missing httpx", True)]),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(main(["needy"]), EXIT_USAGE)

    def test_older_python_message_has_uv_guidance(self) -> None:
        problem = cli.python_problem((3, 12, 7), True)
        assert problem is not None
        self.assertIn("uv python pin 3.14", problem[0])

    def test_missing_pyproject_is_fatal(self) -> None:
        (self.tool_dir / "pyproject.toml").unlink()
        problem = self.check("run")
        assert problem is not None
        self.assertTrue(problem[1])
        self.assertIn("--no-editable", problem[0])


class SiteLookupTest(unittest.TestCase):
    """Where a command finds the site file when it runs in a project folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "project"  # the folder the agent works in
        self.tool = self.root / "tool"  # stands for the folder that holds the llmmanager package
        self.elsewhere = self.root / "elsewhere"
        for folder in (self.project, self.tool, self.elsewhere):
            folder.mkdir()
        previous = Path.cwd()
        self.addCleanup(os.chdir, str(previous))
        os.chdir(str(self.project))
        tool_dir = mock.patch.object(cli, "TOOL_DIR", self.tool)
        tool_dir.start()
        self.addCleanup(tool_dir.stop)
        no_venv_check = mock.patch.object(cli, "venv_problem", return_value=None)  # TOOL_DIR is a fake folder here
        no_venv_check.start()
        self.addCleanup(no_venv_check.stop)
        env = mock.patch.dict(os.environ, {HOME_ENV: str(self.root / "home")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(SITE_ENV, None)

    def write_site(self, folder, model_id, name="site.json"):
        data = example_site_dict()
        data["models"]["strong"]["model_id"] = model_id
        path = folder / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def args(self, *extra):
        return build_parser().parse_args(["render"] + list(extra))

    def strong_model(self, *extra):
        return site_from_args(self.args(*extra)).model("strong").model_id

    def test_site_file_of_the_current_folder_is_used(self):
        self.write_site(self.project, "from-project")
        self.write_site(self.tool, "from-tool")
        os.environ[SITE_ENV] = str(self.write_site(self.elsewhere, "from-env"))
        self.assertEqual(self.strong_model(), "from-project")

    def test_site_file_beside_the_package_is_used_in_a_project_folder(self):
        self.write_site(self.tool, "from-tool")
        self.assertEqual(self.strong_model(), "from-tool")
        self.assertEqual(find_site_path(self.args()), self.tool / "site.json")

    def test_environment_variable_names_the_site_file(self):
        self.write_site(self.tool, "from-tool")
        os.environ[SITE_ENV] = str(self.write_site(self.elsewhere, "from-env", name="corp.json"))
        self.assertEqual(self.strong_model(), "from-env")

    def test_missing_file_named_by_the_environment_variable_is_an_error(self):
        self.write_site(self.tool, "from-tool")
        os.environ[SITE_ENV] = str(self.elsewhere / "absent.json")
        with self.assertRaises(SiteError) as ctx:
            site_from_args(self.args())
        self.assertIn("absent.json", str(ctx.exception))

    def test_explicit_site_option_is_used_as_given(self):
        self.write_site(self.project, "from-project")
        self.write_site(self.tool, "from-tool")
        chosen = self.write_site(self.elsewhere, "from-option")
        self.assertEqual(self.strong_model("--site", str(chosen)), "from-option")
        with self.assertRaises(SiteError) as ctx:
            site_from_args(self.args("--site", str(self.elsewhere / "absent.json")))
        self.assertIn("absent.json", str(ctx.exception))

    def test_error_names_every_place_that_was_tried(self):
        self.assertIsNone(find_site_path(self.args()))
        with self.assertRaises(SiteError) as ctx:
            site_from_args(self.args())
        message = str(ctx.exception)
        self.assertTrue(message.startswith("site file not found: site.json"), message)
        self.assertIn(str(self.tool / "site.json"), message)
        self.assertIn(SITE_ENV, message)
        self.assertIn("site.example.json", message)
        self.assertNotIn("\n", message)

    def test_command_run_in_a_project_folder_finds_the_site_file(self):
        self.write_site(self.tool, "from-tool")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["status"])
        self.assertNotIn("site file not found", err.getvalue())
        self.assertEqual(code, 0, err.getvalue())

    def test_command_without_any_site_file_fails_cleanly(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["status"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("error: site file not found: site.json", err.getvalue())


if __name__ == "__main__":
    unittest.main()
