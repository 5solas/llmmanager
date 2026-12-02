"""Tests for llmmanager.runner with fakes for the queue, recorder, git and strategies."""

from __future__ import annotations

import copy
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from llmmanager.contracts import (
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_SKIPPED,
    CheckReport,
    EngineResult,
    RunContext,
    Task,
    TaskResult,
    Verdict,
)
from llmmanager.errors import GitError
from llmmanager.runner import RunOptions, run_queue
from tests.fakes.unused_git import UnusedGitMethods
from tests.support import make_site

RUN_ID = "20261130-010203"
BRANCH = "llmmanager/" + RUN_ID


class UnusedEngine:
    """The runner hands the context to strategies; the fake strategies here never start an agent."""

    def run_agent(self, **kwargs: Any) -> EngineResult:
        raise AssertionError("the engine is not expected in runner tests")


def unused_checker(task: Task, workdir: Path) -> CheckReport:
    raise AssertionError("the checker is not expected in runner tests")


def unused_reviewer(task: Task, model_alias: str, workdir: Path, log_dir: Path) -> Verdict:
    raise AssertionError("the reviewer is not expected in runner tests")


class FakeQueue:
    def __init__(self, tasks: list[Task], done: list[str] | None = None, errors: list | None = None):
        self.tasks = tasks
        self.done = set(done or [])
        self.errors = list(errors or [])
        self.moves: list[tuple] = []
        self.move_errors: dict[str, Exception] = {}  # task id -> what move() raises for it

    def ready_in_order(self) -> list[Task]:
        return list(self.tasks)

    def done_ids(self):
        self.errors = []  # like the real queue: every listing resets the error list
        return set(self.done)

    def unmet_dependencies(self, task: Task, satisfied) -> list[str]:
        return [dep for dep in task.depends if dep not in satisfied]

    def move(self, task: Task, state: str) -> None:
        if task.id in self.move_errors:
            raise self.move_errors[task.id]
        self.moves.append((task.id, state))


class BareRecorder:
    """Only what the plan asks of a recorder: it cannot load a state or read results back."""

    def __init__(self, events: list[tuple]):
        self.events = events
        self.results: list[TaskResult] = []
        self.states: list[dict] = []

    def append_result(self, result: TaskResult) -> None:
        self.results.append(result)
        self.events.append(("record", result.task_id, result.status))

    def save_state(self, state: dict) -> None:
        self.states.append(copy.deepcopy(state))
        self.events.append(("state", state.get("status")))


class FakeRecorder(BareRecorder):
    """Like the run folder: ``previous_state`` and ``previous_rows`` are what an earlier invocation saved."""

    def __init__(self, events: list[tuple]):
        super().__init__(events)
        self.previous_state: dict = {}
        self.previous_rows: list[dict] = []

    def load_state(self) -> dict:
        return copy.deepcopy(self.states[-1] if self.states else self.previous_state)

    def read_results(self) -> list[dict]:
        return copy.deepcopy(self.previous_rows) + [result.to_json() for result in self.results]


class FakeGit(UnusedGitMethods):
    def __init__(
        self,
        name: str,
        events: list[tuple],
        top: Path,
        clean: bool = True,
        unmerged: list[str] | None = None,
    ):
        self.name = name
        self.events = events
        self.top = top
        self.clean = clean
        self.unmerged = list(unmerged or [])
        self.branch = "main"  # what is checked out
        self.original: str | None = None  # where finish_run() returns to
        # What start_run_branch() finds by itself, when called on the run branch, as the place a
        # killed run started from. None: nothing, so it stays on the run branch unless it is told.
        self.noted_original: str | None = None
        self.head = "base000"  # the current commit
        self.patch_bases: list[str | None] = []  # the ``base`` of every save_patch call
        self.calls: list[tuple] = []
        self.finish_error: Exception | None = None
        # method name -> one entry per call, in order: an exception to raise, or None to succeed
        self.errors: dict[str, list[BaseException | None]] = {}

    def _call(self, *call: Any) -> None:
        self.calls.append(call)
        self.events.append(("git", self.name) + call)
        planned = self.errors.get(call[0])
        error = planned.pop(0) if planned else None
        if error is not None:
            raise error

    def names(self) -> list[str]:
        return [call[0] for call in self.calls]

    def toplevel(self) -> Path:
        return self.top  # a plain lookup: not recorded in ``calls``

    def current_branch(self) -> str:
        return self.branch  # a plain lookup

    def head_commit(self) -> str:
        return self.head  # a plain lookup

    def is_clean(self) -> bool:
        self._call("is_clean")
        return self.clean

    def unmerged_run_branches(self) -> list[str]:
        self._call("unmerged_run_branches")
        return list(self.unmerged)

    def start_run_branch(self, run_id: str, base: str | None = None) -> str:
        self._call("start_run_branch", run_id, base)
        branch = "llmmanager/" + run_id
        self.original = (self.noted_original or branch) if self.branch == branch else self.branch
        self.branch = branch
        return branch

    def commit_all(self, message: str) -> str:
        self._call("commit_all", message)
        return "c0ffee"

    def save_patch(self, dest: Path, base: str | None = None) -> bool:
        self.patch_bases.append(base)
        self._call("save_patch", dest)
        if self.clean:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"patch\n")
        return True

    def discard_changes(self) -> None:
        self._call("discard_changes")

    def set_original_ref(self, ref: str) -> None:
        self._call("set_original_ref", ref)
        self.original = ref

    def finish_run(self) -> None:
        self._call("finish_run")
        if self.finish_error is not None:
            raise self.finish_error
        if self.original is not None:
            self.branch = self.original


