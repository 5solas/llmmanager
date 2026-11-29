"""Tests for llmmanager.runner with fakes for the queue, recorder, git and strategies."""

from __future__ import annotations

import copy
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

from llmmanager.contracts import (
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_SKIPPED,
    RunContext,
    Task,
    TaskResult,
)
from llmmanager.errors import GitError
from llmmanager.runner import RunOptions, run_queue
from tests.support import make_site

RUN_ID = "20261130-010203"
BRANCH = "llmmanager/" + RUN_ID


class FakeQueue:
    def __init__(self, tasks: List[Task], done: Optional[List[str]] = None, errors: Optional[list] = None):
        self.tasks = tasks
        self.done = set(done or [])
        self.errors = list(errors or [])
        self.moves: List[tuple] = []
        self.move_errors: Dict[str, Exception] = {}  # task id -> what move() raises for it

    def ready_in_order(self) -> List[Task]:
        return list(self.tasks)

    def done_ids(self):
        self.errors = []  # like the real queue: every listing resets the error list
        return set(self.done)

    def unmet_dependencies(self, task: Task, satisfied) -> List[str]:
        return [dep for dep in task.depends if dep not in satisfied]

    def move(self, task: Task, state: str) -> None:
        if task.id in self.move_errors:
            raise self.move_errors[task.id]
        self.moves.append((task.id, state))


class FakeRecorder:
    def __init__(self, events: List[tuple]):
        self.events = events
        self.results: List[TaskResult] = []
        self.states: List[dict] = []

    def append_result(self, result: TaskResult) -> None:
        self.results.append(result)
        self.events.append(("record", result.task_id, result.status))

    def save_state(self, state: dict) -> None:
        self.states.append(copy.deepcopy(state))
        self.events.append(("state", state.get("status")))


class FakeGit:
    def __init__(
        self,
        name: str,
        events: List[tuple],
        top: Path,
        clean: bool = True,
        unmerged: Optional[List[str]] = None,
    ):
        self.name = name
        self.events = events
        self.top = top
        self.clean = clean
        self.unmerged = list(unmerged or [])
        self.calls: List[tuple] = []
        self.finish_error: Optional[Exception] = None
        # method name -> one entry per call, in order: an exception to raise, or None to succeed
        self.errors: Dict[str, List[Optional[BaseException]]] = {}

    def _call(self, *call: Any) -> None:
        self.calls.append(call)
        self.events.append(("git", self.name) + call)
        planned = self.errors.get(call[0])
        error = planned.pop(0) if planned else None
        if error is not None:
            raise error

    def names(self) -> List[str]:
        return [call[0] for call in self.calls]

    def toplevel(self) -> Path:
        return self.top  # a plain lookup: not recorded in ``calls``

    def is_clean(self) -> bool:
        self._call("is_clean")
        return self.clean

    def unmerged_run_branches(self) -> List[str]:
        self._call("unmerged_run_branches")
        return list(self.unmerged)

    def start_run_branch(self, run_id: str, base: Optional[str] = None) -> str:
        self._call("start_run_branch", run_id, base)
        return "llmmanager/" + run_id

    def commit_all(self, message: str) -> str:
        self._call("commit_all", message)
        return "c0ffee"

    def save_patch(self, dest: Path, base: Optional[str] = None) -> bool:
        self._call("save_patch", dest)
        return True

    def discard_changes(self) -> None:
        self._call("discard_changes")

    def finish_run(self) -> None:
        self._call("finish_run")
        if self.finish_error is not None:
            raise self.finish_error


class RunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.run_dir = self.root / "runs" / RUN_ID
        self.events: List[tuple] = []
        self.logs: List[str] = []
        self.gits: Dict[Path, FakeGit] = {}
        self.git_for_calls: List[Path] = []
        self.outcomes: Dict[str, Any] = {}  # task id -> status, exception or callable
        self.executed: List[tuple] = []
        self.recorder = FakeRecorder(self.events)
        self.ctx = RunContext(
            site=make_site(),
            engine=None,
            run_id=RUN_ID,
            run_dir=self.run_dir,
            checker=None,
            reviewer=None,
            git_for=self._git_for,
            log=self.logs.append,
        )

    # ---- helpers ----------------------------------------------------------

    def _git_for(self, workdir: Path) -> Optional[FakeGit]:
        self.git_for_calls.append(workdir)
        return self.gits.get(workdir)

    def add_git(self, workdir: Path, top: Optional[Path] = None, **kwargs: Any) -> FakeGit:
        """A workspace for ``workdir``; ``top`` is the repository root when it is not ``workdir`` itself."""
        git = FakeGit(workdir.name, self.events, top or workdir, **kwargs)
        self.gits[workdir] = git
        return git

    def get_strategy(self, name: str):
        def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
            self.executed.append((task.id, name, workdir, task_dir))
            self.events.append(("execute", task.id))
            self.assertIs(ctx, self.ctx)
            self.assertTrue(task_dir.is_dir(), "the task folder must exist before the strategy runs")
            outcome = self.outcomes.get(task.id, STATUS_PASSED)
            if isinstance(outcome, BaseException):
                raise outcome
            reason = "" if outcome == STATUS_PASSED else "checks failed"
            return TaskResult(task_id=task.id, status=outcome, strategy=name, reason=reason)

        return execute

    def run_queue(self, queue: FakeQueue, **options: Any) -> List[TaskResult]:
        options.setdefault("default_workdir", self.work)
        return run_queue(self.ctx, queue, self.recorder, RunOptions(**options), get_strategy=self.get_strategy)

    def executed_ids(self) -> List[str]:
        return [entry[0] for entry in self.executed]

    def statuses(self, results: List[TaskResult]) -> List[tuple]:
        return [(result.task_id, result.status) for result in results]


