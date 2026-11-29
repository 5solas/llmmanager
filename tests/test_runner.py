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

    def ready_in_order(self) -> List[Task]:
        return list(self.tasks)

    def done_ids(self):
        self.errors = []  # like the real queue: every listing resets the error list
        return set(self.done)

    def unmet_dependencies(self, task: Task, satisfied) -> List[str]:
        return [dep for dep in task.depends if dep not in satisfied]

    def move(self, task: Task, state: str) -> None:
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
    def __init__(self, name: str, events: List[tuple], clean: bool = True, unmerged: Optional[List[str]] = None):
        self.name = name
        self.events = events
        self.clean = clean
        self.unmerged = list(unmerged or [])
        self.calls: List[tuple] = []
        self.finish_error: Optional[Exception] = None
        # method name -> one entry per call, in order: an exception to raise, or None to succeed
        self.errors: Dict[str, List[Optional[Exception]]] = {}

    def _call(self, *call: Any) -> None:
        self.calls.append(call)
        self.events.append(("git", self.name) + call)
        planned = self.errors.get(call[0])
        error = planned.pop(0) if planned else None
        if error is not None:
            raise error

    def names(self) -> List[str]:
        return [call[0] for call in self.calls]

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

    def save_patch(self, dest: Path) -> bool:
        self._call("save_patch", dest)
        return True

    def discard_changes(self) -> None:
        self._call("discard_changes")

    def finish_run(self) -> None:
        self._call("finish_run")
        if self.finish_error is not None:
            raise self.finish_error


class TrackingGit(FakeGit):
    """A repository that tracks the queue folder.

    A commit keeps the queue moves made so far; a discard undoes the uncommitted ones,
    like `git reset --hard` plus `git clean -fd` do with tracked and new task files.
    """

    def __init__(self, name: str, events: List[tuple], queue: FakeQueue):
        super().__init__(name, events)
        self.queue = queue
        self.committed: List[tuple] = []
        self.dirty_at_finish: Optional[bool] = None

    def commit_all(self, message: str) -> str:
        commit = super().commit_all(message)
        self.committed = list(self.queue.moves)
        return commit

    def discard_changes(self) -> None:
        super().discard_changes()
        self.queue.moves[:] = self.committed

    def finish_run(self) -> None:
        self.dirty_at_finish = self.queue.moves != self.committed
        super().finish_run()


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

    def add_git(self, workdir: Path, **kwargs: Any) -> FakeGit:
        git = FakeGit(workdir.name, self.events, **kwargs)
        self.gits[workdir] = git
        return git

    def add_tracking_git(self, workdir: Path, queue: FakeQueue) -> TrackingGit:
        git = TrackingGit(workdir.name, self.events, queue)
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
                ("commit_all", "llmmanager: a moved to done"),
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
                ("commit_all", "llmmanager: a moved to failed"),
                ("save_patch", self.run_dir / "tasks" / "b" / "failed.patch"),
                ("discard_changes",),
                ("commit_all", "llmmanager: b moved to failed"),
                ("commit_all", "llmmanager: c Title of c"),
                ("commit_all", "llmmanager: c moved to done"),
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
                ("commit_all", "llmmanager: a moved to failed"),
                ("commit_all", "llmmanager: b Title of b"),
                ("commit_all", "llmmanager: b moved to done"),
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
            [
                "llmmanager: a Title of a",
                "llmmanager: a moved to done",
                "llmmanager: b Title of b",
                "llmmanager: b moved to done",
            ],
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

    def test_finish_run_is_called_after_the_last_task_in_reverse_start_order(self) -> None:
        other = self.root / "other"
        self.add_git(self.work)
        self.add_git(other)
        queue = FakeQueue([task("a"), task("b", workdir=other)])

        self.run_queue(queue)

        tail = [event for event in self.events if event[0] in ("git", "execute")][-2:]
        self.assertEqual(tail, [("git", "other", "finish_run"), ("git", "work", "finish_run")])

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
                ("commit_all", "llmmanager: a moved to failed"),
                ("commit_all", "llmmanager: b Title of b"),
                ("commit_all", "llmmanager: b moved to done"),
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

    def test_discard_failure_stops_that_folder_and_commits_nothing_more_there(self) -> None:
        other = self.root / "other"
        git = self.add_git(self.work)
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
            ["save_patch", "discard_changes", "finish_run"],
            "the failed work that is still in the tree must never be committed",
        )
        self.assertEqual(self.executed_ids(), ["a", "c"])
        self.assertEqual(queue.moves, [("a", "failed"), ("c", "done")])
        warnings = [line for line in self.logs if "cannot remove locked.txt" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn("warning", warnings[0])
        self.assertIn(str(self.work), warnings[0])

    def test_discard_failure_after_a_failed_commit_keeps_the_error_and_stops_the_folder(self) -> None:
        git = self.add_git(self.work)
        git.errors["commit_all"] = [GitError("hook said no")]
        git.errors["discard_changes"] = [GitError("cannot remove locked.txt")]
        queue = FakeQueue([task("a"), task("b")])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_SKIPPED)])
        self.assertIn("hook said no", results[0].reason)
        self.assertEqual(git.names()[3:], ["commit_all", "save_patch", "discard_changes", "finish_run"])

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

        self.assertEqual(git.names()[3:], ["save_patch", "discard_changes", "finish_run"])
        self.assertTrue([line for line in self.logs if "cannot remove locked.txt" in line])


