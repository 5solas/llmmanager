from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from llmmanager import report
from llmmanager.contracts import (
    MODE_FIX,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_SKIPPED,
    STRATEGY_REFINE,
    AttemptRecord,
    TaskResult,
)
from llmmanager.runstate import RunDir

BRANCH = "llmmanager/20261130-101500"


class ReportCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = RunDir(Path(tmp.name) / "runs", "20261130-101500")

    def add_mixed_results(self):
        self.run.append_result(
            TaskResult(
                task_id="add-retry",
                status=STATUS_PASSED,
                attempts=[AttemptRecord(number=1, model_alias="strong", engine_ok=True, checks_ok=True)],
                duration_s=42.5,
                branch=BRANCH,
                commit="abc123",
            )
        )
        self.run.append_result(
            TaskResult(
                task_id="write-docs",
                status=STATUS_PASSED,
                strategy=STRATEGY_REFINE,
                attempts=[AttemptRecord(number=1, model_alias="fast", engine_ok=True, checks_ok=True)],
                duration_s=125.0,
                branch=BRANCH,
                commit="def456",
            )
        )
        self.run.append_result(
            TaskResult(
                task_id="fix-parser",
                status=STATUS_FAILED,
                attempts=[
                    AttemptRecord(number=1, model_alias="strong", failure="first failure"),
                    AttemptRecord(number=2, model_alias="strong", mode=MODE_FIX, failure="second failure"),
                    AttemptRecord(
                        number=3,
                        model_alias="fast",
                        failure="[FAIL] command: python -m unittest\nAssertionError: 1 != 2",
                    ),
                ],
                duration_s=300.0,
                reason="[FAIL] command: python -m unittest",
            )
        )
        self.run.append_result(
            TaskResult(task_id="use-parser", status=STATUS_SKIPPED, reason="waiting for: fix-parser")
        )
        self.run.append_result(
            TaskResult(task_id="broken-task", status=STATUS_ERROR, reason="engine command not found: opencode")
        )