def task(task_id: str, **fields: Any) -> Task:
    fields.setdefault("title", "Title of %s" % task_id)
    fields.setdefault("goal", "Do %s." % task_id)
    return Task(id=task_id, **fields)


class OrderAndResultsTests(RunnerTestCase):
    def test_options_defaults(self) -> None:
        options = RunOptions()
        self.assertIsNone(options.base)
        self.assertIsNone(options.only_ids)
        self.assertFalse(options.stop_on_failure)
        self.assertEqual(options.default_workdir, Path("."))

    def test_runs_tasks_in_queue_order_and_returns_results(self) -> None:
        self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b", strategy="refine"), task("c")])
        self.outcomes["b"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(self.executed_ids(), ["a", "b", "c"])
        self.assertEqual(
            self.statuses(results), [("a", STATUS_PASSED), ("b", STATUS_FAILED), ("c", STATUS_PASSED)]
        )
        self.assertEqual(self.recorder.results, results)
        self.assertEqual(queue.moves, [("a", "done"), ("b", "failed"), ("c", "done")])

    def test_strategy_gets_the_named_strategy_work_folder_and_task_folder(self) -> None:
        queue = FakeQueue([task("a", strategy="vote")])

        self.run_queue(queue)

        self.assertEqual(self.executed, [("a", "vote", self.work, self.run_dir / "tasks" / "a")])

    def test_error_status_moves_the_file_to_failed(self) -> None:
        queue = FakeQueue([task("a")])
        self.outcomes["a"] = STATUS_ERROR

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR)])
        self.assertEqual(queue.moves, [("a", "failed")])

    def test_each_result_is_recorded_before_the_next_task_starts(self) -> None:
        queue = FakeQueue([task("a"), task("b")])

        self.run_queue(queue)

        order = [event for event in self.events if event[0] in ("execute", "record")]
        self.assertEqual(
            order,
            [("execute", "a"), ("record", "a", STATUS_PASSED), ("execute", "b"), ("record", "b", STATUS_PASSED)],
        )

    def test_invalid_task_files_are_logged_and_do_not_stop_the_run(self) -> None:
        bad = self.root / "queue" / "ready" / "bad.md"
        queue = FakeQueue([task("a")], errors=[(bad, "missing section: Goal")])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED)])
        logged = "\n".join(self.logs)
        self.assertIn("bad.md", logged)
        self.assertIn("missing section: Goal", logged)

    def test_strategy_exception_becomes_an_error_result_and_the_run_continues(self) -> None:
        queue = FakeQueue([task("a"), task("b", workdir=self.root / "other")])
        self.outcomes["a"] = RuntimeError("boom")

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_PASSED)])
        self.assertIn("boom", results[0].reason)
        self.assertEqual(queue.moves, [("a", "failed"), ("b", "done")])

    def test_default_get_strategy_is_imported_lazily_from_strategies(self) -> None:
        fake = types.ModuleType("llmmanager.strategies")
        fake.get_strategy = self.get_strategy  # type: ignore[attr-defined]
        queue = FakeQueue([task("a")])

        with mock.patch.dict(sys.modules, {"llmmanager.strategies": fake}):
            results = run_queue(self.ctx, queue, self.recorder, RunOptions(default_workdir=self.work))

        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED)])
        self.assertEqual(self.executed_ids(), ["a"])


class DependencyTests(RunnerTestCase):
    def test_unmet_dependency_is_skipped_and_stays_in_ready(self) -> None:
        queue = FakeQueue([task("a", depends=["x", "y", "d"])], done=["d"])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_SKIPPED)])
        self.assertEqual(results[0].reason, "waiting for: x, y")
        self.assertEqual(self.executed, [])
        self.assertEqual(queue.moves, [])
        self.assertEqual(self.recorder.results, results)
        self.assertEqual(self.git_for_calls, [], "a task that does not run must not open its work folder")

    def test_dependency_done_before_the_run_is_satisfied(self) -> None:
        queue = FakeQueue([task("a", depends=["d"])], done=["d"])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED)])

    def test_dependency_passed_earlier_in_the_same_run_is_satisfied(self) -> None:
        queue = FakeQueue([task("a"), task("b", depends=["a"]), task("c", depends=["b"])])

        results = self.run_queue(queue)

        self.assertEqual(self.executed_ids(), ["a", "b", "c"])
        self.assertEqual([result.status for result in results], [STATUS_PASSED] * 3)

    def test_dependency_that_failed_in_this_run_skips_the_dependent_tasks(self) -> None:
        other = self.root / "other"
        queue = FakeQueue(
            [task("a"), task("b", depends=["a"], workdir=other), task("c", depends=["b"], workdir=other)]
        )
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(
            self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_SKIPPED), ("c", STATUS_SKIPPED)]
        )
        self.assertEqual(results[1].reason, "waiting for: a")
        self.assertEqual(results[2].reason, "waiting for: b")
        self.assertEqual(queue.moves, [("a", "failed")])


