"""Runs the ready queue: one task after another, with the git safety rules.

Per task: skip it when it cannot run, otherwise execute its strategy, then
commit (passed) or save a patch and roll back (failed), move the task file and
record the result. See design 5.7.

Between two tasks every started work folder is clean on its run branch: a git
command that fails turns the task into an error and the folder is rolled back,
and a folder that cannot be rolled back is not used again in this run.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from llmmanager.contracts import (
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_SKIPPED,
    GitWorkspaceProtocol,
    RunContext,
    Task,
    TaskResult,
)

REASON_DIRTY = "work folder has uncommitted changes"
REASON_NO_GIT_FAILURE = "earlier task failed in a folder without git"
REASON_NOT_ROLLED_BACK = "work folder could not be rolled back"
REASON_STOPPED = "stopped after a failure"


@dataclass
class RunOptions:
    """How one `run` invocation is limited."""

    base: Optional[str] = None  # where the run branch starts; None: the current commit
    only_ids: Optional[List[str]] = None
    stop_on_failure: bool = False
    default_workdir: Path = Path(".")


@dataclass
class _Folder:
    """One distinct work folder. ``git`` is set only when its run branch was started."""

    workdir: Path
    git: Optional[GitWorkspaceProtocol] = None
    branch: str = ""
    blocked: str = ""  # non-empty: the reason every further task of this folder is skipped


def _task_workdir(task: Task, default: Path) -> Path:
    path = Path(default) if task.workdir is None else Path(default) / task.workdir
    return Path(os.path.abspath(str(path)))


def _open_folder(ctx: RunContext, workdir: Path, base: Optional[str]) -> _Folder:
    git = ctx.git_for(workdir)
    if git is None:
        return _Folder(workdir)
    if not git.is_clean():
        return _Folder(workdir, blocked=REASON_DIRTY)
    unmerged = git.unmerged_run_branches()
    if unmerged:
        ctx.log("warning: %s has unmerged run branches: %s" % (workdir, ", ".join(unmerged)))
    return _Folder(workdir, git=git, branch=git.start_run_branch(ctx.run_id, base))


def _one_line(exc: BaseException) -> str:
    return " ".join(str(exc).split()) or type(exc).__name__


def _discard(git: GitWorkspaceProtocol, folder: _Folder, ctx: RunContext) -> None:
    """Return the folder to its last commit. When that fails, no later task may use the folder."""
    try:
        git.discard_changes()
    except Exception as exc:
        folder.blocked = REASON_NOT_ROLLED_BACK
        ctx.log(
            "warning: could not roll back %s, its remaining tasks are skipped: %s"
            % (folder.workdir, _one_line(exc))
        )


def _roll_back(git: GitWorkspaceProtocol, folder: _Folder, patch: Path, ctx: RunContext) -> None:
    """Save the uncommitted changes as a patch, then discard them. Never raises a git failure."""
    try:
        git.save_patch(patch)
    except Exception as exc:
        # Still discard: the run branch must not keep work that is not committed.
        ctx.log("warning: could not save %s: %s" % (patch, _one_line(exc)))
    _discard(git, folder, ctx)


def _execute(
    task: Task, ctx: RunContext, workdir: Path, folder: _Folder, get_strategy: Callable[[str], Any]
) -> TaskResult:
    task_dir = ctx.run_dir / "tasks" / task.id
    task_dir.mkdir(parents=True, exist_ok=True)
    git = folder.git
    try:
        result = get_strategy(task.strategy)(task, ctx, workdir, task_dir)
    except Exception as exc:
        result = TaskResult(
            task_id=task.id,
            status=STATUS_ERROR,
            strategy=task.strategy,
            reason="%s: %s" % (type(exc).__name__, exc),
        )
    except BaseException:
        # Interrupted: leave the run branch clean, so the original branch can be
        # checked out without the half-done work and the run can be resumed.
        if git is not None:
            _roll_back(git, folder, task_dir / "interrupted.patch", ctx)
        raise
    if result.status == STATUS_PASSED and git is not None:
        try:
            result.commit = git.commit_all(("llmmanager: %s %s" % (task.id, task.title)).strip())
            result.branch = folder.branch
        except Exception as exc:
            # For example a pre-commit hook that rejects the commit. Work that is
            # not committed must not stay in the tree: it is rolled back below.
            result.status = STATUS_ERROR
            result.reason = "could not commit the changes: %s" % _one_line(exc)
    if result.status in (STATUS_FAILED, STATUS_ERROR):
        if git is not None:
            _roll_back(git, folder, task_dir / "failed.patch", ctx)
        else:
            folder.blocked = REASON_NO_GIT_FAILURE
    return result


def _move(queue: Any, task: Task, state: str, folders: Dict[Path, _Folder], ctx: RunContext) -> None:
    """Move the task file, and commit the move where the queue folder is tracked by a work folder.

    An uncommitted move would be undone by the roll back of a later task and
    would follow ``finish_run`` to the original branch. Every started folder is
    clean at this point, so the commit holds the move and nothing else; it is
    no commit at all when the queue is outside the repository.
    """
    queue.move(task, state)
    for folder in folders.values():
        if folder.git is None or folder.blocked:
            continue
        try:
            folder.git.commit_all("llmmanager: %s moved to %s" % (task.id, state))
        except Exception as exc:
            ctx.log("warning: could not commit the queue move of %s: %s" % (task.id, _one_line(exc)))
            _discard(folder.git, folder, ctx)


def run_queue(
    ctx: RunContext,
    queue: Any,
    recorder: Any,
    options: RunOptions,
    *,
    get_strategy: Optional[Callable[[str], Any]] = None,
) -> List[TaskResult]:
    """Run the ready tasks in order and return one result per task."""
    if get_strategy is None:
        from llmmanager.strategies import get_strategy

    tasks = queue.ready_in_order()
    for path, message in list(queue.errors):
        ctx.log("warning: invalid task file skipped: %s: %s" % (path, message))
    if options.only_ids is not None:
        ready_ids = set(task.id for task in tasks)
        for wanted in options.only_ids:
            if wanted not in ready_ids:
                ctx.log("warning: no ready task has the id %s" % wanted)
        tasks = [task for task in tasks if task.id in options.only_ids]
    satisfied = set(queue.done_ids())

    state: Dict[str, Any] = {"status": "running", "run_id": ctx.run_id, "tasks": [task.id for task in tasks]}
    recorder.save_state(state)

    results: List[TaskResult] = []
    folders: Dict[Path, _Folder] = {}
    stopped = False
    try:
        for task in tasks:
            workdir = _task_workdir(task, options.default_workdir)
            if stopped:
                reason = REASON_STOPPED
            else:
                unmet = queue.unmet_dependencies(task, satisfied)
                if unmet:
                    reason = "waiting for: %s" % ", ".join(unmet)
                else:
                    if workdir not in folders:
                        folders[workdir] = _open_folder(ctx, workdir, options.base)
                    reason = folders[workdir].blocked

            if reason:
                result = TaskResult(task_id=task.id, status=STATUS_SKIPPED, strategy=task.strategy, reason=reason)
            else:
                result = _execute(task, ctx, workdir, folders[workdir], get_strategy)
                if result.status == STATUS_PASSED:
                    satisfied.add(task.id)
                    _move(queue, task, "done", folders, ctx)
                elif result.status in (STATUS_FAILED, STATUS_ERROR):
                    _move(queue, task, "failed", folders, ctx)
                    stopped = options.stop_on_failure

            results.append(result)
            recorder.append_result(result)
            ctx.log("%s: %s%s" % (task.id, result.status, " (%s)" % result.reason if result.reason else ""))
    finally:
        # Last started first: a second folder of the same repository was started
        # on the run branch, and the first one must be the last to switch back.
        for folder in reversed(list(folders.values())):
            if folder.git is None:
                continue
            try:
                folder.git.finish_run()
            except Exception as exc:
                ctx.log("warning: could not return %s to its original branch: %s" % (folder.workdir, exc))

    counts = dict(
        (status, sum(1 for result in results if result.status == status))
        for status in (STATUS_PASSED, STATUS_FAILED, STATUS_SKIPPED, STATUS_ERROR)
    )
    recorder.save_state(dict(state, status="finished", counts=counts))
    return results
