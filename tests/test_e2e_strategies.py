"""End-to-end tests for standalone strategy commands (refine, vote, panel, compete)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from unittest import mock

from llmmanager import cli
from llmmanager.site import HOME_ENV
from tests.fakes import fake_agent
from tests.support import example_site_dict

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
    _write(path / "base.txt", "initial\n")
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


class E2EStrategyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.harness_dir = self.root / "harness"
        self.harness_dir.mkdir()
        self.env = {HOME_ENV: str(self.home)}

    def _setup_site(self, limits: Optional[Dict[str, Any]] = None) -> Path:
        data = example_site_dict()
        data["engines"]["opencode"]["command"] = fake_agent.command(sys.executable)
        if limits:
            data["limits"].update(limits)
        site_path = self.harness_dir / "site.json"
        _write(site_path, json.dumps(data, indent=2) + "\n")
        return site_path

    def _run_cli(
        self,
        argv: List[str],
        scenario: List[Dict[str, Any]],
    ) -> Tuple[int, str, str, Path]:
        scenario_path = self.root / ("scenario_%d.json" % len(list(self.root.glob("scenario_*.json"))))
        _write(scenario_path, json.dumps(scenario))
        env = dict(self.env)
        env[fake_agent.SCENARIO_ENV] = str(scenario_path)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=False):
            with _chdir(self.harness_dir):
                with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                    code = cli.main(argv)
        return code, stdout_buf.getvalue(), stderr_buf.getvalue(), scenario_path

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_refine_rejects_once_then_accepts_and_commits_on_run_branch(self) -> None:
        repo = self.root / "repo_refine"
        orig_branch, orig_commit = _init_repo(repo)
        site_path = self._setup_site()
        task_file = self.root / "refine_task.md"
        _write(
            task_file,
            "---\nid: ref-1\n---\n# Write doc\n\n## Goal\nCreate guide.md.\n\n"
            "## Deliverables\n- guide.md\n\n## Criteria\n- Has examples\n",
        )

        code, out, err, _ = self._run_cli(
            ["refine", str(task_file), "--site", str(site_path), "--workdir", str(repo), "--rounds", "3"],
            scenario=[
                {"expect_agent": "llmm-worker", "write": {"guide.md": "v1\n"}, "say": "DONE"},
                {"expect_agent": "llmm-reviewer", "say": "REASONS:\n- guide.md lacks examples\nVERDICT: FAIL"},
                {"expect_agent": "llmm-worker", "write": {"guide.md": "v2 with examples\n"}, "say": "DONE"},
                {"expect_agent": "llmm-reviewer", "say": "REASONS:\n- no blocking defect\nVERDICT: PASS"},
            ],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("status: passed", out)
        self.assertIn("critique_files:", out)
        self.assertIn("branch: llmmanager/", out)

        # Original branch restored and untouched; run branch holds v2.
        self.assertEqual(_git(repo, "symbolic-ref", "--short", "HEAD").strip(), orig_branch)
        self.assertEqual(_git(repo, "rev-parse", "HEAD").strip(), orig_commit)
        branch_line = [line for line in out.splitlines() if line.startswith("branch: ")][0]
        run_branch = branch_line.split("branch: ", 1)[1].strip()
        self.assertEqual(_git(repo, "show", "%s:guide.md" % run_branch).strip(), "v2 with examples")

    def test_vote_majority_and_no_agreement(self) -> None:
        site_path = self._setup_site(limits={"concurrency": 1})
        work = self.root / "vote_work"
        work.mkdir()
        # Plain text request (not a task file) wrapped automatically.
        question_file = self.root / "leak_question.txt"
        _write(question_file, "Is the leak in cache.py? Answer yes or no.\n")

        # Majority: 2 yes, 1 no -> exit 0.
        code, out, err, _ = self._run_cli(
            ["vote", str(question_file), "--site", str(site_path), "--workdir", str(work), "--samples", "3"],
            scenario=[
                {"expect_agent": "llmm-reviewer", "say": "Checked cache.py.\nANSWER: yes"},
                {"expect_agent": "llmm-reviewer", "say": "No eviction found.\nANSWER: Yes."},
                {"expect_agent": "llmm-reviewer", "say": "Looks okay.\nANSWER: no"},
            ],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("status: passed", out)
        self.assertIn("answer_file:", out)
        answer_path = Path([line for line in out.splitlines() if line.startswith("answer_file: ")][0].split(": ", 1)[1])
        self.assertTrue(answer_path.is_file())
        self.assertIn("표본 3개 중 2개 일치", answer_path.read_text(encoding="utf-8"))

        # No agreement: 3 different answers -> exit 1.
        code, out, err, _ = self._run_cli(
            ["vote", str(question_file), "--site", str(site_path), "--workdir", str(work), "--samples", "3"],
            scenario=[
                {"expect_agent": "llmm-reviewer", "say": "ANSWER: yes"},
                {"expect_agent": "llmm-reviewer", "say": "ANSWER: no"},
                {"expect_agent": "llmm-reviewer", "say": "ANSWER: maybe"},
            ],
        )
        self.assertEqual(code, 1, err + "\n" + out)
        self.assertIn("status: failed", out)
        self.assertIn("no agreement", out)
        self.assertIn("answer_file:", out)

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_panel_runs_review_only_on_dirty_git_tree(self) -> None:
        repo = self.root / "repo_panel_dirty"
        _init_repo(repo)
        # Make tree dirty with uncommitted user edits and untracked file.
        _write(repo / "base.txt", "user wip edit\n")
        _write(repo / "wip.txt", "untracked wip\n")
        status_before = _git(repo, "status", "--porcelain", "--untracked-files=all")

        site_path = self._setup_site(limits={"concurrency": 1})
        task_file = self.root / "panel_task.md"
        _write(
            task_file,
            "---\nid: pan-1\n---\n# Review WIP\n\n## Goal\nReview base.txt.\n\n## Criteria\n- Looks right\n",
        )

        code, out, err, scenario_path = self._run_cli(
            ["panel", str(task_file), "--site", str(site_path), "--workdir", str(repo)],
            scenario=[
                {"expect_agent": "llmm-reviewer", "say": "REASONS:\n- ok\nVERDICT: PASS"},
            ],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("status: passed", out)
        self.assertIn("panel_file:", out)
        panel_path = Path([line for line in out.splitlines() if line.startswith("panel_file: ")][0].split(": ", 1)[1])
        self.assertTrue(panel_path.is_file())

        # No worker ran, only 3 lens reviewers, and dirty tree is completely untouched.
        calls = _read_calls(scenario_path)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(call["agent"] == "llmm-reviewer" for call in calls))
        self.assertEqual((repo / "base.txt").read_text(encoding="utf-8"), "user wip edit\n")
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), status_before)

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_compete_in_git_repo_picks_b_commits_on_run_branch_and_cleans_worktrees(self) -> None:
        repo = self.root / "repo_compete"
        orig_branch, orig_commit = _init_repo(repo)
        # Concurrency 1 ensures deterministic step order: A gets step 0, B gets step 1, judge gets step 2.
        site_path = self._setup_site(limits={"concurrency": 1})
        task_file = self.root / "compete_task.md"
        _write(
            task_file,
            "---\nid: cmp-1\n---\n# Add helper\n\n## Goal\nCreate helper.txt.\n\n"
            "## Deliverables\n- helper.txt\n\n## Checks\n%s -c \"assert open('helper.txt').read().strip().startswith('sol')\"\n"
            % sys.executable,
        )

        code, out, err, _ = self._run_cli(
            [
                "compete",
                str(task_file),
                "--site",
                str(site_path),
                "--workdir",
                str(repo),
                "--candidates",
                "2",
                "--pick",
                "model",
            ],
            scenario=[
                {"expect_agent": "llmm-worker", "write": {"helper.txt": "sol-A\n"}, "say": "DONE"},
                {"expect_agent": "llmm-worker", "write": {"helper.txt": "sol-B\n"}, "say": "DONE"},
                {"expect_agent": "llmm-reviewer", "say": "Candidate B is cleaner.\nWINNER: B"},
            ],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("status: passed", out)
        self.assertIn("comparison_file:", out)
        self.assertIn("branch: llmmanager/", out)

        comp_path = Path(
            [line for line in out.splitlines() if line.startswith("comparison_file: ")][0].split(": ", 1)[1]
        )
        self.assertTrue(comp_path.is_file())
        # Worktrees removed.
        task_dir = comp_path.parent
        self.assertFalse((task_dir / "cand-A" / "wt").exists())
        self.assertFalse((task_dir / "cand-B" / "wt").exists())

        # Original branch checked out and untouched.
        self.assertEqual(_git(repo, "symbolic-ref", "--short", "HEAD").strip(), orig_branch)
        self.assertEqual(_git(repo, "rev-parse", "HEAD").strip(), orig_commit)

        # Only the run branch remains under llmmanager/* (candidate branches deleted), holding B's change.
        branch_line = [line for line in out.splitlines() if line.startswith("branch: ")][0]
        run_branch = branch_line.split("branch: ", 1)[1].strip()
        remaining = [b.strip().lstrip("* ") for b in _git(repo, "branch", "--list", "llmmanager/*").splitlines() if b.strip()]
        self.assertEqual(remaining, [run_branch])
        self.assertEqual(_git(repo, "show", "%s:helper.txt" % run_branch).strip(), "sol-B")


if __name__ == "__main__":
    unittest.main()
