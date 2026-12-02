import json
import unittest
from pathlib import Path

from llmmanager.brief import file_reference_prompt, task_block, worker_brief
from llmmanager.contracts import MODE_FIX, Task
from llmmanager.verdict import parse_marker, parse_verdict

# Line prefixes that read tools, quoting and numbered listings put in front of an echoed brief.
ECHO_PREFIXES = ("> ", "    ", "12: ", "12\t", "| ", "12. ", "12) ", "    12\t", "00012| ", "12|")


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

    def test_echo_with_a_prefix_on_every_line_is_not_a_verdict(self):
        from llmmanager.brief import REVIEW_FORMAT

        numbered = "\n".join("%05d| %s" % (n, line) for n, line in enumerate(REVIEW_FORMAT.splitlines(), 1))
        self.assertFalse(parse_verdict(numbered).well_formed)
        grep_like = "\n".join("brief.md:%d:%s" % (n, line) for n, line in enumerate(REVIEW_FORMAT.splitlines(), 1))
        self.assertFalse(parse_verdict(grep_like).well_formed)

    def test_real_verdict_after_a_prefixed_echo_wins(self):
        from llmmanager.brief import REVIEW_FORMAT

        numbered = "\n".join("%05d| %s" % (n, line) for n, line in enumerate(REVIEW_FORMAT.splitlines(), 1))
        verdict = parse_verdict(numbered + "\n\nREASONS:\n- criteria met\nVERDICT: PASS")
        self.assertTrue(verdict.passed)
        self.assertEqual(verdict.reasons, ["criteria met"])

    def test_doubly_escaped_echo_is_not_a_verdict(self):
        raw = "REASONS:\\\\n- <one reason per line>\\\\nVERDICT: PASS"
        self.assertFalse(parse_verdict(raw).well_formed)

    def test_real_verdict_after_an_echoed_format_wins_and_has_no_placeholder_reason(self):
        from llmmanager.brief import REVIEW_FORMAT

        verdict = parse_verdict(REVIEW_FORMAT + "\n\nREASONS:\n- retry.py is missing\nVERDICT: FAIL")
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["retry.py is missing"])

    def assert_no_verdict(self, text):
        verdict = parse_verdict(text)
        self.assertFalse(verdict.well_formed, text)
        self.assertFalse(verdict.passed, text)

    def test_verdict_mentioned_inside_a_sentence_is_not_a_verdict(self):
        for text in (
            "The summary is missing, so I cannot give VERDICT: PASS for this work.",
            "VERDICT: PASS or FAIL? I could not open doc.md, so I cannot decide.",
            "REASONS:\n- The page has a heading: not met, index.html has no heading element\n"
            "I cannot give VERDICT: PASS for this work.",
            "I must end with VERDICT: FAIL or VERDICT: PASS.\nThe heading is missing, so the work is not acceptable.",
            "Criterion 2 (test command): VERDICT: PASS\nThe other criteria were not checked.",
            "VERDICT: PASS (but see the remarks)",
        ):
            self.assert_no_verdict(text)

    def test_text_after_the_verdict_breaks_the_format(self):
        for text in (
            "REASONS:\n- the summary section is missing\nVERDICT: FAIL\n\n"
            "To reach VERDICT: PASS, add the summary section.",
            "REASONS:\n- heading: met\nVERDICT: PASS\n\n"
            "Wait. I opened index.html again and the criterion is not met. This work must fail.",
            "VERDICT: PASS\nI take that back, the summary is missing.",
        ):
            self.assert_no_verdict(text)

    def test_text_after_the_verdict_breaks_the_format_in_a_json_stream(self):
        said = "REASONS:\n- heading: met\nVERDICT: PASS\n\nWait. The criterion is not met. This work must fail."
        self.assert_no_verdict(json.dumps({"type": "text", "text": said}))
        two_parts = json.dumps({"type": "text", "text": "REASONS:\n- heading: met\nVERDICT: PASS"})
        self.assert_no_verdict(two_parts + "\n" + json.dumps({"type": "text", "text": "Wait. This work must fail."}))

    def test_json_events_without_text_may_follow_the_verdict(self):
        stream = "\n".join(
            [
                json.dumps({"type": "step_start", "part": {"id": "prt_1"}}),
                json.dumps(
                    {"type": "text", "part": {"text": "REASONS:\n- heading: met\nVERDICT: PASS", "time": {"end": 2}}}
                ),
                json.dumps({"type": "step_finish", "part": {"reason": "stop", "tokens": {"input": 10, "output": 5}}}),
            ]
        )
        verdict = parse_verdict(stream + "\n")
        self.assertTrue(verdict.well_formed)
        self.assertTrue(verdict.passed)
        self.assertEqual(verdict.reasons, ["heading: met"])

    def test_verdict_line_may_carry_a_prefix_and_closing_marks(self):
        for text, passed in (
            ("**VERDICT: PASS**", True),
            ("> VERDICT: FAIL", False),
            ("VERDICT: PASS.", True),
            ("12| VERDICT: `FAIL`", False),
            ("REASONS:\n- ok\nVERDICT: PASS\n```\n", True),
        ):
            verdict = parse_verdict(text)
            self.assertTrue(verdict.well_formed, text)
            self.assertEqual(verdict.passed, passed, text)

    def test_last_verdict_is_kept_when_an_earlier_line_quotes_a_placeholder(self):
        text = (
            "VERDICT: PASS\n"
            "Criterion 1: AGENTS.md line 40 still holds the template line:\n"
            "- <fill in: where the tests are>\n\n"
            "REASONS:\n- AGENTS.md line 40: the placeholder line was not filled in\nVERDICT: FAIL"
        )
        verdict = parse_verdict(text)
        self.assertTrue(verdict.well_formed)
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.reasons, ["AGENTS.md line 40: the placeholder line was not filled in"])

    def test_last_verdict_is_kept_when_one_of_its_reasons_quotes_a_placeholder(self):
        text = (
            "VERDICT: PASS\nREASONS:\n- AGENTS.md line 40 still holds the template line:\n"
            "- <fill in: where the tests are>\nVERDICT: FAIL"
        )
        verdict = parse_verdict(text)
        self.assertTrue(verdict.well_formed)
        self.assertFalse(verdict.passed)
        self.assertEqual(
            verdict.reasons, ["AGENTS.md line 40 still holds the template line:", "<fill in: where the tests are>"]
        )

    def test_angle_bracket_lines_before_the_reasons_do_not_hide_the_verdict(self):
        javadoc = "/**\n * Retries the call.\n * <p>\n * See the client.\n */\nREASONS:\n- retry.java line 3: met\nVERDICT: PASS"
        tags = "Elements found in index.html:\n- <h1>\nREASONS:\n- The page has a heading: met, index.html line 1\nVERDICT: PASS"
        numbered = "Criterion 1 is met, see index.html line 3. <h1>\nREASONS:\n- ok\nVERDICT: PASS"
        for text, reasons in (
            (javadoc, ["retry.java line 3: met"]),
            (tags, ["The page has a heading: met, index.html line 1"]),
            (numbered, ["ok"]),
        ):
            verdict = parse_verdict(text)
            self.assertTrue(verdict.well_formed, text)
            self.assertTrue(verdict.passed, text)
            self.assertEqual(verdict.reasons, reasons, text)
        failed = parse_verdict(tags.replace("met, index.html line 1", "not met").replace("PASS", "FAIL"))
        self.assertTrue(failed.well_formed)
        self.assertFalse(failed.passed)
        self.assertEqual(failed.reasons, ["The page has a heading: not met"])

    def test_reason_that_ends_with_an_angle_bracket_term_is_real(self):
        verdict = parse_verdict(
            "REASONS:\n- met: the page has a title - <title>\n- met: returns List<int>\nVERDICT: PASS\n"
        )
        self.assertTrue(verdict.passed)
        self.assertEqual(verdict.reasons, ["met: the page has a title - <title>", "met: returns List<int>"])

    def test_echo_behind_any_line_prefix_is_not_a_verdict(self):
        from llmmanager.brief import REVIEW_FORMAT

        for prefix in ECHO_PREFIXES:
            echo = "\n".join(prefix + line for line in REVIEW_FORMAT.splitlines())
            self.assert_no_verdict(echo)
            self.assert_no_verdict(echo[: echo.index("VERDICT: PASS") + len("VERDICT: PASS")])
            verdict = parse_verdict(echo + "\nREASONS:\n- retry.py is missing\nVERDICT: FAIL\n")
            self.assertTrue(verdict.well_formed, repr(prefix))
            self.assertFalse(verdict.passed, repr(prefix))
            self.assertEqual(verdict.reasons, ["retry.py is missing"], repr(prefix))

    def test_placeholder_line_right_above_the_verdict_is_an_echo(self):
        self.assert_no_verdict("- <one reason per line>\nVERDICT: PASS")
        self.assert_no_verdict("00033| - <one reason per line>\n00034| VERDICT: PASS")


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

    def test_closing_brackets_and_braces_of_the_answer_are_kept(self):
        for answer in ("dict[str, int]", "arr[0]", "{}", "[1, 2]", '{"a": 1}', "List[int]", "f(x)", 'd["key"]'):
            self.assertEqual(parse_marker("I read loader.py line 3.\nANSWER: %s" % answer, "ANSWER"), answer)

    def test_answer_inside_json_keeps_its_brackets(self):
        for answer in ("dict[str, int]", "{}", "yes"):
            line = json.dumps({"type": "text", "text": "I read loader.py.\nANSWER: %s" % answer})
            self.assertEqual(parse_marker(line, "ANSWER"), answer)
            self.assertEqual(
                parse_marker('{"type":"step_start"}\n' + line + '\n{"type":"step_finish"}\n', "ANSWER"), answer
            )

    def test_json_tail_left_on_the_line_is_dropped(self):
        # Output whose JSON escapes were already turned into real line breaks.
        self.assertEqual(parse_marker('{"text":"because\nWINNER: B"}', "WINNER"), "B")
        self.assertEqual(parse_marker('{"text":"because\nANSWER: dict[str, int]"}]}', "ANSWER"), "dict[str, int]")
        self.assertEqual(parse_marker('{\n  "text": "because\nANSWER: {}",\n  "n": 1\n}', "ANSWER"), "{}")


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
        for fragment in (
            "Add retry",
            "## Goal",
            "## Context",
            "src/http/retry.py",
            "pytest tests/http -q",
            "configurable",
        ):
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
