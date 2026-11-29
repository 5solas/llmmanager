"""Wire the real runtime collaborators together for CLI commands."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional, Sequence, Set, Tuple

from llmmanager import checks, gitsafe, review
from llmmanager.contracts import CheckReport, RunContext, Task, Verdict
from llmmanager.engine import Engine
from llmmanager.errors import GitError
from llmmanager.site import Site, expand_path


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


def prepare_repositories(
    workdirs: Sequence[Path],
    queue_dir: Path,
    runs_dir: Path,
    *,
    log: Callable[[str], None] = print,
) -> None:
    """Exclude queue and run folders in each distinct repository and log unusable git folders."""
    seen_roots: Set[str] = set()
    seen_unusable: Set[str] = set()
    excluded = [Path(queue_dir), Path(runs_dir)]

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
        workspace.ensure_excluded(excluded)
