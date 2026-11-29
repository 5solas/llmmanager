"""Command-level tests for verify, status, report, plan, feedback and strategy CLI parsing."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple
from unittest import mock

from llmmanager import cli, runstate
from llmmanager.contracts import AttemptRecord, STATUS_FAILED, STATUS_PASSED, TaskResult
from llmmanager.site import HOME_ENV
from tests.fakes import fake_agent
from tests.fakes.fake_openai_server import FakeOpenAIServer
from tests.support import example_site_dict


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


@contextlib.contextmanager
def _chdir(path: Path) -> Iterator[None]:
    previous = Path.cwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(str(previous))


def _invoke(argv: List[str], cwd: Path, env: Dict[str, str]) -> Tuple[int, str, str]:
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

    def _write_site(self, overrides: Dict[str, Any] = None) -> Path:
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
            "## Deliverables\n- out.txt\n\n## Checks\n"
            + ("%s -c \"print('ok')\"\n" % sys.executable),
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
                attempts=[AttemptRecord(number=1, model_alias="strong", engine_ok=True, checks_ok=False, failure="boom")],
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


if __name__ == "__main__":
    unittest.main()
