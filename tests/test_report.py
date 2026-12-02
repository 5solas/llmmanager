from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmmanager import report
from llmmanager.contracts import (
    MODE_FIX,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_SKIPPED,
    STRATEGY_COMPETE,
    STRATEGY_PANEL,
    STRATEGY_REFINE,
    STRATEGY_VOTE,
    AttemptRecord,
    TaskResult,
)
from llmmanager.runstate import RunDir

BRANCH = "llmmanager/20261130-101500"


class ReportCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.run_dir = RunDir(self.tmp / "runs", "20261130-101500")

    def add_raw_result(self, row):
        """Append a result line as another writer could have left it (null or missing fields)."""
        self.run_dir.ensure()
        with open(str(self.run_dir.path / "results.jsonl"), "ab") as handle:
            handle.write(json.dumps(row).encode("utf-8") + b"\n")

    def add_mixed_results(self):
        self.run_dir.append_result(
            TaskResult(
                task_id="add-retry",
                status=STATUS_PASSED,
                attempts=[AttemptRecord(number=1, model_alias="strong", engine_ok=True, checks_ok=True)],
                duration_s=42.5,
                branch=BRANCH,
                commit="abc123",
            )
        )
        self.run_dir.append_result(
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
        self.run_dir.append_result(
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
        self.run_dir.append_result(
            TaskResult(task_id="use-parser", status=STATUS_SKIPPED, reason="waiting for: fix-parser")
        )
        self.run_dir.append_result(
            TaskResult(task_id="broken-task", status=STATUS_ERROR, reason="engine command not found: opencode")
        )


class BuildReportTests(ReportCase):
    def test_mixed_run(self):
        self.add_mixed_results()
        text = report.build_report(self.run_dir)

        self.assertIn("20261130-101500", text)
        for task_id in ("add-retry", "write-docs", "fix-parser", "use-parser", "broken-task"):
            self.assertIn(task_id, text)
        self.assertIn("## 실패 원인", text)
        self.assertIn("## 병합할 브랜치", text)
        self.assertIn("통과: 2", text)
        self.assertIn("실패: 1", text)
        self.assertIn("건너뜀: 1", text)
        self.assertIn("오류: 1", text)
        self.assertIn(str(self.run_dir.path), text)

    def test_table_has_one_row_per_task(self):
        self.add_mixed_results()
        lines = report.build_report(self.run_dir).splitlines()
        self.assertIn("| 작업 | 상태 | 전략 | 시도 | 시도별 모델 | 소요 시간 |", lines)
        self.assertIn("| add-retry | 통과 | single | 1 | strong | 42.5초 |", lines)
        self.assertIn("| write-docs | 통과 | refine | 1 | fast | 2분 05초 |", lines)
        self.assertIn("| fix-parser | 실패 | single | 3 | strong, strong, fast | 5분 00초 |", lines)
        self.assertIn("| use-parser | 건너뜀 | single | 0 | - | 0.0초 |", lines)
        self.assertIn("| broken-task | 오류 | single | 0 | - | 0.0초 |", lines)

    def test_failure_section_has_reason_and_last_attempt_failure(self):
        self.add_mixed_results()
        text = report.build_report(self.run_dir)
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
        self.assertIn("waiting for: fix-parser", report.build_report(self.run_dir))

    def test_branch_is_listed_once(self):
        self.add_mixed_results()
        text = report.build_report(self.run_dir)
        section = text.split("## 병합할 브랜치")[1]
        self.assertIn(BRANCH, section)
        self.assertEqual(text.count(BRANCH), 1)

    def test_no_failures_and_no_branches_say_so(self):
        self.run_dir.append_result(TaskResult(task_id="only", status=STATUS_PASSED))
        text = report.build_report(self.run_dir)
        self.assertIn("실패한 작업이 없습니다.", text)
        self.assertIn("병합할 브랜치가 없습니다.", text)

    def test_later_result_replaces_an_earlier_one_for_the_same_task(self):
        # A resumed run executes a task again that was skipped before the interruption.
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_SKIPPED, reason="waiting for: t0"))
        self.run_dir.append_result(TaskResult(task_id="t2", status=STATUS_PASSED))
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_PASSED))
        text = report.build_report(self.run_dir)
        self.assertIn("통과: 2", text)
        self.assertIn("건너뜀: 0", text)
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("| t1 |")), 1)

    def test_failed_task_with_a_unicode_line_separator_is_still_reported(self):
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_FAILED, reason="bad tail"))
        self.run_dir.append_result(TaskResult(task_id="t2", status=STATUS_PASSED))
        text = report.build_report(self.run_dir)
        self.assertIn("- 전체: 2", text)
        self.assertIn("실패: 1", text)
        self.assertIn("### t1 (실패)", text)
        self.assertNotIn("실패한 작업이 없습니다.", text)
        self.assertIn("failed: 1", report.build_status(self.run_dir))

    def test_results_cut_off_inside_a_multibyte_character_still_report_the_rest(self):
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_FAILED, reason="테스트 실패"))
        with open(str(self.run_dir.path / "results.jsonl"), "ab") as handle:
            handle.write('{"task_id": "t2", "reason": "테스트 실패'.encode()[:-1])
        text = report.build_report(self.run_dir)
        self.assertIn("- 전체: 1", text)
        self.assertIn("### t1 (실패)", text)
        self.assertIn("failed: 1", report.build_status(self.run_dir))

    def test_table_cells_cannot_break_the_table(self):
        self.run_dir.append_result(TaskResult(task_id="a|b", status=STATUS_PASSED))
        self.assertIn("| a\\|b | 통과 |", report.build_report(self.run_dir))

    def test_empty_run_says_there_are_no_results(self):
        text = report.build_report(self.run_dir)
        self.assertIn("20261130-101500", text)
        self.assertIn("결과가 없습니다", text)
        self.assertIn(str(self.run_dir.path), text)
        self.assertNotIn("| 작업 |", text)

    def test_report_ends_with_a_newline(self):
        self.add_mixed_results()
        self.assertTrue(report.build_report(self.run_dir).endswith("\n"))
        self.assertTrue(report.build_report(RunDir(self.run_dir.path.parent, "empty")).endswith("\n"))


