"""Tests for the refine strategy (draft, critique by the opposite model, fix, repeat)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from llmmanager.brief import REVIEW_FORMAT
from llmmanager.contracts import (
    AGENT_REVIEWER,
    AGENT_WORKER,
    MODE_FIX,
    MODE_FRESH,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_REFINE,
    CheckItem,
    CheckReport,
    EngineResult,
    RunContext,
    Task,
)
from llmmanager.strategies import refine
from tests.support import make_site

PASS_TEXT = "BLOCKING DEFECTS\nnone\n\nREASONS:\n- no blocking defect\nVERDICT: PASS\n"


def fail_text(*reasons: str) -> str:
    lines = ["BLOCKING DEFECTS"] + list(reasons) + ["", "REASONS:"]
    lines += ["- %s" % reason for reason in reasons]
    return "\n".join(lines + ["VERDICT: FAIL", ""])


def said(text: str) -> EngineResult:
    return EngineResult(ok=True, text=text, raw_stdout=text, returncode=0)


def checks_ok() -> CheckReport:
    return CheckReport([CheckItem("command", "python -m unittest", True)])


def checks_bad() -> CheckReport:
    return CheckReport([CheckItem("command", "python -m unittest", False, "exit code 1\nAssertionError: 2 != 3")])


class FakeEngine:
    """Answers worker calls (DONE unless scripted) and critic calls from scripts (the last entry repeats)."""

    def __init__(self, critiques: list[Any], worker: Any = None) -> None:
        self.critiques = list(critiques)
        self.workers = worker if isinstance(worker, list) else [worker if worker is not None else said("DONE")]
        self.calls: list[dict[str, Any]] = []

    def run_agent(self, **kwargs: Any) -> EngineResult:
        self.calls.append(kwargs)
        script = self.workers if kwargs["agent"] == AGENT_WORKER else self.critiques
        outcome = script[min(len(self.by_agent(kwargs["agent"])), len(script)) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def by_agent(self, agent: str) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["agent"] == agent]


class FakeChecker:
    """Returns scripted check reports (the last entry repeats)."""

    def __init__(self, reports: list[CheckReport]) -> None:
        self.reports = list(reports)
        self.calls: list[Any] = []

    def __call__(self, task: Task, workdir: Path) -> CheckReport:
        self.calls.append((task.id, workdir))
        return self.reports[min(len(self.calls), len(self.reports)) - 1]


def make_task(**overrides: Any) -> Task:
    values: dict[str, Any] = dict(
        id="t1",
        title="Write the summary",
        goal="Summarize the design in summary.md.",
        deliverables=["summary.md"],
        criteria=["Every section of the design is covered."],
        strategy=STRATEGY_REFINE,
    )
    values.update(overrides)
    return Task(**values)


class RefineTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workdir = Path(tmp.name) / "work"
        self.workdir.mkdir()
        self.task_dir = Path(tmp.name) / "run" / "tasks" / "t1"
        self.run_root = Path(tmp.name) / "run"

    def run_refine(self, engine: FakeEngine, checker: Any = None, task: Any = None, site: Any = None):
        self.checker = checker or FakeChecker([checks_ok()])

        def reviewer(*args: Any) -> Any:
            raise AssertionError("refine must not call the cross-review collaborator")

        ctx = RunContext(
            site=site or make_site(),
            engine=engine,
            run_id="20261130-120000",
            run_dir=self.run_root,
            checker=self.checker,
            reviewer=reviewer,
            git_for=lambda workdir: None,
            log=lambda message: None,
        )
        return refine.execute(task or make_task(), ctx, self.workdir, self.task_dir)


class AcceptedOnFirstPassTest(RefineTestCase):
    def test_passes_with_one_worker_and_one_critic_call(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        result = self.run_refine(engine)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.task_id, "t1")
        self.assertEqual(result.strategy, STRATEGY_REFINE)
        self.assertEqual(result.extra["rounds_used"], 1)
        self.assertEqual([call["agent"] for call in engine.calls], [AGENT_WORKER, AGENT_REVIEWER])
        self.assertEqual(len(self.checker.calls), 1)
        self.assertEqual(self.checker.calls[0], ("t1", self.workdir))

    def test_records_one_attempt(self) -> None:
        result = self.run_refine(FakeEngine([said(PASS_TEXT)]))

        self.assertEqual(len(result.attempts), 1)
        attempt = result.attempts[0]
        self.assertEqual((attempt.number, attempt.model_alias, attempt.mode), (1, "strong", MODE_FRESH))
        self.assertTrue(attempt.engine_ok)
        self.assertTrue(attempt.checks_ok)
        self.assertTrue(attempt.review_ok)
        self.assertEqual(attempt.failure, "")

    def test_worker_call_uses_the_execute_role_and_a_fresh_brief(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine)

        worker = engine.by_agent(AGENT_WORKER)[0]
        self.assertEqual(worker["model_alias"], "strong")
        self.assertEqual(worker["workdir"], self.workdir)
        self.assertEqual(worker["timeout_s"], 1800)
        self.assertEqual(worker["log_dir"], self.task_dir / "attempt-1")
        self.assertIn("You are given one task.", worker["prompt"])
        self.assertIn("Summarize the design in summary.md.", worker["prompt"])
        self.assertNotIn("Failure output from the previous attempt", worker["prompt"])

    def test_critic_call_is_read_only_agent_with_review_timeout(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine)

        critic = engine.by_agent(AGENT_REVIEWER)[0]
        self.assertEqual(critic["workdir"], self.workdir)
        self.assertEqual(critic["timeout_s"], 600)
        self.assertEqual(critic["log_dir"], self.task_dir / "attempt-1" / "critique")

    def test_saves_the_critique_and_the_check_summary(self) -> None:
        self.run_refine(FakeEngine([said(PASS_TEXT)]))

        critique = (self.task_dir / "critique-1.md").read_text(encoding="utf-8")
        self.assertIn("VERDICT: PASS", critique)
        checks = (self.task_dir / "attempt-1" / "checks.txt").read_text(encoding="utf-8")
        self.assertIn("[PASS] command: python -m unittest", checks)

    def test_result_names_the_critique_file_as_an_absolute_path(self) -> None:
        result = self.run_refine(FakeEngine([said(PASS_TEXT)]))

        self.assertEqual(result.extra["critique_files"], [str(self.task_dir / "critique-1.md")])
        self.assertTrue(Path(result.extra["critique_files"][0]).is_absolute())

    def test_critique_file_paths_are_absolute_for_a_relative_task_folder(self) -> None:
        absolute = self.task_dir
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(str(self.run_root.parent))
        self.task_dir = Path("run") / "tasks" / "t1"
        result = self.run_refine(FakeEngine([said(PASS_TEXT)]))

        (saved,) = result.extra["critique_files"]
        self.assertTrue(Path(saved).is_absolute())
        self.assertTrue(Path(saved).samefile(absolute / "critique-1.md"))

    def test_task_without_checks_or_criteria_is_accepted_on_the_critic_alone(self) -> None:
        task = make_task(deliverables=[], criteria=[])
        result = self.run_refine(FakeEngine([said(PASS_TEXT)]), FakeChecker([CheckReport()]), task)

        self.assertEqual(result.status, STATUS_PASSED)


class CritiquePromptTest(RefineTestCase):
    def test_prompt_has_the_task_the_rules_and_the_fixed_ending(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine)
        prompt = engine.by_agent(AGENT_REVIEWER)[0]["prompt"]

        self.assertIn("Summarize the design in summary.md.", prompt)
        self.assertIn("Every section of the design is covered.", prompt)
        self.assertIn("BLOCKING DEFECTS", prompt)
        self.assertIn("NON-BLOCKING REMARKS", prompt)
        self.assertIn("evidence", prompt)
        self.assertIn("PASS means: no blocking defect", prompt)
        self.assertIn(REVIEW_FORMAT, prompt)
        self.assertTrue(prompt.rstrip().endswith("VERDICT: FAIL"))
        self.assertNotIn("{{", prompt)

    def test_prompt_function_matches_what_the_critic_receives(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        task = make_task()
        self.run_refine(engine, task=task)

        self.assertEqual(engine.by_agent(AGENT_REVIEWER)[0]["prompt"], refine.critique_prompt(task))

    def test_placeholder_text_inside_the_task_is_left_as_written(self) -> None:
        task = make_task(goal="Write a template with the placeholders {{format}} and {{task}} in it.")
        prompt = refine.critique_prompt(task)

        self.assertIn("Write a template with the placeholders {{format}} and {{task}} in it.", prompt)
        self.assertEqual(prompt.count(REVIEW_FORMAT), 1)
        self.assertEqual(prompt.count("# Task: Write the summary"), 1)
        self.assertTrue(prompt.rstrip().endswith("VERDICT: FAIL"))


class RejectedThenAcceptedTest(RefineTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.engine = FakeEngine(
            [
                said(fail_text("summary.md skips section 5.7", "summary.md line 3 names the wrong model")),
                said(PASS_TEXT),
            ]
        )
        self.result = self.run_refine(self.engine)

    def test_passes_on_the_second_pass(self) -> None:
        self.assertEqual(self.result.status, STATUS_PASSED)
        self.assertEqual(self.result.extra["rounds_used"], 2)
        self.assertEqual(
            [call["agent"] for call in self.engine.calls],
            [AGENT_WORKER, AGENT_REVIEWER, AGENT_WORKER, AGENT_REVIEWER],
        )

    def test_second_brief_is_fix_mode_with_the_critic_reasons(self) -> None:
        second = self.engine.by_agent(AGENT_WORKER)[1]

        self.assertIn("This is attempt 2.", second["prompt"])
        self.assertIn("Do not start over.", second["prompt"])
        self.assertIn("Failure output from the previous attempt", second["prompt"])
        self.assertIn("- summary.md skips section 5.7", second["prompt"])
        self.assertIn("- summary.md line 3 names the wrong model", second["prompt"])
        self.assertEqual(second["model_alias"], "strong")
        self.assertEqual(second["log_dir"], self.task_dir / "attempt-2")

    def test_passing_checks_are_not_reported_as_a_failure(self) -> None:
        second = self.engine.by_agent(AGENT_WORKER)[1]

        self.assertNotIn("[PASS]", second["prompt"])

    def test_one_attempt_record_per_pass(self) -> None:
        first, second = self.result.attempts

        self.assertEqual((first.number, first.mode, first.checks_ok, first.review_ok), (1, MODE_FRESH, True, False))
        self.assertIn("summary.md skips section 5.7", first.failure)
        self.assertEqual((second.number, second.mode, second.checks_ok, second.review_ok), (2, MODE_FIX, True, True))
        self.assertEqual(second.failure, "")

    def test_each_critique_is_saved(self) -> None:
        self.assertIn("VERDICT: FAIL", (self.task_dir / "critique-1.md").read_text(encoding="utf-8"))
        self.assertIn("VERDICT: PASS", (self.task_dir / "critique-2.md").read_text(encoding="utf-8"))

    def test_result_lists_every_critique_file_in_order(self) -> None:
        self.assertEqual(
            self.result.extra["critique_files"],
            [str(self.task_dir / "critique-1.md"), str(self.task_dir / "critique-2.md")],
        )


class ChecksGateAcceptanceTest(RefineTestCase):
    def test_failing_checks_keep_iterating_even_when_the_critic_passes(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        checker = FakeChecker([checks_bad(), checks_ok()])
        result = self.run_refine(engine, checker)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["rounds_used"], 2)
        first, second = result.attempts
        self.assertEqual((first.checks_ok, first.review_ok), (False, True))
        self.assertIn("checks failed", first.failure)
        self.assertEqual((second.checks_ok, second.review_ok), (True, True))

    def test_the_failing_check_summary_is_the_feedback(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine, FakeChecker([checks_bad(), checks_ok()]))
        second = engine.by_agent(AGENT_WORKER)[1]["prompt"]

        self.assertIn("This is attempt 2.", second)
        self.assertIn("[FAIL] command: python -m unittest", second)
        self.assertIn("AssertionError: 2 != 3", second)
        self.assertNotIn("no blocking defect", second)

    def test_the_critic_still_runs_when_checks_fail(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine, FakeChecker([checks_bad(), checks_ok()]))

        self.assertEqual(len(engine.by_agent(AGENT_REVIEWER)), 2)

    def test_feedback_has_both_the_checks_and_the_critic_reasons(self) -> None:
        engine = FakeEngine([said(fail_text("summary.md is empty")), said(PASS_TEXT)])
        self.run_refine(engine, FakeChecker([checks_bad(), checks_ok()]))
        second = engine.by_agent(AGENT_WORKER)[1]["prompt"]

        self.assertIn("[FAIL] command: python -m unittest", second)
        self.assertIn("- summary.md is empty", second)

    def test_checks_never_passing_fails_the_task(self) -> None:
        result = self.run_refine(FakeEngine([said(PASS_TEXT)]), FakeChecker([checks_bad()]))

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertIn("checks failed", result.reason)


class RoundsTest(RefineTestCase):
    def test_exhausted_rounds_fail_after_three_passes_by_default(self) -> None:
        engine = FakeEngine([said(fail_text("summary.md skips section 5.7"))])
        result = self.run_refine(engine)

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.strategy, STRATEGY_REFINE)
        self.assertEqual(len(engine.by_agent(AGENT_WORKER)), 3)
        self.assertEqual(len(engine.by_agent(AGENT_REVIEWER)), 3)
        self.assertEqual([attempt.number for attempt in result.attempts], [1, 2, 3])
        self.assertEqual([attempt.mode for attempt in result.attempts], [MODE_FRESH, MODE_FIX, MODE_FIX])
        self.assertEqual([attempt.review_ok for attempt in result.attempts], [False, False, False])
        self.assertEqual(result.extra["rounds_used"], 3)
        self.assertIn("summary.md skips section 5.7", result.reason)
        self.assertNotIn("\n", result.reason)

    def test_rounds_option_limits_the_passes(self) -> None:
        engine = FakeEngine([said(fail_text("still wrong"))])
        result = self.run_refine(engine, task=make_task(options={"rounds": "2"}))

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(len(engine.by_agent(AGENT_WORKER)), 2)
        self.assertEqual(result.extra["rounds_used"], 2)

    def test_rounds_option_allows_more_passes(self) -> None:
        critiques = [said(fail_text("still wrong"))] * 4 + [said(PASS_TEXT)]
        engine = FakeEngine(critiques)
        result = self.run_refine(engine, task=make_task(options={"rounds": "5"}))

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["rounds_used"], 5)

    def test_one_round_means_no_fix_pass(self) -> None:
        engine = FakeEngine([said(fail_text("still wrong"))])
        result = self.run_refine(engine, task=make_task(options={"rounds": "1"}))

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(len(engine.calls), 2)

    def test_rounds_option_may_be_an_int(self) -> None:
        engine = FakeEngine([said(fail_text("still wrong"))])
        result = self.run_refine(engine, task=make_task(options={"rounds": 2}))

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(len(engine.by_agent(AGENT_WORKER)), 2)
        self.assertEqual(result.extra["rounds_used"], 2)


class CriticModelTest(RefineTestCase):
    def test_critic_runs_on_the_opposite_model(self) -> None:
        engine = FakeEngine([said(fail_text("still wrong")), said(PASS_TEXT)])
        self.run_refine(engine)

        self.assertEqual([call["model_alias"] for call in engine.by_agent(AGENT_WORKER)], ["strong", "strong"])
        self.assertEqual([call["model_alias"] for call in engine.by_agent(AGENT_REVIEWER)], ["fast", "fast"])

    def test_critic_is_strong_when_the_fast_model_executes(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        result = self.run_refine(engine, site=make_site({"roles": {"execute": "fast"}}))

        self.assertEqual(engine.by_agent(AGENT_WORKER)[0]["model_alias"], "fast")
        self.assertEqual(engine.by_agent(AGENT_REVIEWER)[0]["model_alias"], "strong")
        self.assertEqual(result.attempts[0].model_alias, "fast")

    def test_critic_is_the_review_role_model_when_that_role_is_pinned(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine, site=make_site({"roles": {"review": "strong"}}))

        self.assertEqual(engine.by_agent(AGENT_WORKER)[0]["model_alias"], "strong")
        self.assertEqual(engine.by_agent(AGENT_REVIEWER)[0]["model_alias"], "strong")

    def test_critic_never_thinks_even_on_a_model_that_can_toggle(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine, site=make_site({"roles": {"execute": "fast"}}))

        critic = engine.by_agent(AGENT_REVIEWER)[0]
        self.assertEqual(critic["model_alias"], "strong")
        self.assertEqual(critic.get("variant", ""), "")

    def test_worker_thinks_when_its_model_can_toggle_thinking(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine)

        self.assertEqual(engine.by_agent(AGENT_WORKER)[0].get("variant"), "think")

    def test_worker_sends_no_variant_when_its_model_cannot_toggle(self) -> None:
        engine = FakeEngine([said(PASS_TEXT)])
        self.run_refine(engine, site=make_site({"roles": {"execute": "fast"}}))

        self.assertEqual(engine.by_agent(AGENT_WORKER)[0].get("variant", ""), "")


class CriticOutputTest(RefineTestCase):
    def test_malformed_verdict_counts_as_fail_with_a_fixed_reason(self) -> None:
        engine = FakeEngine([said("Looks fine to me."), said(PASS_TEXT)])
        result = self.run_refine(engine)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["rounds_used"], 2)
        self.assertFalse(result.attempts[0].review_ok)
        self.assertIn("critique had no verdict", result.attempts[0].failure)
        self.assertIn("critique had no verdict", engine.by_agent(AGENT_WORKER)[1]["prompt"])

    def test_malformed_verdict_every_round_fails_the_task(self) -> None:
        result = self.run_refine(FakeEngine([said("")]))

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertIn("critique had no verdict", result.reason)

    def test_verdict_is_read_from_raw_stdout_when_the_text_has_none(self) -> None:
        raw = '{"part": "REASONS:\\n- no blocking defect\\nVERDICT: PASS"}'
        engine = FakeEngine([EngineResult(ok=True, text="", raw_stdout=raw, returncode=0)])
        result = self.run_refine(engine)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertIn("VERDICT: PASS", (self.task_dir / "critique-1.md").read_text(encoding="utf-8"))

    def test_fail_reasons_are_read_from_raw_stdout_too(self) -> None:
        raw = '{"part": "REASONS:\\n- summary.md is empty\\nVERDICT: FAIL"}'
        engine = FakeEngine([EngineResult(ok=True, text="thinking...", raw_stdout=raw, returncode=0), said(PASS_TEXT)])
        self.run_refine(engine)

        self.assertIn("- summary.md is empty", engine.by_agent(AGENT_WORKER)[1]["prompt"])

    def test_format_text_echoed_in_raw_stdout_is_not_a_verdict(self) -> None:
        # The agent read the brief back (a tool result in the JSON lines) and then gave no verdict.
        raw = json.dumps({"type": "tool", "output": refine.critique_prompt(make_task())}) + "\n"
        raw += json.dumps({"type": "text", "text": "Looks fine to me."}) + "\n"
        echoed = EngineResult(ok=True, text="Looks fine to me.", raw_stdout=raw, returncode=0)
        engine = FakeEngine([echoed, said(PASS_TEXT)])
        result = self.run_refine(engine)

        self.assertFalse(result.attempts[0].review_ok)
        self.assertEqual(result.attempts[0].failure, "critic: critique had no verdict")
        second = engine.by_agent(AGENT_WORKER)[1]["prompt"]
        self.assertIn("- critique had no verdict", second)
        self.assertNotIn("<one reason per line>", second)
        self.assertEqual((self.task_dir / "critique-1.md").read_bytes(), b"Looks fine to me.\n")

    def test_format_text_echoed_in_the_reply_is_not_a_verdict(self) -> None:
        reply = "I will follow these instructions.\n\n" + refine.critique_prompt(make_task())
        result = self.run_refine(FakeEngine([said(reply)]), task=make_task(options={"rounds": "1"}))

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "critic: critique had no verdict")

    def test_a_verdict_given_after_the_echoed_format_still_counts(self) -> None:
        passed = self.run_refine(FakeEngine([said(REVIEW_FORMAT + "\n\n" + PASS_TEXT)]))
        self.assertEqual(passed.status, STATUS_PASSED)

        raw = json.dumps({"output": REVIEW_FORMAT}) + "\n" + json.dumps({"text": fail_text("summary.md is empty")})
        failed = EngineResult(ok=True, text="", raw_stdout=raw, returncode=0)
        result = self.run_refine(FakeEngine([failed]), task=make_task(options={"rounds": "1"}))
        self.assertEqual(result.reason, "critic: summary.md is empty")

    def test_pass_without_a_reasons_block_is_accepted(self) -> None:
        engine = FakeEngine([said("BLOCKING DEFECTS\nnone\n\nVERDICT: PASS\n")])
        result = self.run_refine(engine)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["rounds_used"], 1)
        self.assertTrue(result.attempts[0].review_ok)

    def test_pass_without_reasons_after_the_echoed_brief_is_accepted(self) -> None:
        reply = refine.critique_prompt(make_task()) + "\n\nBLOCKING DEFECTS\nnone\n\nVERDICT: PASS\n"
        result = self.run_refine(FakeEngine([said(reply)]))

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["rounds_used"], 1)

    def test_fail_after_the_echoed_brief_never_reports_the_placeholder(self) -> None:
        brief = refine.critique_prompt(make_task())
        bare = said(brief + "\n\nBLOCKING DEFECTS\nsummary.md is empty\n\nVERDICT: FAIL\n")
        reasoned = said(brief + "\n\n" + fail_text("summary.md skips section 5.7"))
        engine = FakeEngine([bare, reasoned, said(PASS_TEXT)])
        result = self.run_refine(engine)

        self.assertEqual(result.attempts[0].failure, "critic: %s" % refine.NO_REASONS)
        self.assertEqual(result.attempts[1].failure, "critic: summary.md skips section 5.7")
        for call in engine.by_agent(AGENT_WORKER)[1:]:
            self.assertNotIn("<one reason per line>", call["prompt"])
        third = engine.by_agent(AGENT_WORKER)[2]["prompt"]
        self.assertTrue(third.rstrip().endswith("Critic findings (blocking defects):\n- summary.md skips section 5.7"))

    def test_fail_without_reasons_still_gives_the_worker_feedback(self) -> None:
        engine = FakeEngine([said("VERDICT: FAIL"), said(PASS_TEXT)])
        self.run_refine(engine)
        second = engine.by_agent(AGENT_WORKER)[1]["prompt"]

        self.assertIn("Failure output from the previous attempt", second)
        self.assertIn("gave no reasons", second)

    def test_a_critic_run_that_failed_never_counts_as_pass(self) -> None:
        timed_out = EngineResult(ok=False, text=PASS_TEXT, raw_stdout=PASS_TEXT, timed_out=True)
        crashed = EngineResult(ok=False, text=PASS_TEXT, raw_stdout=PASS_TEXT, returncode=3)
        engine = FakeEngine([timed_out, crashed, said(PASS_TEXT)])
        result = self.run_refine(engine)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual([attempt.review_ok for attempt in result.attempts], [False, False, True])
        self.assertIn("timed out", result.attempts[0].failure)
        self.assertIn("exit code 3", result.attempts[1].failure)

    def test_saved_critique_prefers_the_readable_text_when_nothing_has_a_verdict(self) -> None:
        engine = FakeEngine([EngineResult(ok=True, text="Looks fine to me.", raw_stdout='{"part": "Looks fine"}')])
        self.run_refine(engine, task=make_task(options={"rounds": "1"}))

        self.assertEqual((self.task_dir / "critique-1.md").read_bytes(), b"Looks fine to me.\n")

    def test_empty_critic_output_is_still_saved(self) -> None:
        engine = FakeEngine([EngineResult(ok=False, text="", error="cannot start opencode")])
        result = self.run_refine(engine, task=make_task(options={"rounds": "1"}))

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertIn("cannot start opencode", result.reason)
        self.assertTrue((self.task_dir / "critique-1.md").is_file())


class WorkerOutcomeTest(RefineTestCase):
    def test_worker_process_failure_does_not_block_acceptance(self) -> None:
        worker = EngineResult(ok=False, text="", returncode=1)
        result = self.run_refine(FakeEngine([said(PASS_TEXT)], worker=worker))

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertFalse(result.attempts[0].engine_ok)

    def test_worker_that_could_not_start_fails_the_pass_whatever_the_checks_say(self) -> None:
        worker = EngineResult(ok=False, text="", error="command not found: opencode")
        engine = FakeEngine([said(PASS_TEXT)], worker=worker)
        result = self.run_refine(engine)

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.extra["rounds_used"], 3)
        self.assertEqual(result.reason, "agent could not start: command not found: opencode")
        for attempt in result.attempts:
            self.assertFalse(attempt.engine_ok)
            self.assertIsNone(attempt.checks_ok)
            self.assertIsNone(attempt.review_ok)
            self.assertEqual(attempt.failure, "agent could not start: command not found: opencode")

    def test_nothing_is_checked_or_criticized_when_the_worker_could_not_start(self) -> None:
        worker = EngineResult(ok=False, text="", error="command not found: opencode")
        engine = FakeEngine([said(PASS_TEXT)], worker=worker)
        result = self.run_refine(engine)

        self.assertEqual(engine.by_agent(AGENT_REVIEWER), [])
        self.assertEqual(self.checker.calls, [])
        self.assertEqual(result.extra["critique_files"], [])
        self.assertIn("could not start", engine.by_agent(AGENT_WORKER)[1]["prompt"])

    def test_earlier_findings_stay_the_feedback_after_a_pass_that_could_not_start(self) -> None:
        not_started = EngineResult(ok=False, text="", error="command not found: opencode")
        engine = FakeEngine(
            [said(fail_text("summary.md is empty")), said(PASS_TEXT)], worker=[said("DONE"), not_started, said("DONE")]
        )
        result = self.run_refine(engine)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual([attempt.review_ok for attempt in result.attempts], [False, None, True])
        self.assertIn("- summary.md is empty", engine.by_agent(AGENT_WORKER)[2]["prompt"])
        self.assertEqual(
            result.extra["critique_files"],
            [str(self.task_dir / "critique-1.md"), str(self.task_dir / "critique-3.md")],
        )

    def test_critique_files_are_reported_when_a_collaborator_breaks(self) -> None:
        class BrokenChecker(FakeChecker):
            def __call__(self, task: Task, workdir: Path) -> CheckReport:
                if self.calls:
                    raise OSError("disk full")
                return super().__call__(task, workdir)

        result = self.run_refine(FakeEngine([said(fail_text("still wrong"))]), BrokenChecker([checks_ok()]))

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertEqual(result.extra["critique_files"], [str(self.task_dir / "critique-1.md")])

    def test_collaborator_exception_gives_error_status(self) -> None:
        result = self.run_refine(FakeEngine([said(PASS_TEXT)], worker=RuntimeError("engine exploded")))

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertEqual(result.strategy, STRATEGY_REFINE)
        self.assertIn("engine exploded", result.reason)

    def test_checker_exception_keeps_the_earlier_attempts(self) -> None:
        class BrokenChecker(FakeChecker):
            def __call__(self, task: Task, workdir: Path) -> CheckReport:
                if self.calls:
                    raise OSError("disk full")
                return super().__call__(task, workdir)

        engine = FakeEngine([said(fail_text("still wrong"))])
        result = self.run_refine(engine, BrokenChecker([checks_ok()]))

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("disk full", result.reason)
        self.assertEqual(len(result.attempts), 1)

    def test_keyboard_interrupt_is_not_swallowed(self) -> None:
        with self.assertRaises(KeyboardInterrupt):
            self.run_refine(FakeEngine([said(PASS_TEXT)], worker=KeyboardInterrupt()))


if __name__ == "__main__":
    unittest.main()
