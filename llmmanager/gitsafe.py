"""Safe git operations for isolated llmmanager runs and worktrees."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from llmmanager.errors import GitError

RUN_BRANCH_PREFIX = "llmmanager/"

_BASE_GIT_OPTIONS: Tuple[str, ...] = (
    "-c",
    "core.quotepath=off",
    "-c",
    "diff.noprefix=false",
    "-c",
    "diff.mnemonicPrefix=false",
    "-c",
    "diff.relative=false",
    "-c",
    "diff.external=",
    "-c",
    "color.ui=false",
    "-c",
    "column.ui=never",
)


def _git_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ)
    env["LC_MESSAGES"] = "C"
    env["LANGUAGE"] = "C"
    if extra:
        env.update(extra)
    return env


def _inspect_repo(workdir: Path) -> Tuple[Optional[Path], str, bool]:
    """Inspect ``workdir`` and return ``(toplevel, unusable_reason, is_fatal_refusal)``."""
    if not workdir.is_dir():
        return None, "", False
    env = _git_env()
    try:
        inside = subprocess.run(
            ["git"] + list(_BASE_GIT_OPTIONS) + ["rev-parse", "--is-inside-work-tree"],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except OSError:
        return None, "", False

    if inside.returncode != 0:
        detail = (inside.stderr or inside.stdout).strip()
        if "not a git repository (or any " in detail.lower():
            return None, "", False
        first_line = " ".join(detail.splitlines()[0].split()) if detail else "git refused repository"
        return None, "git refused repository: %s" % first_line, True

    if inside.stdout.strip().lower() != "true":
        return None, "", False

    try:
        top = subprocess.run(
            ["git"] + list(_BASE_GIT_OPTIONS) + ["rev-parse", "--show-toplevel"],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except OSError:
        return None, "", False

    if top.returncode != 0 or not top.stdout.strip():
        detail = (top.stderr or top.stdout).strip()
        first_line = " ".join(detail.splitlines()[0].split()) if detail else "cannot determine repository root"
        return None, "git refused repository: %s" % first_line, True

    toplevel = Path(top.stdout.strip()).resolve()
    try:
        head = subprocess.run(
            ["git"] + list(_BASE_GIT_OPTIONS) + ["rev-parse", "--verify", "HEAD"],
            cwd=str(toplevel),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except OSError:
        return None, "", False

    if head.returncode != 0:
        return None, "git repository has no commits yet", False

    return toplevel, "", False


def explain_unusable(workdir: Path) -> str:
    """Return a one-line English reason if ``workdir`` is a git repo llmmanager cannot protect, else ''."""
    _, reason, _ = _inspect_repo(Path(workdir))
    return reason


class GitWorkspace:
    """Safe git operations scoped to one repository (always executed at ``toplevel()``)."""

    def __init__(self, workdir: Path) -> None:
        self.workdir = Path(workdir)
        self._toplevel: Optional[Path] = None
        self._original_ref: Optional[str] = None
        self._original_is_branch: bool = False
        self._worktree_branches: Dict[Path, str] = {}

    def _run(
        self,
        args: Sequence[str],
        *,
        check: bool = True,
        env: Optional[Dict[str, str]] = None,
    ) -> subprocess.CompletedProcess:
        command = ["git"] + list(_BASE_GIT_OPTIONS) + list(args)
        run_env = _git_env() if env is None else env
        try:
            process = subprocess.run(
                command,
                cwd=str(self.toplevel()),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                env=run_env,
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
        command = ["git"] + list(_BASE_GIT_OPTIONS) + list(args)
        run_env = _git_env() if env is None else env
        try:
            process = subprocess.run(
                command,
                cwd=str(self.toplevel()),
                capture_output=True,
                text=False,
                stdin=subprocess.DEVNULL,
                env=run_env,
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
        """Return True when ``workdir`` is inside a usable git work tree with at least one commit."""
        top, reason, is_fatal = _inspect_repo(self.workdir)
        if is_fatal:
            raise GitError(reason)
        if top is None:
            return False
        self._toplevel = top
        return True

    def toplevel(self) -> Path:
        """Return the resolved root folder of the work tree."""
        if self._toplevel is None:
            top, reason, _ = _inspect_repo(self.workdir)
            if top is None:
                raise GitError(reason or ("not a git repository: %s" % self.workdir))
            self._toplevel = top
        return self._toplevel

    def head_commit(self) -> str:
        """Return the full hash of the current HEAD commit."""
        return self._run(["rev-parse", "--verify", "HEAD"]).stdout.strip()

    def ensure_excluded(self, paths: Sequence[Path]) -> None:
        """Append missing repo-relative paths inside ``toplevel()`` to ``.git/info/exclude``."""
        root = self.toplevel()
        raw_exclude = self._run(["rev-parse", "--git-path", "info/exclude"]).stdout.strip()
        exclude_path = Path(raw_exclude)
        if not exclude_path.is_absolute():
            exclude_path = (root / exclude_path).resolve()

        existing_text = ""
        if exclude_path.is_file():
            existing_text = exclude_path.read_text(encoding="utf-8", errors="replace")
        existing_entries = set(line.strip() for line in existing_text.splitlines() if line.strip())

        new_entries: List[str] = []
        normalized_root = os.path.normcase(str(root))
        for item in paths:
            resolved = Path(item).resolve()
            if os.path.normcase(str(resolved)) == normalized_root:
                continue
            try:
                relative = resolved.relative_to(root)
            except ValueError:
                continue
            posix_rel = relative.as_posix().lstrip("/")
            if not posix_rel:
                continue
            is_folder = resolved.is_dir() or (not resolved.exists() and not resolved.suffix)
            entry = "/" + posix_rel + ("/" if is_folder else "")
            if entry not in existing_entries:
                new_entries.append(entry)
                existing_entries.add(entry)

        if not new_entries:
            return
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        prefix = "" if (not existing_text or existing_text.endswith("\n")) else "\n"
        with open(exclude_path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(prefix + "\n".join(new_entries) + "\n")

    def is_clean(self) -> bool:
        """Return True when there are no staged, unstaged, or untracked changes."""
        process = self._run(["status", "--porcelain", "--untracked-files=all"])
        return process.stdout.strip() == ""

    def _symbolic_branch(self) -> Optional[str]:
        symbolic = self._run(["symbolic-ref", "-q", "HEAD"], check=False)
        if symbolic.returncode == 0:
            ref = symbolic.stdout.strip()
            if ref.startswith("refs/heads/"):
                return ref[len("refs/heads/") :]
            if ref:
                return ref
        return None

    def current_branch(self) -> str:
        """Return the active branch name, or ``HEAD`` when detached."""
        branch = self._symbolic_branch()
        if branch is not None:
            return branch
        return self._run(["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()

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

    def _untracked_nested_repos(self, env: Optional[Dict[str, str]] = None) -> List[str]:
        process = self._run(["ls-files", "--others", "--exclude-standard", "-z"], env=env)
        return [entry[:-1] for entry in process.stdout.split("\0") if entry.endswith("/")]

    def _stage_all(self, env: Optional[Dict[str, str]] = None) -> None:
        # Exclude untracked nested git repositories so empty nested repos do not abort staging
        # and committed nested repos are not added as bare 160000 gitlinks.
        nested = self._untracked_nested_repos(env=env)
        command = ["add", "-A", "--", "."]
        for nested_path in nested:
            command.append(":(exclude,literal)" + nested_path)
        self._run(command, env=env)

    def start_run_branch(self, run_id: str, base: Optional[str] = None) -> str:
        """Create or resume ``llmmanager/<run_id>`` and remember the starting branch or commit."""
        if not run_id:
            raise GitError("run_id must not be empty")
        branch = RUN_BRANCH_PREFIX + run_id
        current = self._symbolic_branch()
        previous_is_branch = current is not None
        previous_ref = current if current is not None else self.head_commit()
        if self._branch_exists(branch):
            self._run(["checkout", branch])
        else:
            command = ["checkout", "-b", branch]
            if base:
                command.append(base)
            self._run(command)
        if self._original_ref is None:
            self._original_ref = previous_ref
            self._original_is_branch = previous_is_branch
        return branch

    def commit_all(self, message: str) -> str:
        """Stage all changes and commit on a run branch; return the commit hash or empty string."""
        self._require_run_branch("commit")
        self._stage_all()
        staged = self._run(["diff", "--cached", "--name-only"])
        if not staged.stdout.strip():
            return ""
        command: List[str] = []
        if not self._config_value("user.email"):
            command.extend(["-c", "user.name=llmmanager", "-c", "user.email=llmmanager@localhost"])
        command.extend(["commit", "-m", message])
        self._run(command)
        return self.head_commit()

    def save_patch(self, dest: Path, base: Optional[str] = None) -> bool:
        """Write changes relative to ``base`` (or HEAD) as a patch without touching the real index."""
        base_ref = base if base else "HEAD"

        # Use an isolated temporary index file so the repository index is never modified.
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_index = Path(temp_dir) / "index"
            env = _git_env({"GIT_INDEX_FILE": str(temp_index)})
            self._run(["read-tree", "HEAD"], env=env)
            self._stage_all(env=env)
            diff_process = self._run_bytes(
                [
                    "diff",
                    "--cached",
                    "--binary",
                    "--no-color",
                    "--no-ext-diff",
                    "--src-prefix=a/",
                    "--dst-prefix=b/",
                    base_ref,
                ],
                env=env,
            )
            patch_bytes = diff_process.stdout

        if not patch_bytes:
            return False
        destination = Path(dest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(patch_bytes)
        return True

    def discard_changes(self) -> None:
        """Reset tracked edits and remove untracked non-ignored files (including nested repos) on a run branch."""
        self._require_run_branch("discard changes")
        self._run(["reset", "--hard", "HEAD"])
        self._run(["clean", "-ffd"])

    def finish_run(self) -> None:
        """Check out the remembered original branch or commit; no-op if never started."""
        if self._original_ref is None:
            return
        target = self._original_ref
        if self._original_is_branch:
            self._run(["checkout", target])
        else:
            self._run(["checkout", "--detach", target])
        self._original_ref = None
        self._original_is_branch = False

    def unmerged_run_branches(self) -> List[str]:
        """List local ``llmmanager/*`` branches not merged into HEAD, excluding the current branch."""
        current = self.current_branch()
        process = self._run(
            [
                "branch",
                "--no-column",
                "--no-merged",
                "HEAD",
                "--list",
                RUN_BRANCH_PREFIX + "*",
                "--format=%(refname:short)",
            ]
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
        """Force-remove a worktree and optionally delete its ``llmmanager/`` branch."""
        target = Path(path).resolve()
        tracked_branch = self._worktree_branches.pop(target, None)
        branch = tracked_branch if tracked_branch is not None else self._find_worktree_branch(target)
        self._run(["worktree", "remove", "--force", str(target)])
        if delete_branch and branch and branch.startswith(RUN_BRANCH_PREFIX):
            self._run(["branch", "-D", branch])

    def apply_patch(self, patch: Path) -> None:
        """Apply a patch produced by ``save_patch`` at ``toplevel()``; raise ``GitError`` on conflict."""
        patch_path = Path(patch).resolve()
        if not patch_path.is_file():
            raise GitError("patch file not found: %s" % patch_path)
        self._run(["apply", "--whitespace=nowarn", str(patch_path)])


def git_for(workdir: Path) -> Optional[GitWorkspace]:
    """Return a ``GitWorkspace`` for ``workdir``, or None if git is missing, not a repo, or has no commits."""
    workspace = GitWorkspace(Path(workdir))
    return workspace if workspace.is_repo() else None