class WorkFolderTests(RunnerTestCase):
    def test_relative_workdir_resolves_against_the_default_and_absolute_is_kept(self) -> None:
        elsewhere = self.root / "elsewhere"
        queue = FakeQueue([task("a", workdir=Path("sub/dir")), task("b", workdir=elsewhere), task("c")])

        self.run_queue(queue)

        self.assertEqual(
            [entry[2] for entry in self.executed], [self.work / "sub" / "dir", elsewhere, self.work]
        )
        self.assertEqual(self.git_for_calls, [self.work / "sub" / "dir", elsewhere, self.work])


    def test_every_result_carries_its_work_folder_as_an_absolute_path_string(self) -> None:
        elsewhere = self.root / "elsewhere"
        self.add_git(elsewhere, clean=False)
        queue = FakeQueue(
            [
                task("a", workdir=Path("sub/dir")),
                task("b"),
                task("c", workdir=elsewhere),
                task("d", depends=["x"]),
            ]
        )
        self.outcomes["b"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(
            self.statuses(results),
            [("a", STATUS_PASSED), ("b", STATUS_FAILED), ("c", STATUS_SKIPPED), ("d", STATUS_SKIPPED)],
        )
        self.assertEqual(
            [result.workdir for result in results],
            [str(self.work / "sub" / "dir"), str(self.work), str(elsewhere), str(self.work)],
        )
        self.assertEqual(self.recorder.results[0].workdir, str(self.work / "sub" / "dir"))

    def test_work_folder_of_the_result_is_absolute_for_a_relative_default(self) -> None:
        results = self.run_queue(FakeQueue([task("a")]), default_workdir=Path("."))

        self.assertEqual(results[0].workdir, str(Path.cwd()))


class GitTests(RunnerTestCase):
    def test_dirty_folder_is_skipped_and_left_untouched(self) -> None:
        git = self.add_git(self.work, clean=False, unmerged=["llmmanager/old"])
        queue = FakeQueue([task("a"), task("b")])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_SKIPPED), ("b", STATUS_SKIPPED)])
        for result in results:
            self.assertEqual(result.reason, "work folder has uncommitted changes")
        self.assertEqual(git.names(), ["is_clean"], "a dirty folder gets no branch, commit, discard or checkout")
        self.assertEqual(self.executed, [])
        self.assertEqual(queue.moves, [])
        self.assertEqual(self.recorder.results, results)

    def test_dirty_folder_does_not_block_other_folders(self) -> None:
        other = self.root / "other"
        dirty = self.add_git(self.work, clean=False)
        clean = self.add_git(other)
        queue = FakeQueue([task("a"), task("b", workdir=other)])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_SKIPPED), ("b", STATUS_PASSED)])
        self.assertEqual(dirty.names(), ["is_clean"])
        self.assertIn("commit_all", clean.names())

    def test_pass_commits_and_sets_branch_and_commit(self) -> None:
        git = self.add_git(self.work)
        queue = FakeQueue([task("a", title="Add retries")])

        results = self.run_queue(queue, base="develop")

        self.assertEqual(results[0].status, STATUS_PASSED)
        self.assertEqual(results[0].branch, BRANCH)
        self.assertEqual(results[0].commit, "c0ffee")
        self.assertEqual(
            git.calls,
            [
                ("is_clean",),
                ("unmerged_run_branches",),
                ("start_run_branch", RUN_ID, "develop"),
                ("commit_all", "llmmanager: a Add retries"),
                ("finish_run",),
            ],
        )
        self.assertEqual(self.recorder.results[0].commit, "c0ffee", "the recorded result carries the commit")
        self.assertEqual(queue.moves, [("a", "done")])

    def test_base_defaults_to_none(self) -> None:
        git = self.add_git(self.work)

        self.run_queue(FakeQueue([task("a")]))

        self.assertIn(("start_run_branch", RUN_ID, None), git.calls)

    def test_failure_saves_a_patch_then_discards(self) -> None:
        git = self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b"), task("c")])
        self.outcomes["a"] = STATUS_FAILED
        self.outcomes["b"] = STATUS_ERROR

        results = self.run_queue(queue)

        self.assertEqual(
            self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_ERROR), ("c", STATUS_PASSED)]
        )
        self.assertEqual(
            git.calls[3:],
            [
                ("save_patch", self.run_dir / "tasks" / "a" / "failed.patch"),
                ("discard_changes",),
                ("save_patch", self.run_dir / "tasks" / "b" / "failed.patch"),
                ("discard_changes",),
                ("commit_all", "llmmanager: c Title of c"),
                ("finish_run",),
            ],
        )
        self.assertEqual((results[0].branch, results[0].commit), ("", ""))
        self.assertEqual(queue.moves, [("a", "failed"), ("b", "failed"), ("c", "done")])

    def test_strategy_exception_with_git_rolls_the_folder_back(self) -> None:
        git = self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = RuntimeError("boom")

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_PASSED)])
        self.assertEqual(
            git.calls[3:],
            [
                ("save_patch", self.run_dir / "tasks" / "a" / "failed.patch"),
                ("discard_changes",),
                ("commit_all", "llmmanager: b Title of b"),
                ("finish_run",),
            ],
        )

    def test_two_tasks_in_one_repository_start_the_run_branch_once(self) -> None:
        git = self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b", workdir=Path("."))])

        results = self.run_queue(queue)

        self.assertEqual(self.git_for_calls, [self.work])
        self.assertEqual(git.names().count("is_clean"), 1)
        self.assertEqual(git.names().count("start_run_branch"), 1)
        self.assertEqual(
            [call[1] for call in git.calls if call[0] == "commit_all"],
            ["llmmanager: a Title of a", "llmmanager: b Title of b"],
        )
        self.assertEqual(git.names().count("finish_run"), 1)
        self.assertEqual([result.branch for result in results], [BRANCH, BRANCH])

    def test_unmerged_run_branches_are_logged_as_a_warning(self) -> None:
        self.add_git(self.work, unmerged=["llmmanager/20261129-000000"])

        self.run_queue(FakeQueue([task("a")]))

        warnings = [line for line in self.logs if "llmmanager/20261129-000000" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn("warning", warnings[0].lower())

    def test_no_unmerged_branches_logs_no_warning(self) -> None:
        self.add_git(self.work)

        self.run_queue(FakeQueue([task("a")]))

        self.assertFalse([line for line in self.logs if "warning" in line.lower()])

    def test_finish_run_is_called_once_per_repository_after_the_last_task(self) -> None:
        other = self.root / "other"
        self.add_git(self.work)
        self.add_git(other)
        queue = FakeQueue([task("a"), task("b", workdir=other), task("c")])

        self.run_queue(queue)

        tail = [event for event in self.events if event[0] in ("git", "execute")][-2:]
        self.assertEqual(sorted(tail), [("git", "other", "finish_run"), ("git", "work", "finish_run")])
        finishes = [event for event in self.events if event[0] == "git" and event[2] == "finish_run"]
        self.assertEqual(len(finishes), 2)

    def test_finish_run_is_called_when_a_strategy_raises_keyboard_interrupt(self) -> None:
        other = self.root / "other"
        first = self.add_git(self.work)
        second = self.add_git(other)
        queue = FakeQueue([task("a"), task("b", workdir=other), task("c")])
        self.outcomes["b"] = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(queue)

        self.assertEqual(first.names()[-1], "finish_run")
        self.assertEqual(second.names()[-1], "finish_run")
        self.assertEqual(self.executed_ids(), ["a", "b"])
        self.assertEqual(queue.moves, [("a", "done")])
        self.assertEqual([state["status"] for state in self.recorder.states], ["running"])

    def test_interrupted_task_is_rolled_back_before_leaving_the_run_branch(self) -> None:
        git = self.add_git(self.work)
        queue = FakeQueue([task("a")])
        self.outcomes["a"] = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(queue)

        self.assertEqual(
            git.calls[3:],
            [
                ("save_patch", self.run_dir / "tasks" / "a" / "interrupted.patch"),
                ("discard_changes",),
                ("finish_run",),
            ],
        )

    def test_finish_run_is_called_when_opening_a_later_folder_raises(self) -> None:
        other = self.root / "other"
        first = self.add_git(self.work)
        second = self.add_git(other)
        second.errors["start_run_branch"] = [GitError("no such base")]
        queue = FakeQueue([task("a"), task("b", workdir=other)])

        with self.assertRaises(GitError):
            self.run_queue(queue)

        self.assertEqual(first.names()[-1], "finish_run")
        self.assertNotIn("finish_run", second.names(), "a folder that was never started is not switched back")

    def test_one_failing_finish_run_does_not_prevent_the_others(self) -> None:
        other = self.root / "other"
        first = self.add_git(self.work)
        second = self.add_git(other)
        second.finish_error = GitError("checkout failed")
        queue = FakeQueue([task("a"), task("b", workdir=other)])

        results = self.run_queue(queue)

        self.assertEqual(len(results), 2)
        self.assertEqual(first.names()[-1], "finish_run")
        self.assertTrue([line for line in self.logs if "checkout failed" in line])


class RepositoryTests(RunnerTestCase):
    """Work folders inside one repository share its workspace, run branch and state."""

    def setUp(self) -> None:
        super().setUp()
        self.pkg_a = self.work / "pkg-a"
        self.pkg_b = self.work / "pkg-b"

    def test_two_work_folders_of_one_repository_share_one_workspace_and_run_branch(self) -> None:
        first = self.add_git(self.pkg_a, top=self.work)
        second = self.add_git(self.pkg_b, top=self.work)
        queue = FakeQueue([task("a", workdir=self.pkg_a), task("b", workdir=self.pkg_b)])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED), ("b", STATUS_PASSED)])
        self.assertEqual(
            first.calls,
            [
                ("is_clean",),
                ("unmerged_run_branches",),
                ("start_run_branch", RUN_ID, None),
                ("commit_all", "llmmanager: a Title of a"),
                ("commit_all", "llmmanager: b Title of b"),
                ("finish_run",),
            ],
        )
        self.assertEqual(second.calls, [], "the repository already has its workspace")
        self.assertEqual([result.branch for result in results], [BRANCH, BRANCH])
        self.assertEqual([entry[2] for entry in self.executed], [self.pkg_a, self.pkg_b])

    def test_work_folder_below_the_root_uses_the_workspace_of_the_root(self) -> None:
        root_git = self.add_git(self.work)
        sub_git = self.add_git(self.pkg_a, top=self.work)
        queue = FakeQueue([task("a"), task("b", workdir=self.pkg_a), task("c")])
        self.outcomes["b"] = STATUS_FAILED

        self.run_queue(queue)

        self.assertEqual(sub_git.calls, [])
        self.assertEqual(
            root_git.names()[3:], ["commit_all", "save_patch", "discard_changes", "commit_all", "finish_run"]
        )

    def test_dirty_repository_skips_the_tasks_of_all_its_work_folders(self) -> None:
        first = self.add_git(self.pkg_a, top=self.work, clean=False)
        second = self.add_git(self.pkg_b, top=self.work, clean=False)
        queue = FakeQueue([task("a", workdir=self.pkg_a), task("b", workdir=self.pkg_b)])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_SKIPPED), ("b", STATUS_SKIPPED)])
        self.assertEqual(results[1].reason, "work folder has uncommitted changes")
        self.assertEqual(first.names(), ["is_clean"])
        self.assertEqual(second.calls, [])

    def test_roll_back_failure_stops_every_work_folder_of_that_repository(self) -> None:
        git = self.add_git(self.pkg_a, top=self.work)
        self.add_git(self.pkg_b, top=self.work)
        git.errors["discard_changes"] = [GitError("cannot remove locked.txt")]
        queue = FakeQueue([task("a", workdir=self.pkg_a), task("b", workdir=self.pkg_b)])
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_SKIPPED)])
        self.assertEqual(results[1].reason, "work folder could not be rolled back")
        self.assertEqual(
            self.recorder.states[-1]["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}]
        )

    def test_failure_with_git_does_not_stop_the_other_work_folders_of_the_repository(self) -> None:
        self.add_git(self.pkg_a, top=self.work)
        self.add_git(self.pkg_b, top=self.work)
        queue = FakeQueue([task("a", workdir=self.pkg_a), task("b", workdir=self.pkg_b)])
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_PASSED)])