class NullFieldTests(ReportCase):
    def test_null_failure_of_the_last_attempt_is_no_failure_text(self):
        self.add_raw_result(
            {
                "task_id": "t1",
                "status": STATUS_FAILED,
                "reason": "checks failed",
                "attempts": [{"number": 1, "model_alias": "strong", "failure": None}],
            }
        )
        text = report.build_report(self.run_dir)
        self.assertIn("### t1 (실패)", text)
        self.assertIn("사유: checks failed", text)
        self.assertNotIn("마지막 시도", text)

    def test_null_fields_are_empty_everywhere(self):
        self.add_raw_result(
            {
                "task_id": "t1",
                "status": STATUS_FAILED,
                "strategy": None,
                "attempts": [
                    {"number": 1, "model_alias": "strong", "failure": "first failure"},
                    None,
                    {"number": None, "model_alias": None, "mode": None, "failure": "last failure"},
                ],
                "duration_s": None,
                "reason": None,
                "workdir": None,
                "branch": None,
                "commit": None,
                "extra": None,
            }
        )
        self.add_raw_result({"task_id": None, "status": None, "attempts": None, "extra": {"critique_files": None}})
        text = report.build_report(self.run_dir)
        self.assertNotIn("None", text)
        self.assertIn("- 전체: 2", text)
        self.assertIn("| t1 | 실패 |  | 2 | strong, - | 0.0초 |", text.splitlines())
        self.assertIn("사유: 기록된 사유가 없습니다.", text)
        self.assertIn("마지막 시도 (2회차, 모델 -):", text)
        self.assertIn("last failure", text)
        self.assertIn("병합할 브랜치가 없습니다.", text)
        self.assertNotIn("None", report.build_status(self.run_dir))

    def test_missing_fields_are_empty_everywhere(self):
        self.add_raw_result({"task_id": "t1", "status": STATUS_ERROR, "attempts": [{}]})
        self.add_raw_result({})
        text = report.build_report(self.run_dir)
        self.assertNotIn("None", text)
        self.assertIn("- 전체: 2", text)
        self.assertIn("### t1 (오류)", text)
        self.assertIn("error: 1", report.build_status(self.run_dir))


