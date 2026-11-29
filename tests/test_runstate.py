from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from llmmanager import runstate
from llmmanager.contracts import (
    MODE_FIX,
    STATUS_FAILED,
    STATUS_PASSED,
    AttemptRecord,
    TaskResult,
)
from llmmanager.errors import LlmManagerError
from llmmanager.runstate import RunDir


class TempDirCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "runs"
        self.run = RunDir(self.root, "20261130-101500")


class RunIdTests(unittest.TestCase):
    def test_id_is_date_dash_time(self):
        self.assertEqual(runstate.new_run_id(datetime(2026, 11, 30, 9, 5, 7)), "20261130-090507")

    def test_default_uses_the_current_time(self):
        self.assertRegex(runstate.new_run_id(), r"^\d{8}-\d{6}$")


class FolderTests(TempDirCase):
    def test_run_id_and_path(self):
        self.assertEqual(self.run.run_id, "20261130-101500")
        self.assertEqual(self.run.path, self.root / "20261130-101500")

    def test_nothing_is_created_until_asked(self):
        self.assertFalse(self.root.exists())

    def test_ensure_creates_the_run_folder_and_can_repeat(self):
        self.run.ensure()
        self.run.ensure()
        self.assertTrue(self.run.path.is_dir())

    def test_task_dir_is_created_on_demand(self):
        task_dir = self.run.task_dir("t1")
        self.assertEqual(task_dir, self.run.path / "tasks" / "t1")
        self.assertTrue(task_dir.is_dir())

    def test_attempt_dir_is_created_on_demand(self):
        attempt_dir = self.run.attempt_dir("t1", 2)
        self.assertEqual(attempt_dir, self.run.path / "tasks" / "t1" / "attempt-2")
        self.assertTrue(attempt_dir.is_dir())

    def test_write_text_returns_the_path_and_writes_lf_utf8(self):
        path = self.run.write_text("report.md", "# 보고서\n둘째 줄\n")
        self.assertEqual(path, self.run.path / "report.md")
        self.assertEqual(path.read_bytes(), "# 보고서\n둘째 줄\n".encode("utf-8"))

    def test_write_text_creates_missing_folders(self):
        path = self.run.write_text("tasks/t1/brief.md", "x")
        self.assertEqual(path.read_text(encoding="utf-8"), "x")


class StateTests(TempDirCase):
    def test_missing_state_is_empty(self):
        self.assertEqual(self.run.load_state(), {})

    def test_round_trip(self):
        state = {"status": "running", "counts": {"passed": 1}, "note": "한글"}
        self.run.save_state(state)
        self.assertEqual(self.run.load_state(), state)
        self.assertEqual(RunDir(self.root, self.run.run_id).load_state(), state)

    def test_save_leaves_only_the_state_file(self):
        self.run.save_state({"status": "running"})
        self.assertEqual([p.name for p in self.run.path.iterdir()], ["state.json"])

    def test_save_goes_through_a_temp_file_and_replace(self):
        self.run.save_state({"status": "running"})
        with mock.patch("llmmanager.runstate.os.replace", side_effect=OSError("disk full")) as replace:
            with self.assertRaises(OSError):
                self.run.save_state({"status": "finished"})
        source, target = replace.call_args[0]
        self.assertNotEqual(Path(source), self.run.path / "state.json")
        self.assertEqual(Path(source).parent, self.run.path)
        self.assertEqual(Path(target), self.run.path / "state.json")
        # The interrupted save did not damage the previous state.
        self.assertEqual(self.run.load_state(), {"status": "running"})

    def test_broken_state_file_is_a_clear_error(self):
        self.run.write_text("state.json", "{not json")
        with self.assertRaises(LlmManagerError) as caught:
            self.run.load_state()
        self.assertIn("state.json", str(caught.exception))


