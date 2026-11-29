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
(``left_on_run_branch``). A repository that git cannot open or start has its
tasks skipped with the reason; the other folders still run.

The state file also holds, for every repository the run has on its run branch,
the branch or commit it was on before (``original_refs``). A run whose process
was killed could not leave its run branches: the next invocation with the same
run id takes those repositories back (what the cut-off task left there is saved
as a patch and discarded), also when no remaining task uses them, and returns
them when it ends.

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
from llmmanager.gitsafe import RUN_BRANCH_PREFIX

REASON_DIRTY = "work folder has uncommitted changes"
REASON_NO_GIT_FAILURE = "earlier task failed in a folder without git"
REASON_NOT_ROLLED_BACK = "work folder could not be rolled back"
REASON_COMMITS_KEPT = "an earlier failed task left commits on the run branch"
REASON_STOPPED = "stopped after a failure"

# State key: repository root -> the branch or commit it was on before this run switched it to the run branch.
# An entry is removed when the repository is back there.
ORIGINAL_REFS = "original_refs"
_STATUSES = (STATUS_PASSED, STATUS_FAILED, STATUS_SKIPPED, STATUS_ERROR)


@dataclass
class RunOptions:
    """How one `run` invocation is limited."""

    base: Optional[str] = None  # where the run branch starts; None: the current commit
    only_ids: Optional[List[str]] = None
    stop_on_failure: bool = False
    default_workdir: Path = Path(".")


@dataclass
class _Folder:
    """One repository, or one work folder outside git. ``git`` is set only when it is on the run branch."""

    root: Path  # the repository root, or the work folder itself when it is not in a repository
    git: Optional[GitWorkspaceProtocol] = None
    branch: str = ""
    blocked: str = ""  # non-empty: the reason every further task here is skipped


def _task_workdir(task: Task, default: Path) -> Path:
    path = Path(default) if task.workdir is None else Path(default) / task.workdir
    return Path(os.path.abspath(str(path)))


def _one_line(exc: BaseException) -> str:
    return " ".join(str(exc).split()) or type(exc).__name__


def _git_unusable(exc: BaseException) -> str:
    return "git could not be used: %s" % _one_line(exc)


def _roll_back(
    git: GitWorkspaceProtocol, folder: _Folder, patch: Path, ctx: RunContext, base: Optional[str] = None
) -> None:
    """Save the changes as a patch, then discard them. Never raises a git failure.

    With ``base`` (the commit a task started from) the patch also holds what the task committed.
    When the discard fails, no later task may use the repository and it stays on its run branch.
    """
    try:
        git.save_patch(patch, base=base)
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


def _roll_back_interrupted(
    git: GitWorkspaceProtocol, folder: _Folder, patch: Path, ctx: RunContext, base: Optional[str] = None
) -> None:
    """Roll back the task that was interrupted.

    A second interrupt can arrive while the patch is saved or the tree is discarded. The tree
    may then still hold the half-done work, so the repository stays on its run branch.
    """
    try:
        _roll_back(git, folder, patch, ctx, base)
    except BaseException as exc:
        folder.blocked = REASON_NOT_ROLLED_BACK
        ctx.log(
            "warning: the roll-back of %s was interrupted (%s). It stays on %s with the changes of the task "
            "in the tree; the original branch is not checked out" % (folder.root, _one_line(exc), folder.branch)
        )
        raise


def _leftover_patch(run_dir: Path) -> Path:
    """A patch file in the run folder that does not exist yet. The task that was cut off is not known."""
    number = 1
    while (run_dir / ("interrupted-%d.patch" % number)).exists():
        number += 1
    return run_dir / ("interrupted-%d.patch" % number)


