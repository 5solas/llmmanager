"""Safe git operations for isolated llmmanager runs and worktrees."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from llmmanager.errors import GitError

RUN_BRANCH_PREFIX = "llmmanager/"
_EMPTY_TREE_HASH = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


class GitWorkspace:
    """Safe git operations scoped to one working directory."""

    def __init__(self, workdir: Path) -> None:
        self.workdir = Path(workdir)
        self._original_ref: Optional[str] = None
        self._worktree_branches: Dict[Path, str] = {}

    def _run(
        self,
        args: Sequence[str],
        *,
        check: bool = True,
        env: Optional[Dict[str, str]] = None,
    ) -> subprocess.CompletedProcess:
        command = ["git"] + list(args)
        try:
            process = subprocess.run(
                command,
                cwd=str(self.workdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                env=env,
            )
        except OSError as exc:
            raise GitError("%s failed: %s" % (" ".join(command), exc))
        if check and process.returncode != 0:
            detail = (process.stderr or process.stdout).strip()
            raise GitError("%s failed (exit %d): %s" % (" ".join(command), process.returncode, detail))
        return process

    def _run_bytes(
        self,
        args: Sequence[str],
        *,
        check: bool = True,
        env: Optional[Dict[str, str]] = None,
    ) -> subprocess.CompletedProcess:
        command = ["git"] + list(args)
        try:
            process = subprocess.run(
                command,
                cwd=str(self.workdir),
                capture_output=True,
                text=False,
                stdin=subprocess.DEVNULL,
                env=env,
            )
        except OSError as exc:
            raise GitError("%s failed: %s" % (" ".join(command), exc))
        if check and process.returncode != 0:
            stderr_text = (process.stderr or b"").decode("utf-8", errors="replace").strip()
            stdout_text = (process.stdout or b"").decode("utf-8", errors="replace").strip()
            detail = stderr_text or stdout_text
            raise GitError("%s failed (exit %d): %s" % (" ".join(command), process.returncode, detail))
        return process

    def is_repo(self) -> bool:
        """Return True when the working directory is inside a git work tree."""
        if not self.workdir.is_dir():
            return False
        try:
            process = subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],
                cwd=str(self.workdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
            )
        except OSError:
            return False
        return process.returncode == 0 and process.stdout.strip().lower() == "true"

    def is_clean(self) -> bool:
        """Return True when there are no staged, unstaged, or untracked changes."""
        process = self._run(["status", "--porcelain"])
        return process.stdout.strip() == ""

    def current_branch(self) -> str:
        """Return the active branch name, or ``HEAD`` when detached."""
        symbolic = self._run(["symbolic-ref", "--short", "-q", "HEAD"], check=False)
        if symbolic.returncode == 0 and symbolic.stdout.strip():
            return symbolic.stdout.strip()
        process = self._run(["rev-parse", "--abbrev-ref", "HEAD"])
        return process.stdout.strip()

    def _current_ref(self) -> str:
        symbolic = self._run(["symbolic-ref", "--short", "-q", "HEAD"], check=False)
        if symbolic.returncode == 0 and symbolic.stdout.strip():
            return symbolic.stdout.strip()
        return self._run(["rev-parse", "HEAD"]).stdout.strip()

    def _branch_exists(self, branch: str) -> bool:
        process = self._run(["show-ref", "--verify", "--quiet", "refs/heads/" + branch], check=False)
        return process.returncode == 0

    def _require_run_branch(self, action: str) -> str:
        branch = self.current_branch()
        if not branch.startswith(RUN_BRANCH_PREFIX):
            raise GitError(
                "refusing to %s on branch %r (must start with %r)" % (action, branch, RUN_BRANCH_PREFIX)
            )
        return branch

    def _config_value(self, key: str) -> str:
        process = self._run(["config", "--get", key], check=False)
        return process.stdout.strip() if process.returncode == 0 else ""

    def start_run_branch(self, run_id: str, base: Optional[str] = None) -> str:
        """Create or resume ``llmmanager/<run_id>`` and remember the starting branch or commit."""
        if not run_id:
            raise GitError("run_id must not be empty")
        branch = RUN_BRANCH_PREFIX + run_id
        previous_ref = self._current_ref()
        if self._branch_exists(branch):
            self._run(["checkout", branch])
        else:
            command = ["checkout", "-b", branch]
            if base:
                command.append(base)
            self._run(command)
        if self._original_ref is None:
            self._original_ref = previous_ref
        return branch

    def commit_all(self, message: str) -> str:
        """Stage all changes and commit on a run branch; return the commit hash or empty string."""
        self._require_run_branch("commit")
        self._run(["add", "-A"])
        staged = self._run(["diff", "--cached", "--name-only"])
        if not staged.stdout.strip():
            return ""
        command: List[str] = []
        if not self._config_value("user.email"):
            command.extend(["-c", "user.name=llmmanager", "-c", "user.email=llmmanager@localhost"])
        command.extend(["commit", "-m", message])
        self._run(command)
        return self._run(["rev-parse", "HEAD"]).stdout.strip()

    def save_patch(self, dest: Path) -> bool:
        """Write all uncommitted tracked and untracked changes to ``dest`` without staging them."""
        head_check = self._run(["rev-parse", "--verify", "HEAD"], check=False)
        base_tree = "HEAD" if head_check.returncode == 0 else _EMPTY_TREE_HASH

        # Use an isolated temporary index file so the repository index is never modified.
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_index = Path(temp_dir) / "index"
            env = dict(os.environ)
            env["GIT_INDEX_FILE"] = str(temp_index)
            self._run(["read-tree", base_tree], env=env)
            self._run(["add", "-A"], env=env)
            diff_process = self._run_bytes(["diff", "--cached", "--binary", base_tree], env=env)
            patch_bytes = diff_process.stdout

        if not patch_bytes:
            return False
        destination = Path(dest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(patch_bytes)
        return True

    def discard_changes(self) -> None:
        """Reset tracked edits and delete untracked non-ignored files on a run branch."""
        self._require_run_branch("discard changes")
        self._run(["reset", "--hard", "HEAD"])
        self._run(["clean", "-fd"])

    def finish_run(self) -> None:
        """Check out the remembered original branch or commit; no-op if never started."""
        if self._original_ref is None:
            return
        target = self._original_ref
        self._run(["checkout", target])
        self._original_ref = None

    def unmerged_run_branches(self) -> List[str]:
        """List local ``llmmanager/*`` branches not merged into HEAD, excluding the current branch."""
        current = self.current_branch()
        process = self._run(
            ["branch", "--no-merged", "HEAD", "--list", RUN_BRANCH_PREFIX + "*", "--format=%(refname:short)"]
        )
        return [
            line.strip()
            for line in process.stdout.splitlines()
            if line.strip() and line.strip() != current
        ]

    def add_worktree(self, path: Path, branch: str) -> Path:
        """Create a worktree at ``path`` on a new branch ``branch`` from the current commit."""
        target = Path(path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        self._run(["worktree", "add", "-b", branch, str(target), "HEAD"])
        self._worktree_branches[target] = branch
        return target

    def _find_worktree_branch(self, target: Path) -> Optional[str]:
        process = self._run(["worktree", "list", "--porcelain"])
        normalized_target = os.path.normcase(str(target))
        current_path: Optional[str] = None
        for line in process.stdout.splitlines():
            if not line.strip():
                current_path = None
                continue
            if line.startswith("worktree "):
                entry_path = Path(line[len("worktree ") :].strip()).resolve()
                current_path = os.path.normcase(str(entry_path))
            elif current_path == normalized_target and line.startswith("branch refs/heads/"):
                return line[len("branch refs/heads/") :].strip()
        return None

    def remove_worktree(self, path: Path, delete_branch: bool = True) -> None:
        """Force-remove a worktree and optionally delete its local branch."""
        target = Path(path).resolve()
        branch = self._find_worktree_branch(target)
        tracked_branch = self._worktree_branches.pop(target, None)
        if branch is None:
            branch = tracked_branch
        self._run(["worktree", "remove", "--force", str(target)])
        if delete_branch and branch:
            self._run(["branch", "-D", branch])

    def apply_patch(self, patch: Path) -> None:
        """Apply a patch produced by ``save_patch``; raise ``GitError`` on conflict or error."""
        patch_path = Path(patch).resolve()
        if not patch_path.is_file():
            raise GitError("patch file not found: %s" % patch_path)
        self._run(["apply", "--whitespace=nowarn", str(patch_path)])


def git_for(workdir: Path) -> Optional[GitWorkspace]:
    """Return a ``GitWorkspace`` for ``workdir``, or None if git is missing or not a repo."""
    workspace = GitWorkspace(Path(workdir))
    return workspace if workspace.is_repo() else None