class BuildReportTests(ReportCase):
    def test_mixed_run(self):
        self.add_mixed_results()
        text = report.build_report(self.run)

        self.assertIn("20261130-101500", text)
        for task_id in ("add-retry", "write-docs", "fix-parser", "use-parser", "broken-task"):
            self.assertIn(task_id, text)
        self.assertIn("## 실패 원인", text)
        self.assertIn("## 병합할 브랜치", text)
        self.assertIn("통과: 2", text)
        self.assertIn("실패: 1", text)
        self.assertIn("건너뜀: 1", text)
        self.assertIn("오류: 1", text)
        self.assertIn(str(self.run.path), text)

    def test_table_has_one_row_per_task(self):
        self.add_mixed_results()
        lines = report.build_report(self.run).splitlines()
        self.assertIn("| 작업 | 상태 | 전략 | 시도 | 시도별 모델 | 소요 시간 |", lines)
        self.assertIn("| add-retry | 통과 | single | 1 | strong | 42.5초 |", lines)
        self.assertIn("| write-docs | 통과 | refine | 1 | fast | 2분 05초 |", lines)
        self.assertIn("| fix-parser | 실패 | single | 3 | strong, strong, fast | 5분 00초 |", lines)
        self.assertIn("| use-parser | 건너뜀 | single | 0 | - | 0.0초 |", lines)
        self.assertIn("| broken-task | 오류 | single | 0 | - | 0.0초 |", lines)

    def test_failure_section_has_reason_and_last_attempt_failure(self):
        self.add_mixed_results()
        text = report.build_report(self.run)
        section = text.split("## 실패 원인")[1].split("\n## ")[0]

        self.assertIn("fix-parser", section)
        self.assertIn("[FAIL] command: python -m unittest", section)
        self.assertIn("AssertionError: 1 != 2", section)
        self.assertNotIn("first failure", section)
        self.assertNotIn("second failure", section)
        # A task that ended with an error is explained here too.
        self.assertIn("broken-task", section)
        self.assertIn("engine command not found: opencode", section)
        # Tasks that did not fail are not listed as failures.
        self.assertNotIn("add-retry", section)
        self.assertNotIn("use-parser", section)

    def test_skipped_task_shows_why(self):
        self.add_mixed_results()
        self.assertIn("waiting for: fix-parser", report.build_report(self.run))

    def test_branch_is_listed_once(self):
        self.add_mixed_results()
        text = report.build_report(self.run)
        section = text.split("## 병합할 브랜치")[1]
        self.assertIn(BRANCH, section)
        self.assertEqual(text.count(BRANCH), 1)

    def test_no_failures_and_no_branches_say_so(self):
        self.run.append_result(TaskResult(task_id="only", status=STATUS_PASSED))
        text = report.build_report(self.run)
        self.assertIn("실패한 작업이 없습니다.", text)
        self.assertIn("병합할 브랜치가 없습니다.", text)

    def test_later_result_replaces_an_earlier_one_for_the_same_task(self):
        # A resumed run executes a task again that was skipped before the interruption.
        self.run.append_result(TaskResult(task_id="t1", status=STATUS_SKIPPED, reason="waiting for: t0"))
        self.run.append_result(TaskResult(task_id="t2", status=STATUS_PASSED))
        self.run.append_result(TaskResult(task_id="t1", status=STATUS_PASSED))
        text = report.build_report(self.run)
        self.assertIn("통과: 2", text)
        self.assertIn("건너뜀: 0", text)
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("| t1 |")), 1)

    def test_failed_task_with_a_unicode_line_separator_is_still_reported(self):
        self.run.append_result(TaskResult(task_id="t1", status=STATUS_FAILED, reason="bad tail"))
        self.run.append_result(TaskResult(task_id="t2", status=STATUS_PASSED))
        text = report.build_report(self.run)
        self.assertIn("- 전체: 2", text)
        self.assertIn("실패: 1", text)
        self.assertIn("### t1 (실패)", text)
        self.assertNotIn("실패한 작업이 없습니다.", text)
        self.assertIn("failed: 1", report.build_status(self.run))

    def test_results_cut_off_inside_a_multibyte_character_still_report_the_rest(self):
        self.run.append_result(TaskResult(task_id="t1", status=STATUS_FAILED, reason="테스트 실패"))
        with open(str(self.run.path / "results.jsonl"), "ab") as handle:
            handle.write('{"task_id": "t2", "reason": "테스트 실패'.encode("utf-8")[:-1])
        text = report.build_report(self.run)
        self.assertIn("- 전체: 1", text)
        self.assertIn("### t1 (실패)", text)
        self.assertIn("failed: 1", report.build_status(self.run))

    def test_table_cells_cannot_break_the_table(self):
        self.run.append_result(TaskResult(task_id="a|b", status=STATUS_PASSED))
        self.assertIn("| a\\|b | 통과 |", report.build_report(self.run))

    def test_empty_run_says_there_are_no_results(self):
        text = report.build_report(self.run)
        self.assertIn("20261130-101500", text)
        self.assertIn("결과가 없습니다", text)
        self.assertIn(str(self.run.path), text)
        self.assertNotIn("| 작업 |", text)

    def test_report_ends_with_a_newline(self):
        self.add_mixed_results()
        self.assertTrue(report.build_report(self.run).endswith("\n"))
        self.assertTrue(report.build_report(RunDir(self.run.path.parent, "empty")).endswith("\n"))


class BuildStatusTests(ReportCase):
    def test_status_lines(self):
        self.add_mixed_results()
        self.run.save_state({"status": "running"})
        text = report.build_status(self.run)
        text.encode("ascii")
        self.assertIn("20261130-101500", text)
        self.assertIn("running", text)
        self.assertIn("passed: 2", text)
        self.assertIn("failed: 1", text)
        self.assertIn("skipped: 1", text)
        self.assertIn("error: 1", text)
        self.assertLessEqual(len(text.splitlines()), 5)

    def test_status_without_state_or_results(self):
        text = report.build_status(self.run)
        self.assertIn("20261130-101500", text)
        self.assertIn("unknown", text)
        self.assertIn("passed: 0", text)


if __name__ == "__main__":
    unittest.main()
