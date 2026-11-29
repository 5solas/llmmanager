"""Tests for llmmanager.gitsafe."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from unittest import mock

from llmmanager.errors import GitError
from llmmanager.gitsafe import RUN_BRANCH_PREFIX, GitWorkspace, git_for

GIT_AVAILABLE = shutil.which("git") is not None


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
        (path / ".gitignore").write_text("ignored.log\n", encoding="utf-8", newline="\n")
        (path / "hello.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        (path / "remove_me.txt").write_text("bye\n", encoding="utf-8", newline="\n")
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
        branch = _run_git(path, ["symbolic-ref", "--short", "HEAD"]).stdout.strip()
        commit = _run_git(path, ["rev-parse", "HEAD"]).stdout.strip()
        return branch, commit

    def test_git_for_non_repo_and_repo(self) -> None:
        non_repo = self.root / "not_a_repo"
        non_repo.mkdir()
        self.assertIsNone(git_for(non_repo))
        self.assertFalse(GitWorkspace(non_repo).is_repo())

        missing_path = self.root / "does_not_exist"
        self.assertIsNone(git_for(missing_path))

        workspace = git_for(self.repo_path)
        self.assertIsNotNone(workspace)
        assert workspace is not None
        self.assertTrue(workspace.is_repo())

        subdir = self.repo_path / "nested"
        subdir.mkdir()
        sub_workspace = git_for(subdir)
        self.assertIsNotNone(sub_workspace)

    def test_git_for_returns_none_when_git_missing(self) -> None:
        with mock.patch("llmmanager.gitsafe.subprocess.run", side_effect=FileNotFoundError("git")):
            self.assertIsNone(git_for(self.repo_path))

    def test_clean_and_dirty_detection(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        self.assertTrue(workspace.is_clean())

        # Ignored file does not make the repo dirty.
        (self.repo_path / "ignored.log").write_text("debug\n", encoding="utf-8", newline="\n")
        self.assertTrue(workspace.is_clean())

        # Untracked file makes the repo dirty.
        untracked = self.repo_path / "untracked.txt"
        untracked.write_text("new\n", encoding="utf-8", newline="\n")
        self.assertFalse(workspace.is_clean())
        untracked.unlink()
        self.assertTrue(workspace.is_clean())

        # Unstaged edit to tracked file makes the repo dirty.
        (self.repo_path / "hello.txt").write_text("modified\n", encoding="utf-8", newline="\n")
        self.assertFalse(workspace.is_clean())

        # Staged edit also makes the repo dirty.
        _run_git(self.repo_path, ["add", "hello.txt"])
        self.assertFalse(workspace.is_clean())

    def test_start_resume_and_finish_run_branch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        # No-op when start_run_branch was not called.
        workspace.finish_run()
        self.assertEqual(workspace.current_branch(), self.original_branch)

        run_branch = workspace.start_run_branch("20261130-010000")
        self.assertEqual(run_branch, RUN_BRANCH_PREFIX + "20261130-010000")
        self.assertEqual(workspace.current_branch(), run_branch)

        (self.repo_path / "hello.txt").write_text("changed on run\n", encoding="utf-8", newline="\n")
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

    def test_start_run_branch_with_base_and_from_detached_head(self) -> None:
        # Create a second branch with an extra commit to use as base.
        _run_git(self.repo_path, ["checkout", "-b", "feature-base"])
        (self.repo_path / "base.txt").write_text("from base\n", encoding="utf-8", newline="\n")
        _run_git(self.repo_path, ["add", "base.txt"])
        _run_git(self.repo_path, ["commit", "-m", "base commit"])
        base_commit = _run_git(self.repo_path, ["rev-parse", "HEAD"]).stdout.strip()

        # Detach HEAD at original_commit.
        _run_git(self.repo_path, ["checkout", "--detach", self.original_commit])
        workspace = GitWorkspace(self.repo_path)

        run_branch = workspace.start_run_branch("from-base", base="feature-base")
        self.assertEqual(workspace.current_branch(), run_branch)
        self.assertEqual(_run_git(self.repo_path, ["rev-parse", "HEAD"]).stdout.strip(), base_commit)

        workspace.finish_run()
        self.assertEqual(_run_git(self.repo_path, ["rev-parse", "HEAD"]).stdout.strip(), self.original_commit)
        self.assertEqual(workspace.current_branch(), "HEAD")

    def test_commit_all_returns_hash_and_empty_when_unchanged(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("commit-test")

        # Nothing changed -> empty string.
        self.assertEqual(workspace.commit_all("no-op"), "")

        (self.repo_path / "added.txt").write_text("new file\n", encoding="utf-8", newline="\n")
        commit_hash = workspace.commit_all("add file")
        self.assertEqual(len(commit_hash), 40)
        self.assertEqual(_run_git(self.repo_path, ["rev-parse", "HEAD"]).stdout.strip(), commit_hash)
        self.assertTrue(workspace.is_clean())

        # Configured user identity was used.
        author_email = _run_git(self.repo_path, ["log", "-1", "--format=%ae"]).stdout.strip()
        self.assertEqual(author_email, "test@example.com")

        # Subsequent commit with no changes -> empty string.
        self.assertEqual(workspace.commit_all("no-op 2"), "")
        workspace.finish_run()

    def test_commit_all_refuses_on_normal_branch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        (self.repo_path / "hello.txt").write_text("user edit\n", encoding="utf-8", newline="\n")
        with self.assertRaises(GitError):
            workspace.commit_all("should fail")

        # Nothing was staged and branch did not change.
        staged = _run_git(self.repo_path, ["diff", "--cached", "--name-only"]).stdout.strip()
        self.assertEqual(staged, "")
        self.assertEqual(workspace.current_branch(), self.original_branch)

    def test_commit_all_without_configured_identity(self) -> None:
        no_id_repo = self.root / "no_id_repo"
        no_id_repo.mkdir()
        empty_config = self.root / "empty_gitconfig"
        empty_config.write_text("", encoding="utf-8", newline="\n")

        env_override = {
            "GIT_CONFIG_GLOBAL": str(empty_config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        with mock.patch.dict(os.environ, env_override, clear=False):
            # Also remove environment identity overrides if present.
            for var_name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
                os.environ.pop(var_name, None)

            original_branch, original_commit = self._init_repo(no_id_repo, configure_identity=False)
            workspace = GitWorkspace(no_id_repo)
            workspace.start_run_branch("no-id")
            (no_id_repo / "hello.txt").write_text("edited without id\n", encoding="utf-8", newline="\n")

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

        # Create tracked edit, deletion, and untracked file in a subdirectory.
        (self.repo_path / "hello.txt").write_text("hello patched\n", encoding="utf-8", newline="\n")
        (self.repo_path / "remove_me.txt").unlink()
        nested_dir = self.repo_path / "sub"
        nested_dir.mkdir()
        (nested_dir / "brand_new.txt").write_text("new content\n", encoding="utf-8", newline="\n")

        patch_path = self.root / "patches" / "changes.patch"
        self.assertTrue(workspace.save_patch(patch_path))
        self.assertTrue(patch_path.is_file())

        # Patch includes tracked edit and new file.
        patch_text = patch_path.read_text(encoding="utf-8")
        self.assertIn("hello patched", patch_text)
        self.assertIn("brand_new.txt", patch_text)
        self.assertIn("new content", patch_text)

        # Nothing is left staged.
        staged = _run_git(self.repo_path, ["diff", "--cached", "--name-only"]).stdout.strip()
        self.assertEqual(staged, "")

        # Discard and re-apply patch to verify exact reproduction.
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

    def test_apply_patch_conflict_raises_git_error(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        workspace.start_run_branch("conflict-test")

        (self.repo_path / "hello.txt").write_text("version A\n", encoding="utf-8", newline="\n")
        patch_path = self.root / "conflict.patch"
        self.assertTrue(workspace.save_patch(patch_path))

        workspace.discard_changes()
        (self.repo_path / "hello.txt").write_text("version B\n", encoding="utf-8", newline="\n")
        workspace.commit_all("conflicting commit")

        with self.assertRaises(GitError):
            workspace.apply_patch(patch_path)

        workspace.finish_run()

    def test_discard_changes_refuses_on_normal_branch_and_cleans_on_run_branch(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        (self.repo_path / "hello.txt").write_text("user work\n", encoding="utf-8", newline="\n")
        (self.repo_path / "user_new.txt").write_text("keep me\n", encoding="utf-8", newline="\n")

        with self.assertRaises(GitError):
            workspace.discard_changes()

        # User's uncommitted changes remain untouched.
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "user work\n")
        self.assertTrue((self.repo_path / "user_new.txt").exists())

        # Clean up manually to proceed to run branch test.
        (self.repo_path / "user_new.txt").unlink()
        _run_git(self.repo_path, ["checkout", "--", "hello.txt"])

        workspace.start_run_branch("discard-test")
        (self.repo_path / "hello.txt").write_text("agent edit\n", encoding="utf-8", newline="\n")
        (self.repo_path / "agent_new.txt").write_text("temp file\n", encoding="utf-8", newline="\n")
        untracked_dir = self.repo_path / "temp_dir"
        untracked_dir.mkdir()
        (untracked_dir / "nested.txt").write_text("nested\n", encoding="utf-8", newline="\n")
        (self.repo_path / "staged_new.txt").write_text("staged\n", encoding="utf-8", newline="\n")
        _run_git(self.repo_path, ["add", "staged_new.txt"])
        (self.repo_path / "ignored.log").write_text("keep ignored\n", encoding="utf-8", newline="\n")

        workspace.discard_changes()
        self.assertTrue(workspace.is_clean())
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "hello\n")
        self.assertFalse((self.repo_path / "agent_new.txt").exists())
        self.assertFalse(untracked_dir.exists())
        self.assertFalse((self.repo_path / "staged_new.txt").exists())
        self.assertTrue((self.repo_path / "ignored.log").exists())
        self.assertEqual((self.repo_path / "ignored.log").read_text(encoding="utf-8"), "keep ignored\n")

        workspace.finish_run()

    def test_unmerged_run_branches(self) -> None:
        workspace = GitWorkspace(self.repo_path)

        # Create a run branch with a new commit (unmerged).
        branch_one = workspace.start_run_branch("unmerged-1")
        (self.repo_path / "hello.txt").write_text("branch one\n", encoding="utf-8", newline="\n")
        workspace.commit_all("commit on branch one")
        workspace.finish_run()

        # Create a run branch with no commits (already merged into HEAD).
        workspace.start_run_branch("empty-run")
        workspace.finish_run()

        # Create a non-run branch with a commit (must not be listed).
        _run_git(self.repo_path, ["checkout", "-b", "other-feature"])
        (self.repo_path / "other.txt").write_text("other\n", encoding="utf-8", newline="\n")
        _run_git(self.repo_path, ["add", "other.txt"])
        _run_git(self.repo_path, ["commit", "-m", "other commit"])
        _run_git(self.repo_path, ["checkout", self.original_branch])

        # From original branch, only llmmanager/unmerged-1 is listed.
        self.assertEqual(workspace.unmerged_run_branches(), [branch_one])

        # While currently checked out on branch_one, it is excluded.
        workspace.start_run_branch("unmerged-1")
        self.assertEqual(workspace.unmerged_run_branches(), [])
        workspace.finish_run()

    def test_add_and_remove_worktree(self) -> None:
        workspace = GitWorkspace(self.repo_path)
        worktree_one = self.root / "wt-a"
        branch_one = RUN_BRANCH_PREFIX + "wt-branch-a"

        created_path = workspace.add_worktree(worktree_one, branch_one)
        self.assertEqual(created_path.resolve(), worktree_one.resolve())
        self.assertTrue(worktree_one.is_dir())
        self.assertEqual(GitWorkspace(worktree_one).current_branch(), branch_one)

        # Dirty the worktree, save its patch, and remove it from a fresh GitWorkspace instance.
        (worktree_one / "hello.txt").write_text("from worktree\n", encoding="utf-8", newline="\n")
        (worktree_one / "dirty.txt").write_text("dirty\n", encoding="utf-8", newline="\n")
        worktree_patch = self.root / "wt-a.patch"
        worktree_git = git_for(worktree_one)
        self.assertIsNotNone(worktree_git)
        assert worktree_git is not None
        self.assertTrue(worktree_git.save_patch(worktree_patch))

        GitWorkspace(self.repo_path).remove_worktree(worktree_one, delete_branch=True)
        self.assertFalse(worktree_one.exists())
        branches_output = _run_git(self.repo_path, ["branch", "--list", branch_one]).stdout.strip()
        self.assertEqual(branches_output, "")

        # Apply the worktree patch on a run branch in the main workspace.
        workspace.start_run_branch("apply-wt")
        workspace.apply_patch(worktree_patch)
        self.assertEqual((self.repo_path / "hello.txt").read_text(encoding="utf-8"), "from worktree\n")
        self.assertEqual((self.repo_path / "dirty.txt").read_text(encoding="utf-8"), "dirty\n")
        workspace.discard_changes()
        workspace.finish_run()

        # Test delete_branch=False keeps the branch.
        worktree_two = self.root / "wt-b"
        branch_two = RUN_BRANCH_PREFIX + "wt-branch-b"
        workspace.add_worktree(worktree_two, branch_two)
        workspace.remove_worktree(worktree_two, delete_branch=False)
        self.assertFalse(worktree_two.exists())
        branches_output = _run_git(self.repo_path, ["branch", "--list", branch_two]).stdout.strip()
        self.assertIn(branch_two, branches_output)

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