class UntoldFakeGit(FakeGit):
    """A workspace whose ``set_original_ref`` is a no-op so ``finish_run`` relies on its own note."""

    def set_original_ref(self, ref: str) -> None:
        self._call("set_original_ref", ref)


class RunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.run_dir = self.root / "runs" / RUN_ID
        self.events: list[tuple] = []
        self.logs: list[str] = []
        self.gits: dict[Path, FakeGit] = {}
        self.git_for_calls: list[Path] = []
        self.git_for_errors: dict[Path, Exception] = {}  # work folder -> what git_for raises for it
        self.outcomes: dict[str, Any] = {}  # task id -> status, exception, or callable returning one
        self.executed: list[tuple] = []
        self.recorder = FakeRecorder(self.events)
        self.ctx = RunContext(
            site=make_site(),
            engine=UnusedEngine(),
            run_id=RUN_ID,
            run_dir=self.run_dir,
            checker=unused_checker,
            reviewer=unused_reviewer,
            git_for=self._git_for,
            log=self.logs.append,
        )

    # ---- helpers ----------------------------------------------------------

    def _git_for(self, workdir: Path) -> FakeGit | None:
        self.git_for_calls.append(workdir)
        if workdir in self.git_for_errors:
            raise self.git_for_errors[workdir]
        return self.gits.get(workdir)

    def add_git(self, workdir: Path, top: Path | None = None, kind: type = FakeGit, **kwargs: Any) -> FakeGit:
        """A workspace for ``workdir``; ``top`` is the repository root when it is not ``workdir`` itself."""
        git = kind(workdir.name, self.events, top or workdir, **kwargs)
        self.gits[workdir] = git
        return git

    def get_strategy(self, name: str):
        def execute(task: Task, ctx: RunContext, workdir: Path, task_dir: Path) -> TaskResult:
            self.executed.append((task.id, name, workdir, task_dir))
            self.events.append(("execute", task.id))
            self.assertIs(ctx, self.ctx)
            self.assertTrue(task_dir.is_dir(), "the task folder must exist before the strategy runs")
            outcome = self.outcomes.get(task.id, STATUS_PASSED)
            if callable(outcome):
                outcome = outcome()
            if isinstance(outcome, BaseException):
                raise outcome
            reason = "" if outcome == STATUS_PASSED else "checks failed"
            return TaskResult(task_id=task.id, status=outcome, strategy=name, reason=reason)

        return execute

    def run_queue(self, queue: FakeQueue, recorder: BareRecorder | None = None, **options: Any) -> list[TaskResult]:
        options.setdefault("default_workdir", self.work)
        if recorder is None:
            recorder = self.recorder
        return run_queue(self.ctx, queue, recorder, RunOptions(**options), get_strategy=self.get_strategy)

    def executed_ids(self) -> list[str]:
        return [entry[0] for entry in self.executed]

    def statuses(self, results: list[TaskResult]) -> list[tuple]:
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
        self.assertEqual(self.statuses(results), [("a", STATUS_PASSED), ("b", STATUS_FAILED), ("c", STATUS_PASSED)])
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
        fake.__dict__["get_strategy"] = self.get_strategy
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
        queue = FakeQueue([task("a"), task("b", depends=["a"], workdir=other), task("c", depends=["b"], workdir=other)])
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_SKIPPED), ("c", STATUS_SKIPPED)])
        self.assertEqual(results[1].reason, "waiting for: a")
        self.assertEqual(results[2].reason, "waiting for: b")
        self.assertEqual(queue.moves, [("a", "failed")])


