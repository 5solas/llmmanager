"""Tests for the strategy lookup and the default ``single`` strategy."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

from llmmanager.contracts import (
    AGENT_WORKER,
    MODE_FIX,
    MODE_FRESH,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_SINGLE,
    CheckItem,
    CheckReport,
    EngineResult,
    RunContext,
    Task,
    Verdict,
)
from llmmanager.errors import GitError, LlmManagerError
from llmmanager.strategies import get_strategy, single, task_workdir
from tests.support import make_site

PASSING = CheckReport([CheckItem("command", "python -m unittest", True)])
FAILING = CheckReport(
    [
        CheckItem("deliverable", "out.txt", True),
        CheckItem("command", "python -m unittest", False, "exit code 1\nAssertionError: 2 != 3"),
    ]
)


def _next(items: List[Any], index: int) -> Any:
    """The scripted item for call ``index``; the last one repeats."""
    return items[min(index, len(items) - 1)]


class FakeEngine:
    def __init__(self, results: Optional[List[Any]] = None) -> None:
        self.results = results or [EngineResult(ok=True, text="DONE", returncode=0)]
        self.calls: List[Dict[str, Any]] = []

    def run_agent(self, **kwargs: Any) -> EngineResult:
        self.calls.append(kwargs)
        result = _next(self.results, len(self.calls) - 1)
        if isinstance(result, BaseException):
            raise result
        return result


class FakeChecker:
    def __init__(self, reports: Optional[List[Any]] = None) -> None:
        self.reports = reports or [PASSING]
        self.calls: List[Any] = []

    def __call__(self, task: Task, workdir: Path) -> CheckReport:
        self.calls.append((task, workdir))
        report = _next(self.reports, len(self.calls) - 1)
        if isinstance(report, BaseException):
            raise report
        return report


class FakeReviewer:
    def __init__(self, verdicts: Optional[List[Verdict]] = None) -> None:
        self.verdicts = verdicts or [Verdict(passed=True)]
        self.calls: List[Any] = []

    def __call__(self, task: Task, model_alias: str, workdir: Path, log_dir: Path) -> Verdict:
        self.calls.append((task, model_alias, workdir, log_dir))
        return _next(self.verdicts, len(self.calls) - 1)


class FakeGit:
    def __init__(self, discard_error: Optional[Exception] = None) -> None:
        self.calls: List[Any] = []
        self.discard_error = discard_error

    def save_patch(self, dest: Path) -> bool:
        self.calls.append(("save_patch", dest))
        return True

    def discard_changes(self) -> None:
        self.calls.append(("discard_changes",))
        if self.discard_error is not None:
            raise self.discard_error


class SingleStrategyTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.workdir = root / "work"
        self.workdir.mkdir()
        self.task_dir = root / "runs" / "r1" / "tasks" / "t1"
        self.engine = FakeEngine()
        self.checker = FakeChecker()
        self.reviewer = FakeReviewer()
        self.git: Optional[FakeGit] = None
        self.git_for_calls: List[Path] = []

    def context(self, site_overrides: Optional[Dict[str, Any]] = None) -> RunContext:
        def git_for(workdir: Path) -> Optional[FakeGit]:
            self.git_for_calls.append(workdir)
            return self.git

        return RunContext(
            site=make_site(site_overrides),
            engine=self.engine,
            run_id="r1",
            run_dir=self.task_dir.parent.parent,
            checker=self.checker,
            reviewer=self.reviewer,
            git_for=git_for,
            log=lambda message: None,
        )

    def run_task(self, task: Optional[Task] = None, site_overrides: Optional[Dict[str, Any]] = None):
        task = task or Task(id="t1", title="Add retry", goal="Add a retry to the client.")
        return single.execute(task, self.context(site_overrides), self.workdir, self.task_dir)

    def criteria_task(self) -> Task:
        return Task(id="t1", title="Add retry", goal="Add a retry.", criteria=["Retries three times"])

    # ---- first attempt ------------------------------------------------------

    def test_passes_on_first_attempt_without_review_when_no_criteria(self) -> None:
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.task_id, "t1")
        self.assertEqual(result.strategy, STRATEGY_SINGLE)
        self.assertEqual(result.reason, "")
        self.assertEqual(self.reviewer.calls, [])
        self.assertEqual(len(result.attempts), 1)
        record = result.attempts[0]
        self.assertEqual((record.number, record.model_alias, record.mode), (1, "strong", MODE_FRESH))
        self.assertTrue(record.engine_ok)
        self.assertIs(record.checks_ok, True)
        self.assertIsNone(record.review_ok)
        self.assertEqual(record.failure, "")

    def test_engine_call_arguments(self) -> None:
        self.run_task()

        self.assertEqual(len(self.engine.calls), 1)
        call = self.engine.calls[0]
        self.assertEqual(call["agent"], AGENT_WORKER)
        self.assertEqual(call["model_alias"], "strong")
        self.assertEqual(call["workdir"], self.workdir)
        self.assertEqual(call["timeout_s"], 1800)
        self.assertEqual(call["log_dir"], self.task_dir / "attempt-1")
        self.assertEqual(call["variant"], "think")  # strong has thinking "toggle"
        self.assertIn("You are given one task.", call["prompt"])
        self.assertIn("Add a retry to the client.", call["prompt"])
        self.assertNotIn("Failure output from the previous attempt", call["prompt"])

    def test_no_think_variant_for_a_model_without_thinking_toggle(self) -> None:
        self.run_task(site_overrides={"limits": {"attempt_order": ["fast"], "max_attempts": 1}})

        self.assertEqual(self.engine.calls[0]["model_alias"], "fast")
        self.assertEqual(self.engine.calls[0]["variant"], "")

    def test_check_summary_is_saved_per_attempt(self) -> None:
        self.checker.reports = [FAILING, PASSING]

        self.run_task()

        first = (self.task_dir / "attempt-1" / "checks.txt").read_text(encoding="utf-8")
        second = (self.task_dir / "attempt-2" / "checks.txt").read_text(encoding="utf-8")
        self.assertEqual(first, FAILING.summary())
        self.assertEqual(second, PASSING.summary())
        self.assertEqual(self.checker.calls[0][1], self.workdir)

    def test_review_runs_on_the_opposite_model_when_criteria_exist(self) -> None:
        task = self.criteria_task()

        result = self.run_task(task)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(
            self.reviewer.calls, [(task, "fast", self.workdir, self.task_dir / "attempt-1" / "review")]
        )
        self.assertIs(result.attempts[0].review_ok, True)

    def test_reviewer_model_comes_from_the_review_role(self) -> None:
        # Decision D4: site.role_model("review", worked_by=...), not site.opposite().
        result = self.run_task(self.criteria_task(), site_overrides={"roles": {"review": "strong"}})

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual([call[1] for call in self.reviewer.calls], ["strong"])

    def test_review_is_skipped_when_checks_fail(self) -> None:
        self.checker.reports = [FAILING]

        result = self.run_task(self.criteria_task())

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(self.reviewer.calls, [])
        self.assertIsNone(result.attempts[0].review_ok)

    # ---- retries --------------------------------------------------------------

    def test_fail_then_pass_uses_fix_mode_and_feeds_the_check_summary_back(self) -> None:
        self.checker.reports = [FAILING, PASSING]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual([a.mode for a in result.attempts], [MODE_FRESH, MODE_FIX])
        self.assertEqual([a.model_alias for a in result.attempts], ["strong", "strong"])
        self.assertEqual([a.checks_ok for a in result.attempts], [False, True])
        self.assertIn("python -m unittest", result.attempts[0].failure)
        self.assertEqual(result.attempts[1].failure, "")
        second = self.engine.calls[1]
        self.assertEqual(second["log_dir"], self.task_dir / "attempt-2")
        self.assertIn("This is attempt 2.", second["prompt"])
        self.assertIn("Do not start over.", second["prompt"])
        self.assertIn(FAILING.summary(), second["prompt"])
        self.assertEqual(self.git_for_calls, [])  # same model: the folder is left as it is

    def test_model_switch_with_git_saves_a_patch_discards_and_starts_fresh(self) -> None:
        self.git = FakeGit()
        self.checker.reports = [FAILING, PASSING]

        result = self.run_task(site_overrides={"limits": {"attempt_order": ["strong", "fast"], "max_attempts": 2}})

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(self.git_for_calls, [self.workdir])
        self.assertEqual(
            self.git.calls, [("save_patch", self.task_dir / "attempt-1.patch"), ("discard_changes",)]
        )
        self.assertEqual([a.mode for a in result.attempts], [MODE_FRESH, MODE_FRESH])
        self.assertEqual([a.model_alias for a in result.attempts], ["strong", "fast"])
        second = self.engine.calls[1]
        self.assertEqual(second["model_alias"], "fast")
        self.assertIn("This is attempt 2.", second["prompt"])
        self.assertIn("was removed", second["prompt"])
        self.assertIn(FAILING.summary(), second["prompt"])

    def test_model_switch_without_git_uses_fix_mode(self) -> None:
        self.checker.reports = [FAILING, PASSING]

        result = self.run_task(site_overrides={"limits": {"attempt_order": ["strong", "fast"], "max_attempts": 2}})

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(self.git_for_calls, [self.workdir])
        self.assertEqual([a.mode for a in result.attempts], [MODE_FRESH, MODE_FIX])
        self.assertIn("Do not start over.", self.engine.calls[1]["prompt"])

    def test_all_attempts_fail_gives_failed_with_records_and_reason(self) -> None:
        self.checker.reports = [FAILING]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual([a.number for a in result.attempts], [1, 2, 3])
        self.assertEqual([a.model_alias for a in result.attempts], ["strong", "strong", "fast"])
        self.assertEqual([a.mode for a in result.attempts], [MODE_FRESH, MODE_FIX, MODE_FIX])
        self.assertTrue(all(a.checks_ok is False and a.failure for a in result.attempts))
        self.assertEqual(result.reason, result.attempts[-1].failure.splitlines()[0])
        self.assertIn("python -m unittest", result.reason)
        self.assertNotIn("\n", result.reason)
        self.assertEqual(len(self.engine.calls), 3)

    def test_reviewer_failure_feeds_the_reasons_into_the_next_brief(self) -> None:
        self.reviewer.verdicts = [
            Verdict(passed=False, reasons=["No retry on timeout", "Backoff is missing"]),
            Verdict(passed=True),
        ]

        result = self.run_task(self.criteria_task())

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual([a.review_ok for a in result.attempts], [False, True])
        self.assertEqual([a.checks_ok for a in result.attempts], [True, True])
        self.assertIn("No retry on timeout", result.attempts[0].failure)
        prompt = self.engine.calls[1]["prompt"]
        self.assertIn("Reviewer findings:\n- No retry on timeout\n- Backoff is missing", prompt)
        self.assertEqual(self.reviewer.calls[1][3], self.task_dir / "attempt-2" / "review")

    def test_reviewer_failure_on_every_attempt_fails_the_task(self) -> None:
        self.reviewer.verdicts = [Verdict(passed=False, reasons=["No retry on timeout"])]

        result = self.run_task(self.criteria_task())

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertIn("No retry on timeout", result.reason)
        # The reviewer is always the model that did not do the work.
        self.assertEqual([call[1] for call in self.reviewer.calls], ["fast", "fast", "strong"])

    def test_multi_line_reviewer_reason_gives_a_one_line_failure_and_reason(self) -> None:
        self.reviewer.verdicts = [Verdict(passed=False, reasons=["\nline one\nline two", "second reason"])]

        result = self.run_task(self.criteria_task())

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "review failed: line one")
        self.assertEqual([a.failure for a in result.attempts], ["review failed: line one"] * 3)
        # The next brief still gets every reason in full.
        self.assertIn("line two", self.engine.calls[1]["prompt"])
        self.assertIn("- second reason", self.engine.calls[1]["prompt"])

    def test_multi_line_check_target_gives_a_one_line_failure_and_reason(self) -> None:
        report = CheckReport([CheckItem("command", "python -c \"import a\nimport b\"", False, "exit code 1")])
        self.checker.reports = [report]
        self.engine.results = [EngineResult(ok=False, text="", raw_stdout="noise", returncode=4)]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_FAILED)
        expected = "agent exited with code 4; check failed: command python -c \"import a"
        self.assertEqual(result.reason, expected)
        self.assertEqual([a.failure for a in result.attempts], [expected] * 3)
        self.assertIn(report.summary(), self.engine.calls[1]["prompt"])

    # ---- engine failures ------------------------------------------------------

    def test_engine_failure_still_passes_when_the_checks_pass(self) -> None:
        self.engine.results = [EngineResult(ok=False, text="", returncode=1)]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(len(result.attempts), 1)
        self.assertFalse(result.attempts[0].engine_ok)
        self.assertIs(result.attempts[0].checks_ok, True)
        self.assertEqual(len(self.checker.calls), 1)

    def test_engine_failure_still_passes_when_the_review_passes(self) -> None:
        self.engine.results = [EngineResult(ok=False, text="", returncode=1)]
        self.checker.reports = [CheckReport()]

        result = self.run_task(self.criteria_task())

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(len(self.reviewer.calls), 1)

    def test_engine_failure_with_nothing_verified_never_counts_as_passed(self) -> None:
        # Review Focus 2: no deliverables, checks or criteria, so nothing proves the work was done.
        self.engine.results = [EngineResult(ok=False, text="", raw_stdout="garbage {", returncode=3)]
        self.checker.reports = [CheckReport()]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(len(result.attempts), 3)
        self.assertTrue(all(not a.engine_ok and a.failure for a in result.attempts))
        self.assertIn("exit", result.reason)
        self.assertIn("3", result.reason)
        # Every attempt hands the engine a folder to save the raw output in.
        self.assertEqual(
            [call["log_dir"] for call in self.engine.calls],
            [self.task_dir / ("attempt-%d" % n) for n in (1, 2, 3)],
        )
        self.assertIn("garbage {", self.engine.calls[1]["prompt"])

    def test_agent_that_never_started_never_counts_as_passed_even_when_checks_pass(self) -> None:
        # Review Focus 2: checks that were green before any work prove nothing when the agent did not run.
        self.engine.results = [EngineResult(ok=False, text="", error="could not start:\nopencode not found")]

        result = self.run_task(self.criteria_task())

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(len(result.attempts), 3)
        self.assertTrue(all(not a.engine_ok and a.checks_ok is True for a in result.attempts))
        self.assertTrue(all("opencode not found" in a.failure for a in result.attempts))
        self.assertIn("agent could not run", result.reason)
        self.assertIn("opencode not found", result.reason)
        self.assertNotIn("\n", result.reason)
        self.assertEqual(len(self.checker.calls), 3)  # the checks still run and are saved
        self.assertEqual(self.reviewer.calls, [])  # there is no work to review
        self.assertTrue(all(a.review_ok is None for a in result.attempts))
        self.assertIn("agent could not run", self.engine.calls[1]["prompt"])

    def test_agent_with_an_error_set_fails_even_when_the_result_says_ok(self) -> None:
        # Decision D4: EngineResult.error set fails the attempt, whatever the checks say.
        self.engine.results = [EngineResult(ok=True, text="DONE", returncode=0, error="opencode not found")]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(len(result.attempts), 3)
        self.assertTrue(all(not a.engine_ok and a.checks_ok is True for a in result.attempts))
        self.assertEqual(result.reason, "agent could not run: opencode not found")
        self.assertIn("agent could not run: opencode not found", self.engine.calls[1]["prompt"])

    def test_agent_that_never_started_then_a_good_attempt_passes(self) -> None:
        self.engine.results = [
            EngineResult(ok=False, text="", error="opencode: command not found"),
            EngineResult(ok=True, text="DONE", returncode=0),
        ]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual([a.engine_ok for a in result.attempts], [False, True])
        self.assertIn("opencode: command not found", result.attempts[0].failure)
        self.assertEqual(result.attempts[1].failure, "")

    def test_engine_failure_is_described_in_the_next_brief(self) -> None:
        self.engine.results = [
            EngineResult(ok=False, text="", raw_stdout="x" * 5000 + "LAST LINE", raw_stderr="boom", returncode=2),
            EngineResult(ok=False, text="", timed_out=True),
            EngineResult(ok=False, text="", error="opencode: command not found"),
        ]
        self.checker.reports = [FAILING]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_FAILED)
        second, third = self.engine.calls[1]["prompt"], self.engine.calls[2]["prompt"]
        self.assertIn("exited with code 2", second)
        self.assertIn("LAST LINE", second)
        self.assertIn("boom", second)
        self.assertNotIn("x" * 5000, second)  # only the tail of the output
        self.assertIn(FAILING.summary(), second)
        self.assertIn("timed out after 1800s", third)
        self.assertIn("exited with code 2", result.attempts[0].failure)
        self.assertIn("timed out", result.attempts[1].failure)
        self.assertIn("opencode: command not found", result.attempts[2].failure)
        self.assertNotIn("\n", result.reason)

    def test_blank_agent_text_does_not_hide_the_raw_output_in_the_feedback(self) -> None:
        self.engine.results = [
            EngineResult(ok=False, text=" \n\t", raw_stdout="OOM killed\n", raw_stderr="", returncode=137)
        ]
        self.checker.reports = [FAILING]

        self.run_task()

        second = self.engine.calls[1]["prompt"]
        self.assertIn("agent exited with code 137", second)
        self.assertIn("OOM killed", second)

    # ---- errors ---------------------------------------------------------------

    def test_collaborator_exception_gives_error_status_with_the_message(self) -> None:
        self.checker.reports = [RuntimeError("disk is full")]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("disk is full", result.reason)
        self.assertEqual(len(result.attempts), 1)
        self.assertIn("disk is full", result.attempts[0].failure)

    def test_engine_exception_gives_error_status(self) -> None:
        self.engine.results = [LlmManagerError("engine command is not configured")]

        result = self.run_task()

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertEqual(result.reason, "engine command is not configured")

    def test_git_refusal_on_model_switch_gives_error_status(self) -> None:
        self.git = FakeGit(discard_error=GitError("refusing to discard changes outside a llmmanager/ branch"))
        self.checker.reports = [FAILING]

        result = self.run_task(site_overrides={"limits": {"attempt_order": ["strong", "fast"], "max_attempts": 2}})

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("refusing to discard", result.reason)
        self.assertEqual(len(self.engine.calls), 1)
        self.assertEqual(len(result.attempts), 1)

    def test_keyboard_interrupt_is_not_swallowed(self) -> None:
        self.engine.results = [KeyboardInterrupt()]

        with self.assertRaises(KeyboardInterrupt):
            self.run_task()


class StrategyLookupTest(unittest.TestCase):
    def test_get_strategy_returns_the_modules_execute(self) -> None:
        self.assertIs(get_strategy("single"), single.execute)

    def test_unknown_names_raise(self) -> None:
        for name in ("nope", "", "__init__", "single.execute", "../site", "os"):
            with self.subTest(name=name):
                with self.assertRaises(LlmManagerError) as caught:
                    get_strategy(name)
                self.assertIn("unknown strategy: %s" % name, str(caught.exception))

    def test_task_workdir(self) -> None:
        default = Path("base") / "folder"
        absolute = Path(tempfile.gettempdir()).resolve() / "elsewhere"

        self.assertEqual(task_workdir(Task(id="t", title="t", goal="g"), default), default)
        self.assertEqual(
            task_workdir(Task(id="t", title="t", goal="g", workdir=Path("sub")), default), default / "sub"
        )
        self.assertEqual(task_workdir(Task(id="t", title="t", goal="g", workdir=absolute), default), absolute)


if __name__ == "__main__":
    unittest.main()