class ResultFileTests(ReportCase):
    def test_files_recorded_by_strategies_are_listed_per_task(self):
        compare = str(self.run_dir.path / "tasks" / "pick-lib" / "compare.md")
        answer = str(self.run_dir.path / "tasks" / "count-rows" / "answer.md")
        panel = str(self.run_dir.path / "tasks" / "audit" / "panel.md")
        critiques = [str(self.run_dir.path / "tasks" / "essay" / ("attempt-%d" % n) / "critique.md") for n in (1, 2)]
        for task_id, status, strategy, extra in (
            ("pick-lib", STATUS_PASSED, STRATEGY_COMPETE, {"comparison_file": compare}),
            ("count-rows", STATUS_PASSED, STRATEGY_VOTE, {"answer": "forty-two", "answer_file": answer}),
            ("audit", STATUS_FAILED, STRATEGY_PANEL, {"panel_file": panel}),
            ("essay", STATUS_PASSED, STRATEGY_REFINE, {"critique_files": critiques}),
            ("plain-task", STATUS_PASSED, STRATEGY_REFINE, {"tally": {"a": 2}}),
        ):
            self.run_dir.append_result(TaskResult(task_id=task_id, status=status, strategy=strategy, extra=extra))

        section = report.build_report(self.run_dir).split("## 결과 파일")[1].split("\n## ")[0]
        lines = section.splitlines()
        self.assertIn("- pick-lib, 후보 비교: `%s`" % compare, lines)
        self.assertIn("- count-rows, 답변: `%s`" % answer, lines)
        self.assertIn("- audit, 패널 검토: `%s`" % panel, lines)
        self.assertIn("- essay, 비평: `%s`" % critiques[0], lines)
        self.assertIn("- essay, 비평: `%s`" % critiques[1], lines)
        self.assertNotIn("plain-task", section)
        self.assertNotIn("forty-two", section)

    def test_no_section_when_no_task_recorded_a_file(self):
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_PASSED, extra={"answer": "42"}))
        self.run_dir.append_result(
            TaskResult(
                task_id="t2",
                status=STATUS_PASSED,
                extra={"comparison_file": "", "answer_file": None, "critique_files": []},
            )
        )
        self.assertNotIn("결과 파일", report.build_report(self.run_dir))


class MergeBranchTests(ReportCase):
    def repository(self, name):
        path = self.tmp / name
        (path / ".git").mkdir(parents=True)
        return path

    def section(self):
        return report.build_report(self.run_dir).split("## 병합할 브랜치")[1]

    def test_the_same_branch_name_is_listed_for_each_repository(self):
        one, two = self.repository("one"), self.repository("two")
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_PASSED, workdir=str(one), branch=BRANCH))
        self.run_dir.append_result(TaskResult(task_id="t2", status=STATUS_PASSED, workdir=str(two), branch=BRANCH))
        self.run_dir.append_result(TaskResult(task_id="t3", status=STATUS_FAILED, workdir=str(two), branch=BRANCH))
        lines = self.section().splitlines()
        self.assertIn("- 저장소 `%s`: 브랜치 `%s`" % (one, BRANCH), lines)
        self.assertIn("- 저장소 `%s`: 브랜치 `%s`" % (two, BRANCH), lines)
        self.assertEqual(self.section().count(BRANCH), 2)

    def test_work_folders_inside_one_repository_share_one_line(self):
        repo = self.repository("mono")
        (repo / "web" / "src").mkdir(parents=True)
        (repo / "api").mkdir()
        for task_id, workdir in (("t1", repo / "api"), ("t2", repo / "web" / "src"), ("t3", repo)):
            self.run_dir.append_result(
                TaskResult(task_id=task_id, status=STATUS_PASSED, workdir=str(workdir), branch=BRANCH)
            )
        self.assertEqual(
            [line for line in self.section().splitlines() if line],
            ["- 저장소 `%s`: 브랜치 `%s`" % (repo, BRANCH)],
        )

    def test_a_work_folder_whose_repository_is_not_found_is_named_itself(self):
        workdir = self.tmp / "moved-away" / "sub"
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_PASSED, workdir=str(workdir), branch=BRANCH))
        # No folder above holds .git, whatever the temp folder of this machine is inside of.
        with mock.patch.object(Path, "exists", return_value=False):
            section = self.section()
        self.assertIn("- 저장소 `%s`: 브랜치 `%s`" % (workdir, BRANCH), section.splitlines())

    def test_a_task_without_a_branch_lists_nothing(self):
        repo = self.repository("one")
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_FAILED, workdir=str(repo)))
        self.assertIn("병합할 브랜치가 없습니다.", self.section())
        self.assertNotIn(str(repo), self.section())

    def test_the_last_result_of_a_task_decides_its_branch(self):
        repo = self.repository("one")
        self.run_dir.append_result(
            TaskResult(task_id="t1", status=STATUS_PASSED, workdir=str(repo), branch="llmmanager/old")
        )
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_PASSED, workdir=str(repo), branch=BRANCH))
        self.assertNotIn("llmmanager/old", self.section())
        self.assertIn(BRANCH, self.section())


