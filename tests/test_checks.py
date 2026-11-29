"""Tests for llmmanager.checks (deliverable and command checks)."""

from __future__ import annotations

import errno
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

from llmmanager.checks import run_checks
from llmmanager.contracts import CheckReport, ProcResult, Task


def proc(returncode=0, stdout="", stderr="", timed_out=False, error="", duration_s=0.5):
    return ProcResult(
        argv="",
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        duration_s=duration_s,
        timed_out=timed_out,
        error=error,
    )


class FakeRun:
    """Stands in for llmmanager.proc.run: records calls, answers from a table."""

    def __init__(self, results: Dict[str, ProcResult] = None):
        self.results = results or {}
        self.calls: List[Tuple[Any, Dict[str, Any]]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        return self.results.get(cmd, proc())

    def commands(self) -> List[str]:
        return [cmd for cmd, _ in self.calls]


def make_task(deliverables=(), checks=()):
    return Task(id="t1", title="T", goal="g", deliverables=list(deliverables), checks=list(checks))


class ChecksTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workdir = Path(tmp.name)


class DeliverableTests(ChecksTestCase):
    def check_one(self, deliverable):
        report = run_checks(make_task([deliverable]), self.workdir, timeout_s=5, run=FakeRun())
        self.assertEqual(len(report.items), 1)
        return report.items[0]

    def test_missing_file_fails(self):
        item = self.check_one("out/result.txt")
        self.assertEqual((item.kind, item.target, item.ok, item.detail), ("deliverable", "out/result.txt", False, "missing"))

    def test_empty_file_fails(self):
        (self.workdir / "empty.txt").write_text("", encoding="utf-8")
        item = self.check_one("empty.txt")
        self.assertFalse(item.ok)
        self.assertEqual(item.detail, "empty")

    def test_directory_fails(self):
        (self.workdir / "src").mkdir()
        item = self.check_one("src")
        self.assertFalse(item.ok)
        self.assertEqual(item.detail, "not a file")

    def test_relative_file_with_content_passes(self):
        (self.workdir / "sub").mkdir()
        (self.workdir / "sub" / "a.txt").write_text("x", encoding="utf-8")
        item = self.check_one("sub/a.txt")
        self.assertTrue(item.ok)
        self.assertEqual(item.detail, "")

    def test_absolute_path_is_allowed(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        target = Path(other.name) / "abs.txt"
        target.write_text("x", encoding="utf-8")
        item = self.check_one(str(target))
        self.assertTrue(item.ok)
        self.assertEqual(item.target, str(target))

    def test_relative_path_is_resolved_against_workdir_not_cwd(self):
        # The file exists in the current directory of the test run but not in workdir.
        item = self.check_one("site.example.json")
        self.assertEqual(item.detail, "missing")

    def test_path_that_cannot_be_checked_is_a_failed_item_not_an_exception(self):
        # The OS text of the error can be in the system language; the detail uses os.strerror.
        errors = (
            PermissionError(errno.EACCES, "액세스가 거부되었습니다"),
            OSError(errno.ENAMETOOLONG, "File name too long"),
        )
        for error in errors:
            with self.subTest(error=error):
                with mock.patch.object(Path, "stat", side_effect=error):
                    item = self.check_one("locked/result.txt")
                self.assertEqual((item.kind, item.target, item.ok), ("deliverable", "locked/result.txt", False))
                self.assertEqual(item.detail, "cannot check: " + os.strerror(error.errno))

    def test_later_items_are_still_checked_after_a_path_that_cannot_be_checked(self):
        run = FakeRun()
        task = make_task(["locked/result.txt"], ["after"])
        with mock.patch.object(Path, "stat", side_effect=PermissionError(errno.EACCES, "Permission denied")):
            report = run_checks(task, self.workdir, timeout_s=5, run=run)
        self.assertEqual([(item.kind, item.ok) for item in report.items], [("deliverable", False), ("command", True)])
        self.assertEqual(run.commands(), ["after"])

    def test_sentence_instead_of_a_path_fails_without_raising(self):
        # A weak model can write a whole sentence as a deliverable; one path part is then too long.
        for target in ("가" * 300, "write the result to a\x00file"):
            with self.subTest(target=target):
                item = self.check_one(target)
                self.assertFalse(item.ok)
                self.assertTrue(item.detail)


class CommandTests(ChecksTestCase):
    def test_run_gets_command_cwd_timeout_and_shell(self):
        run = FakeRun()
        run_checks(make_task(checks=["pytest tests/http -q"]), self.workdir, timeout_s=42, run=run)
        self.assertEqual(run.calls, [("pytest tests/http -q", {"cwd": self.workdir, "timeout": 42, "shell": True})])

    def test_all_commands_run_in_order_after_failures(self):
        run = FakeRun({"second": proc(returncode=1)})
        task = make_task(deliverables=["nope.txt"], checks=["first", "second", "third"])
        report = run_checks(task, self.workdir, timeout_s=5, run=run)
        self.assertEqual(run.commands(), ["first", "second", "third"])
        self.assertEqual(
            [(item.kind, item.target, item.ok) for item in report.items],
            [
                ("deliverable", "nope.txt", False),
                ("command", "first", True),
                ("command", "second", False),
                ("command", "third", True),
            ],
        )
        self.assertFalse(report.ok)

    def test_exit_code_detail_is_followed_by_stdout_and_stderr(self):
        run = FakeRun({"lint": proc(returncode=3, stdout="checked 2 files\n", stderr="E501 line too long\n")})
        item = run_checks(make_task(checks=["lint"]), self.workdir, timeout_s=5, run=run).items[0]
        self.assertFalse(item.ok)
        self.assertEqual(item.detail, "exit code 3\nchecked 2 files\nE501 line too long")

    def test_failure_without_output_has_only_the_reason(self):
        run = FakeRun({"lint": proc(returncode=1)})
        item = run_checks(make_task(checks=["lint"]), self.workdir, timeout_s=5, run=run).items[0]
        self.assertEqual(item.detail, "exit code 1")

    def test_output_is_cut_to_the_last_4000_chars(self):
        output = "HEAD" + "a" * 3000 + "b" * 4000
        run = FakeRun({"big": proc(returncode=1, stdout=output)})
        item = run_checks(make_task(checks=["big"]), self.workdir, timeout_s=5, run=run).items[0]
        self.assertTrue(item.detail.startswith("exit code 1\n"))
        self.assertTrue(item.detail.endswith("b" * 4000))
        self.assertNotIn("a", item.detail.split("\n", 1)[1].replace("...(truncated)...", ""))
        self.assertNotIn("HEAD", item.detail)

    def test_timeout_is_a_failed_check_with_the_partial_output(self):
        run = FakeRun({"serve": proc(returncode=None, stdout="listening on 8000\n", timed_out=True)})
        task = make_task(checks=["serve", "after"])
        report = run_checks(task, self.workdir, timeout_s=7, run=run)
        item = report.items[0]
        self.assertFalse(item.ok)
        self.assertEqual(item.detail, "timed out after 7s\nlistening on 8000")
        self.assertFalse(report.ok)
        self.assertEqual(run.commands(), ["serve", "after"])

    def test_start_error_detail(self):
        run = FakeRun({"nosuchtool": proc(returncode=None, error="cannot start: nosuchtool not found")})
        item = run_checks(make_task(checks=["nosuchtool"]), self.workdir, timeout_s=5, run=run).items[0]
        self.assertFalse(item.ok)
        self.assertEqual(item.detail, "cannot start: nosuchtool not found")

    def test_passing_report(self):
        (self.workdir / "a.txt").write_text("x", encoding="utf-8")
        run = FakeRun({"ok": proc(stdout="lots of passing output\n", duration_s=1.25)})
        report = run_checks(make_task(["a.txt"], ["ok"]), self.workdir, timeout_s=5, run=run)
        self.assertTrue(report.ok)
        self.assertEqual(report.failures(), [])
        command = report.items[1]
        self.assertEqual((command.kind, command.target, command.ok, command.detail), ("command", "ok", True, ""))
        self.assertEqual(command.duration_s, 1.25)

    def test_no_deliverables_and_no_checks_is_an_empty_passing_report(self):
        run = FakeRun()
        report = run_checks(make_task(), self.workdir, timeout_s=5, run=run)
        self.assertEqual(report.items, [])
        self.assertTrue(report.ok)
        self.assertEqual(run.calls, [])

    def test_summary_of_mixed_report_has_failing_command_and_output_tail(self):
        (self.workdir / "a.txt").write_text("x", encoding="utf-8")
        output = "collected 3 items\n" + "." * 300 + "\nAssertionError: 1 != 2\n"
        run = FakeRun({"pytest -q": proc(returncode=1, stdout=output, stderr="1 failed\n")})
        task = make_task(["a.txt", "gone.txt"], ["ruff check .", "pytest -q"])
        summary = run_checks(task, self.workdir, timeout_s=5, run=run).summary()
        self.assertIn("[PASS] deliverable: a.txt", summary)
        self.assertIn("[FAIL] deliverable: gone.txt\nmissing", summary)
        self.assertIn("[PASS] command: ruff check .", summary)
        self.assertIn("[FAIL] command: pytest -q\nexit code 1\ncollected 3 items", summary)
        self.assertTrue(summary.endswith("AssertionError: 1 != 2\n1 failed"))


class SummaryBudgetTests(ChecksTestCase):
    """The summary is the retry feedback: cutting it must not drop what failed and why."""

    def test_long_output_does_not_push_out_the_failing_command_or_earlier_failures(self):
        output = "line\n" * 1999 + "AssertionError: 1 != 2\n"
        run = FakeRun({"pytest -q": proc(returncode=1, stdout=output)})
        report = run_checks(make_task(["gone.txt"], ["pytest -q"]), self.workdir, timeout_s=5, run=run)
        summary = report.summary()
        self.assertLessEqual(len(summary), 4000)
        self.assertGreater(len(summary), 3900)
        self.assertTrue(
            summary.startswith(
                "[FAIL] deliverable: gone.txt\nmissing\n"
                "[FAIL] command: pytest -q\nexit code 1\n...(truncated)...\n"
            ),
            summary[:200],
        )
        self.assertTrue(summary.endswith("line\nline\nAssertionError: 1 != 2"), summary[-200:])
        self.assertEqual(summary.count("...(truncated)..."), 1)

    def test_budget_is_shared_between_failing_commands_and_short_output_stays_whole(self):
        run = FakeRun(
            {
                "lint": proc(returncode=2, stdout="E501 line too long\n"),
                "unit": proc(returncode=1, stdout="u" * 5000 + "\nUNIT-END\n"),
                "e2e": proc(returncode=None, timed_out=True, stderr="e" * 5000 + "\nE2E-END\n"),
            }
        )
        task = make_task(checks=["lint", "unit", "fine", "e2e"])
        summary = run_checks(task, self.workdir, timeout_s=5, run=run).summary()
        self.assertLessEqual(len(summary), 4000)
        self.assertTrue(
            summary.startswith(
                "[FAIL] command: lint\nexit code 2\nE501 line too long\n"
                "[FAIL] command: unit\nexit code 1\n...(truncated)...\nuuu"
            ),
            summary[:200],
        )
        self.assertIn(
            "uuu\nUNIT-END\n[PASS] command: fine\n[FAIL] command: e2e\ntimed out after 5s\n...(truncated)...\neee",
            summary,
        )
        self.assertTrue(summary.endswith("eee\nE2E-END"), summary[-200:])
        self.assertIn("u" * 1500, summary)
        self.assertIn("e" * 1500, summary)

    def test_smaller_budget_is_respected_and_keeps_the_header_lines(self):
        run = FakeRun({"pytest -q": proc(returncode=1, stdout="x" * 3000 + "\nLAST LINE\n")})
        report = run_checks(make_task(["gone.txt"], ["pytest -q"]), self.workdir, timeout_s=5, run=run)
        summary = report.summary(max_chars=300)
        self.assertLessEqual(len(summary), 300)
        self.assertIn("[FAIL] deliverable: gone.txt\nmissing", summary)
        self.assertIn("[FAIL] command: pytest -q\nexit code 1\n...(truncated)...\n", summary)
        self.assertTrue(summary.endswith("xxx\nLAST LINE"))

    def test_summary_that_fits_is_the_contract_summary(self):
        run = FakeRun({"pytest -q": proc(returncode=1, stdout="b" * 3000, stderr="1 failed\n")})
        report = run_checks(make_task(["gone.txt"], ["ok", "pytest -q"]), self.workdir, timeout_s=5, run=run)
        self.assertIsInstance(report, CheckReport)
        self.assertEqual(report.summary(), CheckReport(list(report.items)).summary())
        self.assertNotIn("truncated", report.summary())

    def test_budget_too_small_for_the_header_lines_falls_back_to_the_contract_summary(self):
        run = FakeRun({"pytest -q": proc(returncode=1, stdout="x" * 3000)})
        report = run_checks(make_task(["gone.txt"], ["pytest -q"]), self.workdir, timeout_s=5, run=run)
        self.assertEqual(report.summary(max_chars=20), CheckReport(list(report.items)).summary(max_chars=20))

    def test_item_detail_keeps_the_full_4000_char_tail(self):
        run = FakeRun({"pytest -q": proc(returncode=1, stdout="a" * 3000 + "b" * 4000)})
        report = run_checks(make_task(checks=["pytest -q"]), self.workdir, timeout_s=5, run=run)
        report.summary()
        self.assertEqual(report.items[0].detail, "exit code 1\n...(truncated)...\n" + "b" * 4000)


class DefaultRunTests(ChecksTestCase):
    def test_run_defaults_to_llmmanager_proc_run(self):
        fake = FakeRun()
        module = types.ModuleType("llmmanager.proc")
        module.run = fake
        with mock.patch.dict(sys.modules, {"llmmanager.proc": module}):
            report = run_checks(make_task(checks=["echo hi"]), self.workdir, timeout_s=9)
        self.assertTrue(report.ok)
        self.assertEqual(fake.calls, [("echo hi", {"cwd": self.workdir, "timeout": 9, "shell": True})])


if __name__ == "__main__":
    unittest.main()
