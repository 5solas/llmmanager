"""Tests for the panel strategy (W1-14)."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from llmmanager.contracts import (
    AGENT_REVIEWER,
    AGENT_WORKER,
    MODE_FIX,
    MODE_FRESH,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_PANEL,
    CheckItem,
    CheckReport,
    EngineResult,
    RunContext,
    Task,
)
from llmmanager.strategies import panel
from tests.fakes.unused_git import UnusedGitMethods
from tests.support import make_site

PASS_TEXT = "Looks right.\nREASONS:\n- matches the goal\nVERDICT: PASS"
FIX_MARK = "Do not start over"  # only in a MODE_FIX brief
FRESH_RETRY_MARK = "was removed"  # only in a MODE_FRESH brief of a later attempt


def fail_text(*reasons):
    return "REASONS:\n%s\nVERDICT: FAIL" % "\n".join("- %s" % reason for reason in reasons)


def scripted(script):
    """Lens responder: per lens name a list of outputs, used in order; the last one repeats."""
    lock = threading.Lock()

    def respond(call):
        with lock:
            outputs = script.get(call["lens"])
            if not outputs:
                return PASS_TEXT
            return outputs.pop(0) if len(outputs) > 1 else outputs[0]

    return respond


class FakeEngine:
    """Thread-safe engine: records every call and the highest number of simultaneous calls."""

    def __init__(self, worker=None, lens=None, delay=0.0):
        self.calls = []
        self.max_active = 0
        self._active = 0
        self._lock = threading.Lock()
        self._worker = worker or (lambda call: EngineResult(ok=True, text="DONE"))
        self._lens = lens or (lambda call: PASS_TEXT)
        self._delay = delay

    def run_agent(self, *, agent, model_alias, prompt, workdir, timeout_s, log_dir=None, variant=""):
        found = re.search(r"^Your lens: (.+)$", prompt, re.MULTILINE)
        call = {
            "agent": agent,
            "model": model_alias,
            "prompt": prompt,
            "workdir": workdir,
            "timeout_s": timeout_s,
            "log_dir": log_dir,
            "variant": variant,
            "lens": found.group(1) if found else "",
        }
        with self._lock:
            self.calls.append(call)
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        try:
            if self._delay:
                time.sleep(self._delay)
            out = self._worker(call) if agent == AGENT_WORKER else self._lens(call)
            return out if isinstance(out, EngineResult) else EngineResult(ok=True, text=out)
        finally:
            with self._lock:
                self._active -= 1

    def of(self, agent):
        return [call for call in self.calls if call["agent"] == agent]


class FakeChecker:
    """Returns the given reports in order; the last one repeats. No reports: always passes."""

    def __init__(self, *reports):
        self.reports = list(reports)
        self.calls = []

    def __call__(self, task, workdir):
        self.calls.append(workdir)
        if not self.reports:
            return CheckReport([CheckItem("command", "python -m unittest", True)])
        return self.reports.pop(0) if len(self.reports) > 1 else self.reports[0]


class FakeGit(UnusedGitMethods):
    def __init__(self):
        self.calls = []

    def save_patch(self, dest, base=None):
        self.calls.append(("save_patch", dest))
        return True

    def discard_changes(self):
        self.calls.append(("discard_changes",))


def failing_report(detail="AssertionError: 1 != 2"):
    return CheckReport(
        [
            CheckItem("deliverable", "out.txt", True),
            CheckItem("command", "python -m unittest", False, detail),
        ]
    )


def no_reviewer(*args):
    raise AssertionError("the panel strategy must not call ctx.reviewer")


class PanelTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="llmm-panel-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.workdir = self.tmp / "work"
        self.workdir.mkdir()
        self.task_dir = self.tmp / "run" / "tasks" / "t1"

    def task(self, **overrides):
        values: dict[str, Any] = dict(
            id="t1", title="Add parser", goal="Write the parser.", checks=["python -m unittest"]
        )
        values.update(overrides)
        return Task(**values)

    def ctx(self, engine, checker=None, git=None, limits=None):
        return RunContext(
            site=make_site({"limits": limits or {}}),
            engine=engine,
            run_id="20261130-000000",
            run_dir=self.tmp / "run",
            checker=checker or FakeChecker(),
            reviewer=no_reviewer,
            git_for=lambda workdir: git,
            log=lambda message: None,
        )

    def execute(self, task, ctx):
        return panel.execute(task, ctx, self.workdir, self.task_dir)


class RunPanelTests(PanelTestCase):
    def test_all_lenses_pass(self):
        engine = FakeEngine()
        ok, reasons, text = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertTrue(ok)
        self.assertEqual(reasons, [])
        self.assertIn("correctness", text)
        calls = sorted(engine.calls, key=lambda call: str(call["log_dir"]))
        self.assertEqual([call["lens"] for call in calls], ["correctness", "edge-cases", "simplicity"])
        self.assertEqual([call["agent"] for call in calls], [AGENT_REVIEWER] * 3)
        self.assertEqual([call["model"] for call in calls], ["strong", "fast", "strong"])
        self.assertEqual([call["timeout_s"] for call in calls], [600] * 3)
        self.assertEqual([call["variant"] for call in calls], [""] * 3)  # thinking is for workers only
        self.assertEqual([call["workdir"] for call in calls], [self.workdir] * 3)
        self.assertEqual(len(set(call["log_dir"] for call in calls)), 3)

    def test_prompt_has_task_lens_instruction_and_review_format(self):
        engine = FakeEngine()
        panel.run_panel(self.task(criteria=["Handles empty input"]), self.ctx(engine), self.workdir, self.tmp / "logs")
        prompts = dict((call["lens"], call["prompt"]) for call in engine.calls)
        for lens, prompt in prompts.items():
            self.assertIn("Write the parser.", prompt)
            self.assertIn("Handles empty input", prompt)
            self.assertIn(panel.LENS_INSTRUCTIONS[lens], prompt)
            self.assertIn("VERDICT: PASS", prompt)
            self.assertNotIn("{{", prompt)
        self.assertNotEqual(prompts["correctness"], prompts["simplicity"])

    def test_one_lens_fails_merges_only_its_reasons(self):
        engine = FakeEngine(lens=scripted({"edge-cases": [fail_text("empty input crashes", "no test for zero")]}))
        ok, reasons, text = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertFalse(ok)
        self.assertEqual(reasons, ["[edge-cases] empty input crashes", "[edge-cases] no test for zero"])
        self.assertIn("empty input crashes", text)

    def test_custom_lenses(self):
        engine = FakeEngine()
        task = self.task(options={"lenses": " security , Simplicity,, naming "})
        ok, _, text = panel.run_panel(task, self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertTrue(ok)
        prompts = dict((call["lens"], call["prompt"]) for call in engine.calls)
        self.assertEqual(sorted(prompts), ["Simplicity", "naming", "security"])
        self.assertIn("Review with a focus on security.", prompts["security"])
        self.assertIn("Review with a focus on naming.", prompts["naming"])
        self.assertIn(panel.LENS_INSTRUCTIONS["simplicity"], prompts["Simplicity"])
        self.assertNotIn("correctness", text)

    def test_empty_lenses_option_uses_defaults(self):
        engine = FakeEngine()
        panel.run_panel(self.task(options={"lenses": " , "}), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertEqual(sorted(call["lens"] for call in engine.calls), ["correctness", "edge-cases", "simplicity"])

    def test_lenses_option_that_is_not_a_string(self):
        engine = FakeEngine()
        panel.run_panel(self.task(options={"lenses": 7}), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertEqual([call["lens"] for call in engine.calls], ["7"])

    def test_pass_without_a_reasons_block_counts(self):
        engine = FakeEngine(lens=lambda call: "No blocking problem through this lens.\nVERDICT: PASS")
        ok, reasons, text = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertTrue(ok)
        self.assertEqual(reasons, [])
        self.assertNotIn("FAIL", text)

    def test_malformed_lens_output_is_a_fail(self):
        engine = FakeEngine(lens=scripted({"simplicity": ["I think it is fine."]}))
        ok, reasons, text = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertFalse(ok)
        self.assertEqual(len(reasons), 1)
        self.assertIn("[simplicity]", reasons[0])
        self.assertIn("no verdict", reasons[0])
        self.assertIn("FAIL", text)

    def test_lens_that_timed_out_without_a_verdict_says_so(self):
        timed_out = EngineResult(ok=False, text="", timed_out=True)
        engine = FakeEngine(lens=scripted({"correctness": [timed_out]}))
        ok, reasons, _ = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertFalse(ok)
        self.assertIn("timed out", reasons[0])

    def test_lens_whose_process_failed_is_a_fail_whatever_it_printed(self):
        task = self.task(options={"lenses": "correctness"})
        for number, (outcome, expected) in enumerate(
            (
                (EngineResult(ok=False, text=PASS_TEXT, timed_out=True), "The reviewer timed out."),
                (EngineResult(ok=False, text=PASS_TEXT, returncode=2), "The reviewer exited with code 2."),
                (
                    EngineResult(ok=False, text="", raw_stdout=PASS_TEXT, error="opencode\nnot found"),
                    "The reviewer could not run: opencode not found",
                ),
                # An error means the reviewer never started, whatever ``ok`` says.
                (
                    EngineResult(ok=True, text=PASS_TEXT, error="opencode\nnot found"),
                    "The reviewer could not run: opencode not found",
                ),
            )
        ):
            engine = FakeEngine(lens=lambda call, outcome=outcome: outcome)
            log_dir = self.tmp / ("logs%d" % number)
            ok, reasons, text = panel.run_panel(task, self.ctx(engine), self.workdir, log_dir)
            self.assertFalse(ok, expected)
            self.assertEqual(reasons, ["[correctness] " + expected])
            self.assertIn("판정: FAIL", text)
            self.assertNotIn("matches the goal", text)

    def test_verdict_is_read_from_raw_stdout_when_text_has_none(self):
        raw = EngineResult(ok=True, text="", raw_stdout='{"text":"REASONS:\\n- fine\\nVERDICT: PASS"}')
        engine = FakeEngine(lens=lambda call: raw)
        ok, reasons, _ = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_format_echoed_in_raw_stdout_is_not_a_verdict(self):
        # The reviewer read the brief back (a tool result in the JSON lines) and then gave no verdict.
        def echoing(call):
            raw = json.dumps({"tool": "read", "output": call["prompt"]}) + "\n"
            raw += json.dumps({"text": "I think the work is fine."}) + "\n"
            return EngineResult(ok=True, text="I think the work is fine.", raw_stdout=raw)

        log_dir = self.tmp / "logs"
        ok, reasons, text = panel.run_panel(self.task(), self.ctx(FakeEngine(lens=echoing)), self.workdir, log_dir)
        self.assertFalse(ok)
        self.assertEqual(
            reasons,
            ["[%s] no verdict in the reviewer output" % lens for lens in ("correctness", "edge-cases", "simplicity")],
        )
        self.assertNotIn("<one reason per line>", text)
        self.assertNotIn("<one reason per line>", (log_dir / "panel.md").read_text(encoding="utf-8"))

    def test_format_echoed_in_the_reply_is_not_a_verdict(self):
        engine = FakeEngine(lens=lambda call: "I will follow these instructions.\n\n" + call["prompt"])
        ok, reasons, _ = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertFalse(ok)
        self.assertEqual(reasons[0], "[correctness] no verdict in the reviewer output")

    def test_a_verdict_given_after_the_echoed_format_still_counts(self):
        def echo_then(reply):
            def respond(call):
                raw = json.dumps({"tool": "read", "output": call["prompt"]}) + "\n" + json.dumps({"text": reply})
                return EngineResult(ok=True, text="", raw_stdout=raw)

            return respond

        engine = FakeEngine(lens=echo_then(PASS_TEXT))
        ok, reasons, _ = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertTrue(ok)
        self.assertEqual(reasons, [])

        engine = FakeEngine(lens=echo_then(fail_text("empty input crashes")))
        task = self.task(options={"lenses": "edge-cases"})
        ok, reasons, _ = panel.run_panel(task, self.ctx(engine), self.workdir, self.tmp / "logs2")
        self.assertFalse(ok)
        self.assertEqual(reasons, ["[edge-cases] empty input crashes"])

        # The reviewer's own verdict has no REASONS block: the placeholder of the echoed format is not its reason.
        engine = FakeEngine(lens=echo_then("The work is fine.\nVERDICT: PASS"))
        ok, reasons, _ = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs3")
        self.assertTrue(ok)
        self.assertEqual(reasons, [])

        engine = FakeEngine(lens=echo_then("The parser is wrong.\nVERDICT: FAIL"))
        ok, reasons, text = panel.run_panel(task, self.ctx(engine), self.workdir, self.tmp / "logs4")
        self.assertFalse(ok)
        self.assertEqual(reasons, ["[edge-cases] the reviewer answered FAIL without giving a reason"])
        self.assertNotIn("<one reason per line>", text)

    def test_fail_without_reasons_still_reports_the_lens(self):
        engine = FakeEngine(lens=scripted({"correctness": ["VERDICT: FAIL"]}))
        ok, reasons, _ = panel.run_panel(self.task(), self.ctx(engine), self.workdir, self.tmp / "logs")
        self.assertFalse(ok)
        self.assertEqual(reasons, ["[correctness] the reviewer answered FAIL without giving a reason"])

    def test_concurrency_limit_respected(self):
        task = self.task(options={"lenses": "a, b, c, d, e"})
        engine = FakeEngine(delay=0.1)
        panel.run_panel(task, self.ctx(engine, limits={"concurrency": 2}), self.workdir, self.tmp / "logs")
        self.assertEqual(len(engine.calls), 5)
        self.assertEqual(engine.max_active, 2)

        engine = FakeEngine(delay=0.02)
        panel.run_panel(task, self.ctx(engine, limits={"concurrency": 1}), self.workdir, self.tmp / "logs1")
        self.assertEqual(engine.max_active, 1)

    def test_lens_exception_starts_no_queued_lens(self):
        def broken(call):
            raise RuntimeError("lens exploded")

        engine = FakeEngine(lens=broken)
        with self.assertRaises(RuntimeError):
            panel.run_panel(self.task(), self.ctx(engine, limits={"concurrency": 1}), self.workdir, self.tmp / "logs")
        self.assertEqual([call["lens"] for call in engine.calls], ["correctness"])

    def test_lens_exception_while_an_earlier_lens_runs_starts_no_queued_lens(self):
        second_failed = threading.Event()

        def respond(call):
            if call["lens"] == "edge-cases":
                second_failed.set()
                raise RuntimeError("lens exploded")
            second_failed.wait(5)  # the first lens is still running when the second one fails
            time.sleep(0.1)
            return PASS_TEXT

        engine = FakeEngine(lens=respond)
        with self.assertRaises(RuntimeError):
            panel.run_panel(self.task(), self.ctx(engine, limits={"concurrency": 2}), self.workdir, self.tmp / "logs")
        self.assertEqual(sorted(call["lens"] for call in engine.calls), ["correctness", "edge-cases"])

    def test_interrupt_in_a_lens_starts_no_queued_lens(self):
        def interrupted(call):
            raise KeyboardInterrupt()

        engine = FakeEngine(lens=interrupted)
        with self.assertRaises(KeyboardInterrupt):
            panel.run_panel(self.task(), self.ctx(engine, limits={"concurrency": 1}), self.workdir, self.tmp / "logs")
        self.assertEqual(len(engine.calls), 1)

    def test_interrupt_while_waiting_starts_no_queued_lens(self):
        # A real Ctrl-C arrives while the main thread waits for the running lenses.
        # The lenses end only after the main thread has handled it (or, when it never does, after 2 seconds).
        if threading.current_thread() is not threading.main_thread():
            self.skipTest("Python handles a signal only in the main thread")
        task = self.task(options={"lenses": "a, b, c, d"})
        for concurrency, expected in ((1, ["a"]), (2, ["a", "b"])):
            handled = threading.Event()
            both_started = threading.Barrier(concurrency)
            sent = []

            def on_interrupt(signum, frame, handled=handled):
                handled.set()
                raise KeyboardInterrupt()

            def slow(call, handled=handled, both_started=both_started, sent=sent):
                try:
                    both_started.wait(2)
                except threading.BrokenBarrierError:
                    pass  # a queued lens started alone: the assertion below reports it
                if call["lens"] == "a" and not sent:
                    sent.append(True)
                    signal.raise_signal(signal.SIGINT)
                handled.wait(2)
                time.sleep(0.1)  # the main thread is leaving run_panel now
                return PASS_TEXT

            engine = FakeEngine(lens=slow)
            ctx = self.ctx(engine, limits={"concurrency": concurrency})
            log_dir = self.tmp / ("logs%d" % concurrency)
            before = signal.signal(signal.SIGINT, on_interrupt)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    panel.run_panel(task, ctx, self.workdir, log_dir)
            finally:
                signal.signal(signal.SIGINT, before)
            self.assertEqual(sorted(call["lens"] for call in engine.calls), expected)
            self.assertFalse((log_dir / "panel.md").exists())

    def test_interrupt_while_waiting_kills_the_running_lenses(self):
        # Leaving the pool waits for the lenses that run. They must be killed, not waited for.
        if threading.current_thread() is not threading.main_thread():
            self.skipTest("Python handles a signal only in the main thread")
        both_started = threading.Barrier(2)
        release = threading.Event()
        self.addCleanup(release.set)
        ended_by_kill = []

        def on_interrupt(signum, frame):
            raise KeyboardInterrupt()

        def blocked(call):
            both_started.wait(5)
            if call["lens"] == "a":
                # In the middle of a wait step of the main thread. An interrupt that lands while it
                # starts a thread or wakes up from a step can come out of CPython as RuntimeError.
                time.sleep(panel.WAIT_STEP_S / 2)
                signal.raise_signal(signal.SIGINT)
            ended_by_kill.append(release.wait(5))  # False: the session ran until it ended by itself
            return PASS_TEXT

        def killed():
            release.set()  # what the kill does: the running sessions end
            time.sleep(0.2)  # the freed threads take the queued lenses now, unless they were told to stop

        engine = FakeEngine(lens=blocked)
        ctx = self.ctx(engine, limits={"concurrency": 2})
        task = self.task(options={"lenses": "a, b, c, d"})
        before = signal.signal(signal.SIGINT, on_interrupt)
        try:
            with mock.patch("llmmanager.proc.kill_all", side_effect=killed) as kill_all:
                with self.assertRaises(KeyboardInterrupt):
                    panel.run_panel(task, ctx, self.workdir, self.tmp / "logs")
        finally:
            signal.signal(signal.SIGINT, before)
        kill_all.assert_called_once_with()
        self.assertEqual(ended_by_kill, [True, True])
        self.assertEqual(sorted(call["lens"] for call in engine.calls), ["a", "b"])

    def test_panel_md_written(self):
        engine = FakeEngine(lens=scripted({"edge-cases": [fail_text("empty input crashes")]}))
        log_dir = self.tmp / "logs" / "panel"
        _, _, text = panel.run_panel(self.task(), self.ctx(engine), self.workdir, log_dir)
        data = (log_dir / "panel.md").read_bytes()
        self.assertNotIn(b"\r", data)
        written = data.decode("utf-8")
        self.assertEqual(written, text)
        self.assertIn("# 패널 리뷰: Add parser", written)
        self.assertIn("종합 판정: 실패", written)
        for lens in ("correctness", "edge-cases", "simplicity"):
            self.assertIn("## 관점: %s" % lens, written)
        section = written.split("## 관점: edge-cases")[1].split("## 관점:")[0]
        self.assertIn("모델: fast", section)
        self.assertIn("판정: FAIL", section)
        self.assertIn("empty input crashes", section)
        first = written.split("## 관점: correctness")[1].split("## 관점:")[0]
        self.assertIn("모델: strong", first)
        self.assertIn("판정: PASS", first)
        self.assertIn("matches the goal", first)


class ExecuteTests(PanelTestCase):
    def test_all_lenses_pass_on_first_attempt(self):
        engine = FakeEngine()
        checker = FakeChecker()
        result = self.execute(self.task(), self.ctx(engine, checker))  # no criteria: the panel still runs
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.strategy, STRATEGY_PANEL)
        self.assertEqual(result.task_id, "t1")
        self.assertEqual(result.reason, "")
        self.assertEqual(len(engine.of(AGENT_WORKER)), 1)
        self.assertEqual(len(engine.of(AGENT_REVIEWER)), 3)
        self.assertEqual(len(result.attempts), 1)
        record = result.attempts[0]
        self.assertEqual((record.number, record.model_alias, record.mode), (1, "strong", MODE_FRESH))
        self.assertEqual((record.engine_ok, record.checks_ok, record.review_ok), (True, True, True))
        self.assertEqual(record.failure, "")
        worker = engine.of(AGENT_WORKER)[0]
        self.assertEqual(worker["timeout_s"], 1800)
        self.assertEqual(worker["workdir"], self.workdir)
        self.assertEqual(worker["log_dir"], self.task_dir / "attempt-1")
        self.assertEqual(worker["variant"], "think")  # strong is a thinking-toggle model
        self.assertIn("Write the parser.", worker["prompt"])
        self.assertEqual(checker.calls, [self.workdir])
        self.assertIn("[PASS]", (self.task_dir / "attempt-1" / "checks.txt").read_text(encoding="utf-8"))
        report = Path(result.extra["panel_file"])
        self.assertEqual(report, self.task_dir / "attempt-1" / "panel" / "panel.md")
        self.assertTrue(report.is_file())

    def test_panel_file_is_an_absolute_path(self):
        os.chdir(str(self.tmp))
        self.addCleanup(os.chdir, str(Path(__file__).resolve().parent))  # runs before the temp folder is removed
        result = panel.execute(self.task(), self.ctx(FakeEngine()), self.workdir, Path("run") / "tasks" / "t1")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertTrue(os.path.isabs(result.extra["panel_file"]))
        self.assertTrue(os.path.isfile(result.extra["panel_file"]))

    def test_failed_lens_reasons_reach_the_next_attempt(self):
        engine = FakeEngine(lens=scripted({"edge-cases": [fail_text("empty input crashes"), PASS_TEXT]}))
        result = self.execute(self.task(), self.ctx(engine))
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(len(result.attempts), 2)
        first, second = result.attempts
        self.assertEqual((first.checks_ok, first.review_ok), (True, False))
        self.assertIn("empty input crashes", first.failure)
        self.assertEqual((second.mode, second.review_ok, second.failure), (MODE_FIX, True, ""))
        briefs = [call["prompt"] for call in engine.of(AGENT_WORKER)]
        self.assertEqual(len(briefs), 2)
        self.assertNotIn("empty input crashes", briefs[0])
        self.assertIn(FIX_MARK, briefs[1])
        self.assertIn("Panel findings:", briefs[1])
        self.assertIn("[edge-cases] empty input crashes", briefs[1])
        self.assertEqual(Path(result.extra["panel_file"]), self.task_dir / "attempt-2" / "panel" / "panel.md")

    def test_checks_failing_skips_the_panel_and_feeds_the_summary_back(self):
        engine = FakeEngine()
        checker = FakeChecker(failing_report(), CheckReport([CheckItem("command", "python -m unittest", True)]))
        result = self.execute(self.task(), self.ctx(engine, checker))
        self.assertEqual(result.status, STATUS_PASSED)
        first, second = result.attempts
        self.assertEqual((first.checks_ok, first.review_ok), (False, None))
        self.assertIn("python -m unittest", first.failure)
        self.assertEqual(len(engine.of(AGENT_REVIEWER)), 3)  # only the second attempt was reviewed
        second_brief = engine.of(AGENT_WORKER)[1]["prompt"]
        self.assertIn("[FAIL] command: python -m unittest", second_brief)
        self.assertIn("AssertionError: 1 != 2", second_brief)
        self.assertIn("AssertionError", (self.task_dir / "attempt-1" / "checks.txt").read_text(encoding="utf-8"))
        self.assertEqual(second.mode, MODE_FIX)

    def test_all_attempts_fail(self):
        engine = FakeEngine(lens=scripted({"correctness": ["no verdict here"]}))
        result = self.execute(self.task(), self.ctx(engine))
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual([record.model_alias for record in result.attempts], ["strong", "strong", "fast"])
        self.assertEqual([record.review_ok for record in result.attempts], [False, False, False])
        self.assertIn("no verdict", result.reason)
        self.assertNotIn("\n", result.reason)
        self.assertEqual(result.reason, result.attempts[-1].failure)
        self.assertEqual(engine.of(AGENT_WORKER)[2]["variant"], "")  # fast has thinking off

    def test_model_switch_with_git_saves_patch_discards_and_starts_fresh(self):
        engine = FakeEngine()
        git = FakeGit()
        checker = FakeChecker(failing_report(), CheckReport())
        ctx = self.ctx(engine, checker, git, {"max_attempts": 2, "attempt_order": ["strong", "fast"]})
        result = self.execute(self.task(), ctx)
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(git.calls, [("save_patch", self.task_dir / "attempt-1.patch"), ("discard_changes",)])
        self.assertEqual([record.mode for record in result.attempts], [MODE_FRESH, MODE_FRESH])
        second_brief = engine.of(AGENT_WORKER)[1]["prompt"]
        self.assertIn(FRESH_RETRY_MARK, second_brief)
        self.assertIn("AssertionError: 1 != 2", second_brief)

    def test_model_switch_without_git_uses_fix_mode(self):
        engine = FakeEngine()
        checker = FakeChecker(failing_report(), CheckReport())
        ctx = self.ctx(engine, checker, None, {"max_attempts": 2, "attempt_order": ["strong", "fast"]})
        result = self.execute(self.task(), ctx)
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual([record.mode for record in result.attempts], [MODE_FRESH, MODE_FIX])
        self.assertIn(FIX_MARK, engine.of(AGENT_WORKER)[1]["prompt"])

    def test_same_model_retry_leaves_git_alone(self):
        git = FakeGit()
        checker = FakeChecker(failing_report(), CheckReport())
        result = self.execute(self.task(), self.ctx(FakeEngine(), checker, git))
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(git.calls, [])
        self.assertEqual(result.attempts[1].mode, MODE_FIX)

    def test_engine_failure_but_checks_and_panel_pass(self):
        engine = FakeEngine(worker=lambda call: EngineResult(ok=False, text="", returncode=1))
        result = self.execute(self.task(), self.ctx(engine))
        self.assertEqual(result.status, STATUS_PASSED)
        record = result.attempts[0]
        self.assertEqual((record.engine_ok, record.checks_ok, record.review_ok), (False, True, True))

    def test_worker_that_could_not_start_fails_whatever_the_checks_say(self):
        for ok in (False, True):  # an error means the agent never started, whatever ``ok`` says
            engine = FakeEngine(worker=lambda call, ok=ok: EngineResult(ok=ok, text="", error="opencode not found"))
            result = self.execute(self.task(), self.ctx(engine))  # the checks and every lens would pass
            self.assertEqual(result.status, STATUS_FAILED)
            self.assertEqual(result.reason, "The agent could not run: opencode not found")
            self.assertEqual(len(result.attempts), 3)
            for record in result.attempts:
                self.assertEqual((record.engine_ok, record.checks_ok, record.review_ok), (False, True, None))
                self.assertEqual(record.failure, result.reason)
            self.assertEqual(engine.of(AGENT_REVIEWER), [])  # no work was done, so there is nothing to review
            self.assertNotIn("panel_file", result.extra)
            self.assertIn("could not run: opencode not found", engine.of(AGENT_WORKER)[1]["prompt"])

    def test_engine_failure_feedback_skips_blank_text_for_the_raw_output(self):
        outcomes = [
            EngineResult(ok=False, text="  \n", raw_stdout="OOM killed\n", returncode=137),
            EngineResult(ok=True, text="DONE"),
        ]
        engine = FakeEngine(worker=lambda call: outcomes.pop(0))
        checker = FakeChecker(failing_report(), CheckReport())
        result = self.execute(self.task(), self.ctx(engine, checker))
        self.assertEqual(result.status, STATUS_PASSED)
        second_brief = engine.of(AGENT_WORKER)[1]["prompt"]
        self.assertIn("code 137", second_brief)
        self.assertIn("OOM killed", second_brief)

    def test_engine_failure_is_described_in_the_next_brief(self):
        outcomes = [
            EngineResult(ok=False, text="partial work log", timed_out=True),
            EngineResult(ok=True, text="DONE"),
        ]
        engine = FakeEngine(worker=lambda call: outcomes.pop(0))
        checker = FakeChecker(failing_report(), CheckReport())
        result = self.execute(self.task(), self.ctx(engine, checker))
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertIn("timed out", result.attempts[0].failure)
        second_brief = engine.of(AGENT_WORKER)[1]["prompt"]
        self.assertIn("timed out", second_brief)
        self.assertIn("partial work log", second_brief)
        self.assertIn("[FAIL] command: python -m unittest", second_brief)

    def test_engine_exit_code_and_start_error_are_described(self):
        for outcome, expected in (
            (EngineResult(ok=False, text="", returncode=3), "code 3"),
            (EngineResult(ok=False, text="", error="opencode not found"), "opencode not found"),
        ):
            engine = FakeEngine(worker=lambda call, outcome=outcome: outcome)
            ctx = self.ctx(engine, FakeChecker(failing_report()), None, {"max_attempts": 1})
            result = self.execute(self.task(), ctx)
            self.assertEqual(result.status, STATUS_FAILED)
            self.assertIn(expected, result.reason)

    def test_collaborator_exception_gives_error_status(self):
        def broken_checker(task, workdir):
            raise RuntimeError("checker exploded")

        result = self.execute(self.task(), self.ctx(FakeEngine(), broken_checker))
        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("checker exploded", result.reason)
        self.assertEqual(len(result.attempts), 1)

    def test_lens_exception_gives_error_status(self):
        def broken_lens(call):
            raise RuntimeError("lens exploded")

        result = self.execute(self.task(), self.ctx(FakeEngine(lens=broken_lens)))
        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("lens exploded", result.reason)

    def test_keyboard_interrupt_is_not_swallowed(self):
        def interrupted(call):
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.execute(self.task(), self.ctx(FakeEngine(worker=interrupted)))


class ReviewOnlyTests(PanelTestCase):
    def review_task(self, **overrides):
        options = {"review_only": "1"}
        options.update(overrides.pop("options", {}))
        return self.task(options=options, **overrides)

    def test_no_worker_call_and_pass(self):
        engine = FakeEngine()
        checker = FakeChecker()
        git = FakeGit()
        result = self.execute(self.review_task(), self.ctx(engine, checker, git))
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(engine.of(AGENT_WORKER), [])
        self.assertEqual(len(engine.of(AGENT_REVIEWER)), 3)
        self.assertEqual(len(checker.calls), 1)
        self.assertEqual(git.calls, [])
        self.assertEqual(len(result.attempts), 1)
        record = result.attempts[0]
        self.assertEqual((record.number, record.checks_ok, record.review_ok), (1, True, True))
        self.assertTrue(Path(result.extra["panel_file"]).is_file())

    def test_review_only_set_as_an_integer(self):
        engine = FakeEngine()
        result = self.execute(self.review_task(options={"review_only": 1}), self.ctx(engine))
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(engine.of(AGENT_WORKER), [])
        self.assertEqual(len(engine.of(AGENT_REVIEWER)), 3)

        engine = FakeEngine()
        self.execute(self.review_task(options={"review_only": 0}), self.ctx(engine))
        self.assertEqual(len(engine.of(AGENT_WORKER)), 1)

    def test_checks_are_not_run_when_the_task_has_none(self):
        engine = FakeEngine()
        checker = FakeChecker(failing_report())
        result = self.execute(self.review_task(checks=[]), self.ctx(engine, checker))
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(checker.calls, [])
        self.assertIsNone(result.attempts[0].checks_ok)

    def test_failing_checks_fail_even_when_the_panel_passes(self):
        engine = FakeEngine()
        result = self.execute(self.review_task(), self.ctx(engine, FakeChecker(failing_report())))
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(engine.of(AGENT_WORKER), [])
        self.assertEqual(len(result.attempts), 1)
        self.assertEqual((result.attempts[0].checks_ok, result.attempts[0].review_ok), (False, True))
        self.assertIn("python -m unittest", result.reason)

    def test_failing_panel_fails_once_without_retry(self):
        engine = FakeEngine(lens=scripted({"simplicity": [fail_text("unused helper in parser.py")]}))
        result = self.execute(self.review_task(), self.ctx(engine))
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(engine.of(AGENT_WORKER), [])
        self.assertEqual(len(engine.of(AGENT_REVIEWER)), 3)
        self.assertEqual(len(result.attempts), 1)
        self.assertEqual((result.attempts[0].checks_ok, result.attempts[0].review_ok), (True, False))
        self.assertIn("unused helper in parser.py", result.reason)

    def test_other_values_of_review_only_do_the_work(self):
        engine = FakeEngine()
        result = self.execute(self.review_task(options={"review_only": "0"}), self.ctx(engine))
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(len(engine.of(AGENT_WORKER)), 1)


if __name__ == "__main__":
    unittest.main()
