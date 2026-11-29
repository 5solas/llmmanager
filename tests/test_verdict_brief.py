import unittest
from pathlib import Path

from llmmanager.brief import file_reference_prompt, task_block, worker_brief
from llmmanager.contracts import MODE_FIX, Task
from llmmanager.verdict import parse_marker, parse_verdict


class VerdictTest(unittest.TestCase):
    def test_pass_with_reasons(self):
        verdict = parse_verdict("Looks fine.\nREASONS:\n- tests cover the retry\n- names are clear\nVERDICT: PASS\n")
        self.assertTrue(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["tests cover the retry", "names are clear"])

    def test_fail(self):
        verdict = parse_verdict("REASONS:\n- signature changed\nVERDICT: FAIL")
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.reasons, ["signature changed"])

    def test_last_verdict_wins(self):
        verdict = parse_verdict("The format is VERDICT: PASS or VERDICT: FAIL.\nREASONS:\n- broken\nVERDICT: FAIL")
        self.assertFalse(verdict.passed)

    def test_missing_verdict_is_a_malformed_fail(self):
        verdict = parse_verdict("I think it is good.")
        self.assertFalse(verdict.passed)
        self.assertFalse(verdict.well_formed)

    def test_empty_text(self):
        self.assertFalse(parse_verdict("").well_formed)

    def test_markdown_decoration_and_case(self):
        self.assertTrue(parse_verdict("verdict: **pass**").passed)

    def test_json_escaped_output(self):
        raw = '{"type":"text","text":"REASONS:\\n- file missing\\nVERDICT: FAIL"}'
        verdict = parse_verdict(raw)
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["file missing"])

    def test_passing_word_is_not_a_verdict(self):
        self.assertFalse(parse_verdict("VERDICT: PASSING maybe").well_formed)

    def test_pass_without_reasons_is_well_formed(self):
        verdict = parse_verdict("All criteria are met.\nVERDICT: PASS")
        self.assertTrue(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, [])

    def test_echoed_format_alone_is_not_a_verdict(self):
        from llmmanager.brief import REVIEW_FORMAT

        verdict = parse_verdict("I read the brief:\n" + REVIEW_FORMAT)
        self.assertFalse(verdict.well_formed)
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.reasons, [])

    def test_real_verdict_before_an_echoed_format_wins(self):
        from llmmanager.brief import REVIEW_FORMAT

        verdict = parse_verdict("REASONS:\n- all good\nVERDICT: PASS\n\nThe brief said:\n" + REVIEW_FORMAT)
        self.assertTrue(verdict.passed)
        self.assertEqual(verdict.reasons, ["all good"])

    def test_real_verdict_after_an_echoed_format_wins_and_has_no_placeholder_reason(self):
        from llmmanager.brief import REVIEW_FORMAT

        verdict = parse_verdict(REVIEW_FORMAT + "\n\nREASONS:\n- retry.py is missing\nVERDICT: FAIL")
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["retry.py is missing"])


class MarkerTest(unittest.TestCase):
    def test_last_marker_value(self):
        self.assertEqual(parse_marker("ANSWER: 1\nmore\nANSWER: 42\n", "ANSWER"), "42")

    def test_missing_marker(self):
        self.assertIsNone(parse_marker("no marker here", "WINNER"))

    def test_json_escaped_marker(self):
        self.assertEqual(parse_marker('{"text":"because\\nWINNER: B"}', "WINNER"), "B")

    def test_decorated_marker(self):
        self.assertEqual(parse_marker("**WINNER:** `A`", "WINNER"), "A")

    def test_placeholder_value_is_skipped(self):
        self.assertIsNone(parse_marker("End with:\nANSWER: <short answer>", "ANSWER"))
        self.assertEqual(parse_marker("ANSWER: 7\nFormat was:\nANSWER: <short answer>", "ANSWER"), "7")
        self.assertEqual(parse_marker("WINNER: <letter>\nso\nWINNER: B", "WINNER"), "B")


class BriefTest(unittest.TestCase):
    def make_task(self):
        return Task(
            id="t1",
            title="Add retry",
            goal="Add retry to the client.",
            context="Read src/http/client.py.",
            deliverables=["src/http/retry.py"],
            checks=["pytest tests/http -q"],
            criteria=["Retry count is configurable"],
        )

    def test_task_block_has_every_section(self):
        block = task_block(self.make_task())
        for fragment in ("Add retry", "## Goal", "## Context", "src/http/retry.py", "pytest tests/http -q", "configurable"):
            self.assertIn(fragment, block)

    def test_task_block_leaves_out_empty_sections(self):
        block = task_block(Task(id="t", title="T", goal="G", criteria=["c"]))
        self.assertNotIn("## Context", block)
        self.assertNotIn("Check commands", block)

    def test_first_attempt_brief(self):
        brief = worker_brief(self.make_task())
        self.assertIn("Rules:", brief)
        self.assertIn("DONE", brief)
        self.assertNotIn("Failure output", brief)

    def test_fix_brief_carries_feedback(self):
        brief = worker_brief(self.make_task(), mode=MODE_FIX, feedback="AssertionError: 1 != 2", attempt=2)
        self.assertIn("attempt 2", brief)
        self.assertIn("Do not start over", brief)
        self.assertIn("AssertionError: 1 != 2", brief)

    def test_fresh_retry_brief_says_previous_attempt_was_removed(self):
        brief = worker_brief(self.make_task(), feedback="boom", attempt=3)
        self.assertIn("was removed", brief)

    def test_hint_is_included(self):
        self.assertIn("Approach to take: smallest change", worker_brief(self.make_task(), hint="smallest change"))

    def test_file_reference_prompt_names_the_file(self):
        self.assertIn("brief.md", file_reference_prompt(Path("runs") / "x" / "brief.md"))


if __name__ == "__main__":
    unittest.main()
