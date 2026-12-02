"""Command-level tests for verify, status, report, plan, feedback and strategy CLI parsing."""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

from llmmanager import cli, runstate, taskfile
from llmmanager.commands import run as run_command
from llmmanager.commands import strategy as strategy_command
from llmmanager.contracts import STATUS_FAILED, STATUS_PASSED, AttemptRecord, TaskResult
from llmmanager.errors import LlmManagerError, TaskFileError
from llmmanager.site import HOME_ENV
from tests.fakes import fake_agent
from tests.fakes.fake_openai_server import FakeOpenAIServer
from tests.support import example_site_dict


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


@contextlib.contextmanager
def _chdir(path: Path) -> Generator[None]:
    previous = Path.cwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(str(previous))


def _invoke(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with mock.patch.dict(os.environ, env, clear=False):
        with _chdir(cwd):
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                code = cli.main(argv)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.cwd = self.root / "project"
        self.cwd.mkdir()
        self.env = {HOME_ENV: str(self.home)}

    def _write_site(self, overrides: dict[str, Any] | None = None) -> Path:
        data = example_site_dict()
        data["engines"]["opencode"]["command"] = fake_agent.command(sys.executable)
        if overrides:
            for key, value in overrides.items():
                if isinstance(value, dict) and isinstance(data.get(key), dict):
                    merged = dict(data[key])
                    merged.update(value)
                    data[key] = merged
                else:
                    data[key] = value
        site_path = self.cwd / "site.json"
        _write(site_path, json.dumps(data, indent=2) + "\n")
        return site_path

    def test_verify_pass_fail_and_nothing_to_verify(self) -> None:
        self._write_site()
        work = self.root / "work"
        _write(work / "out.txt", "hello\n")

        task_pass = self.root / "pass.md"
        _write(
            task_pass,
            "---\nid: v-pass\n---\n# Verify Pass\n\n## Goal\nCheck out.txt.\n\n"
            "## Deliverables\n- out.txt\n\n## Checks\n" + ("%s -c \"print('ok')\"\n" % sys.executable),
        )
        code, out, err = _invoke(["verify", str(task_pass), "--workdir", str(work)], self.cwd, self.env)
        self.assertEqual(code, 0, err)
        self.assertIn("[PASS] deliverable: out.txt", out)

        task_fail = self.root / "fail.md"
        _write(
            task_fail,
            "---\nid: v-fail\n---\n# Verify Fail\n\n## Goal\nCheck missing.\n\n"
            "## Deliverables\n- missing.txt\n\n## Criteria\n- exists\n",
        )
        code, out, _ = _invoke(["verify", str(task_fail), "--workdir", str(work)], self.cwd, self.env)
        self.assertEqual(code, 1)
        self.assertIn("[FAIL] deliverable: missing.txt", out)

        task_criteria_only = self.root / "criteria.md"
        _write(
            task_criteria_only,
            "---\nid: v-crit\n---\n# Criteria Only\n\n## Goal\nWrite prose.\n\n## Criteria\n- Clear\n",
        )
        code, out, _ = _invoke(["verify", str(task_criteria_only)], self.cwd, self.env)
        self.assertEqual(code, 0)
        self.assertIn("nothing to verify by machine", out.lower())

    def test_status_and_report_commands(self) -> None:
        site_path = self._write_site()
        runs_dir = self.cwd / "runs"

        # No runs yet (an adhoc run must not count as a queue run).
        runstate.new_run_dir(runs_dir, adhoc=True)
        code, out, _ = _invoke(["status", "--site", str(site_path)], self.cwd, self.env)
        self.assertEqual(code, 0)
        self.assertIn("no runs", out.lower())
        code, out, _ = _invoke(["report", "--site", str(site_path)], self.cwd, self.env)
        self.assertEqual(code, 0)
        self.assertIn("no runs", out.lower())

        # Create a queue run with one passed and one failed task.
        run_dir = runstate.RunDir(runs_dir, "20261130-100000")
        run_dir.ensure()
        run_dir.save_state({"status": "finished", "run_id": run_dir.run_id})
        run_dir.append_result(
            TaskResult(
                task_id="t1",
                status=STATUS_PASSED,
                attempts=[AttemptRecord(number=1, model_alias="strong", engine_ok=True, checks_ok=True)],
                branch="llmmanager/20261130-100000",
                commit="a" * 40,
            )
        )
        run_dir.append_result(
            TaskResult(
                task_id="t2",
                status=STATUS_FAILED,
                reason="check failed",
                attempts=[
                    AttemptRecord(number=1, model_alias="strong", engine_ok=True, checks_ok=False, failure="boom")
                ],
            )
        )

        code, out, _ = _invoke(["status", "--site", str(site_path)], self.cwd, self.env)
        self.assertEqual(code, 0)
        self.assertIn("20261130-100000", out)
        self.assertIn("passed: 1", out)
        self.assertIn("failed: 1", out)

        code, out, _ = _invoke(["report", "--site", str(site_path), "--run", "20261130-100000"], self.cwd, self.env)
        self.assertEqual(code, 0)
        self.assertIn("# llmmanager 실행 보고서", out)
        self.assertIn("t1", out)
        self.assertIn("t2", out)

        # Missing --run exits 2.
        code, _, err = _invoke(["status", "--site", str(site_path), "--run", "20990101-000000"], self.cwd, self.env)
        self.assertEqual(code, 2)
        self.assertIn("not found", err.lower())

    def test_plan_command_creates_drafts_and_reports_invalid(self) -> None:
        site_path = self._write_site()
        draft_dir = self.cwd / "queue" / "draft"
        valid_draft = str(draft_dir / "001-first.md")
        bad_draft = str(draft_dir / "002-broken.md")
        scenario_path = self.root / "plan_scenario.json"
        _write(
            scenario_path,
            json.dumps(
                [
                    {
                        "expect_agent": "llmm-planner",
                        "write": {
                            valid_draft: (
                                "---\nid: 001-first\n---\n# First Task\n\n## Goal\nDo step 1.\n\n"
                                "## Deliverables\n- step1.txt\n\n## Criteria\n- step1.txt exists\n"
                            ),
                            bad_draft: "# Missing goal and gates\n",
                        },
                        "say": "Created drafts.",
                    }
                ]
            ),
        )
        request_file = self.root / "request.md"
        _write(request_file, "Build feature X in small steps.\n")

        env = dict(self.env)
        env[fake_agent.SCENARIO_ENV] = str(scenario_path)
        code, out, err = _invoke(
            ["plan", str(request_file), "--site", str(site_path), "--workdir", str(self.cwd)],
            self.cwd,
            env,
        )
        self.assertEqual(code, 0, err)
        self.assertIn("001-first.md", out)
        self.assertIn("002-broken.md", out)
        self.assertIn("ready", out.lower())
        self.assertTrue((self.cwd / "runs" / "adhoc").is_dir())

        # Empty plan (no drafts created) exits 1.
        empty_scenario = self.root / "plan_empty.json"
        _write(empty_scenario, json.dumps([{"say": "Nothing written."}]))
        env[fake_agent.SCENARIO_ENV] = str(empty_scenario)
        code, out, _ = _invoke(["plan", str(request_file), "--site", str(site_path)], self.cwd, env)
        self.assertEqual(code, 1)

    def test_feedback_no_probe_and_with_fake_openai_server(self) -> None:
        site_path = self._write_site()
        runs_dir = self.cwd / "runs"
        run_dir = runstate.RunDir(runs_dir, "20261130-110000")
        run_dir.ensure()
        run_dir.save_state({"status": "finished", "run_id": run_dir.run_id})
        run_dir.append_result(
            TaskResult(
                task_id="secret-task",
                status=STATUS_FAILED,
                reason="secret reason",
                attempts=[AttemptRecord(number=1, model_alias="strong", failure="check failed")],
            )
        )
        _write(run_dir.attempt_dir("secret-task", 1) / "checks.txt", "[FAIL] command: pytest\nAssertionError\n")

        # 1. --no-probe writes to default feedback-<run_id>.txt.
        code, out, err = _invoke(
            ["feedback", "--site", str(site_path), "--no-probe"],
            self.cwd,
            self.env,
        )
        self.assertEqual(code, 0, err)
        default_file = self.cwd / "feedback-20261130-110000.txt"
        self.assertTrue(default_file.is_file())
        self.assertIn(default_file.name, out)
        bundle = default_file.read_text(encoding="utf-8")
        self.assertIn("== versions ==", bundle)
        self.assertIn("== probe ==", bundle)
        self.assertIn("(not collected)", bundle)
        self.assertNotIn("AssertionError", bundle)

        # 2. With FakeOpenAIServer-backed probe and --include-logs + --out.
        with FakeOpenAIServer(
            models=[
                {"id": "nemotron-3.5-super-vl", "max_model_len": 131072},
                {"id": "gemma-4-26b", "max_model_len": 131072},
            ]
        ) as server:
            data = example_site_dict()
            data["models"]["strong"]["base_url"] = server.base_url
            data["models"]["fast"]["base_url"] = server.base_url
            data["models"]["strong"]["api_key_env"] = ""
            data["models"]["fast"]["api_key_env"] = ""
            probe_site_path = self.cwd / "site_probe.json"
            _write(probe_site_path, json.dumps(data, indent=2) + "\n")

            custom_out = self.root / "custom_feedback.txt"
            code, out, err = _invoke(
                [
                    "feedback",
                    "--site",
                    str(probe_site_path),
                    "--include-logs",
                    "--out",
                    str(custom_out),
                ],
                self.cwd,
                self.env,
            )
            self.assertEqual(code, 0, err)
            self.assertTrue(custom_out.is_file())
            text = custom_out.read_text(encoding="utf-8")
            self.assertIn("Model: strong", text)
            self.assertIn("Model: fast", text)
            self.assertIn("AssertionError", text)
            self.assertNotIn("secret-task", text)

    def test_strategy_bad_option_exits_usage(self) -> None:
        site_path = self._write_site()
        req = self.root / "plain.txt"
        _write(req, "Do something useful.\n")
        code, _, err = _invoke(
            ["refine", str(req), "--site", str(site_path), "--rounds", "0"],
            self.cwd,
            self.env,
        )
        self.assertEqual(code, 2)
        self.assertIn("rounds", err.lower())

    def test_queue_run_lock_is_exclusive_and_never_stale(self) -> None:
        runs_dir = self.cwd / "runs"
        lock_file = runs_dir / run_command.LOCK_FILE
        _write(lock_file, "99999999\n")  # left by a process that is gone: nothing holds it

        with run_command._queue_run_lock(runs_dir):
            self.assertEqual(lock_file.read_text(encoding="ascii").strip(), str(os.getpid()))
            with self.assertRaises(LlmManagerError) as caught:
                with run_command._queue_run_lock(runs_dir):
                    self.fail("a second holder got the lock")
            message = str(caught.exception)
            self.assertIn("another run is in progress", message)
            self.assertIn("(process %d)" % os.getpid(), message)
            self.assertNotIn("\n", message)
            # The refused attempt did not disturb the holder's lock file.
            self.assertEqual(lock_file.read_text(encoding="ascii").strip(), str(os.getpid()))

        # Released: the file stays (it is a file, so it is not a run) and can be locked again.
        self.assertEqual(lock_file.read_text(encoding="ascii"), "")
        self.assertEqual(runstate.list_runs(runs_dir), [])
        with run_command._queue_run_lock(runs_dir):
            pass

        # A file system that cannot lock files: the run goes on, with a warning.
        stdout_buf = io.StringIO()
        no_locks = OSError(errno.ENOLCK, "No locks available")
        with mock.patch.object(run_command, "_try_lock", side_effect=no_locks):
            with contextlib.redirect_stdout(stdout_buf):
                with run_command._queue_run_lock(runs_dir):
                    pass
        self.assertIn("warning: cannot lock", stdout_buf.getvalue())

    def test_status_report_and_feedback_find_a_strategy_command_run(self) -> None:
        site_path = self._write_site()
        runs_dir = self.cwd / "runs"
        adhoc = runstate.new_run_dir(runs_dir, adhoc=True)
        adhoc.save_state({"status": "finished", "run_id": adhoc.run_id, "tasks": ["q1"], "counts": {"failed": 1}})
        adhoc.append_result(
            TaskResult(
                task_id="q1",
                status=STATUS_FAILED,
                strategy="vote",
                reason="no agreement",
                attempts=[AttemptRecord(number=1, model_alias="strong", engine_ok=True)],
            )
        )

        code, out, err = _invoke(["status", "--site", str(site_path), "--run", adhoc.run_id], self.cwd, self.env)
        self.assertEqual(code, 0, err)
        self.assertIn(adhoc.run_id, out)
        self.assertIn("failed: 1", out)

        code, out, err = _invoke(["report", "--site", str(site_path), "--run", adhoc.run_id], self.cwd, self.env)
        self.assertEqual(code, 0, err)
        self.assertIn("q1", out)
        self.assertIn("no agreement", out)

        code, out, err = _invoke(
            ["feedback", "--site", str(site_path), "--no-probe", "--run", adhoc.run_id], self.cwd, self.env
        )
        self.assertEqual(code, 0, err)
        bundle = (self.cwd / ("feedback-%s.txt" % adhoc.run_id)).read_text(encoding="utf-8")
        self.assertIn("== run %s ==" % adhoc.run_id, bundle)
        self.assertIn("failed=1", bundle)

        # Without --run the commands still mean the latest queue run (decision D5), and the
        # adhoc folder itself is not a run.
        code, out, _ = _invoke(["status", "--site", str(site_path)], self.cwd, self.env)
        self.assertEqual(code, 0)
        self.assertIn("no runs", out.lower())
        for command in ("status", "report", "feedback"):
            code, _, err = _invoke([command, "--site", str(site_path), "--run", "adhoc"], self.cwd, self.env)
            self.assertEqual(code, 2, command)
            self.assertIn("invalid run id", err, command)

    def test_strategy_command_rejects_a_task_file_with_mistakes(self) -> None:
        site_path = self._write_site()
        work = self.root / "work"
        work.mkdir()
        failing_check = '%s -c "import sys; sys.exit(1)"' % sys.executable
        scenario_path = self.root / "scenario.json"
        _write(scenario_path, json.dumps([{"write": {"out.txt": "x\n"}, "say": "REASONS:\n- ok\nVERDICT: PASS"}]))
        env = dict(self.env)
        env[fake_agent.SCENARIO_ENV] = str(scenario_path)

        # One mistyped frontmatter key. As a plain request the file would lose its failing check,
        # its deliverable and its work folder, and the command would report "passed".
        typo = self.root / "t1.md"
        _write(
            typo,
            "---\nid: t1\nwork_dir: %s\n---\n# Build it\n\n## Goal\nWrite out.txt.\n\n"
            "## Deliverables\n- out.txt\n\n## Checks\n%s\n\n## Criteria\n- Works\n" % (work, failing_check),
        )
        # No frontmatter, as the skills write task files; the Checks heading is misspelled.
        no_gate = self.root / "t2.md"
        _write(no_gate, "# Build it\n\n## Goal\nWrite out.txt.\n\n## Check\n%s\n" % failing_check)

        commands = (("refine", ["--rounds", "1"]), ("compete", ["--candidates", "1"]), ("vote", []), ("panel", []))
        for command, extra in commands:
            code, out, err = _invoke([command, str(typo), "--site", str(site_path)] + extra, self.cwd, env)
            self.assertEqual(code, 2, "%s: %s%s" % (command, out, err))
            self.assertIn(str(typo), err)
            self.assertIn("unknown frontmatter key 'work_dir'", err)
            self.assertNotIn("passed", out)

        code, out, err = _invoke(["refine", str(no_gate), "--site", str(site_path), "--rounds", "1"], self.cwd, env)
        self.assertEqual(code, 2, out + err)
        self.assertIn(str(no_gate), err)
        self.assertIn("Deliverables, Checks, Criteria", err)

        # Nothing ran and nothing was written.
        self.assertFalse(Path(str(scenario_path) + ".calls.jsonl").exists())
        self.assertFalse((self.cwd / "runs").exists())
        self.assertEqual(list(self.cwd.glob("out.txt")), [])

    def test_task_file_keeps_its_gates_when_its_name_cannot_be_an_id(self) -> None:
        # The id of a file without an "id:" line comes from the file name. A name with a space
        # (or Korean) is not an id; that must not turn the task into a plain request.
        task_file = self.root / "my task.md"
        _write(
            task_file,
            "# Build it\n\n## Goal\nWrite out.txt.\n\n## Deliverables\n- out.txt\n\n"
            "## Checks\npython -m pytest -q\n\n## Criteria\n- Works\n",
        )
        task = strategy_command._load_task_or_request(task_file)
        self.assertEqual(task.id, "my-task")
        self.assertEqual(task.path, task_file)
        self.assertEqual(task.goal, "Write out.txt.")
        self.assertEqual(task.deliverables, ["out.txt"])
        self.assertEqual(task.checks, ["python -m pytest -q"])
        self.assertEqual(task.criteria, ["Works"])

        # A mistake in such a file is reported under the real file name.
        _write(task_file, "---\nrounds: 0\n---\n## Goal\nWrite out.txt.\n\n## Criteria\n- Works\n")
        with self.assertRaises(TaskFileError) as caught:
            strategy_command._load_task_or_request(task_file)
        self.assertIn(str(task_file), str(caught.exception))
        self.assertIn("rounds must be a positive integer", str(caught.exception))
        self.assertNotIn("my-task.md", str(caught.exception))

    def test_plain_request_is_still_wrapped_into_a_task(self) -> None:
        request = self.root / "요청 1.txt"
        text = "# Login page\n\nMake the login page faster.\n\n## Context\nSee src/login.py.\n"
        _write(request, text)
        task = strategy_command._load_task_or_request(request)
        self.assertEqual(task.goal, text.strip())
        self.assertEqual(task.criteria, ["The result fully addresses the request"])
        self.assertEqual((task.deliverables, task.checks, task.workdir), ([], [], None))
        self.assertEqual(task.path, request)
        self.assertEqual(taskfile.validate_task(task), [])

        empty = self.root / "empty.txt"
        _write(empty, "\n  \n")
        with self.assertRaises(LlmManagerError) as caught:
            strategy_command._load_task_or_request(empty)
        self.assertIn("empty", str(caught.exception))

    def test_verify_uses_find_site_path_for_check_timeout(self) -> None:
        # No site.json in cwd; site is found via LLMMANAGER_SITE with check_timeout_s=1.
        site_dir = self.root / "config_dir"
        data = example_site_dict()
        data["limits"]["check_timeout_s"] = 1
        env_site = site_dir / "site.json"
        _write(env_site, json.dumps(data, indent=2) + "\n")

        task_slow = self.root / "slow_verify.md"
        _write(
            task_slow,
            "---\nid: v-slow\n---\n# Slow Check\n\n## Goal\nSleep.\n\n## Checks\n"
            + ('%s -c "import time; time.sleep(10)"\n' % sys.executable),
        )
        env = dict(self.env)
        env["LLMMANAGER_SITE"] = str(env_site)
        code, out, err = _invoke(["verify", str(task_slow)], self.cwd, env)
        self.assertEqual(code, 1, err)
        self.assertIn("timed out after 1s", out)

    def test_strategy_nonexistent_workdir_exits_2_before_creating_run_folder(self) -> None:
        site_path = self._write_site()
        req = self.root / "plain_req.txt"
        _write(req, "Do something.\n")
        missing_dir = self.root / "does_not_exist_dir"
        not_a_dir = self.root / "a_file.txt"
        _write(not_a_dir, "not a directory\n")

        for command in ("compete", "refine", "vote", "panel"):
            for bad_workdir in (missing_dir, not_a_dir):
                code, _, err = _invoke(
                    [command, str(req), "--site", str(site_path), "--workdir", str(bad_workdir)],
                    self.cwd,
                    self.env,
                )
                self.assertEqual(code, 2, "%s with %s" % (command, bad_workdir))
                self.assertIn("work folder does not exist", err.lower())
        self.assertFalse((self.cwd / "runs").exists())

    def test_plan_command_excludes_queue_and_runs_in_git_workdir(self) -> None:
        import shutil
        import subprocess

        if not shutil.which("git"):
            self.skipTest("git is not installed")
        repo = self.root / "plan_repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
        _write(repo / ".gitignore", "site.json\n")
        _write(repo / "app.py", "print('hi')\n")
        subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)

        data = example_site_dict()
        data["engines"]["opencode"]["command"] = fake_agent.command(sys.executable)
        site_path = repo / "site.json"
        _write(site_path, json.dumps(data, indent=2) + "\n")

        draft_path = str(repo / "queue" / "draft" / "001-task.md")
        scenario_path = self.root / "plan_git_scenario.json"
        _write(
            scenario_path,
            json.dumps(
                [
                    {
                        "expect_agent": "llmm-planner",
                        "write": {
                            draft_path: (
                                "---\nid: 001-task\n---\n# Task\n\n## Goal\nDo work.\n\n"
                                "## Deliverables\n- out.txt\n\n## Criteria\n- done\n"
                            )
                        },
                        "say": "Planned.",
                    }
                ]
            ),
        )
        req = self.root / "plan_req.md"
        _write(req, "Plan some work.\n")
        env = dict(self.env)
        env[fake_agent.SCENARIO_ENV] = str(scenario_path)
        code, out, err = _invoke(["plan", str(req), "--site", str(site_path), "--workdir", str(repo)], repo, env)
        self.assertEqual(code, 0, err + "\n" + out)
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=str(repo),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(status, "")


if __name__ == "__main__":
    unittest.main()