class RunWarningTests(ReportCase):
    """What the runner could not finish: a repository left on its run branch, a task file not moved."""

    REPO = "D:\\work\\repo"
    MOVE_NOTE = "could not move the task file to done: [WinError 32] file in use: 'a.md'"

    def leave_on_run_branch(self, status="finished"):
        self.run_dir.ensure()
        self.run_dir.save_state({"status": status, "left_on_run_branch": [{"folder": self.REPO, "branch": BRANCH}]})

    def add_unmoved_task(self):
        self.run_dir.append_result(
            TaskResult(
                task_id="a",
                status=STATUS_PASSED,
                reason=self.MOVE_NOTE,
                branch=BRANCH,
                extra={"queue_move_error": self.MOVE_NOTE},
            )
        )

    def test_report_names_a_repository_left_on_its_run_branch(self):
        self.run_dir.append_result(TaskResult(task_id="b", status=STATUS_FAILED, reason="checks failed"))
        self.leave_on_run_branch()
        text = report.build_report(self.run_dir)
        section = text.split("## 실행 브랜치에 남은 저장소")[1].split("\n## ")[0]
        self.assertIn("- 저장소 `%s`: 브랜치 `%s`" % (self.REPO, BRANCH), section.splitlines())
        self.assertIn("git status", section)
        # The rest of the report is still there.
        self.assertIn("## 요약", text)
        self.assertIn("### b (실패)", text)

    def test_report_of_a_run_without_results_still_names_the_repository(self):
        # Interrupted in the first task: nothing is recorded, but the repository is on the run branch.
        self.leave_on_run_branch(status="running")
        text = report.build_report(self.run_dir)
        self.assertIn("결과가 없습니다", text)
        self.assertIn("## 실행 브랜치에 남은 저장소", text)
        self.assertIn("- 저장소 `%s`: 브랜치 `%s`" % (self.REPO, BRANCH), text.splitlines())
        self.assertTrue(text.endswith("\n"))

    def test_report_lists_a_passed_task_whose_file_was_not_moved(self):
        self.add_unmoved_task()
        self.run_dir.append_result(TaskResult(task_id="moved", status=STATUS_PASSED))
        text = report.build_report(self.run_dir)
        self.assertIn("| a | 통과 |", text)
        section = text.split("## 옮기지 못한 작업 파일")[1].split("\n## ")[0]
        entries = [line for line in section.splitlines() if line.startswith("- ")]
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].startswith("- a (통과)"))
        self.assertIn("`done/`", entries[0])
        self.assertIn(self.MOVE_NOTE, entries[0])
        self.assertIn("`ready/`", section)
        self.assertIn("다시 실행", section)

    def test_report_sends_a_failed_task_whose_file_was_not_moved_to_failed(self):
        note = "could not move the task file to failed: gone"
        self.run_dir.append_result(
            TaskResult(task_id="b", status=STATUS_FAILED, reason=note, extra={"queue_move_error": note})
        )
        section = report.build_report(self.run_dir).split("## 옮기지 못한 작업 파일")[1].split("\n## ")[0]
        entries = [line for line in section.splitlines() if line.startswith("- ")]
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].startswith("- b (실패)"))
        self.assertIn("`failed/`", entries[0])

    def test_a_later_result_without_the_move_error_clears_it(self):
        self.add_unmoved_task()
        self.run_dir.append_result(TaskResult(task_id="a", status=STATUS_PASSED))
        self.assertNotIn("옮기지 못한", report.build_report(self.run_dir))
        self.assertNotIn("not moved", report.build_status(self.run_dir))

    def test_no_warning_sections_when_nothing_went_wrong(self):
        self.add_mixed_results()
        self.run_dir.save_state({"status": "finished"})
        text = report.build_report(self.run_dir)
        self.assertNotIn("실행 브랜치에 남은", text)
        self.assertNotIn("옮기지 못한", text)
        self.assertNotIn("warning", report.build_status(self.run_dir))

    def test_unusable_values_are_ignored(self):
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_PASSED, extra={"queue_move_error": ""}))
        self.add_raw_result({"task_id": "t2", "status": STATUS_PASSED, "extra": {"queue_move_error": None}})
        for left in (None, [], "repo", [None, "repo", {}, {"folder": None, "branch": None}]):
            self.run_dir.save_state({"status": "finished", "left_on_run_branch": left})
            text = report.build_report(self.run_dir)
            self.assertNotIn("실행 브랜치에 남은", text)
            self.assertNotIn("옮기지 못한", text)
            self.assertNotIn("None", text)
            self.assertNotIn("warning", report.build_status(self.run_dir))

    def test_status_has_one_line_for_each_warning(self):
        self.add_unmoved_task()
        self.run_dir.append_result(TaskResult(task_id="b", status=STATUS_FAILED, reason="checks failed"))
        self.leave_on_run_branch()
        text = report.build_status(self.run_dir)
        text.encode("ascii")
        lines = text.splitlines()
        self.assertIn("status: finished", lines)
        self.assertIn("passed: 1  failed: 1  skipped: 0  error: 0", lines)
        self.assertIn("warning: repository left on its run branch: %s (%s)" % (self.REPO, BRANCH), lines)
        warnings = [line for line in lines if line.startswith("warning: ")]
        self.assertEqual(len(warnings), 2)
        self.assertTrue(warnings[1].startswith("warning: task file not moved"))
        self.assertTrue(warnings[1].endswith(": a"))

    def test_status_of_a_run_without_results_still_names_the_repository(self):
        self.leave_on_run_branch(status="running")
        lines = report.build_status(self.run_dir).splitlines()
        self.assertIn("status: running", lines)
        self.assertIn("warning: repository left on its run branch: %s (%s)" % (self.REPO, BRANCH), lines)