def _start_repository(
    ctx: RunContext,
    git: GitWorkspaceProtocol,
    folder: _Folder,
    base: Optional[str],
    state: Dict[str, Any],
    recorder: Any,
) -> None:
    """Check a repository and put it on the run branch, the first time it is used."""
    folder.branch = RUN_BRANCH_PREFIX + ctx.run_id
    key = str(folder.root)
    current = git.current_branch()
    # On the run branch with a saved original: an earlier process of this run was killed there.
    # What is in the tree is what the cut-off task left, not changes of the user.
    killed = current == folder.branch and key in state.get(ORIGINAL_REFS, {})
    if killed:
        folder.git = git  # from here on it has to be returned
        patch = _leftover_patch(ctx.run_dir)
        _roll_back_interrupted(git, folder, patch, ctx)
        if patch.is_file():
            ctx.log(
                "warning: %s was left on %s by a run that was cut off: what the unfinished task left there "
                "is saved to %s%s" % (folder.root, folder.branch, patch, "" if folder.blocked else " and discarded")
            )
        if folder.blocked:
            return
    elif not git.is_clean():
        folder.blocked = REASON_DIRTY
        return
    # The branch of this run exists already when the run is resumed: it is not an earlier run.
    unmerged = [name for name in git.unmerged_run_branches() if name != folder.branch]
    if unmerged:
        ctx.log("warning: %s has unmerged run branches: %s" % (folder.root, ", ".join(unmerged)))
    originals = state.setdefault(ORIGINAL_REFS, {})
    if not killed:
        # Saved before the checkout: a process that is killed cannot say later where it came from.
        originals[key] = git.head_commit() if current == "HEAD" else current
        recorder.save_state(state)
    try:
        folder.branch = git.start_run_branch(ctx.run_id, base)
    except Exception:
        if git.current_branch() == folder.branch:
            folder.git = git  # it failed after the checkout: the repository still has to be returned
        else:
            del originals[key]
        raise
    folder.git = git
    if killed:
        # This workspace did not leave the original branch itself, so it is told where to return to.
        # The method is not in GitWorkspaceProtocol: a workspace without it has to know by itself.
        set_original = getattr(git, "set_original_ref", None)
        if set_original is not None:
            set_original(originals[key])


def _open_repository(
    ctx: RunContext,
    git: GitWorkspaceProtocol,
    base: Optional[str],
    repos: Dict[Path, _Folder],
    state: Dict[str, Any],
    recorder: Any,
) -> _Folder:
    """The entry of the repository ``git`` works on. It is checked and started the first time it is used."""
    root = Path(os.path.abspath(str(git.toplevel())))
    if root in repos:
        return repos[root]
    folder = repos[root] = _Folder(root)
    try:
        _start_repository(ctx, git, folder, base, state, recorder)
    except Exception as exc:
        folder.blocked = folder.blocked or _git_unusable(exc)
    return folder


def _open_folder(
    ctx: RunContext,
    workdir: Path,
    base: Optional[str],
    repos: Dict[Path, _Folder],
    state: Dict[str, Any],
    recorder: Any,
) -> _Folder:
    """The entry ``workdir`` belongs to.

    A git command that fails here blocks the folder: its tasks are skipped with the reason and
    the rest of the queue still runs.
    """
    try:
        git = ctx.git_for(workdir)
        if git is None:
            return _Folder(workdir)
        return _open_repository(ctx, git, base, repos, state, recorder)
    except Exception as exc:
        return _Folder(workdir, blocked=_git_unusable(exc))


def _recover(
    ctx: RunContext, base: Optional[str], repos: Dict[Path, _Folder], state: Dict[str, Any], recorder: Any
) -> None:
    """Take back the repositories that a killed process of this run left on the run branch.

    Also the ones no remaining task uses: they are returned when the run ends.
    """
    branch = RUN_BRANCH_PREFIX + ctx.run_id
    for root in list(state.get(ORIGINAL_REFS, {})):
        try:
            git = ctx.git_for(Path(root))
            if git is not None and git.current_branch() == branch:
                _open_repository(ctx, git, base, repos, state, recorder)
            else:
                del state[ORIGINAL_REFS][root]  # it was returned, or is no repository any more
        except Exception as exc:
            ctx.log("warning: could not check whether %s is still on %s: %s" % (root, branch, _one_line(exc)))


def _commits_kept(git: GitWorkspaceProtocol, base: str) -> bool:
    """True when the run branch holds commits made since ``base``: a task committed, against its rules."""
    try:
        return bool(base) and git.head_commit() != base
    except Exception:
        return False