class GitFailureTests(RunnerTestCase):
    """A git command that fails after the strategy settled must not leave work behind or stop the run."""

    def test_commit_failure_becomes_an_error_result_and_the_run_continues(self) -> None:
        git = self.add_git(self.work)
        git.errors["commit_all"] = [GitError("git commit failed (exit 1): lint\nhook said no")]
        queue = FakeQueue([task("a"), task("b")])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_PASSED)])
        self.assertEqual(
            results[0].reason, "could not commit the changes: git commit failed (exit 1): lint hook said no"
        )
        self.assertEqual((results[0].branch, results[0].commit), ("", ""))
        self.assertEqual(
            git.calls[3:],
            [
                ("commit_all", "llmmanager: a Title of a"),
                ("save_patch", self.run_dir / "tasks" / "a" / "failed.patch"),
                ("discard_changes",),
                ("commit_all", "llmmanager: b Title of b"),
                ("finish_run",),
            ],
        )
        self.assertEqual(queue.moves, [("a", "failed"), ("b", "done")])
        self.assertEqual(self.recorder.results, results)
        self.assertEqual([state["status"] for state in self.recorder.states], ["running", "finished"])
        self.assertEqual(
            self.recorder.states[-1]["counts"], {"passed": 1, "failed": 0, "skipped": 0, "error": 1}
        )

    def test_commit_failure_does_not_satisfy_dependencies(self) -> None:
        git = self.add_git(self.work)
        git.errors["commit_all"] = [GitError("hook said no")]
        queue = FakeQueue([task("a"), task("b", depends=["a"]), task("c")])

        results = self.run_queue(queue)

        self.assertEqual(
            self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_SKIPPED), ("c", STATUS_PASSED)]
        )
        self.assertEqual(results[1].reason, "waiting for: a")

    def test_commit_failure_counts_for_stop_on_failure(self) -> None:
        git = self.add_git(self.work)
        git.errors["commit_all"] = [GitError("hook said no")]
        queue = FakeQueue([task("a"), task("b")])

        results = self.run_queue(queue, stop_on_failure=True)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_SKIPPED)])
        self.assertEqual(results[1].reason, "stopped after a failure")

    def test_discard_failure_stops_that_repository_and_leaves_it_on_the_run_branch(self) -> None:
        other = self.root / "other"
        git = self.add_git(self.work)
        other_git = self.add_git(other)
        git.errors["discard_changes"] = [GitError("cannot remove locked.txt")]
        queue = FakeQueue([task("a"), task("b"), task("c", workdir=other)])
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(
            self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_SKIPPED), ("c", STATUS_PASSED)]
        )
        self.assertEqual(results[1].reason, "work folder could not be rolled back")
        self.assertEqual(
            git.names()[3:],
            ["save_patch", "discard_changes"],
            "the failed work is still in the tree: no commit, and no checkout of the original branch",
        )
        self.assertEqual(other_git.names()[-1], "finish_run", "a repository that is clean still switches back")
        self.assertEqual(self.executed_ids(), ["a", "c"])
        self.assertEqual(queue.moves, [("a", "failed"), ("c", "done")])
        warnings = [line for line in self.logs if "cannot remove locked.txt" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn("warning", warnings[0])
        self.assertIn(str(self.work), warnings[0])
        self.assertIn("stays on %s" % BRANCH, warnings[0])
        final = self.recorder.states[-1]
        self.assertEqual(final["status"], "finished")
        self.assertEqual(final["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

    def test_state_has_no_left_on_run_branch_entry_when_every_roll_back_worked(self) -> None:
        self.add_git(self.work)
        self.outcomes["a"] = STATUS_FAILED

        self.run_queue(FakeQueue([task("a")]))

        self.assertEqual([state["status"] for state in self.recorder.states], ["running", "finished"])
        self.assertNotIn("left_on_run_branch", self.recorder.states[-1])

    def test_discard_failure_after_a_failed_commit_keeps_the_error_and_stops_the_folder(self) -> None:
        git = self.add_git(self.work)
        git.errors["commit_all"] = [GitError("hook said no")]
        git.errors["discard_changes"] = [GitError("cannot remove locked.txt")]
        queue = FakeQueue([task("a"), task("b")])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_SKIPPED)])
        self.assertIn("hook said no", results[0].reason)
        self.assertEqual(git.names()[3:], ["commit_all", "save_patch", "discard_changes"])

    def test_patch_failure_is_logged_and_the_folder_is_still_rolled_back(self) -> None:
        git = self.add_git(self.work)
        git.errors["save_patch"] = [GitError("disk full")]
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_PASSED)])
        self.assertEqual(git.names()[3:5], ["save_patch", "discard_changes"])
        warnings = [line for line in self.logs if "disk full" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn("warning", warnings[0])
        self.assertIn("failed.patch", warnings[0])

    def test_interrupt_is_not_replaced_by_a_failing_roll_back(self) -> None:
        git = self.add_git(self.work)
        git.errors["discard_changes"] = [GitError("cannot remove locked.txt")]
        self.outcomes["a"] = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(FakeQueue([task("a")]))

        self.assertEqual(
            git.calls[3:],
            [("save_patch", self.run_dir / "tasks" / "a" / "interrupted.patch"), ("discard_changes",)],
            "the half-done work is still in the tree: the original branch must not be checked out",
        )
        self.assertTrue([line for line in self.logs if "cannot remove locked.txt" in line])
        last = self.recorder.states[-1]
        self.assertEqual(last["status"], "running", "an interrupted run is not finished")
        self.assertEqual(last["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

    def test_interrupt_during_the_commit_is_rolled_back_before_leaving_the_run_branch(self) -> None:
        git = self.add_git(self.work)
        git.errors["commit_all"] = [KeyboardInterrupt()]

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(FakeQueue([task("a")]))

        self.assertEqual(
            git.calls[3:],
            [
                ("commit_all", "llmmanager: a Title of a"),
                ("save_patch", self.run_dir / "tasks" / "a" / "interrupted.patch"),
                ("discard_changes",),
                ("finish_run",),
            ],
        )

    def test_interrupt_while_saving_the_failed_patch_is_rolled_back_as_an_interrupt(self) -> None:
        git = self.add_git(self.work)
        git.errors["save_patch"] = [KeyboardInterrupt()]
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = STATUS_FAILED

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(queue)

        self.assertEqual(
            git.calls[3:],
            [
                ("save_patch", self.run_dir / "tasks" / "a" / "failed.patch"),
                ("save_patch", self.run_dir / "tasks" / "a" / "interrupted.patch"),
                ("discard_changes",),
                ("finish_run",),
            ],
        )
        self.assertEqual(self.executed_ids(), ["a"])
        self.assertEqual(queue.moves, [], "the interrupted task stays in ready, so the run can be resumed")
        self.assertEqual(self.recorder.results, [])
        self.assertEqual([state["status"] for state in self.recorder.states], ["running"])
        self.assertNotIn("left_on_run_branch", self.recorder.states[-1])
        self.assertFalse([line for line in self.logs if "warning" in line])

    def test_interrupt_during_the_discard_of_a_failed_task_is_rolled_back_as_an_interrupt(self) -> None:
        git = self.add_git(self.work)
        git.errors["discard_changes"] = [KeyboardInterrupt()]
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = RuntimeError("boom")

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(queue)

        self.assertEqual(
            git.calls[3:],
            [
                ("save_patch", self.run_dir / "tasks" / "a" / "failed.patch"),
                ("discard_changes",),
                ("save_patch", self.run_dir / "tasks" / "a" / "interrupted.patch"),
                ("discard_changes",),
                ("finish_run",),
            ],
        )
        self.assertEqual(queue.moves, [])
        self.assertEqual([state["status"] for state in self.recorder.states], ["running"])
        self.assertNotIn("left_on_run_branch", self.recorder.states[-1])
        self.assertFalse([line for line in self.logs if "warning" in line])

    def test_second_interrupt_during_the_discard_stays_on_the_run_branch(self) -> None:
        other = self.root / "other"
        other_git = self.add_git(other)
        git = self.add_git(self.work)
        git.errors["discard_changes"] = [KeyboardInterrupt()]
        queue = FakeQueue([task("a", workdir=other), task("b"), task("c")])
        self.outcomes["b"] = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(queue)

        self.assertEqual(
            git.calls[3:],
            [("save_patch", self.run_dir / "tasks" / "b" / "interrupted.patch"), ("discard_changes",)],
            "the discard did not complete: the original branch must not be checked out",
        )
        self.assertEqual(other_git.names()[-1], "finish_run", "a repository that is clean still switches back")
        warnings = [line for line in self.logs if "warning" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn(str(self.work), warnings[0])
        self.assertIn("interrupted", warnings[0])
        self.assertIn("stays on %s" % BRANCH, warnings[0])
        last = self.recorder.states[-1]
        self.assertEqual(last["status"], "running", "an interrupted run is not finished")
        self.assertEqual(last["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

    def test_second_interrupt_while_saving_the_interrupted_patch_stays_on_the_run_branch(self) -> None:
        git = self.add_git(self.work)
        git.errors["save_patch"] = [KeyboardInterrupt()]
        self.outcomes["a"] = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(FakeQueue([task("a")]))

        self.assertEqual(
            git.calls[3:],
            [("save_patch", self.run_dir / "tasks" / "a" / "interrupted.patch")],
            "the half-done work is neither saved nor discarded: it stays in the tree, on the run branch",
        )
        warnings = [line for line in self.logs if "warning" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn("stays on %s" % BRANCH, warnings[0])
        last = self.recorder.states[-1]
        self.assertEqual(last["status"], "running")
        self.assertEqual(last["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

    def test_second_interrupt_after_an_interrupted_failed_roll_back_stays_on_the_run_branch(self) -> None:
        git = self.add_git(self.work)
        git.errors["discard_changes"] = [KeyboardInterrupt(), KeyboardInterrupt()]
        self.outcomes["a"] = STATUS_FAILED

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(FakeQueue([task("a")]))

        self.assertEqual(
            git.names()[3:], ["save_patch", "discard_changes", "save_patch", "discard_changes"]
        )
        self.assertEqual(
            self.recorder.states[-1]["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}]
        )

    def test_failing_finish_run_is_in_the_log_and_the_state_file(self) -> None:
        other = self.root / "other"
        git = self.add_git(self.work)
        other_git = self.add_git(other)
        git.finish_error = GitError("git checkout failed (exit 1):\nerror: pathspec 'feature' did not match")
        queue = FakeQueue([task("a"), task("b", workdir=other)])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED), ("b", STATUS_PASSED)])
        self.assertEqual(git.names()[-1], "finish_run")
        self.assertEqual(other_git.names()[-1], "finish_run")
        warnings = [line for line in self.logs if "warning" in line]
        self.assertEqual(len(warnings), 1)
        self.assertNotIn("\n", warnings[0])
        self.assertIn(str(self.work), warnings[0])
        self.assertIn("git checkout failed (exit 1): error: pathspec 'feature' did not match", warnings[0])
        self.assertIn("stays on %s" % BRANCH, warnings[0])
        final = self.recorder.states[-1]
        self.assertEqual(final["status"], "finished")
        self.assertEqual(final["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

    def test_failing_finish_run_after_an_interrupt_is_in_the_state_file(self) -> None:
        git = self.add_git(self.work)
        git.finish_error = GitError("checkout failed")
        self.outcomes["a"] = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(FakeQueue([task("a")]))

        self.assertEqual(git.names()[3:], ["save_patch", "discard_changes", "finish_run"])
        last = self.recorder.states[-1]
        self.assertEqual(last["status"], "running")
        self.assertEqual(last["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])


class QueueMoveFailureTests(RunnerTestCase):
    """The task is settled (and committed) before its file moves: a failing move must not lose that."""

    def test_failing_move_keeps_the_result_and_the_run_goes_on(self) -> None:
        git = self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b", depends=["a"])])
        queue.move_errors["a"] = RuntimeError("cannot move task file a.md to done:\nNo such file or directory")

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED), ("b", STATUS_PASSED)])
        self.assertEqual(self.recorder.results, results)
        self.assertEqual(results[0].commit, "c0ffee")
        note = "could not move the task file to done: cannot move task file a.md to done: No such file or directory"
        self.assertEqual(results[0].extra, {"queue_move_error": note})
        self.assertEqual(results[0].reason, note)
        self.assertEqual(queue.moves, [("b", "done")])
        self.assertEqual(git.names()[-1], "finish_run")
        self.assertEqual([state["status"] for state in self.recorder.states], ["running", "finished"])
        self.assertEqual(self.recorder.states[-1]["counts"], {"passed": 2, "failed": 0, "skipped": 0, "error": 0})
        self.assertEqual(len([line for line in self.logs if "No such file or directory" in line]), 1)

    def test_failing_move_of_a_failed_task_keeps_the_failure_reason(self) -> None:
        queue = FakeQueue([task("a")])
        queue.move_errors["a"] = OSError("gone")
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue, stop_on_failure=True)

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED)])
        self.assertEqual(results[0].reason, "checks failed; could not move the task file to failed: gone")
        self.assertEqual(results[0].extra["queue_move_error"], "could not move the task file to failed: gone")
        self.assertEqual(self.recorder.results, results)
        self.assertEqual(self.recorder.states[-1]["status"], "finished")


class NonGitTests(RunnerTestCase):
    def test_failure_without_git_skips_the_rest_of_that_folder_only(self) -> None:
        other = self.root / "other"
        queue = FakeQueue([task("a"), task("b", workdir=other), task("c"), task("d", workdir=other)])
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(
            self.statuses(results),
            [("a", STATUS_FAILED), ("b", STATUS_PASSED), ("c", STATUS_SKIPPED), ("d", STATUS_PASSED)],
        )
        self.assertEqual(results[2].reason, "earlier task failed in a folder without git")
        self.assertEqual(self.executed_ids(), ["a", "b", "d"])
        self.assertEqual(queue.moves, [("a", "failed"), ("b", "done"), ("d", "done")])

    def test_error_without_git_also_stops_that_folder(self) -> None:
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = STATUS_ERROR

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_SKIPPED)])

    def test_failure_with_git_does_not_stop_the_folder(self) -> None:
        self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_PASSED)])

    def test_pass_without_git_has_no_branch_or_commit(self) -> None:
        results = self.run_queue(FakeQueue([task("a")]))

        self.assertEqual((results[0].branch, results[0].commit), ("", ""))


