"""Runs the ready queue: one task after another, with the git safety rules.

Per task: skip it when it cannot run, otherwise execute its strategy, then
commit (passed) or save a patch and roll back (failed), move the task file and
record the result. See design 5.7.

Git works on whole repositories: the work folders inside one repository share
one workspace and one run branch. Between two tasks every started repository is
clean on its run branch: a git command that fails turns the task into an error
and the repository is rolled back. A repository that cannot be rolled back is
not used again in this run and stays on its run branch. Every repository that
stays on its run branch is named in the log and in the state file
(``left_on_run_branch``).

The queue and run folders are expected to be excluded from git by the caller
(``ensure_excluded``), so moving a task file never needs a commit.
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
    """One repository, or one work folder outside git. ``git`` is set only when its run branch was started."""

    root: Path  # the repository root, or the work folder itself when it is not in a repository
    git: Optional[GitWorkspaceProtocol] = None
    branch: str = ""
    blocked: str = ""  # non-empty: the reason every further task here is skipped


def _task_workdir(task: Task, default: Path) -> Path:
    path = Path(default) if task.workdir is None else Path(default) / task.workdir
    return Path(os.path.abspath(str(path)))


def _open_folder(ctx: RunContext, workdir: Path, base: Optional[str], repos: Dict[Path, _Folder]) -> _Folder:
    """The entry ``workdir`` belongs to. A repository is checked and started the first time it is used."""
    git = ctx.git_for(workdir)
    if git is None:
        return _Folder(workdir)
    root = Path(os.path.abspath(str(git.toplevel())))
    if root in repos:
        return repos[root]
    if not git.is_clean():
        folder = _Folder(root, blocked=REASON_DIRTY)
    else:
        unmerged = git.unmerged_run_branches()
        if unmerged:
            ctx.log("warning: %s has unmerged run branches: %s" % (root, ", ".join(unmerged)))
        folder = _Folder(root, git=git, branch=git.start_run_branch(ctx.run_id, base))
    repos[root] = folder
    return folder


def _one_line(exc: BaseException) -> str:
    return " ".join(str(exc).split()) or type(exc).__name__


def _roll_back(git: GitWorkspaceProtocol, folder: _Folder, patch: Path, ctx: RunContext) -> None:
    """Save the uncommitted changes as a patch, then discard them. Never raises a git failure.

    When the discard fails, no later task may use the repository and it stays on its run branch.
    """
    try:
        git.save_patch(patch)
    except Exception as exc:
        # Still discard: the run branch must not keep work that is not committed.
        ctx.log("warning: could not save %s: %s" % (patch, _one_line(exc)))
    try:
        git.discard_changes()
    except Exception as exc:
        folder.blocked = REASON_NOT_ROLLED_BACK
        ctx.log(
            "warning: could not roll back %s: %s. Its remaining tasks are skipped and it stays on %s; "
            "the original branch is not checked out" % (folder.root, _one_line(exc), folder.branch)
        )


def _roll_back_interrupted(git: GitWorkspaceProtocol, folder: _Folder, patch: Path, ctx: RunContext) -> None:
    """Roll back the task that was interrupted.

    A second interrupt can arrive while the patch is saved or the tree is discarded. The tree
    may then still hold the half-done work, so the repository stays on its run branch.
    """
    try:
        _roll_back(git, folder, patch, ctx)
    except BaseException as exc:
        folder.blocked = REASON_NOT_ROLLED_BACK
        ctx.log(
            "warning: the roll-back of %s was interrupted (%s). It stays on %s with the changes of the task "
            "in the tree; the original branch is not checked out" % (folder.root, _one_line(exc), folder.branch)
        )
        raise


def _execute(
    task: Task, ctx: RunContext, workdir: Path, folder: _Folder, get_strategy: Callable[[str], Any]
) -> TaskResult:
    task_dir = ctx.run_dir / "tasks" / task.id
    task_dir.mkdir(parents=True, exist_ok=True)
    git = folder.git
    try:
        try:
            result = get_strategy(task.strategy)(task, ctx, workdir, task_dir)
        except Exception as exc:
            result = TaskResult(
                task_id=task.id,
                status=STATUS_ERROR,
                strategy=task.strategy,
                reason="%s: %s" % (type(exc).__name__, exc),
            )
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
    except BaseException:
        # Interrupted, in the strategy or in a git command: leave the run branch
        # clean, so the original branch can be checked out without the half-done
        # work and the run can be resumed.
        if git is not None:
            _roll_back_interrupted(git, folder, task_dir / "interrupted.patch", ctx)
        raise
    return result


def _move(queue: Any, task: Task, state: str, result: TaskResult) -> None:
    """Move the task file. A move that fails is noted in the result: the task itself is already settled."""
    try:
        queue.move(task, state)
    except Exception as exc:
        note = "could not move the task file to %s: %s" % (state, _one_line(exc))
        result.extra["queue_move_error"] = note
        result.reason = "; ".join(part for part in (result.reason, note) if part)


def _finish(ctx: RunContext, repos: Dict[Path, _Folder]) -> List[Dict[str, str]]:
    """Return every started repository to its original branch.

    Returns the ones that stay on the run branch: not rolled back, or the checkout failed.
    """
    left: List[Dict[str, str]] = []
    for folder in repos.values():
        if folder.git is None:
            continue
        if folder.blocked == REASON_NOT_ROLLED_BACK:
            # The tree still holds a task's changes: a checkout would carry them to the original branch.
            left.append({"folder": str(folder.root), "branch": folder.branch})
            continue
        try:
            folder.git.finish_run()
        except Exception as exc:
            left.append({"folder": str(folder.root), "branch": folder.branch})
            ctx.log(
                "warning: could not return %s to its original branch: %s. It stays on %s"
                % (folder.root, _one_line(exc), folder.branch)
            )
    return left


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
    folders: Dict[Path, _Folder] = {}  # by work folder; the work folders of one repository share an entry
    repos: Dict[Path, _Folder] = {}  # by repository root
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
                        folders[workdir] = _open_folder(ctx, workdir, options.base, repos)
                    reason = folders[workdir].blocked

            if reason:
                result = TaskResult(task_id=task.id, status=STATUS_SKIPPED, strategy=task.strategy, reason=reason)
            else:
                result = _execute(task, ctx, workdir, folders[workdir], get_strategy)
                if result.status == STATUS_PASSED:
                    satisfied.add(task.id)
                    _move(queue, task, "done", result)
                elif result.status in (STATUS_FAILED, STATUS_ERROR):
                    _move(queue, task, "failed", result)
                    stopped = options.stop_on_failure

            result.workdir = str(workdir)
            results.append(result)
            recorder.append_result(result)
            ctx.log("%s: %s%s" % (task.id, result.status, " (%s)" % result.reason if result.reason else ""))
    finally:
        left = _finish(ctx, repos)
        if left:
            state["left_on_run_branch"] = left
            recorder.save_state(state)

    counts = dict(
        (status, sum(1 for result in results if result.status == status))
        for status in (STATUS_PASSED, STATUS_FAILED, STATUS_SKIPPED, STATUS_ERROR)
    )
    recorder.save_state(dict(state, status="finished", counts=counts))
    return results
