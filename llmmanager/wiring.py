"""Wire the real runtime collaborators together for CLI commands."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Callable, Optional, Sequence, Set, Tuple

from llmmanager import checks, gitsafe, review, runstate
from llmmanager.contracts import CheckReport, RunContext, Task, Verdict
from llmmanager.engine import Engine
from llmmanager.errors import GitError, LlmManagerError
from llmmanager.site import Site, expand_path

# A run id is one folder name: no path separator, no drive, not "." or "..".
_RUN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")


def _resolve_dir(value: str, cwd: Path) -> Path:
    expanded = expand_path(value)
    if expanded.is_absolute():
        return Path(os.path.abspath(str(expanded)))
    return Path(os.path.abspath(str(Path(cwd) / expanded)))


def resolve_dirs(site: Site, cwd: Path) -> Tuple[Path, Path]:
    """Resolve ``site.queue_dir`` and ``site.runs_dir``, anchoring relative paths at ``cwd``."""
    base = Path(cwd)
    return _resolve_dir(site.queue_dir, base), _resolve_dir(site.runs_dir, base)


def build_context(
    site: Site,
    run_dir: Path,
    run_id: str,
    *,
    log: Callable[[str], None] = print,
) -> RunContext:
    """Build a ``RunContext`` backed by the real engine, checks, reviewer and git helpers."""
    engine = Engine(site)
    check_timeout = int(site.limit("check_timeout_s"))

    def run_checker(task: Task, workdir: Path) -> CheckReport:
        return checks.run_checks(task, workdir, timeout_s=check_timeout)

    def run_reviewer(task: Task, model_alias: str, workdir: Path, log_dir: Path) -> Verdict:
        return review.review_task(engine, site, task, model_alias, workdir, log_dir)

    return RunContext(
        site=site,
        engine=engine,
        run_id=run_id,
        run_dir=Path(run_dir),
        checker=run_checker,
        reviewer=run_reviewer,
        git_for=gitsafe.git_for,
        log=log,
    )


def find_run(runs_dir: Path, run_id: str) -> runstate.RunDir:
    """The run named ``run_id``: a queue run, else a run of a strategy command (under ``adhoc``)."""
    if not _RUN_ID_RE.fullmatch(run_id) or run_id == runstate.ADHOC_DIR:
        raise LlmManagerError("invalid run id: %r" % (run_id,))
    for runs_root in (Path(runs_dir), Path(runs_dir) / runstate.ADHOC_DIR):
        run = runstate.RunDir(runs_root, run_id)
        if run.path.is_dir():
            return run
    raise LlmManagerError("run not found: %s" % run_id)


def _is_tracked(root: Path, path: Path) -> bool:
    """True when ``path`` lies in the repository at ``root`` and git tracks it, or a file below it."""
    try:
        relative = Path(path).resolve().relative_to(root)
    except ValueError:
        return False  # outside this repository
    command = ["git", "ls-files", "-z", "--", ":(literal)" + relative.as_posix()]
    try:
        listed = subprocess.run(command, cwd=str(root), capture_output=True, stdin=subprocess.DEVNULL)
    except OSError as exc:
        raise GitError("%s failed: %s" % (" ".join(command), exc))
    if listed.returncode != 0:
        detail = listed.stderr.decode("utf-8", errors="replace").strip()
        raise GitError("%s failed (exit %d): %s" % (" ".join(command), listed.returncode, detail))
    return bool(listed.stdout)


def prepare_repositories(
    workdirs: Sequence[Path],
    queue_dir: Path,
    runs_dir: Path,
    *,
    log: Callable[[str], None] = print,
    inputs: Sequence[Path] = (),
) -> None:
    """Exclude queue and run folders in each distinct repository and log unusable git folders.

    Raises GitError (from ``ensure_excluded``) for a repository that tracks files in one of the
    two folders: an exclusion does nothing for them. ``inputs`` are files handed to the command
    (the task file, the site file). Each is excluded as well in the repository it lies in, unless
    git tracks it there: a tracked file is the user's to commit and is left to the clean check.
    """
    seen_roots: Set[str] = set()
    seen_unusable: Set[str] = set()
    folders = [Path(queue_dir), Path(runs_dir)]
    input_files = [Path(path) for path in inputs]

    for raw_folder in workdirs:
        folder = Path(raw_folder)
        folder_key = os.path.normcase(os.path.abspath(str(folder)))
        try:
            workspace: Optional[gitsafe.GitWorkspace] = gitsafe.git_for(folder)
        except GitError as exc:
            if folder_key not in seen_unusable:
                seen_unusable.add(folder_key)
                log("warning: %s: %s" % (folder, exc))
            continue

        if workspace is None:
            if folder_key not in seen_unusable:
                reason = gitsafe.explain_unusable(folder)
                if reason:
                    seen_unusable.add(folder_key)
                    log("warning: %s: %s" % (folder, reason))
            continue

        root = workspace.toplevel()
        root_key = os.path.normcase(str(root))
        if root_key in seen_roots:
            continue
        seen_roots.add(root_key)
        untracked_inputs = [path for path in input_files if not _is_tracked(root, path)]
        workspace.ensure_excluded(folders + untracked_inputs)