class BuildStatusTests(ReportCase):
    def test_status_lines(self):
        self.add_mixed_results()
        self.run_dir.save_state({"status": "running"})
        text = report.build_status(self.run_dir)
        text.encode("ascii")
        self.assertIn("20261130-101500", text)
        self.assertIn("running", text)
        self.assertIn("passed: 2", text)
        self.assertIn("failed: 1", text)
        self.assertIn("skipped: 1", text)
        self.assertIn("error: 1", text)
        self.assertLessEqual(len(text.splitlines()), 5)

    def test_status_without_state_or_results(self):
        text = report.build_status(self.run_dir)
        self.assertIn("20261130-101500", text)
        self.assertIn("unknown", text)
        self.assertIn("passed: 0", text)

    def test_null_state_status_is_unknown(self):
        self.run_dir.save_state({"status": None})
        self.assertIn("status: unknown", report.build_status(self.run_dir))

    def test_resumed_task_is_counted_once_with_its_last_result(self):
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_FAILED, reason="interrupted"))
        self.run_dir.append_result(TaskResult(task_id="t2", status=STATUS_SKIPPED, reason="waiting for: t1"))
        self.run_dir.append_result(TaskResult(task_id="t1", status=STATUS_PASSED))
        self.run_dir.append_result(TaskResult(task_id="t2", status=STATUS_PASSED))
        text = report.build_status(self.run_dir)
        self.assertIn("passed: 2", text)
        self.assertIn("failed: 0", text)
        self.assertIn("skipped: 0", text)


if __name__ == "__main__":
    unittest.main()
