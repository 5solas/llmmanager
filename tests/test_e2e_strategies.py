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
from collections.abc import Generator
from pathlib import Path
from typing import Any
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


def _init_repo(path: Path) -> tuple[str, str]:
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
def _chdir(path: Path) -> Generator[None]:
    previous = Path.cwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(str(previous))


def _read_calls(scenario_path: Path) -> list[dict[str, Any]]:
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

    def _setup_site(self, limits: dict[str, Any] | None = None) -> Path:
        data = example_site_dict()
        data["engines"]["opencode"]["command"] = fake_agent.command(sys.executable)
        if limits:
            data["limits"].update(limits)
        site_path = self.harness_dir / "site.json"
        _write(site_path, json.dumps(data, indent=2) + "\n")
        return site_path

    def _run_cli(
        self,
        argv: list[str],
        scenario: list[dict[str, Any]],
        cwd: Path | None = None,
    ) -> tuple[int, str, str, Path]:
        scenario_path = self.root / ("scenario_%d.json" % len(list(self.root.glob("scenario_*.json"))))
        _write(scenario_path, json.dumps(scenario))
        env = dict(self.env)
        env[fake_agent.SCENARIO_ENV] = str(scenario_path)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=False):
            with _chdir(cwd or self.harness_dir):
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
        remaining = [
            b.strip().lstrip("* ") for b in _git(repo, "branch", "--list", "llmmanager/*").splitlines() if b.strip()
        ]
        self.assertEqual(remaining, [run_branch])
        self.assertEqual(_git(repo, "show", "%s:helper.txt" % run_branch).strip(), "sol-B")

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_refine_runs_as_its_skill_says_with_task_and_site_file_in_the_project(self) -> None:
        # llmm-refine: write refine-task.md in the project folder, then run the command there.
        # The files handed to the command are not the user's uncommitted work.
        repo = self.root / "proj_refine"
        orig_branch, orig_commit = _init_repo(repo)
        shutil.copyfile(str(self._setup_site()), str(repo / "site.json"))
        _write(
            repo / "refine-task.md",
            "# Write the migration guide\n\n## Goal\nWrite docs/migration.md.\n\n"
            "## Deliverables\n- docs/migration.md\n\n## Criteria\n- Every renamed key is listed\n",
        )

        code, out, err, scenario_path = self._run_cli(
            ["refine", "refine-task.md", "--rounds", "3"],
            scenario=[
                {"expect_agent": "llmm-worker", "write": {"docs/migration.md": "guide\n"}, "say": "DONE"},
                {"expect_agent": "llmm-reviewer", "say": "REASONS:\n- no blocking defect\nVERDICT: PASS"},
            ],
            cwd=repo,
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("status: passed", out)
        self.assertEqual(len(_read_calls(scenario_path)), 2)

        # The run folder, the task file and the site file are still there and none of them dirties the tree.
        self.assertTrue((repo / "runs" / "adhoc").is_dir())
        self.assertTrue((repo / "refine-task.md").is_file())
        self.assertTrue((repo / "site.json").is_file())
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(_git(repo, "symbolic-ref", "--short", "HEAD").strip(), orig_branch)
        self.assertEqual(_git(repo, "rev-parse", "HEAD").strip(), orig_commit)
        run_branch = [line for line in out.splitlines() if line.startswith("branch: ")][0].split(": ", 1)[1]
        self.assertEqual(
            _git(repo, "ls-tree", "-r", "--name-only", run_branch).split(), ["base.txt", "docs/migration.md"]
        )

        # The printed run id opens the run in the other commands.
        run_id = [line for line in out.splitlines() if line.startswith("run: ")][0].split(": ", 1)[1]
        self.assertEqual(run_branch, "llmmanager/" + run_id)
        code, out, err, _ = self._run_cli(["status", "--run", run_id], scenario=[{"say": "unused"}], cwd=repo)
        self.assertEqual(code, 0, err)
        self.assertIn("passed: 1", out)

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_compete_runs_with_its_task_file_inside_the_work_repository(self) -> None:
        repo = self.root / "proj_compete"
        _init_repo(repo)
        site_path = self._setup_site(limits={"concurrency": 1})
        task_file = repo / "compete-task.md"
        _write(
            task_file,
            "# Add helper\n\n## Goal\nCreate helper.txt.\n\n## Deliverables\n- helper.txt\n\n"
            "## Checks\n%s -c \"assert open('helper.txt').read().strip() == 'sol'\"\n" % sys.executable,
        )

        # Started from another folder, with the project given by --workdir.
        code, out, err, scenario_path = self._run_cli(
            ["compete", str(task_file), "--site", str(site_path), "--workdir", str(repo), "--candidates", "1"],
            scenario=[{"expect_agent": "llmm-worker", "write": {"helper.txt": "sol\n"}, "say": "DONE"}],
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("status: passed", out)
        self.assertEqual(len(_read_calls(scenario_path)), 1)
        self.assertTrue(task_file.is_file())
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")

        # A task file that is committed is the user's file: an uncommitted edit to it still blocks the run.
        _git(repo, "add", "-f", "compete-task.md")
        _git(repo, "commit", "-q", "-m", "keep the task file")
        _write(task_file, task_file.read_text(encoding="utf-8") + "\n## Criteria\n- Short\n")
        code, out, err, scenario_path = self._run_cli(
            ["compete", str(task_file), "--site", str(site_path), "--workdir", str(repo), "--candidates", "1"],
            scenario=[{"expect_agent": "llmm-worker", "write": {"helper.txt": "sol\n"}, "say": "DONE"}],
        )
        self.assertEqual(code, 1, err + "\n" + out)
        self.assertIn("status: skipped", out)
        self.assertIn("uncommitted changes", out)
        self.assertEqual(_read_calls(scenario_path), [])

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_panel_and_vote_do_not_leave_their_run_folder_as_untracked_files(self) -> None:
        # Decision D2: the run folder under the current folder never dirties a repository, or the
        # next queue run would skip every task of that repository.
        repo = self.root / "proj_panel_vote"
        _init_repo(repo)
        site_path = self._setup_site(limits={"concurrency": 1})
        panel_task = self.root / "panel_task.md"
        _write(panel_task, "# Review\n\n## Goal\nReview base.txt.\n\n## Criteria\n- Looks right\n")
        question = self.root / "question.txt"
        _write(question, "Is base.txt empty? Answer yes or no.\n")

        code, out, err, _ = self._run_cli(
            ["panel", str(panel_task), "--site", str(site_path)],
            scenario=[{"expect_agent": "llmm-reviewer", "say": "REASONS:\n- ok\nVERDICT: PASS"}],
            cwd=repo,
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertTrue((repo / "runs" / "adhoc").is_dir())
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertIn("/runs/", (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines())

        code, out, err, _ = self._run_cli(
            ["vote", str(question), "--site", str(site_path), "--samples", "3"],
            scenario=[{"expect_agent": "llmm-reviewer", "say": "ANSWER: no"}],
            cwd=repo,
        )
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertEqual(len(list((repo / "runs" / "adhoc").iterdir())), 2)
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_vote_that_writes_a_deliverable_follows_the_git_safety_rules(self) -> None:
        repo = self.root / "repo_vote_deliverable"
        _write(repo / "notes.md", "v1\n")
        orig_branch, orig_commit = _init_repo(repo)
        site_path = self._setup_site(limits={"concurrency": 1})
        task_file = self.root / "q1.md"
        _write(
            task_file,
            "---\nid: q1\n---\n# Pick the mode\n\n## Goal\nWhich mode is used? Answer with one word.\n\n"
            "## Deliverables\n- notes.md\n\n## Criteria\n- One word\n",
        )
        argv = ["vote", str(task_file), "--site", str(site_path), "--workdir", str(repo), "--samples", "3"]
        scenario = [{"expect_agent": "llmm-reviewer", "say": "ANSWER: sync"}]

        # Uncommitted work in the deliverable: the vote must not run, and must not overwrite it.
        _write(repo / "notes.md", "v1\nMY UNCOMMITTED ANALYSIS\n")
        code, out, err, scenario_path = self._run_cli(argv, scenario=scenario)
        self.assertEqual(code, 1, err + "\n" + out)
        self.assertIn("status: skipped", out)
        self.assertIn("uncommitted changes", out)
        self.assertEqual(_read_calls(scenario_path), [])
        self.assertEqual((repo / "notes.md").read_text(encoding="utf-8"), "v1\nMY UNCOMMITTED ANALYSIS\n")

        # Clean tree: the answer is committed on the run branch and the original branch is untouched.
        _git(repo, "checkout", "-q", "--", "notes.md")
        code, out, err, scenario_path = self._run_cli(argv, scenario=scenario)
        self.assertEqual(code, 0, err + "\n" + out)
        self.assertIn("status: passed", out)
        self.assertIn("answer_file:", out)
        self.assertEqual(len(_read_calls(scenario_path)), 3)
        run_branch = [line for line in out.splitlines() if line.startswith("branch: ")][0].split(": ", 1)[1]
        self.assertEqual(_git(repo, "show", "%s:notes.md" % run_branch).strip(), "sync")
        self.assertEqual(_git(repo, "symbolic-ref", "--short", "HEAD").strip(), orig_branch)
        self.assertEqual(_git(repo, "rev-parse", "HEAD").strip(), orig_commit)
        self.assertEqual((repo / "notes.md").read_text(encoding="utf-8"), "v1\n")
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")


if __name__ == "__main__":
    unittest.main()
