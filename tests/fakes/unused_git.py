"""Base for fake git workspaces: every ``GitWorkspaceProtocol`` method fails unless the fake defines it.

A fake that inherits from it matches the protocol, and a call the test did not plan for fails loudly.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn


class UnusedGitMethods:
    def _unused(self, name: str) -> NoReturn:
        raise AssertionError("%s.%s is not expected in this test" % (type(self).__name__, name))

    def is_repo(self) -> bool:
        self._unused("is_repo")

    def toplevel(self) -> Path:
        self._unused("toplevel")

    def head_commit(self) -> str:
        self._unused("head_commit")

    def ensure_excluded(self, paths: Sequence[Path]) -> None:
        self._unused("ensure_excluded")

    def is_clean(self) -> bool:
        self._unused("is_clean")

    def current_branch(self) -> str:
        self._unused("current_branch")

    def start_run_branch(self, run_id: str, base: str | None = None) -> str:
        self._unused("start_run_branch")

    def set_original_ref(self, ref: str) -> None:
        self._unused("set_original_ref")

    def commit_all(self, message: str) -> str:
        self._unused("commit_all")

    def save_patch(self, dest: Path, base: str | None = None) -> bool:
        self._unused("save_patch")

    def discard_changes(self) -> None:
        self._unused("discard_changes")

    def finish_run(self) -> None:
        self._unused("finish_run")

    def unmerged_run_branches(self) -> list[str]:
        self._unused("unmerged_run_branches")

    def add_worktree(self, path: Path, branch: str) -> Path:
        self._unused("add_worktree")

    def remove_worktree(self, path: Path, delete_branch: bool = True) -> None:
        self._unused("remove_worktree")

    def apply_patch(self, patch: Path) -> None:
        self._unused("apply_patch")
