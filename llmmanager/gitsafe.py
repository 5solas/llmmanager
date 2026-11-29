"""Safe git operations for isolated llmmanager runs and worktrees."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from llmmanager import proc
from llmmanager.contracts import ProcResult
from llmmanager.errors import GitError

RUN_BRANCH_PREFIX = "llmmanager/"

# Limit for one git command. It is generous, because a slow hook is fine; a hook or a prompt
# that never returns must not hang an unattended run.
GIT_TIMEOUT_S = 600

# Notes kept in the repository configuration as ``branch.<run branch>.<key>``, so that another
# workspace object or a later process finds them. git removes them when the branch is deleted.
_KEY_ACCEPTED = "llmmanager-accepted"  # the last commit llmmanager itself accepted on the run branch
_KEY_ORIGINAL = "llmmanager-original"  # "branch <name>" or "commit <hash>": where the run started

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
    """The settings every git command gets on top of the current environment."""
    env = {"LC_MESSAGES": "C", "LANGUAGE": "C", "GIT_TERMINAL_PROMPT": "0"}
    if extra:
        env.update(extra)
    return env


def _git(args: Sequence[str], cwd: Path, env: Optional[Dict[str, str]] = None) -> ProcResult:
    """Run one git command with the time limit.

    It goes through ``proc.run``: at the limit the whole process tree is killed (the hook, not
    only git), and output is read from files, so a process a hook left running cannot block it.
    """
    return proc.run(
        ["git"] + list(_BASE_GIT_OPTIONS) + list(args),
        cwd=cwd,
        timeout=GIT_TIMEOUT_S,
        env=_git_env() if env is None else env,
    )


def _refusal(result: ProcResult, fallback: str) -> str:
    """One line saying why git did not answer a question about the repository."""
    if result.timed_out:
        return "git refused repository: git timed out after %d s" % GIT_TIMEOUT_S
    detail = (result.stderr or result.stdout).strip()
    return "git refused repository: %s" % (" ".join(detail.splitlines()[0].split()) if detail else fallback)


def _inspect_repo(workdir: Path) -> Tuple[Optional[Path], str, bool]:
    """Inspect ``workdir`` and return ``(toplevel, unusable_reason, is_fatal_refusal)``."""
    if not workdir.is_dir():
        return None, "", False
    inside = _git(["rev-parse", "--is-inside-work-tree"], workdir)
    if inside.error:  # git is not installed or cannot start
        return None, "", False

    if inside.returncode != 0:
        if "not a git repository (or any " in (inside.stderr or inside.stdout).lower():
            return None, "", False
        return None, _refusal(inside, "git refused repository"), True

    if inside.stdout.strip().lower() != "true":
        return None, "", False

    top = _git(["rev-parse", "--show-toplevel"], workdir)
    if top.error:
        return None, "", False

    if top.returncode != 0 or not top.stdout.strip():
        return None, _refusal(top, "cannot determine repository root"), True

    toplevel = Path(top.stdout.strip()).resolve()
    head = _git(["rev-parse", "--verify", "HEAD"], toplevel)
    if head.error:
        return None, "", False

    if head.timed_out:
        return None, _refusal(head, ""), True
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
        self._started_branch: str = ""
        self._worktree_branches: Dict[Path, str] = {}

    def _run(
        self,
        args: Sequence[str],
        *,
        check: bool = True,
        env: Optional[Dict[str, str]] = None,
    ) -> ProcResult:
        """Run git at ``toplevel()``. A command that cannot start or hits the time limit always raises."""
        process = _git(args, self.toplevel(), env)
        command = " ".join(["git"] + list(_BASE_GIT_OPTIONS) + list(args))
        if process.error:
            raise GitError("%s failed: %s" % (command, process.error))
        if process.timed_out:
            raise GitError(
                "%s timed out after %d s and was stopped (a hook or a prompt that does not return?)"
                % (command, GIT_TIMEOUT_S)
            )
        if check and process.returncode != 0:
            detail = (process.stderr or process.stdout).strip()
            raise GitError("%s failed (exit %d): %s" % (command, process.returncode, detail))
        return process

    def _note(self, branch: str, key: str) -> str:
        process = self._run(["config", "--local", "--get", "branch.%s.%s" % (branch, key)], check=False)
        return process.stdout.strip() if process.returncode == 0 else ""

    def _set_note(self, branch: str, key: str, value: str) -> None:
        self._run(["config", "--local", "--replace-all", "branch.%s.%s" % (branch, key), value])

    def _drop_note(self, branch: str, key: str) -> None:
        self._run(["config", "--local", "--unset-all", "branch.%s.%s" % (branch, key)], check=False)

    def _accepted_commit(self, branch: str) -> str:
        """The commit run branch ``branch`` had at its start or after its last ``commit_all``; '' when not noted.

        Commits above it were made by an agent during a task that is not accepted (yet).
        """
        if not branch.startswith(RUN_BRANCH_PREFIX):
            return ""
        noted = self._note(branch, _KEY_ACCEPTED)
        if not noted:
            return ""
        found = self._run(["rev-parse", "--verify", "--quiet", noted + "^{commit}"], check=False)
        return found.stdout.strip() if found.returncode == 0 else ""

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

    def _refuse_tracked(self, relative_paths: Sequence[str]) -> None:
        """Raise when git tracks a file at or below one of these paths: an exclusion does nothing for it."""
        listing = self._run(["ls-files", "-z", "--"] + [":(literal)" + path for path in relative_paths])
        tracked = [name for name in listing.stdout.split("\0") if name]
        if not tracked:
            return
        holders = [
            path
            for path in relative_paths
            if any(name == path or name.startswith(path + "/") for name in tracked)
        ]
        remedy = " ".join('"%s"' % path if " " in path else path for path in holders or relative_paths)
        raise GitError(
            "%s: git tracks %d file(s) that llmmanager moves or writes during a run (first: %s). A run would "
            "dirty the branch and undo queue moves. In that repository run `git rm -r --cached -- %s`, "
            "commit, and start again" % (self.toplevel(), len(tracked), tracked[0], remedy)
        )

    def ensure_excluded(self, paths: Sequence[Path]) -> None:
        """Append missing repo-relative paths inside ``toplevel()`` to ``.git/info/exclude``.

        Raises ``GitError``, before anything is written, when git tracks a file at or below one of them.
        """
        root = self.toplevel()
        inside: List[Tuple[str, bool]] = []  # (path relative to the root, is a folder)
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
            inside.append((posix_rel, resolved.is_dir() or (not resolved.exists() and not resolved.suffix)))
        if not inside:
            return
        self._refuse_tracked([posix_rel for posix_rel, _ in inside])

        raw_exclude = self._run(["rev-parse", "--git-path", "info/exclude"]).stdout.strip()
        exclude_path = Path(raw_exclude)
        if not exclude_path.is_absolute():
            exclude_path = (root / exclude_path).resolve()

        existing_text = ""
        if exclude_path.is_file():
            existing_text = exclude_path.read_text(encoding="utf-8", errors="replace")
        existing_entries = set(line.strip() for line in existing_text.splitlines() if line.strip())

        new_entries: List[str] = []
        for posix_rel, is_folder in inside:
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
        if current == branch:
            # Already on the run branch. A run that was killed could not return: the note it left
            # names where it started. Without a note the user checked the branch out and stays on it.
            kind, _, noted = self._note(branch, _KEY_ORIGINAL).partition(" ")
            if kind in ("branch", "commit") and noted:
                previous_is_branch, previous_ref = kind == "branch", noted
            else:
                previous_is_branch, previous_ref = True, branch
        else:
            if current is not None and current.startswith(RUN_BRANCH_PREFIX):
                raise GitError(
                    "repository is already on another run branch %r; switch back to your branch before starting a new run"
                    % current
                )
            previous_is_branch = current is not None
            previous_ref = current if current is not None else self.head_commit()
            if self._branch_exists(branch):
                command = ["checkout", branch]
            else:
                command = ["checkout", "-b", branch]
                if base:
                    command.append(base)
            # Noted before the checkout, so that no kill can leave the run branch without it.
            self._set_note(branch, _KEY_ORIGINAL, ("branch " if previous_is_branch else "commit ") + previous_ref)
            try:
                self._run(command)
            except GitError:
                if self._symbolic_branch() != branch:
                    self._drop_note(branch, _KEY_ORIGINAL)
                raise
        self._set_note(branch, _KEY_ACCEPTED, self.head_commit())
        if self._original_ref is None:
            self._original_ref = previous_ref
            self._original_is_branch = previous_is_branch
            self._started_branch = branch
        return branch

    def set_original_ref(self, ref: str) -> None:
        """Name the branch or commit ``finish_run`` returns to; raise ``GitError`` when it does not exist.

        For a caller that takes over a run branch this object did not start (the run was killed)
        and that saved by itself where the repository was before the run.
        """
        is_branch = self._branch_exists(ref)
        if not is_branch:
            found = self._run(["rev-parse", "--verify", "--quiet", ref + "^{commit}"], check=False)
            if found.returncode != 0:
                raise GitError("no such branch or commit: %s" % ref)
        current = self._symbolic_branch() or ""
        self._original_ref = ref
        self._original_is_branch = is_branch
        self._started_branch = current if current.startswith(RUN_BRANCH_PREFIX) else ""

    def commit_all(self, message: str) -> str:
        """Stage all changes and commit on a run branch; return the commit hash or empty string.

        The branch as it is afterwards counts as accepted: ``discard_changes`` returns to it.
        """
        branch = self._require_run_branch("commit")
        self._stage_all()
        staged = self._run(["diff", "--cached", "--name-only"])
        commit = ""
        if staged.stdout.strip():
            command: List[str] = []
            if not self._config_value("user.email"):
                command.extend(["-c", "user.name=llmmanager", "-c", "user.email=llmmanager@localhost"])
            command.extend(["commit", "-m", message])
            self._run(command)
            commit = self.head_commit()
        # Only a branch begun with start_run_branch has the note; a worktree branch gets none.
        if self._note(branch, _KEY_ACCEPTED):
            self._set_note(branch, _KEY_ACCEPTED, commit or self.head_commit())
        return commit

    def save_patch(self, dest: Path, base: Optional[str] = None) -> bool:
        """Write changes relative to ``base`` as a patch without touching the real index.

        Without ``base`` the patch is relative to the last accepted commit of the run branch (so it
        also holds commits an agent made since), and to HEAD on any other branch.
        """
        base_ref = base if base else (self._accepted_commit(self.current_branch()) or "HEAD")

        # Use an isolated temporary index file so the repository index is never modified.
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_index = Path(temp_dir) / "index"
            temp_patch = Path(temp_dir) / "changes.patch"
            env = _git_env({"GIT_INDEX_FILE": str(temp_index)})
            self._run(["read-tree", "HEAD"], env=env)
            self._stage_all(env=env)
            # git writes the file itself: the bytes of a patch must not pass through text decoding.
            self._run(
                [
                    "diff",
                    "--cached",
                    "--binary",
                    "--no-color",
                    "--no-ext-diff",
                    "--src-prefix=a/",
                    "--dst-prefix=b/",
                    "--output=" + str(temp_patch),
                    base_ref,
                ],
                env=env,
            )
            patch_bytes = temp_patch.read_bytes() if temp_patch.is_file() else b""

        if not patch_bytes:
            return False
        destination = Path(dest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(patch_bytes)
        return True

    def discard_changes(self) -> None:
        """Return a run branch to its last accepted commit and remove untracked non-ignored files.

        Commits an agent made since are dropped from the branch, nested repositories are removed.
        """
        branch = self._require_run_branch("discard changes")
        self._run(["reset", "--hard", self._accepted_commit(branch) or "HEAD"])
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
        started_branch = self._started_branch
        self._original_ref = None
        self._original_is_branch = False
        self._started_branch = ""
        if started_branch:
            try:
                self._drop_note(started_branch, _KEY_ORIGINAL)
            except GitError:
                pass  # the run is back where it started; a note left behind only names that place again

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
        remove_error: Optional[GitError] = None
        try:
            self._run(["worktree", "remove", "--force", str(target)])
        except GitError as exc:
            remove_error = exc
            self._run(["worktree", "prune"], check=False)
        if delete_branch and branch and branch.startswith(RUN_BRANCH_PREFIX):
            if remove_error is not None:
                deleted = self._run(["branch", "-D", branch], check=False)
                if deleted.returncode != 0 and (target / ".git").exists():
                    _git(["checkout", "--detach", "HEAD"], target)
                    self._run(["branch", "-D", branch], check=False)
            else:
                self._run(["branch", "-D", branch])
        if remove_error is not None:
            raise remove_error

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