def _execute(
    task: Task, ctx: RunContext, workdir: Path, folder: _Folder, get_strategy: Callable[[str], Any]
) -> TaskResult:
    task_dir = ctx.run_dir / "tasks" / task.id
    task_dir.mkdir(parents=True, exist_ok=True)
    git = folder.git
    base = ""  # the commit the task starts from
    try:
        try:
            if git is not None:
                base = git.head_commit()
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
                _roll_back(git, folder, task_dir / "failed.patch", ctx, base or None)
                if not folder.blocked and _commits_kept(git, base):
                    # The protocol has no reset to a commit: nothing may be built on the failed work.
                    folder.blocked = REASON_COMMITS_KEPT
                    note = "commits made during the task are still on %s: remove them before merging that branch"
                    result.reason = "; ".join(part for part in (result.reason, note % folder.branch) if part)
            else:
                folder.blocked = REASON_NO_GIT_FAILURE
    except BaseException:
        # Interrupted, in the strategy or in a git command: leave the run branch
        # clean, so the original branch can be checked out without the half-done
        # work and the run can be resumed.
        if git is not None:
            _roll_back_interrupted(git, folder, task_dir / "interrupted.patch", ctx, base or None)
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


def _finish(ctx: RunContext, repos: Dict[Path, _Folder], state: Dict[str, Any]) -> List[Dict[str, str]]:
    """Return every started repository to its original branch and drop its saved original from ``state``.

    Returns the ones that stay on the run branch: not rolled back, the checkout failed, or the
    repository was on the run branch before this process started it and its origin is not known.
    """
    left: List[Dict[str, str]] = []
    for folder in repos.values():
        if folder.git is None:
            continue
        entry = {"folder": str(folder.root), "branch": folder.branch}
        if folder.blocked == REASON_NOT_ROLLED_BACK:
            # The tree still holds a task's changes: a checkout would carry them to the original branch.
            left.append(entry)
            continue
        try:
            folder.git.finish_run()
            returned = folder.git.current_branch() != folder.branch
        except Exception as exc:
            left.append(entry)
            ctx.log(
                "warning: could not return %s to its original branch: %s. It stays on %s"
                % (folder.root, _one_line(exc), folder.branch)
            )
            continue
        if not returned:
            left.append(entry)
            ctx.log(
                "warning: %s is still on %s: it was on that branch when the run started there, and the "
                "branch it was on before is not known. Check out your branch by hand" % (folder.root, folder.branch)
            )
        else:
            state.get(ORIGINAL_REFS, {}).pop(entry["folder"], None)
    if not state.get(ORIGINAL_REFS):
        state.pop(ORIGINAL_REFS, None)
    return left


def _previous_state(recorder: Any) -> Dict[str, Any]:
    """What an earlier invocation of this run saved; {} for a new run or a recorder that cannot load."""
    load = getattr(recorder, "load_state", None)
    state = load() if load is not None else {}
    return state if isinstance(state, dict) else {}


def _counts(recorder: Any, results: List[TaskResult]) -> Dict[str, int]:
    """Tasks per status over the whole run: the last result line of each task id counts (decision D5)."""
    read = getattr(recorder, "read_results", None)
    if read is None:
        statuses = [result.status for result in results]
    else:
        latest: Dict[str, Any] = {}
        for row in read():
            latest[str(row.get("task_id"))] = row.get("status")
        statuses = list(latest.values())
    return dict((status, statuses.count(status)) for status in _STATUSES)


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

    # A resumed run keeps the tasks it already settled and the saved originals of its repositories.
    previous = _previous_state(recorder)
    task_ids = list(previous["tasks"]) if isinstance(previous.get("tasks"), list) else []
    task_ids += [task.id for task in tasks if task.id not in task_ids]
    state: Dict[str, Any] = {"status": "running", "run_id": ctx.run_id, "tasks": task_ids}
    if isinstance(previous.get(ORIGINAL_REFS), dict) and previous[ORIGINAL_REFS]:
        state[ORIGINAL_REFS] = dict(previous[ORIGINAL_REFS])
    recorder.save_state(state)

    results: List[TaskResult] = []
    folders: Dict[Path, _Folder] = {}  # by work folder; the work folders of one repository share an entry
    repos: Dict[Path, _Folder] = {}  # by repository root
    stopped = False
    completed = False
    try:
        _recover(ctx, options.base, repos, state, recorder)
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
                        folders[workdir] = _open_folder(ctx, workdir, options.base, repos, state, recorder)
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
        completed = True
    finally:
        left = _finish(ctx, repos, state)
        if left:
            state["left_on_run_branch"] = left
        if not completed:
            # Interrupted: the state stays "running", without the originals of the repositories that are back.
            recorder.save_state(state)

    recorder.save_state(dict(state, status="finished", counts=_counts(recorder, results)))
    return results