class WorkFolderTests(RunnerTestCase):
    def test_relative_workdir_resolves_against_the_default_and_absolute_is_kept(self) -> None:
        elsewhere = self.root / "elsewhere"
        queue = FakeQueue([task("a", workdir=Path("sub/dir")), task("b", workdir=elsewhere), task("c")])

        self.run_queue(queue)

        self.assertEqual([entry[2] for entry in self.executed], [self.work / "sub" / "dir", elsewhere, self.work])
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

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_ERROR), ("c", STATUS_PASSED)])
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
        self.assertEqual(set(state["status"] for state in self.recorder.states), {"running"})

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

    def test_finish_run_is_called_when_opening_a_later_folder_is_interrupted(self) -> None:
        other = self.root / "other"
        first = self.add_git(self.work)
        second = self.add_git(other)
        second.errors["start_run_branch"] = [KeyboardInterrupt()]
        queue = FakeQueue([task("a"), task("b", workdir=other)])

        with self.assertRaises(KeyboardInterrupt):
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
        self.assertEqual(self.recorder.states[-1]["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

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
        self.assertEqual([state["status"] for state in self.recorder.states], ["running", "running", "finished"])
        self.assertEqual(self.recorder.states[-1]["counts"], {"passed": 1, "failed": 0, "skipped": 0, "error": 1})

    def test_commit_failure_does_not_satisfy_dependencies(self) -> None:
        git = self.add_git(self.work)
        git.errors["commit_all"] = [GitError("hook said no")]
        queue = FakeQueue([task("a"), task("b", depends=["a"]), task("c")])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_SKIPPED), ("c", STATUS_PASSED)])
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

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_SKIPPED), ("c", STATUS_PASSED)])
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

        self.assertEqual([state["status"] for state in self.recorder.states], ["running", "running", "finished"])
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
        self.assertEqual(set(state["status"] for state in self.recorder.states), {"running"})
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
        self.assertEqual(set(state["status"] for state in self.recorder.states), {"running"})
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

        self.assertEqual(git.names()[3:], ["save_patch", "discard_changes", "save_patch", "discard_changes"])
        self.assertEqual(self.recorder.states[-1]["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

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
        self.assertEqual([state["status"] for state in self.recorder.states], ["running", "running", "finished"])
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
        self.assertEqual([state["status"] for state in states], ["running", "running", "finished"])
        self.assertEqual(states[0]["run_id"], RUN_ID)
        self.assertEqual(states[-1]["run_id"], RUN_ID)
        self.assertEqual(states[0]["tasks"], ["a", "b", "c", "d", "e"])
        self.assertEqual(states[-1]["counts"], {"passed": 2, "failed": 1, "skipped": 1, "error": 1})
        self.assertEqual(self.events[0], ("state", "running"), "running is saved before anything else happens")
        self.assertEqual(self.events[-1], ("state", "finished"))

    def test_empty_queue_finishes_with_zero_counts(self) -> None:
        results = self.run_queue(FakeQueue([]))

        self.assertEqual(results, [])
        self.assertEqual(self.recorder.states[-1]["counts"], {"passed": 0, "failed": 0, "skipped": 0, "error": 0})

    def test_resumed_run_counts_the_last_result_of_every_task_and_keeps_the_task_list(self) -> None:
        self.recorder.previous_state = {"status": "running", "run_id": RUN_ID, "tasks": ["a", "b", "c", "d"]}
        self.recorder.previous_rows = [
            TaskResult(task_id="a", status=STATUS_FAILED, reason="checks failed").to_json(),
            TaskResult(task_id="b", status=STATUS_PASSED).to_json(),
            TaskResult(task_id="d", status=STATUS_SKIPPED, reason="waiting for: c").to_json(),
        ]
        queue = FakeQueue([task("c"), task("d", depends=["c"]), task("e")], done=["b"])

        results = self.run_queue(queue)

        self.assertEqual([result.status for result in results], [STATUS_PASSED] * 3)
        states = self.recorder.states
        self.assertEqual(states[0]["tasks"], ["a", "b", "c", "d", "e"], "earlier tasks stay, new ones are added")
        self.assertEqual(states[-1]["status"], "finished")
        self.assertEqual(states[-1]["tasks"], ["a", "b", "c", "d", "e"])
        self.assertEqual(states[-1]["counts"], {"passed": 4, "failed": 1, "skipped": 0, "error": 0})

    def test_recorder_that_cannot_read_back_gets_the_counts_of_this_invocation(self) -> None:
        recorder = BareRecorder(self.events)
        self.outcomes["b"] = STATUS_FAILED

        self.run_queue(FakeQueue([task("a"), task("b")]), recorder=recorder)

        final = recorder.states[-1]
        self.assertEqual(final["tasks"], ["a", "b"])
        self.assertEqual(final["counts"], {"passed": 1, "failed": 1, "skipped": 0, "error": 0})


class OpenFailureTests(RunnerTestCase):
    """A git failure while a repository is opened stops the tasks of that folder, not the run."""

    def test_refused_repository_skips_its_tasks_and_the_rest_of_the_queue_runs(self) -> None:
        broken = self.root / "broken"
        plain = self.root / "plain"
        good = self.add_git(self.work)
        self.git_for_errors[broken] = GitError("git refused repository: fatal: detected dubious\nownership")
        queue = FakeQueue(
            [
                task("a"),
                task("b", workdir=broken),
                task("c", workdir=plain),
                task("d", workdir=broken),
                task("e"),
            ]
        )

        results = self.run_queue(queue)

        self.assertEqual(
            self.statuses(results),
            [
                ("a", STATUS_PASSED),
                ("b", STATUS_SKIPPED),
                ("c", STATUS_PASSED),
                ("d", STATUS_SKIPPED),
                ("e", STATUS_PASSED),
            ],
        )
        reason = "git could not be used: git refused repository: fatal: detected dubious ownership"
        self.assertEqual([results[1].reason, results[3].reason], [reason, reason])
        self.assertEqual(self.git_for_calls.count(broken), 1, "the folder is not opened again for its next task")
        self.assertEqual(queue.moves, [("a", "done"), ("c", "done"), ("e", "done")])
        self.assertEqual(good.names()[-1], "finish_run")
        self.assertEqual(self.recorder.results, results)
        final = self.recorder.states[-1]
        self.assertEqual(final["status"], "finished")
        self.assertEqual(final["counts"], {"passed": 3, "failed": 0, "skipped": 2, "error": 0})
        self.assertNotIn("left_on_run_branch", final)

    def test_failing_start_of_the_run_branch_skips_that_repository_only(self) -> None:
        other = self.root / "other"
        first = self.add_git(self.work)
        second = self.add_git(other)
        second.errors["start_run_branch"] = [
            GitError("git checkout -b %s develop failed (exit 128): fatal: 'develop' is not a commit" % BRANCH)
        ]
        queue = FakeQueue([task("a"), task("b", workdir=other), task("c"), task("d", workdir=other)])

        results = self.run_queue(queue, base="develop")

        self.assertEqual(
            self.statuses(results),
            [("a", STATUS_PASSED), ("b", STATUS_SKIPPED), ("c", STATUS_PASSED), ("d", STATUS_SKIPPED)],
        )
        self.assertEqual(
            results[1].reason,
            "git could not be used: git checkout -b %s develop failed (exit 128): "
            "fatal: 'develop' is not a commit" % BRANCH,
        )
        self.assertEqual(results[3].reason, results[1].reason)
        self.assertEqual(second.names().count("start_run_branch"), 1, "not tried again for the next task")
        self.assertNotIn("finish_run", second.names(), "a folder that was never started is not switched back")
        self.assertEqual(first.names()[-1], "finish_run")
        self.assertEqual(self.executed_ids(), ["a", "c"])
        self.assertEqual(queue.moves, [("a", "done"), ("c", "done")])
        final = self.recorder.states[-1]
        self.assertEqual(final["status"], "finished")
        self.assertNotIn("left_on_run_branch", final)
        self.assertNotIn("original_refs", final, "it never left its branch")

    def test_start_that_fails_after_the_checkout_still_returns_the_repository(self) -> None:
        class FailsAfterTheCheckout(FakeGit):
            def start_run_branch(self, run_id: str, base: str | None = None) -> str:
                super().start_run_branch(run_id, base)
                raise GitError("git config failed (exit 255): could not lock config file")

        git = FailsAfterTheCheckout("work", self.events, self.work)
        self.gits[self.work] = git

        results = self.run_queue(FakeQueue([task("a")]))

        self.assertEqual(self.statuses(results), [("a", STATUS_SKIPPED)])
        self.assertEqual(
            results[0].reason, "git could not be used: git config failed (exit 255): could not lock config file"
        )
        self.assertEqual(git.names()[-1], "finish_run")
        self.assertEqual(git.branch, "main")
        final = self.recorder.states[-1]
        self.assertNotIn("left_on_run_branch", final)
        self.assertNotIn("original_refs", final)

    def test_failing_clean_check_skips_every_work_folder_of_that_repository(self) -> None:
        pkg_a = self.work / "pkg-a"
        pkg_b = self.work / "pkg-b"
        first = self.add_git(pkg_a, top=self.work)
        second = self.add_git(pkg_b, top=self.work)
        first.errors["is_clean"] = [GitError("git status failed (exit 128): fatal: index file corrupt")]
        queue = FakeQueue([task("a", workdir=pkg_a), task("b", workdir=pkg_b)])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_SKIPPED), ("b", STATUS_SKIPPED)])
        reason = "git could not be used: git status failed (exit 128): fatal: index file corrupt"
        self.assertEqual([results[0].reason, results[1].reason], [reason, reason])
        self.assertEqual(first.names(), ["is_clean"])
        self.assertEqual(second.calls, [])
        self.assertEqual(self.recorder.states[-1]["status"], "finished")