class ResultsTests(TempDirCase):
    def test_no_results_file_reads_empty(self):
        self.assertEqual(self.run.read_results(), [])

    def test_append_and_read_with_attempts(self):
        failed = TaskResult(
            task_id="t1",
            status=STATUS_FAILED,
            attempts=[
                AttemptRecord(number=1, model_alias="strong", engine_ok=True, checks_ok=False, failure="테스트 실패"),
                AttemptRecord(number=2, model_alias="fast", mode=MODE_FIX, duration_s=3.5, failure="still red"),
            ],
            duration_s=12.5,
            reason="still red",
        )
        passed = TaskResult(task_id="t2", status=STATUS_PASSED, branch="llmmanager/20261130-101500", commit="abc123")
        self.run.append_result(failed)
        self.run.append_result(passed)

        lines = (self.run.path / "results.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["task_id"], "t1")

        rows = self.run.read_results()
        self.assertEqual([row["task_id"] for row in rows], ["t1", "t2"])
        self.assertEqual(rows[0], failed.to_json())
        self.assertEqual([a["model_alias"] for a in rows[0]["attempts"]], ["strong", "fast"])
        self.assertEqual(rows[0]["attempts"][0]["failure"], "테스트 실패")
        self.assertEqual(rows[0]["attempts"][1]["mode"], MODE_FIX)
        self.assertEqual(rows[1]["branch"], "llmmanager/20261130-101500")

    def test_extra_with_a_path_is_written_as_text(self):
        comparison = Path("tasks") / "t1" / "comparison.md"
        self.run.append_result(TaskResult(task_id="t1", status=STATUS_PASSED, extra={"comparison": comparison}))
        self.assertEqual(self.run.read_results()[0]["extra"], {"comparison": str(comparison)})

    def test_a_line_cut_off_by_an_interruption_is_skipped(self):
        self.run.append_result(TaskResult(task_id="t1", status=STATUS_PASSED))
        with open(str(self.run.path / "results.jsonl"), "a", encoding="utf-8") as handle:
            handle.write('\n{"task_id": "t2", "sta')
        self.assertEqual([row["task_id"] for row in self.run.read_results()], ["t1"])

    def test_unicode_line_separators_inside_text_do_not_split_a_record(self):
        # str.splitlines() also breaks on these; a record holds them literally (ensure_ascii=False).
        for separator in (" ", " ", "\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e"):
            with self.subTest(separator=repr(separator)):
                run = RunDir(self.root, "sep-%04x" % ord(separator))
                text = "bad" + separator + "tail"
                failed = TaskResult(
                    task_id="t1",
                    status=STATUS_FAILED,
                    attempts=[AttemptRecord(number=1, model_alias="strong", failure=text)],
                    reason=text,
                    extra={"answer": text},
                )
                run.append_result(failed)
                run.append_result(TaskResult(task_id="t2", status=STATUS_PASSED))

                rows = run.read_results()
                self.assertEqual([row["task_id"] for row in rows], ["t1", "t2"])
                self.assertEqual(rows[0], failed.to_json())

    def test_a_line_cut_off_inside_a_multibyte_character_is_skipped(self):
        self.run.append_result(TaskResult(task_id="t1", status=STATUS_PASSED, reason="통과"))
        fragment = '{"task_id": "t2", "reason": "테스트 실패'.encode("utf-8")[:-1]
        with open(str(self.run.path / "results.jsonl"), "ab") as handle:
            handle.write(fragment)
        rows = self.run.read_results()
        self.assertEqual([row["task_id"] for row in rows], ["t1"])
        self.assertEqual(rows[0]["reason"], "통과")

    def test_a_damaged_line_does_not_hide_the_lines_after_it(self):
        self.run.append_result(TaskResult(task_id="t1", status=STATUS_PASSED))
        with open(str(self.run.path / "results.jsonl"), "ab") as handle:
            handle.write('{"task_id": "t2", "reason": "실패'.encode("utf-8")[:-1] + b"\n")
        self.run.append_result(TaskResult(task_id="t3", status=STATUS_FAILED, reason="실패"))
        self.assertEqual([row["task_id"] for row in self.run.read_results()], ["t1", "t3"])


class ListingTests(TempDirCase):
    def test_missing_runs_folder(self):
        self.assertEqual(runstate.list_runs(self.root), [])
        self.assertIsNone(runstate.latest_run(self.root))

    def test_runs_are_sorted_and_files_are_ignored(self):
        for run_id in ("20261130-101500", "20261129-235959", "20261130-090000"):
            RunDir(self.root, run_id).ensure()
        (self.root / "notes.txt").write_text("x", encoding="utf-8")
        self.assertEqual(
            runstate.list_runs(self.root),
            ["20261129-235959", "20261130-090000", "20261130-101500"],
        )

    def test_latest_run(self):
        for run_id in ("20261130-101500", "20261129-235959"):
            RunDir(self.root, run_id).ensure()
        latest = runstate.latest_run(self.root)
        self.assertIsInstance(latest, RunDir)
        self.assertEqual(latest.run_id, "20261130-101500")
        self.assertEqual(latest.path, self.root / "20261130-101500")


if __name__ == "__main__":
    unittest.main()
