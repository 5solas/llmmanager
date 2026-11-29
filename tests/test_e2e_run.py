"""End-to-end tests for ``llmmanager run`` with real modules and ``fake_agent``."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from unittest import mock

from llmmanager import cli, runstate
from llmmanager.site import HOME_ENV, load_site
from tests.fakes import fake_agent
from tests.support import REPO_ROOT, example_site_dict

GIT_AVAILABLE = shutil.which("git") is not None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git"] + list(args),
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=True,
    )
    return proc.stdout


def _init_repo(path: Path) -> Tuple[str, str]:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    _write(path / "base.txt", "original\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "initial commit")
    ref = _git(path, "symbolic-ref", "HEAD").strip()
    branch = ref[len("refs/heads/") :]
    commit = _git(path, "rev-parse", "HEAD").strip()
    return branch, commit


@contextlib.contextmanager
def _chdir(path: Path) -> Iterator[None]:
    previous = Path.cwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(str(previous))


def _read_calls(scenario_path: Path) -> List[Dict[str, Any]]:
    calls_file = Path(str(scenario_path) + ".calls.jsonl")
    if not calls_file.is_file():
        return []
    return [json.loads(line) for line in calls_file.read_text(encoding="utf-8").splitlines() if line.strip()]


class E2ERunTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.harness_dir = self.root / "harness"
        self.harness_dir.mkdir()
        self.env = {HOME_ENV: str(self.home)}

    def _setup_site(
        self,
        *,
        cwd: Optional[Path] = None,
        limits: Optional[Dict[str, Any]] = None,
        queue_dir: str = "queue",
        runs_dir: str = "runs",
        install_preflight: bool = True,
    ) -> Path:
        base_dir = cwd or self.harness_dir
        data = example_site_dict()
        data["engines"]["opencode"]["command"] = fake_agent.command(sys.executable)
        data["queue_dir"] = queue_dir
        data["runs_dir"] = runs_dir
        if limits:
            data["limits"].update(limits)
        site_path = base_dir / "site.json"
        _write(site_path, json.dumps(data, indent=2) + "\n")
        if install_preflight:
            site = load_site(site_path)
            with mock.patch.dict(os.environ, self.env, clear=False):
                config_path = site.path("opencode_config")
            _write(config_path, "// %s\n{}\n" % site.fingerprint_line())
        return site_path

    def _run_cli(
        self,
        argv: List[str],
        *,
        scenario: Optional[List[Dict[str, Any]]] = None,
        cwd: Optional[Path] = None,
    ) -> Tuple[int, str, str, Optional[Path]]:
        env = dict(self.env)
        scenario_path: Optional[Path] = None
        if scenario is not None:
            scenario_path = self.root / ("scenario_%d.json" % len(list(self.root.glob("scenario_*.json"))))
            _write(scenario_path, json.dumps(scenario))
            env[fake_agent.SCENARIO_ENV] = str(scenario_path)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=False):
            with _chdir(cwd or self.harness_dir):
                with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                    code = cli.main(argv)
        return code, stdout_buf.getvalue(), stderr_buf.getvalue(), scenario_path

    def _write_ready_task(self, queue_dir: Path, filename: str, content: str) -> Path:
        path = queue_dir / "ready" / filename
        _write(path, content)
        return path

    def test_preflight_missing_exits_2_with_install_hint(self) -> None:
        site_path = self._setup_site(install_preflight=False)
        code, _, err, _ = self._run_cli(["run", "--site", str(site_path)])
        self.assertEqual(code, 2)
        self.assertIn("install", err.lower())

    def test_no_ready_tasks_exits_0(self) -> None:
        site_path = self._setup_site()
        code, out, err, _ = self._run_cli(["run", "--site", str(site_path)])
        self.assertEqual(code, 0, err)
        self.assertIn("no ready tasks", out.lower())

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_pass_first_attempt_commits_on_run_branch_and_writes_report(self) -> None:
        repo = self.root / "repo_pass"
        orig_branch, orig_commit = _init_repo(repo)
        site_path = self._setup_site()
        queue_dir = self.harness_dir / "queue"
        self._write_ready_task(
            queue_dir,
            "001-hello.md",
            "---\nid: 001-hello\nworkdir: %s\n---\n# Create hello\n\n## Goal\nWrite out.txt.\n\n"
            "## Deliverables\n- out.txt\n\n## Checks\n%s -c \"assert open('out.txt').read().strip() == 'done'\"\n"
            % (repo, sys.executable),
        )

        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path)],
            scenario=[{"write": {"out.txt": "done\n"}, "say": "DONE"}],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("passed: 1", out)
        self.assertIn("report:", out)

        # Task moved to done.
        self.assertTrue((queue_dir / "done" / "001-hello.md").is_file())
        self.assertFalse((queue_dir / "ready" / "001-hello.md").exists())

        # Original branch checked out and untouched; commit exists on llmmanager/<run_id>.
        self.assertEqual(_git(repo, "symbolic-ref", "--short", "HEAD").strip(), orig_branch)
        self.assertEqual(_git(repo, "rev-parse", "HEAD").strip(), orig_commit)
        run_dir = runstate.latest_run(self.harness_dir / "runs")
        self.assertIsNotNone(run_dir)
        assert run_dir is not None
        self.assertTrue((run_dir.path / "report.md").is_file())
        run_branch = "llmmanager/" + run_dir.run_id
        self.assertIn(run_branch, _git(repo, "branch", "--list", run_branch))
        committed_file = _git(repo, "show", "%s:out.txt" % run_branch).strip()
        self.assertEqual(committed_file, "done")

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_fail_then_pass_second_brief_contains_failing_check_output(self) -> None:
        repo = self.root / "repo_retry"
        _init_repo(repo)
        site_path = self._setup_site()
        check_cmd = "%s -c \"import sys; v = open('val.txt').read().strip(); print('GOT=' + v); sys.exit(0 if v == 'good' else 1)\"" % sys.executable
        self._write_ready_task(
            self.harness_dir / "queue",
            "001-retry.md",
            "---\nid: 001-retry\nworkdir: %s\n---\n# Retry task\n\n## Goal\nWrite good.\n\n"
            "## Deliverables\n- val.txt\n\n## Checks\n%s\n" % (repo, check_cmd),
        )

        code, out, err, scenario_path = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[
                {"write": {"val.txt": "bad\n"}, "say": "DONE"},
                {"write": {"val.txt": "good\n"}, "say": "DONE"},
            ],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        assert scenario_path is not None
        calls = _read_calls(scenario_path)
        self.assertEqual(len(calls), 2)
        self.assertIn("GOT=bad", calls[1]["brief"])

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_review_rejection_then_pass(self) -> None:
        repo = self.root / "repo_review"
        _init_repo(repo)
        site_path = self._setup_site()
        self._write_ready_task(
            self.harness_dir / "queue",
            "001-rev.md",
            "---\nid: 001-rev\nworkdir: %s\n---\n# Reviewed task\n\n## Goal\nWrite doc.md.\n\n"
            "## Deliverables\n- doc.md\n\n## Criteria\n- Includes summary\n" % repo,
        )

        code, out, err, scenario_path = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[
                {"expect_agent": "llmm-worker", "write": {"doc.md": "draft\n"}, "say": "DONE"},
                {"expect_agent": "llmm-reviewer", "say": "REASONS:\n- missing summary section\nVERDICT: FAIL"},
                {"expect_agent": "llmm-worker", "write": {"doc.md": "draft\nsummary\n"}, "say": "DONE"},
                {"expect_agent": "llmm-reviewer", "say": "REASONS:\n- summary present\nVERDICT: PASS"},
            ],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        assert scenario_path is not None
        calls = _read_calls(scenario_path)
        self.assertEqual(len(calls), 4)
        self.assertIn("missing summary section", calls[2]["brief"])

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_all_attempts_fail_rolls_back_saves_patch_and_exits_1(self) -> None:
        repo = self.root / "repo_fail"
        orig_branch, orig_commit = _init_repo(repo)
        site_path = self._setup_site(limits={"max_attempts": 2, "attempt_order": ["strong", "fast"]})
        queue_dir = self.harness_dir / "queue"
        self._write_ready_task(
            queue_dir,
            "001-fail.md",
            "---\nid: 001-fail\nworkdir: %s\n---\n# Always fail\n\n## Goal\nWrite ok.\n\n"
            "## Deliverables\n- bad.txt\n\n## Checks\n%s -c \"import sys; sys.exit(1)\"\n"
            % (repo, sys.executable),
        )

        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[
                {"write": {"bad.txt": "attempt1\n"}, "say": "DONE"},
                {"write": {"bad.txt": "attempt2\n"}, "say": "DONE"},
            ],
        )
        self.assertEqual(code, 1, err + "\n" + out)
        self.assertTrue((queue_dir / "failed" / "001-fail.md").is_file())
        run_dir = runstate.latest_run(self.harness_dir / "runs")
        assert run_dir is not None
        patch = run_dir.path / "tasks" / "001-fail" / "failed.patch"
        self.assertTrue(patch.is_file())
        self.assertIn("attempt2", patch.read_text(encoding="utf-8"))
        self.assertEqual(_git(repo, "status", "--porcelain").strip(), "")
        self.assertEqual(_git(repo, "symbolic-ref", "--short", "HEAD").strip(), orig_branch)
        self.assertEqual(_git(repo, "rev-parse", "HEAD").strip(), orig_commit)

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_agent_timeout_fails_attempt(self) -> None:
        repo = self.root / "repo_timeout"
        _init_repo(repo)
        site_path = self._setup_site(
            limits={"max_attempts": 2, "attempt_order": ["strong", "strong"], "execute_timeout_s": 1}
        )
        self._write_ready_task(
            self.harness_dir / "queue",
            "001-slow.md",
            "---\nid: 001-slow\nworkdir: %s\n---\n# Timeout test\n\n## Goal\nWrite out.txt.\n\n"
            "## Deliverables\n- out.txt\n\n## Checks\n%s -c \"assert open('out.txt').read().strip() == 'ok'\"\n"
            % (repo, sys.executable),
        )

        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[
                {"sleep": 10, "say": "too late"},
                {"write": {"out.txt": "ok\n"}, "say": "DONE"},
            ],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        run_dir = runstate.latest_run(self.harness_dir / "runs")
        assert run_dir is not None
        rows = run_dir.read_results()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]["attempts"]), 2)
        self.assertFalse(rows[0]["attempts"][0]["engine_ok"])
        self.assertIn("timed out", rows[0]["attempts"][0]["failure"].lower())

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_dependency_on_failed_task_is_skipped_and_stays_ready(self) -> None:
        repo = self.root / "repo_dep"
        _init_repo(repo)
        site_path = self._setup_site(limits={"max_attempts": 1, "attempt_order": ["strong"]})
        queue_dir = self.harness_dir / "queue"
        self._write_ready_task(
            queue_dir,
            "001-first.md",
            "---\nid: 001-first\nworkdir: %s\n---\n# First\n\n## Goal\nFail.\n\n"
            "## Checks\n%s -c \"import sys; sys.exit(1)\"\n" % (repo, sys.executable),
        )
        self._write_ready_task(
            queue_dir,
            "002-second.md",
            "---\nid: 002-second\nworkdir: %s\ndepends: 001-first\n---\n# Second\n\n## Goal\nDepend.\n\n"
            "## Checks\n%s -c \"print('ok')\"\n" % (repo, sys.executable),
        )

        code, out, _, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[{"say": "DONE"}],
        )
        self.assertEqual(code, 1)
        self.assertTrue((queue_dir / "failed" / "001-first.md").is_file())
        self.assertTrue((queue_dir / "ready" / "002-second.md").is_file())
        self.assertIn("skipped: 1", out)

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_dirty_repository_is_refused_and_left_untouched(self) -> None:
        repo = self.root / "repo_dirty"
        orig_branch, orig_commit = _init_repo(repo)
        _write(repo / "base.txt", "user uncommitted edit\n")
        _write(repo / "user_notes.txt", "do not touch\n")
        status_before = _git(repo, "status", "--porcelain", "--untracked-files=all")

        site_path = self._setup_site()
        queue_dir = self.harness_dir / "queue"
        self._write_ready_task(
            queue_dir,
            "001-dirty.md",
            "---\nid: 001-dirty\nworkdir: %s\n---\n# Dirty\n\n## Goal\nEdit.\n\n"
            "## Checks\n%s -c \"print('ok')\"\n" % (repo, sys.executable),
        )

        code, out, _, scenario_path = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[{"write": {"base.txt": "OVERWRITTEN"}, "say": "DONE"}],
        )
        self.assertEqual(code, 1)
        self.assertIn("skipped: 1", out)
        self.assertIn("no task passed", out.lower())
        assert scenario_path is not None
        self.assertEqual(_read_calls(scenario_path), [])
        self.assertEqual((repo / "base.txt").read_text(encoding="utf-8"), "user uncommitted edit\n")
        self.assertEqual((repo / "user_notes.txt").read_text(encoding="utf-8"), "do not touch\n")
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), status_before)
        self.assertEqual(_git(repo, "symbolic-ref", "--short", "HEAD").strip(), orig_branch)
        self.assertEqual(_git(repo, "rev-parse", "HEAD").strip(), orig_commit)
        self.assertTrue((queue_dir / "ready" / "001-dirty.md").is_file())

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_queue_and_runs_inside_repo_do_not_dirty_and_survive_rollback(self) -> None:
        repo = self.root / "repo_self_hosted"
        _init_repo(repo)
        site_path = self._setup_site(cwd=repo, limits={"max_attempts": 1, "attempt_order": ["strong"]})
        # Exclude site.json too so only queue/ and runs/ test D2 exclusion.
        _write(repo / ".gitignore", "site.json\n")
        _git(repo, "add", ".gitignore")
        _git(repo, "commit", "-q", "-m", "ignore site.json")

        queue_dir = repo / "queue"
        self._write_ready_task(
            queue_dir,
            "001-rollback.md",
            "---\nid: 001-rollback\n---\n# Fail inside repo\n\n## Goal\nFail.\n\n"
            "## Deliverables\n- temp.txt\n\n## Checks\n%s -c \"import sys; sys.exit(1)\"\n" % sys.executable,
        )

        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[{"write": {"temp.txt": "should be discarded\n"}, "say": "DONE"}],
            cwd=repo,
        )
        self.assertEqual(code, 1, err + "\n" + out)
        self.assertIn("failed: 1", out)
        # Task rolled back temp.txt, but queue/ and runs/ inside the repo survived!
        self.assertFalse((repo / "temp.txt").exists())
        self.assertTrue((queue_dir / "failed" / "001-rollback.md").is_file())
        run_dir = runstate.latest_run(repo / "runs")
        self.assertIsNotNone(run_dir)
        assert run_dir is not None
        self.assertTrue((run_dir.path / "report.md").is_file())
        self.assertTrue((run_dir.path / "tasks" / "001-rollback" / "failed.patch").is_file())

    def test_non_git_folder_pass_and_failure_stops_remaining(self) -> None:
        nongit = self.root / "nongit_work"
        nongit.mkdir()
        site_path = self._setup_site(limits={"max_attempts": 1, "attempt_order": ["strong"]})
        queue_dir = self.harness_dir / "queue"
        self._write_ready_task(
            queue_dir,
            "001-ok.md",
            "---\nid: 001-ok\nworkdir: %s\n---\n# Pass\n\n## Goal\nWrite a.txt.\n\n"
            "## Deliverables\n- a.txt\n\n## Checks\n%s -c \"assert open('a.txt').read().strip() == 'ok'\"\n"
            % (nongit, sys.executable),
        )
        self._write_ready_task(
            queue_dir,
            "002-fail.md",
            "---\nid: 002-fail\nworkdir: %s\n---\n# Fail\n\n## Goal\nFail.\n\n"
            "## Checks\n%s -c \"import sys; sys.exit(1)\"\n" % (nongit, sys.executable),
        )
        self._write_ready_task(
            queue_dir,
            "003-after.md",
            "---\nid: 003-after\nworkdir: %s\n---\n# After\n\n## Goal\nSkip.\n\n"
            "## Checks\n%s -c \"print('ok')\"\n" % (nongit, sys.executable),
        )

        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[
                {"write": {"a.txt": "ok\n"}, "say": "DONE"},
                {"write": {"b.txt": "partial\n"}, "say": "DONE"},
            ],
        )
        self.assertEqual(code, 1, err + "\n" + out)
        self.assertIn("passed: 1", out)
        self.assertIn("failed: 1", out)
        self.assertIn("skipped: 1", out)
        self.assertTrue((queue_dir / "done" / "001-ok.md").is_file())
        self.assertTrue((queue_dir / "failed" / "002-fail.md").is_file())
        self.assertTrue((queue_dir / "ready" / "003-after.md").is_file())

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_resume_interrupted_run_uses_same_run_id(self) -> None:
        repo = self.root / "repo_resume"
        _init_repo(repo)
        site_path = self._setup_site()
        runs_dir = self.harness_dir / "runs"
        interrupted_id = "20261130-010203"
        existing = runstate.RunDir(runs_dir, interrupted_id)
        existing.ensure()
        existing.save_state({"status": "running", "run_id": interrupted_id, "tasks": ["001-resumed"]})
        # The interrupted process is gone; the lock file it left behind must not block the resume.
        _write(runs_dir / "run.lock", "99999999\n")

        self._write_ready_task(
            self.harness_dir / "queue",
            "001-resumed.md",
            "---\nid: 001-resumed\nworkdir: %s\n---\n# Resumed\n\n## Goal\nWrite ok.\n\n"
            "## Deliverables\n- res.txt\n\n## Checks\n%s -c \"assert open('res.txt').read().strip() == 'yes'\"\n"
            % (repo, sys.executable),
        )

        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[{"write": {"res.txt": "yes\n"}, "say": "DONE"}],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertEqual(runstate.list_runs(runs_dir), [interrupted_id])
        self.assertEqual(existing.load_state()["status"], "finished")
        self.assertIn(interrupted_id, out)

    def test_second_run_is_refused_while_another_run_is_in_progress(self) -> None:
        # A run whose state says "running" is resumed only when no live process holds the run
        # lock. Otherwise two processes would run the same tasks in the same tree at once.
        work = self.root / "work_overlap"
        work.mkdir()
        site_path = self._setup_site()
        queue_dir = self.harness_dir / "queue"
        runs_dir = self.harness_dir / "runs"
        self._write_ready_task(
            queue_dir,
            "001-slow.md",
            "---\nid: 001-slow\nworkdir: %s\n---\n# Slow\n\n## Goal\nWrite a.txt.\n\n"
            "## Deliverables\n- a.txt\n\n## Checks\n%s -c \"print('ok')\"\n" % (work, sys.executable),
        )
        scenario_path = self.root / "scenario_first_run.json"
        _write(scenario_path, json.dumps([{"sleep": 3, "write": {"a.txt": "first\n"}, "say": "DONE"}]))
        env = dict(os.environ)
        env.update(self.env)
        env[fake_agent.SCENARIO_ENV] = str(scenario_path)
        env["PYTHONPATH"] = str(REPO_ROOT)
        first = subprocess.Popen(
            [sys.executable, "-m", "llmmanager", "run", "--site", str(site_path), "--skip-preflight"],
            cwd=str(self.harness_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 60
            while not Path(str(scenario_path) + ".calls.jsonl").is_file():  # the first run's agent has started
                self.assertIsNone(first.poll(), "the first run ended before its agent started")
                self.assertLess(time.monotonic(), deadline, "the first run did not start its agent")
                time.sleep(0.05)
            run_id = runstate.list_runs(runs_dir)[0]
            self.assertEqual(runstate.RunDir(runs_dir, run_id).load_state().get("status"), "running")

            # No scenario for this one: its agent must never start.
            code, out, err, _ = self._run_cli(["run", "--site", str(site_path), "--skip-preflight"])
            self.assertEqual(code, 2, err + "\n" + out)
            self.assertIn("another run is in progress", err)
            self.assertEqual(len(err.strip().splitlines()), 1)

            first_out, first_err = first.communicate(timeout=120)
        finally:
            if first.poll() is None:
                first.kill()
                first.communicate()
        first_output = (first_err + first_out).decode("utf-8", "replace")
        self.assertEqual(first.returncode, 0, first_output)

        # The task ran once, in one run, and its file is where a passed task belongs.
        self.assertEqual(runstate.list_runs(runs_dir), [run_id])
        rows = runstate.RunDir(runs_dir, run_id).read_results()
        self.assertEqual([(row["task_id"], row["status"]) for row in rows], [("001-slow", "passed")])
        self.assertEqual(len(_read_calls(scenario_path)), 1)
        self.assertTrue((queue_dir / "done" / "001-slow.md").is_file())
        self.assertEqual([path.name for path in (queue_dir / "failed").iterdir()], [])

        # The first run is over, so the next one is not refused.
        code, out, err, _ = self._run_cli(["run", "--site", str(site_path), "--skip-preflight"])
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("no ready tasks", out.lower())

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_queue_tracked_by_the_work_repository_is_refused_before_anything_runs(self) -> None:
        # Excluding the queue folder has no effect on task files git already tracks: a move would
        # show as a deletion, a rollback would put the file back in ready/, and the next commit
        # would take the deletions of other task files with it.
        repo = self.root / "repo_tracked_queue"
        _init_repo(repo)
        site_path = self._setup_site(cwd=repo, limits={"max_attempts": 1, "attempt_order": ["strong"]})
        _write(repo / ".gitignore", "site.json\n")
        queue_dir = repo / "queue"
        self._write_ready_task(
            queue_dir,
            "001-a.md",
            "---\nid: 001-a\n---\n# A\n\n## Goal\nWrite a.txt.\n\n## Deliverables\n- a.txt\n\n"
            "## Checks\n%s -c \"print('ok')\"\n" % sys.executable,
        )
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "commit the queue")
        orig_branch = _git(repo, "symbolic-ref", "--short", "HEAD").strip()
        orig_commit = _git(repo, "rev-parse", "HEAD").strip()

        code, out, err, scenario_path = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[{"write": {"a.txt": "x\n"}, "say": "DONE"}],
            cwd=repo,
        )
        self.assertEqual(code, 2, err + "\n" + out)
        self.assertIn("queue", err)
        self.assertIn("git rm -r --cached", err)
        self.assertEqual(len(err.strip().splitlines()), 1)

        # Nothing ran, the task is still ready, and the repository is exactly as it was.
        assert scenario_path is not None
        self.assertEqual(_read_calls(scenario_path), [])
        self.assertTrue((queue_dir / "ready" / "001-a.md").is_file())
        self.assertEqual(runstate.list_runs(repo / "runs"), [])
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(_git(repo, "symbolic-ref", "--short", "HEAD").strip(), orig_branch)
        self.assertEqual(_git(repo, "rev-parse", "HEAD").strip(), orig_commit)

        # After the remedy the message gives, the same command runs the task.
        _git(repo, "rm", "-r", "-q", "--cached", "--", "queue")
        _git(repo, "commit", "-q", "-m", "stop tracking the queue")
        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[{"write": {"a.txt": "x\n"}, "say": "DONE"}],
            cwd=repo,
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("passed: 1", out)
        self.assertTrue((queue_dir / "done" / "001-a.md").is_file())
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_repo_left_on_different_run_branch_skips_its_tasks_and_runs_other_repos(self) -> None:
        repo_a = self.root / "repo_left_on_old_run"
        _init_repo(repo_a)
        _git(repo_a, "checkout", "-b", "llmmanager/20261130-000001")

        repo_b = self.root / "repo_clean_other"
        orig_b, _ = _init_repo(repo_b)

        site_path = self._setup_site()
        queue_dir = self.harness_dir / "queue"
        self._write_ready_task(
            queue_dir,
            "001-stuck.md",
            "---\nid: 001-stuck\nworkdir: %s\n---\n# Stuck repo\n\n## Goal\nWrite x.\n\n"
            "## Checks\n%s -c \"print('ok')\"\n" % (repo_a, sys.executable),
        )
        self._write_ready_task(
            queue_dir,
            "002-good.md",
            "---\nid: 002-good\nworkdir: %s\n---\n# Clean repo\n\n## Goal\nWrite y.txt.\n\n"
            "## Deliverables\n- y.txt\n\n## Checks\n%s -c \"assert open('y.txt').read().strip() == 'ok'\"\n"
            % (repo_b, sys.executable),
        )

        # One skipped (left on old run branch) and one passed -> exit 0.
        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[{"write": {"y.txt": "ok\n"}, "say": "DONE"}],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("passed: 1", out)
        self.assertIn("skipped: 1", out)
        self.assertIn("llmmanager/20261130-000001", out)
        self.assertTrue((queue_dir / "ready" / "001-stuck.md").is_file())
        self.assertTrue((queue_dir / "done" / "002-good.md").is_file())
        self.assertEqual(_git(repo_a, "symbolic-ref", "--short", "HEAD").strip(), "llmmanager/20261130-000001")
        self.assertEqual(_git(repo_b, "symbolic-ref", "--short", "HEAD").strip(), orig_b)

        # Now only 001-stuck remains -> 0 passed, 1 skipped -> exit 1 with message.
        code, out, err, _ = self._run_cli(
            ["run", "--site", str(site_path), "--skip-preflight"],
            scenario=[{"say": "DONE"}],
        )
        self.assertEqual(code, 1, err + "\n" + out)
        self.assertIn("skipped: 1", out)
        self.assertIn("no task passed", out.lower())


if __name__ == "__main__":
    unittest.main()