class OptionTests(RunnerTestCase):
    def test_stop_on_failure_skips_everything_after_the_first_failure(self) -> None:
        other = self.root / "other"
        self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b"), task("c"), task("d", workdir=other, depends=["x"])])
        self.outcomes["b"] = STATUS_FAILED

        results = self.run_queue(queue, stop_on_failure=True)

        self.assertEqual(
            self.statuses(results),
            [("a", STATUS_PASSED), ("b", STATUS_FAILED), ("c", STATUS_SKIPPED), ("d", STATUS_SKIPPED)],
        )
        self.assertEqual(results[2].reason, "stopped after a failure")
        self.assertEqual(results[3].reason, "stopped after a failure")
        self.assertEqual(self.executed_ids(), ["a", "b"])
        self.assertEqual(queue.moves, [("a", "done"), ("b", "failed")])

    def test_stop_on_failure_also_stops_after_an_error(self) -> None:
        self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = STATUS_ERROR

        results = self.run_queue(queue, stop_on_failure=True)

        self.assertEqual(results[1].reason, "stopped after a failure")

    def test_without_stop_on_failure_the_run_continues(self) -> None:
        self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = STATUS_FAILED

        self.run_queue(queue)

        self.assertEqual(self.executed_ids(), ["a", "b"])

    def test_only_ids_filters_the_tasks(self) -> None:
        queue = FakeQueue([task("a"), task("b"), task("c")])

        results = self.run_queue(queue, only_ids=["c", "a"])

        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED), ("c", STATUS_PASSED)])
        self.assertEqual(self.executed_ids(), ["a", "c"])
        self.assertEqual(self.recorder.results, results)

    def test_only_ids_task_still_needs_its_dependencies(self) -> None:
        queue = FakeQueue([task("a"), task("b", depends=["a"])])

        results = self.run_queue(queue, only_ids=["b"])

        self.assertEqual(self.statuses(results), [("b", STATUS_SKIPPED)])
        self.assertEqual(results[0].reason, "waiting for: a")

    def test_only_ids_that_match_nothing_are_logged(self) -> None:
        queue = FakeQueue([task("a")])

        results = self.run_queue(queue, only_ids=["nope"])

        self.assertEqual(results, [])
        self.assertTrue([line for line in self.logs if "nope" in line])


class StateTests(RunnerTestCase):
    def test_state_is_saved_as_running_then_finished_with_counts(self) -> None:
        queue = FakeQueue([task("a"), task("b"), task("c", depends=["x"]), task("d"), task("e")])
        self.add_git(self.work)
        self.outcomes["b"] = STATUS_FAILED
        self.outcomes["d"] = STATUS_ERROR

        self.run_queue(queue)

        states = self.recorder.states
        self.assertEqual([state["status"] for state in states], ["running", "finished"])
        self.assertEqual(states[0]["run_id"], RUN_ID)
        self.assertEqual(states[1]["run_id"], RUN_ID)
        self.assertEqual(states[1]["counts"], {"passed": 2, "failed": 1, "skipped": 1, "error": 1})
        self.assertEqual(self.events[0], ("state", "running"), "running is saved before anything else happens")
        self.assertEqual(self.events[-1], ("state", "finished"))

    def test_empty_queue_finishes_with_zero_counts(self) -> None:
        results = self.run_queue(FakeQueue([]))

        self.assertEqual(results, [])
        self.assertEqual(
            self.recorder.states[-1]["counts"], {"passed": 0, "failed": 0, "skipped": 0, "error": 0}
        )


if __name__ == "__main__":
    unittest.main()