class OwnRunBranchWarningTests(RunnerTestCase):
    """The branch of the run that is being resumed is not an unmerged branch of an earlier run."""

    def test_resumed_run_does_not_report_its_own_branch_as_unmerged(self) -> None:
        self.add_git(self.work, unmerged=[BRANCH])

        self.run_queue(FakeQueue([task("a")]))

        self.assertFalse([line for line in self.logs if "warning" in line.lower()])

    def test_branches_of_earlier_runs_are_still_reported_on_a_resumed_run(self) -> None:
        self.add_git(self.work, unmerged=["llmmanager/20261129-000000", BRANCH])

        self.run_queue(FakeQueue([task("a")]))

        warnings = [line for line in self.logs if "unmerged" in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn("llmmanager/20261129-000000", warnings[0])
        self.assertNotIn(BRANCH, warnings[0])


class AgentCommitTests(RunnerTestCase):
    """A task must not commit. When it does and then fails, the work is kept in the patch and reported."""

    def committing(self, git: FakeGit, outcome: Any):
        def run() -> Any:
            git.head = "agent111"
            return outcome

        return run

    def test_failed_patch_holds_everything_since_the_commit_the_task_started_from(self) -> None:
        git = self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = STATUS_FAILED

        results = self.run_queue(queue)

        self.assertEqual(git.patch_bases, ["base000"])
        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_PASSED)])
        self.assertEqual(results[0].reason, "checks failed", "nothing was committed: nothing to report")

    def test_commit_made_by_a_failed_task_stops_the_repository_and_is_in_the_reason(self) -> None:
        other = self.root / "other"
        git = self.add_git(self.work)
        other_git = self.add_git(other)
        queue = FakeQueue([task("a"), task("b"), task("c", workdir=other)])
        self.outcomes["a"] = self.committing(git, STATUS_FAILED)

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_FAILED), ("b", STATUS_SKIPPED), ("c", STATUS_PASSED)])
        self.assertEqual(git.patch_bases, ["base000"], "the patch starts at the commit before the task")
        self.assertEqual(
            git.calls[3:],
            [
                ("save_patch", self.run_dir / "tasks" / "a" / "failed.patch"),
                ("discard_changes",),
                ("finish_run",),
            ],
        )
        self.assertEqual(
            results[0].reason,
            "checks failed; commits made during the task are still on %s: "
            "remove them before merging that branch" % BRANCH,
        )
        self.assertEqual(results[1].reason, "an earlier failed task left commits on the run branch")
        self.assertEqual(self.executed_ids(), ["a", "c"])
        self.assertEqual(queue.moves, [("a", "failed"), ("c", "done")])
        self.assertEqual(other_git.names()[-1], "finish_run")
        self.assertTrue([line for line in self.logs if line.startswith("a: failed") and BRANCH in line])
        self.assertNotIn("left_on_run_branch", self.recorder.states[-1], "the tree is clean: it switches back")

    def test_commit_made_by_a_task_that_raised_is_handled_like_a_failed_one(self) -> None:
        git = self.add_git(self.work)
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = self.committing(git, RuntimeError("boom"))

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("a", STATUS_ERROR), ("b", STATUS_SKIPPED)])
        self.assertIn("boom", results[0].reason)
        self.assertIn("commits made during the task are still on %s" % BRANCH, results[0].reason)

    def test_roll_back_failure_keeps_its_own_reason_when_the_task_also_committed(self) -> None:
        git = self.add_git(self.work)
        git.errors["discard_changes"] = [GitError("cannot remove locked.txt")]
        queue = FakeQueue([task("a"), task("b")])
        self.outcomes["a"] = self.committing(git, STATUS_FAILED)

        results = self.run_queue(queue)

        self.assertEqual(results[1].reason, "work folder could not be rolled back")
        self.assertNotIn("finish_run", git.names())
        self.assertEqual(self.recorder.states[-1]["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

    def test_interrupted_patch_holds_everything_since_the_commit_the_task_started_from(self) -> None:
        git = self.add_git(self.work)
        self.outcomes["a"] = self.committing(git, KeyboardInterrupt())

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(FakeQueue([task("a")]))

        self.assertEqual(git.calls[3], ("save_patch", self.run_dir / "tasks" / "a" / "interrupted.patch"))
        self.assertEqual(git.patch_bases, ["base000"])


class OriginalRefTests(RunnerTestCase):
    """Where each repository was before the run is in the state file: a killed run cannot say it later."""

    def test_original_branch_is_saved_before_the_run_branch_is_started_and_dropped_when_it_is_back(self) -> None:
        git = self.add_git(self.work)
        git.branch = "feature/x"

        self.run_queue(FakeQueue([task("a")]))

        states = self.recorder.states
        self.assertEqual([state["status"] for state in states], ["running", "running", "finished"])
        self.assertNotIn("original_refs", states[0])
        self.assertEqual(states[1]["original_refs"], {str(self.work): "feature/x"})
        saved = [index for index, event in enumerate(self.events) if event == ("state", "running")][1]
        started = self.events.index(("git", "work", "start_run_branch", RUN_ID, None))
        self.assertLess(saved, started, "a kill right after the checkout must not lose the original branch")
        self.assertNotIn("original_refs", states[-1], "it is back on its branch")
        self.assertEqual(git.branch, "feature/x")
        self.assertNotIn("set_original_ref", git.names(), "the workspace that started the branch knows its origin")

    def test_detached_head_is_saved_as_its_commit(self) -> None:
        git = self.add_git(self.work)
        git.branch = "HEAD"
        git.head = "0123abc"

        self.run_queue(FakeQueue([task("a")]))

        self.assertEqual(self.recorder.states[1]["original_refs"], {str(self.work): "0123abc"})

    def test_work_folders_of_one_repository_save_its_root_once(self) -> None:
        pkg_a = self.work / "pkg-a"
        pkg_b = self.work / "pkg-b"
        self.add_git(pkg_a, top=self.work)
        self.add_git(pkg_b, top=self.work)

        self.run_queue(FakeQueue([task("a", workdir=pkg_a), task("b", workdir=pkg_b)]))

        self.assertEqual(
            [state.get("original_refs") for state in self.recorder.states], [None, {str(self.work): "main"}, None]
        )

    def test_interrupted_run_drops_the_original_of_a_repository_that_is_back(self) -> None:
        self.add_git(self.work)
        self.outcomes["a"] = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(FakeQueue([task("a")]))

        last = self.recorder.states[-1]
        self.assertEqual(last["status"], "running")
        self.assertNotIn("original_refs", last, "what the user does on the run branch afterwards is the user's")

    def test_repository_that_is_not_rolled_back_keeps_its_original(self) -> None:
        git = self.add_git(self.work)
        git.errors["discard_changes"] = [GitError("cannot remove locked.txt")]
        self.outcomes["a"] = STATUS_FAILED

        self.run_queue(FakeQueue([task("a")]))

        final = self.recorder.states[-1]
        self.assertEqual(final["original_refs"], {str(self.work): "main"})
        self.assertEqual(final["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

    def test_dirty_or_unusable_repository_has_no_saved_original(self) -> None:
        other = self.root / "other"
        self.add_git(self.work, clean=False)
        self.git_for_errors[other] = GitError("git refused repository")

        self.run_queue(FakeQueue([task("a"), task("b", workdir=other)]))

        self.assertEqual([state["status"] for state in self.recorder.states], ["running", "finished"])
        self.assertNotIn("original_refs", self.recorder.states[-1])


class KilledRunTests(RunnerTestCase):
    """A run whose process was killed left its repositories on the run branch; the same run id resumes it."""

    def setUp(self) -> None:
        super().setUp()
        self.recorder.previous_state = {"status": "running", "run_id": RUN_ID, "tasks": ["a", "b", "c"]}

    def killed(self, workdir: Path, original: str = "main", **kwargs: Any) -> FakeGit:
        """A repository the killed process left on the run branch; ``original`` is what the state file holds."""
        git = self.add_git(workdir, **kwargs)
        git.branch = BRANCH
        self.recorder.previous_state.setdefault("original_refs", {})[str(workdir)] = original
        return git

    def warnings(self) -> list[str]:
        return [line for line in self.logs if "warning" in line]

    def test_leftovers_of_the_killed_task_are_saved_and_discarded_and_the_tasks_run(self) -> None:
        git = self.killed(self.work, clean=False)
        queue = FakeQueue([task("b"), task("c")])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("b", STATUS_PASSED), ("c", STATUS_PASSED)])
        patch = self.run_dir / "interrupted-1.patch"
        self.assertEqual(
            git.calls,
            [
                ("save_patch", patch),
                ("discard_changes",),
                ("unmerged_run_branches",),
                ("start_run_branch", RUN_ID, None),
                ("set_original_ref", "main"),
                ("commit_all", "llmmanager: b Title of b"),
                ("commit_all", "llmmanager: c Title of c"),
                ("finish_run",),
            ],
            "no clean check: the tree of a killed run is not the user's",
        )
        self.assertEqual(git.patch_bases, [None])
        self.assertEqual([result.branch for result in results], [BRANCH, BRANCH])
        self.assertEqual(queue.moves, [("b", "done"), ("c", "done")])
        self.assertEqual(len(self.warnings()), 1)
        for part in (str(self.work), BRANCH, str(patch), "discarded"):
            self.assertIn(part, self.warnings()[0])
        self.assertEqual(git.branch, "main", "the run ends on the branch it started from")
        final = self.recorder.states[-1]
        self.assertEqual(final["status"], "finished")
        self.assertNotIn("left_on_run_branch", final)
        self.assertNotIn("original_refs", final)

    def test_clean_repository_on_the_run_branch_returns_to_the_saved_branch(self) -> None:
        git = self.killed(self.work, original="feature/x")

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_PASSED)])
        self.assertEqual(git.names()[-4:], ["start_run_branch", "set_original_ref", "commit_all", "finish_run"])
        self.assertEqual(git.branch, "feature/x")
        self.assertEqual(self.warnings(), [], "nothing was left in the tree: nothing to report")
        self.assertFalse((self.run_dir / "interrupted-1.patch").exists())
        final = self.recorder.states[-1]
        self.assertNotIn("left_on_run_branch", final)
        self.assertNotIn("original_refs", final)

    def test_saved_original_is_kept_until_the_repository_is_back(self) -> None:
        self.killed(self.work, original="feature/x")

        self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(
            [state.get("original_refs") for state in self.recorder.states],
            [{str(self.work): "feature/x"}, None],
            "the run branch itself is never saved as the original",
        )

    def test_leftover_patch_does_not_replace_an_earlier_one(self) -> None:
        git = self.killed(self.work, clean=False)
        self.run_dir.mkdir(parents=True)
        (self.run_dir / "interrupted-1.patch").write_bytes(b"earlier\n")

        self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(git.calls[0], ("save_patch", self.run_dir / "interrupted-2.patch"))
        self.assertEqual((self.run_dir / "interrupted-1.patch").read_bytes(), b"earlier\n")

    def test_leftovers_that_cannot_be_discarded_stop_the_repository(self) -> None:
        git = self.killed(self.work, clean=False)
        git.errors["discard_changes"] = [GitError("cannot remove locked.txt")]
        queue = FakeQueue([task("b"), task("c", workdir=self.root / "plain")])

        results = self.run_queue(queue)

        self.assertEqual(self.statuses(results), [("b", STATUS_SKIPPED), ("c", STATUS_PASSED)])
        self.assertEqual(results[0].reason, "work folder could not be rolled back")
        self.assertEqual(git.names(), ["save_patch", "discard_changes"])
        saved = [line for line in self.warnings() if "interrupted-1.patch" in line]
        self.assertEqual(len(saved), 1)
        self.assertNotIn("discarded", saved[0])
        final = self.recorder.states[-1]
        self.assertEqual(final["status"], "finished")
        self.assertEqual(final["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])
        self.assertEqual(final["original_refs"], {str(self.work): "main"})

    def test_repository_no_remaining_task_uses_is_also_returned(self) -> None:
        other = self.root / "other"
        git = self.killed(other, clean=False)

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_PASSED)])
        self.assertEqual(
            git.calls,
            [
                ("save_patch", self.run_dir / "interrupted-1.patch"),
                ("discard_changes",),
                ("unmerged_run_branches",),
                ("start_run_branch", RUN_ID, None),
                ("set_original_ref", "main"),
                ("finish_run",),
            ],
        )
        self.assertEqual(git.branch, "main")
        self.assertNotIn("left_on_run_branch", self.recorder.states[-1])

    def test_repositories_are_taken_back_even_when_no_task_can_run(self) -> None:
        git = self.killed(self.work)

        results = self.run_queue(FakeQueue([task("b", depends=["x"])]))

        self.assertEqual(self.statuses(results), [("b", STATUS_SKIPPED)])
        self.assertEqual(git.names()[-3:], ["start_run_branch", "set_original_ref", "finish_run"])
        self.assertEqual(git.branch, "main")

    def test_saved_repository_that_is_back_on_its_branch_is_left_alone(self) -> None:
        other = self.root / "other"
        git = self.add_git(other)
        self.recorder.previous_state["original_refs"] = {str(other): "main"}

        self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(git.calls, [], "no run branch, no discard, no checkout")
        self.assertEqual(self.warnings(), [])
        self.assertNotIn("original_refs", self.recorder.states[-1])

    def test_workspace_that_cannot_be_told_returns_to_what_it_noted_itself(self) -> None:
        git = self.killed(self.work, kind=UntoldFakeGit)
        git.noted_original = "main"

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_PASSED)])
        self.assertEqual(git.branch, "main")
        self.assertNotIn("left_on_run_branch", self.recorder.states[-1])

    def test_workspace_that_stays_on_the_run_branch_is_reported(self) -> None:
        git = self.killed(self.work, kind=UntoldFakeGit, clean=False)

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_PASSED)], "the queue still advances")
        self.assertEqual(git.names()[-1], "finish_run")
        self.assertEqual(git.branch, BRANCH)
        stays = [line for line in self.warnings() if "by hand" in line]
        self.assertEqual(len(stays), 1)
        for part in (str(self.work), BRANCH):
            self.assertIn(part, stays[0])
        final = self.recorder.states[-1]
        self.assertEqual(final["status"], "finished")
        self.assertEqual(final["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])
        self.assertEqual(final["original_refs"], {str(self.work): "main"}, "still the place to return to")

    def test_saved_original_that_no_longer_exists_stops_the_repository_and_is_reported(self) -> None:
        git = self.killed(self.work)
        git.errors["set_original_ref"] = [GitError("no such branch or commit: main")]

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_SKIPPED)])
        self.assertEqual(results[0].reason, "git could not be used: no such branch or commit: main")
        self.assertEqual(git.names()[-1], "finish_run")
        self.assertEqual(self.recorder.states[-1]["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])

    def test_saved_repository_that_git_refuses_is_logged_and_the_run_goes_on(self) -> None:
        other = self.root / "other"
        self.recorder.previous_state["original_refs"] = {str(other): "main"}
        self.git_for_errors[other] = GitError("git refused repository: fatal: detected dubious\nownership")

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_PASSED)])
        self.assertEqual(len(self.warnings()), 1)
        self.assertIn(str(other), self.warnings()[0])
        self.assertIn("git refused repository: fatal: detected dubious ownership", self.warnings()[0])
        final = self.recorder.states[-1]
        self.assertEqual(final["status"], "finished")
        self.assertEqual(final["original_refs"], {str(other): "main"}, "not checked: it may be on the run branch")

    def test_failing_start_on_the_run_branch_is_reported_as_left_on_the_run_branch(self) -> None:
        git = self.killed(self.work)
        git.errors["start_run_branch"] = [GitError("git config failed (exit 255): could not lock config file")]

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_SKIPPED)])
        self.assertEqual(
            results[0].reason, "git could not be used: git config failed (exit 255): could not lock config file"
        )
        final = self.recorder.states[-1]
        self.assertEqual(final["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])
        self.assertEqual(final["original_refs"], {str(self.work): "main"})

    def test_dirty_repository_on_the_run_branch_without_a_saved_original_is_the_users(self) -> None:
        git = self.add_git(self.work, clean=False)
        git.branch = BRANCH

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_SKIPPED)])
        self.assertEqual(results[0].reason, "work folder has uncommitted changes")
        self.assertEqual(git.names(), ["is_clean"], "nothing of the user is saved away or discarded")

    def test_clean_repository_the_user_put_on_the_run_branch_is_reported_when_it_stays_there(self) -> None:
        git = self.add_git(self.work)
        git.branch = BRANCH

        results = self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(self.statuses(results), [("b", STATUS_PASSED)])
        self.assertEqual(
            git.names(), ["is_clean", "unmerged_run_branches", "start_run_branch", "commit_all", "finish_run"]
        )
        self.assertEqual(self.recorder.states[-1]["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])
        self.assertEqual(len([line for line in self.warnings() if "by hand" in line]), 1)

    def test_interrupt_while_taking_a_repository_back_leaves_it_reported(self) -> None:
        git = self.killed(self.work, clean=False)
        git.errors["discard_changes"] = [KeyboardInterrupt()]

        with self.assertRaises(KeyboardInterrupt):
            self.run_queue(FakeQueue([task("b")]))

        self.assertEqual(
            git.names(), ["save_patch", "discard_changes"], "the tree may still hold the changes: no checkout"
        )
        last = self.recorder.states[-1]
        self.assertEqual(last["status"], "running")
        self.assertEqual(last["left_on_run_branch"], [{"folder": str(self.work), "branch": BRANCH}])
        self.assertEqual(last["original_refs"], {str(self.work): "main"}, "the next resume takes it back again")


if __name__ == "__main__":
    unittest.main()