class TrackedQueueTests(RunnerTestCase):
    """The queue folder may be tracked in the repository the tasks work in."""

    def test_later_roll_back_does_not_undo_the_move_of_an_earlier_task(self) -> None:
        queue = FakeQueue([task("a"), task("b"), task("c")])
        git = self.add_tracking_git(self.work, queue)
        self.outcomes["b"] = STATUS_FAILED
        self.outcomes["c"] = RuntimeError("boom")

        results = self.run_queue(queue)

        self.assertEqual(
            self.statuses(results), [("a", STATUS_PASSED), ("b", STATUS_FAILED), ("c", STATUS_ERROR)]
        )
        self.assertEqual(queue.moves, [("a", "done"), ("b", "failed"), ("c", "failed")])
        self.assertIs(git.dirty_at_finish, False, "no queue move may follow finish_run to the original branch")

    def test_task_commit_points_at_the_work_and_not_at_the_queue_move(self) -> None:
        queue = FakeQueue([task("a")])
        git = self.add_git(self.work)
        git.commit_all = mock.Mock(side_effect=["work-commit", "move-commit"])  # type: ignore[assignment]

        results = self.run_queue(queue)

        self.assertEqual(results[0].commit, "work-commit")
        self.assertEqual(
            git.commit_all.call_args_list,
            [mock.call("llmmanager: a Title of a"), mock.call("llmmanager: a moved to done")],
        )

    def test_move_of_a_task_from_another_folder_is_committed_where_the_queue_is_tracked(self) -> None:
        other = self.root / "other"
        queue = FakeQueue([task("a"), task("b", workdir=other), task("c")])
        git = self.add_tracking_git(self.work, queue)
        self.outcomes["c"] = STATUS_FAILED

        self.run_queue(queue)

        self.assertEqual(queue.moves, [("a", "done"), ("b", "done"), ("c", "failed")])
        self.assertIs(git.dirty_at_finish, False)

    def test_move_that_cannot_be_committed_is_rolled_back_and_the_run_continues(self) -> None:
        queue = FakeQueue([task("a"), task("b")])
        git = self.add_tracking_git(self.work, queue)
        git.errors["commit_all"] = [None, GitError("hook said no")]

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED), ("b", STATUS_PASSED)])
        self.assertEqual(results[0].commit, "c0ffee")
        self.assertEqual(
            git.names()[3:],
            ["commit_all", "commit_all", "discard_changes", "commit_all", "commit_all", "finish_run"],
        )
        self.assertIs(git.dirty_at_finish, False)
        warnings = [line for line in self.logs if "hook said no" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn("warning", warnings[0])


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
