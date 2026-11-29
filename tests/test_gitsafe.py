"""Tests for llmmanager.gitsafe."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from unittest import mock

from llmmanager import gitsafe
from llmmanager.contracts import ProcResult
from llmmanager.errors import GitError
from llmmanager.gitsafe import RUN_BRANCH_PREFIX, GitWorkspace, explain_unusable, git_for

GIT_AVAILABLE = shutil.which("git") is not None


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _run_git(
    repo_path: Path,
    args: List[str],
    *,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + args,
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        env=env,
        check=True,
    )


@unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
class GitSafeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self._temp_dir.name)
        self.repo_path = self.root / "repo"
        self.repo_path.mkdir()
        self.original_branch, self.original_commit = self._init_repo(self.repo_path)

    def tearDown(self) -> None:
        if (self.repo_path / ".git").exists():
            current_original_head = _run_git(
                self.repo_path,
                ["rev-parse", "refs/heads/" + self.original_branch],
            ).stdout.strip()
            self.assertEqual(
                current_original_head,
                self.original_commit,
                "original user branch must never gain a commit",
            )
        self._temp_dir.cleanup()

    def _init_repo(self, path: Path, configure_identity: bool = True) -> Tuple[str, str]:
        _run_git(path, ["init"])
        if configure_identity:
            _run_git(path, ["config", "user.name", "Test User"])
            _run_git(path, ["config", "user.email", "test@example.com"])
        _write_text(path / ".gitignore", "ignored.log\n")
        _write_text(path / "hello.txt", "hello\n")
        _write_text(path / "remove_me.txt", "bye\n")
        _run_git(path, ["add", "-A"])
        commit_args = ["commit", "-m", "initial commit"]
        if not configure_identity:
            commit_args = [
                "-c",
                "user.name=Init User",
                "-c",
                "user.email=init@example.com",
            ] + commit_args
        _run_git(path, commit_args)
        full_ref = _run_git(path, ["symbolic-ref", "HEAD"]).stdout.strip()
        branch = full_ref[len("refs/heads/") :]
        commit = _run_git(path, ["rev-parse", "HEAD"]).stdout.strip()
        return branch, commit

    def test_git_for_non_repo_and_repo(self) -> None:
        non_repo = self.root / "not_a_repo"
        non_repo.mkdir()
        self.assertIsNone(git_for(non_repo))
        self.assertFalse(GitWorkspace(non_repo).is_repo())
        self.assertEqual(explain_unusable(non_repo), "")

        missing_path = self.root / "does_not_exist"
        self.assertIsNone(git_for(missing_path))
        self.assertEqual(explain_unusable(missing_path), "")

        workspace = git_for(self.repo_path)
        self.assertIsNotNone(workspace)
        assert workspace is not None
        self.assertTrue(workspace.is_repo())
        self.assertEqual(workspace.toplevel(), self.repo_path.resolve())
        self.assertEqual(workspace.head_commit(), self.original_commit)
        self.assertEqual(explain_unusable(self.repo_path), "")

        subdir = self.repo_path / "nested"
        subdir.mkdir()
        sub_workspace = git_for(subdir)
        self.assertIsNotNone(sub_workspace)
        assert sub_workspace is not None
        self.assertEqual(sub_workspace.toplevel(), self.repo_path.resolve())

    def test_git_for_returns_none_when_git_missing(self) -> None:
        missing = ProcResult(argv=["git"], returncode=None, stdout="", stderr="", duration_s=0.0, error="command not found: git")
        with mock.patch("llmmanager.gitsafe.proc.run", return_value=missing):
            self.assertIsNone(git_for(self.repo_path))
            self.assertEqual(explain_unusable(self.repo_path), "")

    def test_git_that_does_not_answer_is_a_refusal(self) -> None:
        silent = ProcResult(argv=["git"], returncode=None, stdout="", stderr="", duration_s=600.0, timed_out=True)
        with mock.patch("llmmanager.gitsafe.proc.run", return_value=silent) as run:
            with self.assertRaises(GitError) as context:
                git_for(self.repo_path)
            self.assertIn("timed out", str(context.exception))
            self.assertIn("timed out", explain_unusable(self.repo_path))
            # Every git call is given a time limit.
            self.assertTrue(run.call_args_list)
            for call in run.call_args_list:
                self.assertEqual(call.kwargs.get("timeout"), gitsafe.GIT_TIMEOUT_S)

    def test_unborn_repo_returns_none_and_explains_reason(self) -> None:
        empty_repo = self.root / "empty_repo"
        empty_repo.mkdir()
        _run_git(empty_repo, ["init"])

        self.assertIsNone(git_for(empty_repo))
        self.assertFalse(GitWorkspace(empty_repo).is_repo())
        reason = explain_unusable(empty_repo)
        self.assertTrue(reason)
        self.assertNotIn("\n", reason)
        self.assertIn("no commits", reason.lower())

    def test_refused_repo_raises_git_error_and_explains_reason(self) -> None:
        broken_repo = self.root / "broken_gitfile"
        broken_repo.mkdir()
        _write_text(broken_repo / ".git", "gitdir: /nonexistent/path/to/gitdir\n")

        with self.assertRaises(GitError):
            git_for(broken_repo)
        with self.assertRaises(GitError):
            GitWorkspace(broken_repo).is_repo()
        reason = explain_unusable(broken_repo)
        self.assertTrue(reason)
        self.assertNotIn("\n", reason)

        # Simulate git rejecting a repository for dubious ownership (safe.directory).
        dubious_result = ProcResult(
            argv=["git", "rev-parse", "--is-inside-work-tree"],
            returncode=128,
            stdout="",
            stderr="fatal: detected dubious ownership in repository at '%s'\nTo add an exception..." % self.repo_path,
            duration_s=0.0,
        )
        with mock.patch("llmmanager.gitsafe.proc.run", return_value=dubious_result):
            with self.assertRaises(GitError) as context:
                git_for(self.repo_path)
            self.assertIn("dubious ownership", str(context.exception).lower())
            dubious_reason = explain_unusable(self.repo_path)
            self.assertIn("dubious ownership", dubious_reason.lower())
            self.assertNotIn("\n", dubious_reason)

    def test_clean_and_dirty_detection(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        self.assertTrue(workspace.is_clean())

        # Ignored file does not make the repo dirty.
        _write_text(self.repo_path / "ignored.log", "debug\n")
        self.assertTrue(workspace.is_clean())

        # Untracked file makes the repo dirty.
        untracked = self.repo_path / "untracked.txt"
        _write_text(untracked, "new\n")
        self.assertFalse(workspace.is_clean())

        # Even with status.showUntrackedFiles=no, untracked files must be detected.
        _run_git(self.repo_path, ["config", "status.showUntrackedFiles", "no"])
        self.assertFalse(workspace.is_clean())
        untracked.unlink()
        self.assertTrue(workspace.is_clean())

        # Unstaged edit to tracked file makes the repo dirty.
        _write_text(self.repo_path / "hello.txt", "modified\n")
        self.assertFalse(workspace.is_clean())

        # Staged edit also makes the repo dirty.
        _run_git(self.repo_path, ["add", "hello.txt"])
        self.assertFalse(workspace.is_clean())

    def test_ensure_excluded(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        queue_dir = self.repo_path / "queue"
        runs_dir = self.repo_path / "runs"
        queue_dir.mkdir()
        outside_dir = self.root / "outside_dir"
        outside_dir.mkdir()
        single_file = self.repo_path / "local_only.tmp"
        _write_text(single_file, "tmp\n")

        # Include an existing dir, a not-yet-existing dir, an existing file, an outside path, and repo root.
        workspace.ensure_excluded([queue_dir, runs_dir, single_file, outside_dir, self.repo_path])
        # Second call must be idempotent.
        workspace.ensure_excluded([queue_dir, runs_dir, single_file])

        exclude_file = self.repo_path / ".git" / "info" / "exclude"
        lines = [line.strip() for line in exclude_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(lines.count("/queue/"), 1)
        self.assertEqual(lines.count("/runs/"), 1)
        self.assertEqual(lines.count("/local_only.tmp"), 1)
        self.assertFalse(any("outside_dir" in line for line in lines))

        # Excluded folders do not dirty the tree, are not committed, not patched, and not discarded.
        _write_text(queue_dir / "ready" / "t1.md", "# task\n")
        _write_text(runs_dir / "r1" / "state.json", "{}\n")
        self.assertTrue(workspace.is_clean())

        # A nested folder with the same name is NOT excluded because entries are anchored at repo root.
        _write_text(self.repo_path / "src" / "queue" / "code.py", "x = 1\n")
        self.assertFalse(workspace.is_clean())

        workspace.start_run_branch("exclude-test")
        patch_path = self.root / "exclude.patch"
        self.assertTrue(workspace.save_patch(patch_path))
        patch_text = patch_path.read_text(encoding="utf-8")
        self.assertIn("src/queue/code.py", patch_text)
        self.assertNotIn("state.json", patch_text)
        self.assertNotIn("t1.md", patch_text)

        workspace.discard_changes()
        self.assertTrue((queue_dir / "ready" / "t1.md").is_file())
        self.assertTrue((runs_dir / "r1" / "state.json").is_file())
        self.assertFalse((self.repo_path / "src" / "queue" / "code.py").exists())
        workspace.finish_run()

    def test_ensure_excluded_refuses_paths_that_git_tracks(self) -> None:
        # An exclusion has no effect on tracked files: moving a tracked task file would dirty the
        # branch, enter a commit, and be undone by the roll-back of a later task.
        queue_dir = self.repo_path / "queue"
        runs_dir = self.repo_path / "runs"
        _write_text(queue_dir / "ready" / "301-pass.md", "# task\n")
        _write_text(queue_dir / "ready" / "302-fail.md", "# task\n")
        _run_git(self.repo_path, ["add", "-A"])
        _run_git(self.repo_path, ["commit", "-m", "user commits the queue"])
        self.original_commit = _run_git(self.repo_path, ["rev-parse", "HEAD"]).stdout.strip()

        workspace = GitWorkspace(self.repo_path)
        exclude_file = self.repo_path / ".git" / "info" / "exclude"
        before = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""

        with self.assertRaises(GitError) as context:
            workspace.ensure_excluded([queue_dir, runs_dir])
        message = str(context.exception)
        self.assertNotIn("\n", message)
        self.assertIn(str(self.repo_path.resolve()), message)
        self.assertIn("queue/ready/301-pass.md", message)
        self.assertIn("git rm -r --cached -- queue`", message)

        # The refusal touches nothing.
        after = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
        self.assertEqual(after, before)
        self.assertTrue(workspace.is_clean())

        # The remedy named in the message makes the same call pass, and the task files stay on disk.
        _run_git(self.repo_path, ["rm", "-r", "--cached", "--", "queue"])
        _run_git(self.repo_path, ["commit", "-m", "stop tracking the queue"])
        self.original_commit = _run_git(self.repo_path, ["rev-parse", "HEAD"]).stdout.strip()
        workspace.ensure_excluded([queue_dir, runs_dir])
        self.assertTrue(workspace.is_clean())
        self.assertTrue((queue_dir / "ready" / "301-pass.md").is_file())

    def _agent_commits(self, name: str, text: str) -> None:
        """What a worker does when it breaks the rule against committing."""
        _write_text(self.repo_path / name, text)
        _run_git(self.repo_path, ["add", "-A"])
        _run_git(self.repo_path, ["commit", "-m", "agent commit of " + name])

    def test_rollback_covers_commits_the_agent_made(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("agent-commit")
        start = workspace.head_commit()

        self._agent_commits("bad.txt", "committed by the agent\n")
        _write_text(self.repo_path / "second.txt", "left uncommitted\n")

        # The patch of the failed task holds the committed work too, and the roll-back removes it.
        failed_patch = self.root / "failed.patch"
        self.assertTrue(workspace.save_patch(failed_patch))
        patch_text = failed_patch.read_text(encoding="utf-8")
        self.assertIn("bad.txt", patch_text)
        self.assertIn("second.txt", patch_text)
        workspace.discard_changes()
        self.assertEqual(workspace.head_commit(), start)
        self.assertFalse((self.repo_path / "bad.txt").exists())
        self.assertFalse((self.repo_path / "second.txt").exists())
        self.assertTrue(workspace.is_clean())

        # A task that passed moves the point the next roll-back returns to.
        _write_text(self.repo_path / "good.txt", "accepted\n")
        accepted = workspace.commit_all("task that passed")
        self.assertEqual(len(accepted), 40)

        # Strategies ask for a new workspace object at a model switch: it must find the same point.
        self._agent_commits("bad2.txt", "second agent commit\n")
        fresh = git_for(self.repo_path)
        assert fresh is not None
        attempt_patch = self.root / "attempt-1.patch"
        self.assertTrue(fresh.save_patch(attempt_patch))
        attempt_text = attempt_patch.read_text(encoding="utf-8")
        self.assertIn("bad2.txt", attempt_text)
        self.assertNotIn("good.txt", attempt_text)
        fresh.discard_changes()
        self.assertEqual(fresh.head_commit(), accepted)
        self.assertTrue((self.repo_path / "good.txt").is_file())
        self.assertFalse((self.repo_path / "bad2.txt").exists())

        workspace.finish_run()
        self.assertEqual(workspace.current_branch(), self.original_branch)

    def test_commits_of_a_task_that_passed_are_kept(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("agent-commit-passed")

        # The agent committed everything itself and the task passed: nothing is left to commit.
        self._agent_commits("kept.txt", "work of a task that passed\n")
        agent_commit = workspace.head_commit()
        self.assertEqual(workspace.commit_all("task that passed"), "")

        # The roll-back of the next task must not remove it.
        _write_text(self.repo_path / "junk.txt", "failed task\n")
        workspace.discard_changes()
        self.assertEqual(workspace.head_commit(), agent_commit)
        self.assertTrue((self.repo_path / "kept.txt").is_file())
        self.assertFalse((self.repo_path / "junk.txt").exists())
        workspace.finish_run()

    def test_patch_base_is_not_carried_over_to_a_worktree_branch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("with-worktree")
        worktree_path = self.root / "wt-norecord"
        workspace.add_worktree(worktree_path, RUN_BRANCH_PREFIX + "with-worktree-t1-A")
        wt_git = git_for(worktree_path)
        assert wt_git is not None

        # A candidate branch was never started as a run branch: without a base, HEAD is the base.
        _write_text(worktree_path / "committed.txt", "candidate commit\n")
        wt_git.commit_all("candidate commit")
        _write_text(worktree_path / "dirty.txt", "uncommitted\n")
        patch_path = self.root / "wt-norecord.patch"
        self.assertTrue(wt_git.save_patch(patch_path))
        patch_text = patch_path.read_text(encoding="utf-8")
        self.assertIn("dirty.txt", patch_text)
        self.assertNotIn("committed.txt", patch_text)

        workspace.remove_worktree(worktree_path, delete_branch=True)
        workspace.finish_run()

    def _write_hook(self, name: str, body: str) -> None:
        _run_git(self.repo_path, ["config", "core.hooksPath", ".git/hooks"])
        hook = self.repo_path / ".git" / "hooks" / name
        _write_text(hook, "#!/bin/sh\n" + body)
        os.chmod(str(hook), 0o755)

    def test_git_command_that_never_returns_times_out(self) -> None:
        self._write_hook("pre-commit", "sleep 60\n")
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("hook-hangs")
        _write_text(self.repo_path / "hello.txt", "edit behind a hook that hangs\n")

        started = time.monotonic()
        with mock.patch("llmmanager.gitsafe.GIT_TIMEOUT_S", 3):
            with self.assertRaises(GitError) as context:
                workspace.commit_all("blocked by a hook")
        self.assertLess(time.monotonic() - started, 40)
        message = str(context.exception)
        self.assertIn("timed out after 3 s", message)
        self.assertIn("commit", message)
        self.assertNotIn("\n", message)

        # Nothing was committed, and the run can still be rolled back and ended.
        self.assertEqual(workspace.head_commit(), self.original_commit)
        workspace.discard_changes()
        self.assertTrue(workspace.is_clean())
        workspace.finish_run()
        self.assertEqual(workspace.current_branch(), self.original_branch)

    def test_git_is_told_not_to_prompt_on_the_terminal(self) -> None:
        self._write_hook("pre-commit", 'printf "%s" "$GIT_TERMINAL_PROMPT" > .git/prompt-setting\n')
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("no-prompt")
        _write_text(self.repo_path / "hello.txt", "edit\n")
        self.assertEqual(len(workspace.commit_all("commit through the hook")), 40)
        setting = (self.repo_path / ".git" / "prompt-setting").read_text(encoding="utf-8")
        self.assertEqual(setting, "0")
        workspace.finish_run()

    def test_resumed_run_returns_to_the_original_branch_after_a_kill(self) -> None:
        run_branch = RUN_BRANCH_PREFIX + "killed"
        # The first process is killed while a task works: finish_run never runs.
        GitWorkspace(self.repo_path).start_run_branch("killed")

        resumed = GitWorkspace(self.repo_path)
        self.assertEqual(resumed.current_branch(), run_branch)
        self.assertEqual(resumed.start_run_branch("killed"), run_branch)
        self.assertEqual(resumed.current_branch(), run_branch)
        _write_text(self.repo_path / "hello.txt", "work of the resumed run\n")
        self.assertEqual(len(resumed.commit_all("task of the resumed run")), 40)
        resumed.finish_run()
        self.assertEqual(resumed.current_branch(), self.original_branch)
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "hello\n")

    def test_resumed_run_returns_to_the_original_commit_after_a_kill(self) -> None:
        _run_git(self.repo_path, ["checkout", "--detach", self.original_commit])
        GitWorkspace(self.repo_path).start_run_branch("killed-detached")

        resumed = GitWorkspace(self.repo_path)
        resumed.start_run_branch("killed-detached")
        _write_text(self.repo_path / "hello.txt", "work of the resumed run\n")
        resumed.commit_all("task of the resumed run")
        resumed.finish_run()
        self.assertEqual(resumed.current_branch(), "HEAD")
        self.assertEqual(resumed.head_commit(), self.original_commit)

    def test_set_original_ref_names_where_a_taken_over_run_returns(self) -> None:
        run_branch = RUN_BRANCH_PREFIX + "taken-over"
        GitWorkspace(self.repo_path).start_run_branch("taken-over")  # killed: still on the run branch

        # The caller saved the original branch itself and never calls start_run_branch again.
        taken = GitWorkspace(self.repo_path)
        taken.finish_run()
        self.assertEqual(taken.current_branch(), run_branch, "nothing is known yet: finish_run does nothing")
        with self.assertRaises(GitError) as context:
            taken.set_original_ref("no-such-branch")
        self.assertIn("no-such-branch", str(context.exception))
        taken.finish_run()
        self.assertEqual(taken.current_branch(), run_branch)

        taken.set_original_ref(self.original_branch)
        taken.finish_run()
        self.assertEqual(taken.current_branch(), self.original_branch)

        # A commit is returned to with a detached HEAD.
        _run_git(self.repo_path, ["checkout", run_branch])
        again = GitWorkspace(self.repo_path)
        again.set_original_ref(self.original_commit)
        again.finish_run()
        self.assertEqual(again.current_branch(), "HEAD")
        self.assertEqual(again.head_commit(), self.original_commit)

    def test_run_started_from_its_own_run_branch_stays_there(self) -> None:
        run_branch = RUN_BRANCH_PREFIX + "by-hand"
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("by-hand")
        workspace.finish_run()
        self.assertEqual(workspace.current_branch(), self.original_branch)

        # The earlier run ended normally and the user checked out its branch: that is where they were.
        _run_git(self.repo_path, ["checkout", run_branch])
        again = GitWorkspace(self.repo_path)
        again.start_run_branch("by-hand")
        again.finish_run()
        self.assertEqual(again.current_branch(), run_branch)

    def test_save_patch_keeps_the_exact_bytes(self) -> None:
        _run_git(self.repo_path, ["config", "core.autocrlf", "false"])
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("patch-bytes")

        legacy_text = "첫 줄\r\n둘째 줄\r\n".encode("cp949")  # not UTF-8, CRLF line ends
        binary = b"\x00\x01\r\n\xff\xfe\r\n\x00"
        (self.repo_path / "legacy.txt").write_bytes(legacy_text)
        (self.repo_path / "data.bin").write_bytes(binary)

        patch_path = self.root / "bytes.patch"
        self.assertTrue(workspace.save_patch(patch_path))
        workspace.discard_changes()
        self.assertFalse((self.repo_path / "legacy.txt").exists())

        workspace.apply_patch(patch_path)
        self.assertEqual((self.repo_path / "legacy.txt").read_bytes(), legacy_text)
        self.assertEqual((self.repo_path / "data.bin").read_bytes(), binary)
        workspace.discard_changes()
        workspace.finish_run()

    def test_start_resume_and_finish_run_branch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        # No-op when start_run_branch was not called.
        workspace.finish_run()
        self.assertEqual(workspace.current_branch(), self.original_branch)

        run_branch = workspace.start_run_branch("20261130-010000")
        self.assertEqual(run_branch, RUN_BRANCH_PREFIX + "20261130-010000")
        self.assertEqual(workspace.current_branch(), run_branch)

        _write_text(self.repo_path / "hello.txt", "changed on run\n")
        commit_hash = workspace.commit_all("task 1")
        self.assertEqual(len(commit_hash), 40)

        workspace.finish_run()
        self.assertEqual(workspace.current_branch(), self.original_branch)
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "hello\n")

        # Resume existing run branch preserves its commit and returns to original branch on finish.
        resumed_branch = workspace.start_run_branch("20261130-010000")
        self.assertEqual(resumed_branch, run_branch)
        self.assertEqual(workspace.current_branch(), run_branch)
        self.assertEqual(
            (self.repo_path / "hello.txt").read_text(encoding="utf-8"),
            "changed on run\n",
        )

        workspace.finish_run()
        self.assertEqual(workspace.current_branch(), self.original_branch)

    def test_finish_run_returns_to_branch_when_tag_shares_branch_name(self) -> None:
        _run_git(self.repo_path, ["tag", self.original_branch])
        workspace = GitWorkspace(self.repo_path)
        self.assertEqual(workspace.current_branch(), self.original_branch)

        workspace.start_run_branch("tag-collision")
        workspace.finish_run()

        self.assertEqual(workspace.current_branch(), self.original_branch)
        full_ref = _run_git(self.repo_path, ["symbolic-ref", "HEAD"]).stdout.strip()
        self.assertEqual(full_ref, "refs/heads/" + self.original_branch)

    def test_start_run_branch_with_base_and_from_detached_head(self) -> None:
        _run_git(self.repo_path, ["checkout", "-b", "feature-base"])
        _write_text(self.repo_path / "base.txt", "from base\n")
        _run_git(self.repo_path, ["add", "base.txt"])
        _run_git(self.repo_path, ["commit", "-m", "base commit"])
        base_commit = _run_git(self.repo_path, ["rev-parse", "HEAD"]).stdout.strip()

        _run_git(self.repo_path, ["checkout", "--detach", self.original_commit])
        workspace = GitWorkspace(self.repo_path)

        run_branch = workspace.start_run_branch("from-base", base="feature-base")
        self.assertEqual(workspace.current_branch(), run_branch)
        self.assertEqual(workspace.head_commit(), base_commit)

        workspace.finish_run()
        self.assertEqual(workspace.head_commit(), self.original_commit)
        self.assertEqual(workspace.current_branch(), "HEAD")

    def test_commit_all_returns_hash_and_empty_when_unchanged(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("commit-test")

        self.assertEqual(workspace.commit_all("no-op"), "")

        _write_text(self.repo_path / "added.txt", "new file\n")
        commit_hash = workspace.commit_all("add file")
        self.assertEqual(len(commit_hash), 40)
        self.assertEqual(workspace.head_commit(), commit_hash)
        self.assertTrue(workspace.is_clean())

        author_email = _run_git(self.repo_path, ["log", "-1", "--format=%ae"]).stdout.strip()
        self.assertEqual(author_email, "test@example.com")

        self.assertEqual(workspace.commit_all("no-op 2"), "")
        workspace.finish_run()

    def test_commit_all_refuses_on_normal_branch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        _write_text(self.repo_path / "hello.txt", "user edit\n")
        with self.assertRaises(GitError):
            workspace.commit_all("should fail")

        staged = _run_git(self.repo_path, ["diff", "--cached", "--name-only"]).stdout.strip()
        self.assertEqual(staged, "")
        self.assertEqual(workspace.current_branch(), self.original_branch)

    def test_commit_all_without_configured_identity(self) -> None:
        no_id_repo = self.root / "no_id_repo"
        no_id_repo.mkdir()
        empty_config = self.root / "empty_gitconfig"
        _write_text(empty_config, "")

        env_override = {
            "GIT_CONFIG_GLOBAL": str(empty_config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        with mock.patch.dict(os.environ, env_override, clear=False):
            for var_name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
                os.environ.pop(var_name, None)

            original_branch, original_commit = self._init_repo(no_id_repo, configure_identity=False)
            workspace = GitWorkspace(no_id_repo)
            workspace.start_run_branch("no-id")
            _write_text(no_id_repo / "hello.txt", "edited without id\n")

            commit_hash = workspace.commit_all("fallback identity")
            self.assertEqual(len(commit_hash), 40)

            author_name = _run_git(no_id_repo, ["log", "-1", "--format=%an"]).stdout.strip()
            author_email = _run_git(no_id_repo, ["log", "-1", "--format=%ae"]).stdout.strip()
            self.assertEqual(author_name, "llmmanager")
            self.assertEqual(author_email, "llmmanager@localhost")

            workspace.finish_run()
            head_original = _run_git(no_id_repo, ["rev-parse", "refs/heads/" + original_branch]).stdout.strip()
            self.assertEqual(head_original, original_commit)

    def test_save_patch_and_apply_patch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("patch-test")

        empty_patch = self.root / "patches" / "empty.patch"
        self.assertFalse(workspace.save_patch(empty_patch))
        self.assertFalse(empty_patch.exists())

        _write_text(self.repo_path / "hello.txt", "hello patched\n")
        (self.repo_path / "remove_me.txt").unlink()
        nested_dir = self.repo_path / "sub"
        _write_text(nested_dir / "brand_new.txt", "new content\n")

        patch_path = self.root / "patches" / "changes.patch"
        self.assertTrue(workspace.save_patch(patch_path))
        self.assertTrue(patch_path.is_file())

        patch_text = patch_path.read_text(encoding="utf-8")
        self.assertIn("hello patched", patch_text)
        self.assertIn("brand_new.txt", patch_text)
        self.assertIn("new content", patch_text)

        staged = _run_git(self.repo_path, ["diff", "--cached", "--name-only"]).stdout.strip()
        self.assertEqual(staged, "")

        workspace.discard_changes()
        self.assertTrue(workspace.is_clean())
        self.assertFalse((nested_dir / "brand_new.txt").exists())
        self.assertTrue((self.repo_path / "remove_me.txt").exists())

        workspace.apply_patch(patch_path)
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "hello patched\n")
        self.assertEqual((nested_dir / "brand_new.txt").read_text(encoding="utf-8"), "new content\n")
        self.assertFalse((self.repo_path / "remove_me.txt").exists())

        workspace.discard_changes()
        workspace.finish_run()

    def test_save_patch_with_base_includes_commits_and_uncommitted_changes(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        worktree_path = self.root / "wt-base"
        workspace.add_worktree(worktree_path, RUN_BRANCH_PREFIX + "wt-base")

        wt_git = git_for(worktree_path)
        assert wt_git is not None
        base_commit = wt_git.head_commit()

        # Candidate commits a change AND leaves uncommitted and untracked changes.
        _write_text(worktree_path / "hello.txt", "committed change\n")
        _write_text(worktree_path / "committed_new.txt", "in commit\n")
        (worktree_path / "remove_me.txt").unlink()
        wt_git.commit_all("candidate commit")
        _write_text(worktree_path / "uncommitted.txt", "still dirty\n")

        patch_path = self.root / "base.patch"
        self.assertTrue(wt_git.save_patch(patch_path, base=base_commit))
        staged = _run_git(worktree_path, ["diff", "--cached", "--name-only"]).stdout.strip()
        self.assertEqual(staged, "")

        workspace.remove_worktree(worktree_path, delete_branch=True)

        workspace.start_run_branch("apply-base-patch")
        workspace.apply_patch(patch_path)
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "committed change\n")
        self.assertEqual((self.repo_path / "committed_new.txt").read_text(encoding="utf-8"), "in commit\n")
        self.assertEqual((self.repo_path / "uncommitted.txt").read_text(encoding="utf-8"), "still dirty\n")
        self.assertFalse((self.repo_path / "remove_me.txt").exists())
        workspace.discard_changes()
        workspace.finish_run()

    def test_save_patch_neutralizes_user_diff_config(self) -> None:
        _run_git(self.repo_path, ["config", "diff.noprefix", "true"])
        _run_git(self.repo_path, ["config", "color.ui", "always"])
        _run_git(self.repo_path, ["config", "diff.external", "nonexistent-external-diff-tool"])

        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("diff-config")
        _write_text(self.repo_path / "hello.txt", "neutralized diff\n")
        _write_text(self.repo_path / "한글 파일.txt", "내용\n")

        patch_path = self.root / "neutral.patch"
        self.assertTrue(workspace.save_patch(patch_path))
        patch_text = patch_path.read_text(encoding="utf-8")
        self.assertNotIn("\x1b[", patch_text)
        self.assertIn("diff --git a/hello.txt b/hello.txt", patch_text)

        workspace.discard_changes()
        workspace.apply_patch(patch_path)
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "neutralized diff\n")
        self.assertEqual((self.repo_path / "한글 파일.txt").read_text(encoding="utf-8"), "내용\n")
        workspace.discard_changes()
        workspace.finish_run()

    def test_subdirectory_workspace_acts_on_whole_repository(self) -> None:
        backend = self.repo_path / "backend"
        frontend = self.repo_path / "frontend"
        _write_text(backend / "app.py", "v1\n")
        _write_text(frontend / "ui.js", "v1\n")
        _run_git(self.repo_path, ["add", "-A"])
        _run_git(self.repo_path, ["commit", "-m", "add subdirs"])
        self.original_commit = _run_git(self.repo_path, ["rev-parse", "HEAD"]).stdout.strip()

        sub_workspace = GitWorkspace(backend)
        self.assertEqual(sub_workspace.toplevel(), self.repo_path.resolve())
        sub_workspace.start_run_branch("subdir-whole-repo")

        _write_text(backend / "app.py", "v2\n")
        _write_text(frontend / "ui.js", "v2\n")
        _write_text(self.repo_path / "top_new.txt", "at root\n")

        patch_path = self.root / "subdir.patch"
        self.assertTrue(sub_workspace.save_patch(patch_path))

        # discard_changes from subdir must clean untracked files outside subdir too.
        sub_workspace.discard_changes()
        self.assertTrue(sub_workspace.is_clean())
        self.assertFalse((self.repo_path / "top_new.txt").exists())
        self.assertEqual((frontend / "ui.js").read_text(encoding="utf-8"), "v1\n")

        # apply_patch from subdir must apply hunks outside subdir too.
        sub_workspace.apply_patch(patch_path)
        self.assertEqual((backend / "app.py").read_text(encoding="utf-8"), "v2\n")
        self.assertEqual((frontend / "ui.js").read_text(encoding="utf-8"), "v2\n")
        self.assertEqual((self.repo_path / "top_new.txt").read_text(encoding="utf-8"), "at root\n")

        sub_workspace.discard_changes()
        sub_workspace.finish_run()

    def test_nested_git_repositories_do_not_break_patch_commit_or_discard(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("nested-repos")

        # Agent creates an empty nested repo, a committed nested repo, and a regular edit.
        empty_nested = self.repo_path / "newproj"
        empty_nested.mkdir()
        _run_git(empty_nested, ["init"])
        _write_text(empty_nested / "draft.txt", "draft\n")

        committed_nested = self.repo_path / "vendor" / "dep"
        committed_nested.mkdir(parents=True)
        _run_git(committed_nested, ["init"])
        _write_text(committed_nested / "lib.py", "x = 1\n")
        _run_git(committed_nested, ["add", "-A"])
        _run_git(committed_nested, ["-c", "user.name=u", "-c", "user.email=u@e", "commit", "-m", "sub"])

        _write_text(self.repo_path / "hello.txt", "real edit\n")
        _write_text(self.repo_path / "ignored.log", "keep ignored\n")

        # save_patch succeeds without raising or emitting a gitlink.
        patch_path = self.root / "nested.patch"
        self.assertTrue(workspace.save_patch(patch_path))
        patch_text = patch_path.read_text(encoding="utf-8")
        self.assertIn("real edit", patch_text)
        self.assertNotIn("Subproject commit", patch_text)

        # commit_all succeeds without adding a 160000 gitlink.
        commit_hash = workspace.commit_all("commit with nested repos present")
        self.assertEqual(len(commit_hash), 40)
        tree_listing = _run_git(self.repo_path, ["ls-tree", "-r", "HEAD"]).stdout
        self.assertNotIn("160000", tree_listing)

        # discard_changes removes both untracked nested repos while keeping ignored files.
        workspace.discard_changes()
        self.assertFalse(empty_nested.exists())
        self.assertFalse(committed_nested.exists())
        self.assertTrue((self.repo_path / "ignored.log").is_file())
        self.assertTrue(workspace.is_clean())

        workspace.finish_run()

    def test_apply_patch_conflict_raises_git_error(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("conflict-test")

        _write_text(self.repo_path / "hello.txt", "version A\n")
        patch_path = self.root / "conflict.patch"
        self.assertTrue(workspace.save_patch(patch_path))

        workspace.discard_changes()
        _write_text(self.repo_path / "hello.txt", "version B\n")
        workspace.commit_all("conflicting commit")

        with self.assertRaises(GitError):
            workspace.apply_patch(patch_path)

        workspace.finish_run()

    def test_discard_changes_refuses_on_normal_branch_and_cleans_on_run_branch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        _write_text(self.repo_path / "hello.txt", "user work\n")
        _write_text(self.repo_path / "user_new.txt", "keep me\n")

        with self.assertRaises(GitError):
            workspace.discard_changes()

        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "user work\n")
        self.assertTrue((self.repo_path / "user_new.txt").exists())

        (self.repo_path / "user_new.txt").unlink()
        _run_git(self.repo_path, ["checkout", "--", "hello.txt"])

        workspace.start_run_branch("discard-test")
        _write_text(self.repo_path / "hello.txt", "agent edit\n")
        _write_text(self.repo_path / "agent_new.txt", "temp file\n")
        untracked_dir = self.repo_path / "temp_dir"
        _write_text(untracked_dir / "nested.txt", "nested\n")
        _write_text(self.repo_path / "staged_new.txt", "staged\n")
        _run_git(self.repo_path, ["add", "staged_new.txt"])
        _write_text(self.repo_path / "ignored.log", "keep ignored\n")

        workspace.discard_changes()
        self.assertTrue(workspace.is_clean())
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "hello\n")
        self.assertFalse((self.repo_path / "agent_new.txt").exists())
        self.assertFalse(untracked_dir.exists())
        self.assertFalse((self.repo_path / "staged_new.txt").exists())
        self.assertTrue((self.repo_path / "ignored.log").exists())
        self.assertEqual((self.repo_path / "ignored.log").read_text(encoding="utf-8"), "keep ignored\n")

        workspace.finish_run()

    def test_unmerged_run_branches_and_column_ui(self) -> None:
        _run_git(self.repo_path, ["config", "column.ui", "always"])
        workspace = GitWorkspace(self.repo_path)

        created_branches: List[str] = []
        for name in ("run0", "run1", "run2"):
            branch_name = workspace.start_run_branch(name)
            _write_text(self.repo_path / "hello.txt", "branch %s\n" % name)
            workspace.commit_all("commit on %s" % name)
            workspace.finish_run()
            created_branches.append(branch_name)

        # Run branch with no extra commits (already merged into HEAD).
        workspace.start_run_branch("empty-run")
        workspace.finish_run()

        # Non-run branch with a commit (must not be listed).
        _run_git(self.repo_path, ["checkout", "-b", "other-feature"])
        _write_text(self.repo_path / "other.txt", "other\n")
        _run_git(self.repo_path, ["add", "other.txt"])
        _run_git(self.repo_path, ["commit", "-m", "other commit"])
        _run_git(self.repo_path, ["checkout", self.original_branch])

        self.assertEqual(workspace.unmerged_run_branches(), created_branches)

        # While on run0, run0 is excluded and run1/run2 remain separate elements.
        workspace.start_run_branch("run0")
        self.assertEqual(workspace.unmerged_run_branches(), created_branches[1:])
        workspace.finish_run()

    def test_add_and_remove_worktree(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        worktree_one = self.root / "wt-a"
        branch_one = RUN_BRANCH_PREFIX + "wt-branch-a"

        created_path = workspace.add_worktree(worktree_one, branch_one)
        self.assertEqual(created_path.resolve(), worktree_one.resolve())
        self.assertTrue(worktree_one.is_dir())
        self.assertEqual(GitWorkspace(worktree_one).current_branch(), branch_one)

        _write_text(worktree_one / "hello.txt", "from worktree\n")
        _write_text(worktree_one / "dirty.txt", "dirty\n")
        worktree_patch = self.root / "wt-a.patch"
        worktree_git = git_for(worktree_one)
        self.assertIsNotNone(worktree_git)
        assert worktree_git is not None
        self.assertTrue(worktree_git.save_patch(worktree_patch))

        GitWorkspace(self.repo_path).remove_worktree(worktree_one, delete_branch=True)
        self.assertFalse(worktree_one.exists())
        branches_output = _run_git(self.repo_path, ["branch", "--list", branch_one]).stdout.strip()
        self.assertEqual(branches_output, "")

        workspace.start_run_branch("apply-wt")
        workspace.apply_patch(worktree_patch)
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "from worktree\n")
        self.assertEqual((self.repo_path / "dirty.txt").read_text(encoding="utf-8"), "dirty\n")
        workspace.discard_changes()
        workspace.finish_run()

        worktree_two = self.root / "wt-b"
        branch_two = RUN_BRANCH_PREFIX + "wt-branch-b"
        workspace.add_worktree(worktree_two, branch_two)
        workspace.remove_worktree(worktree_two, delete_branch=False)
        self.assertFalse(worktree_two.exists())
        branches_output = _run_git(self.repo_path, ["branch", "--list", branch_two]).stdout.strip()
        self.assertIn(branch_two, branches_output)

    def test_remove_worktree_never_deletes_user_branch_if_agent_switched(self) -> None:
        # User has a local branch with unmerged work.
        _run_git(self.repo_path, ["checkout", "-b", "feature-user"])
        _write_text(self.repo_path / "user_feature.txt", "precious\n")
        _run_git(self.repo_path, ["add", "user_feature.txt"])
        _run_git(self.repo_path, ["commit", "-m", "user feature commit"])
        _run_git(self.repo_path, ["checkout", self.original_branch])

        workspace = GitWorkspace(self.repo_path)
        wt_one = self.root / "wt-switch-same"
        run_branch_one = RUN_BRANCH_PREFIX + "r1-t1-A"
        workspace.add_worktree(wt_one, run_branch_one)
        # Agent switches to the user's branch inside the worktree.
        _run_git(wt_one, ["checkout", "feature-user"])

        workspace.remove_worktree(wt_one, delete_branch=True)
        self.assertFalse(wt_one.exists())
        self.assertEqual(_run_git(self.repo_path, ["branch", "--list", "feature-user"]).stdout.strip(), "feature-user")
        self.assertEqual(_run_git(self.repo_path, ["branch", "--list", run_branch_one]).stdout.strip(), "")

        # Even from a fresh GitWorkspace instance, a non-prefix branch must never be deleted.
        wt_two = self.root / "wt-switch-fresh"
        run_branch_two = RUN_BRANCH_PREFIX + "r1-t1-B"
        workspace.add_worktree(wt_two, run_branch_two)
        _run_git(wt_two, ["checkout", "feature-user"])
        GitWorkspace(self.repo_path).remove_worktree(wt_two, delete_branch=True)
        self.assertFalse(wt_two.exists())
        self.assertEqual(_run_git(self.repo_path, ["branch", "--list", "feature-user"]).stdout.strip(), "feature-user")

    def test_start_run_branch_refuses_when_on_different_run_branch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        old_branch = workspace.start_run_branch("old-run")
        # Simulate a killed process: repository stayed on llmmanager/old-run.
        fresh_workspace = GitWorkspace(self.repo_path)
        with self.assertRaises(GitError) as context:
            fresh_workspace.start_run_branch("new-run")
        message = str(context.exception)
        self.assertIn(old_branch, message)
        self.assertIn("switch", message.lower())
        self.assertEqual(fresh_workspace.current_branch(), old_branch)

        # Resuming the same run branch stays allowed and returns to original branch on finish.
        resumed = fresh_workspace.start_run_branch("old-run")
        self.assertEqual(resumed, old_branch)
        fresh_workspace.finish_run()
        self.assertEqual(fresh_workspace.current_branch(), self.original_branch)

    def test_remove_worktree_deletes_branch_and_prunes_even_when_remove_fails(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        wt_path = self.root / "wt-locked"
        branch = RUN_BRANCH_PREFIX + "r1-t1-locked"
        workspace.add_worktree(wt_path, branch)

        # Simulate git worktree remove --force failing while the directory still exists.
        original_run = workspace._run

        def fail_worktree_remove(args, **kwargs):
            if list(args[:2]) == ["worktree", "remove"]:
                raise GitError("git worktree remove --force failed (exit 255): file in use")
            return original_run(args, **kwargs)

        with mock.patch.object(workspace, "_run", side_effect=fail_worktree_remove):
            with self.assertRaises(GitError) as context:
                workspace.remove_worktree(wt_path, delete_branch=True)
        self.assertIn("worktree remove", str(context.exception))
        # Candidate branch was deleted despite the removal error.
        self.assertEqual(_run_git(self.repo_path, ["branch", "--list", branch]).stdout.strip(), "")

        # Also verify with a real locked file handle on Windows when possible.
        if os.name == "nt":
            wt_real = self.root / "wt-real-lock"
            branch_real = RUN_BRANCH_PREFIX + "r1-t1-reallock"
            workspace.add_worktree(wt_real, branch_real)
            lock_file = wt_real / "held.txt"
            _write_text(lock_file, "held\n")
            with open(str(lock_file), "r+"):
                with self.assertRaises(GitError):
                    workspace.remove_worktree(wt_real, delete_branch=True)
            self.assertEqual(_run_git(self.repo_path, ["branch", "--list", branch_real]).stdout.strip(), "")

    def test_apply_patch_missing_file_raises_git_error(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        with self.assertRaises(GitError):
            workspace.apply_patch(self.root / "missing.patch")

    def test_failing_git_command_raises_git_error_with_details(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        with self.assertRaises(GitError) as context:
            workspace.start_run_branch("bad-base", base="nonexistent-ref-xyz")
        message = str(context.exception)
        self.assertIn("checkout", message)
        self.assertTrue(len(message) > 10)


if __name__ == "__main__":
    unittest.main()
