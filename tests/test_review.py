from __future__ import annotations

import json
import unittest
from pathlib import Path

from llmmanager.brief import REVIEW_FORMAT
from llmmanager.contracts import AGENT_REVIEWER, EngineResult, Task
from llmmanager.review import ask_verdict, build_review_prompt, review_task
from tests.support import make_site

WORKDIR = Path("work")
LOG_DIR = Path("logs") / "review"

PASS_TEXT = "All criteria hold.\nREASONS:\n- retry count is read from config (src/http/retry.py:12)\nVERDICT: PASS\n"
FAIL_TEXT = "REASONS:\n- retry.py is missing\n- no test covers the timeout\nVERDICT: FAIL\n"
MALFORMED_TEXT = "I think the work looks good."
# Line prefixes that read tools, quoting and numbered listings put in front of an echoed brief.
ECHO_PREFIXES = ("> ", "    ", "12: ", "12\t", "| ", "12. ", "12) ", "    12\t", "00012| ", "12|")


def numbered(text):
    """``text`` as a read tool shows it: every line with its line number."""
    return "\n".join("%05d| %s" % (number, line) for number, line in enumerate(text.splitlines(), 1))


def make_task():
    return Task(
        id="t1",
        title="Add retry",
        goal="Add retry to the client.",
        context="Read src/http/client.py.",
        deliverables=["src/http/retry.py"],
        checks=["pytest tests/http -q"],
        criteria=["Retry count is configurable", "The public signature is unchanged"],
    )


class FakeEngine:
    """Returns the queued results in order and records every call."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def run_agent(self, **kwargs):
        self.calls.append(kwargs)
        return self.results.pop(0)


def ask(engine, prompt="PROMPT"):
    return ask_verdict(engine, model_alias="fast", prompt=prompt, workdir=WORKDIR, log_dir=LOG_DIR, timeout_s=30)


class BuildReviewPromptTest(unittest.TestCase):
    def test_contains_every_criterion_and_the_format(self):
        prompt = build_review_prompt(make_task())
        self.assertIn("Retry count is configurable", prompt)
        self.assertIn("The public signature is unchanged", prompt)
        self.assertIn(REVIEW_FORMAT, prompt)

    def test_ends_with_the_format(self):
        self.assertTrue(build_review_prompt(make_task()).rstrip().endswith("VERDICT: FAIL"))

    def test_contains_the_task_block(self):
        prompt = build_review_prompt(make_task())
        for fragment in ("# Task: Add retry", "Add retry to the client.", "src/http/retry.py", "pytest tests/http -q"):
            self.assertIn(fragment, prompt)

    def test_contains_the_check_summary(self):
        prompt = build_review_prompt(make_task(), check_summary="[PASS] command: pytest tests/http -q")
        self.assertIn("[PASS] command: pytest tests/http -q", prompt)

    def check_results(self, task, **kwargs):
        """The text of the brief's check results section."""
        prompt = build_review_prompt(task, **kwargs)
        section = prompt[prompt.index("## Check results") : prompt.index(REVIEW_FORMAT)]
        return section.split("\n", 1)[1].strip()

    def test_without_a_summary_says_that_the_checks_passed(self):
        # The harness calls the reviewer only after every deliverable and check command passed.
        results = self.check_results(make_task())
        self.assertNotIn("No check results were given", results)
        self.assertEqual(
            results.splitlines(),
            [
                "The harness checked every deliverable file. Each one exists and is not empty.",
                "The harness ran every check command. Each one exited with code 0.",
                "Do not run the check commands again.",
            ],
        )

    def test_without_a_summary_and_with_deliverables_only(self):
        task = make_task()
        task.checks = []
        self.assertEqual(
            self.check_results(task).splitlines(),
            [
                "The harness checked every deliverable file. Each one exists and is not empty.",
                "This task has no check commands.",
            ],
        )

    def test_without_a_summary_and_with_check_commands_only(self):
        task = make_task()
        task.deliverables = []
        self.assertEqual(
            self.check_results(task).splitlines(),
            [
                "The harness ran every check command. Each one exited with code 0.",
                "Do not run the check commands again.",
            ],
        )

    def test_without_a_summary_and_with_nothing_to_check(self):
        task = make_task()
        task.deliverables = []
        task.checks = []
        self.assertEqual(self.check_results(task), "This task has no check commands.")

    def test_blank_summary_counts_as_no_summary(self):
        self.assertEqual(self.check_results(make_task(), check_summary=" \n"), self.check_results(make_task()))

    def test_given_summary_replaces_the_statement(self):
        summary = "[PASS] deliverable: src/http/retry.py\n[PASS] command: pytest tests/http -q"
        self.assertEqual(self.check_results(make_task(), check_summary=summary), summary)

    def test_no_placeholder_is_left(self):
        for summary in ("", "[PASS] deliverable: src/http/retry.py"):
            prompt = build_review_prompt(make_task(), check_summary=summary)
            self.assertNotIn("{{", prompt)
            self.assertNotIn("}}", prompt)

    def test_placeholder_text_inside_the_task_is_kept_as_written(self):
        task = make_task()
        task.goal = "Render {{checks}} and {{format}} in the template."
        self.assertIn("Render {{checks}} and {{format}} in the template.", build_review_prompt(task))

    def test_placeholder_text_inside_the_check_summary_is_kept_as_written(self):
        summary = "[FAIL] command: pytest\nE  AssertionError: '{{task}}' != '{{format}}' ({{checks}})"
        prompt = build_review_prompt(make_task(), check_summary=summary)
        self.assertIn(summary, prompt)
        self.assertEqual(prompt.count("# Task:"), 1)
        self.assertEqual(prompt.count(REVIEW_FORMAT), 1)

    def test_says_the_reviewer_is_strict_and_cannot_edit(self):
        prompt = build_review_prompt(make_task())
        self.assertIn("strict reviewer", prompt)
        self.assertIn("cannot edit", prompt)
        self.assertIn("not met", prompt)


class AskVerdictTest(unittest.TestCase):
    def test_pass(self):
        engine = FakeEngine(EngineResult(ok=True, text=PASS_TEXT))
        verdict = ask(engine)
        self.assertTrue(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["retry count is read from config (src/http/retry.py:12)"])
        self.assertEqual(len(engine.calls), 1)

    def test_runs_the_reviewer_agent_with_the_given_arguments(self):
        engine = FakeEngine(EngineResult(ok=True, text=PASS_TEXT))
        ask(engine, prompt="THE PROMPT")
        self.assertEqual(
            engine.calls[0],
            {
                "agent": AGENT_REVIEWER,
                "model_alias": "fast",
                "prompt": "THE PROMPT",
                "workdir": WORKDIR,
                "timeout_s": 30,
                "log_dir": LOG_DIR,
            },
        )

    def test_fail_with_reasons(self):
        engine = FakeEngine(EngineResult(ok=True, text=FAIL_TEXT))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["retry.py is missing", "no test covers the timeout"])
        self.assertEqual(len(engine.calls), 1)

    def test_malformed_then_well_formed_on_retry(self):
        engine = FakeEngine(EngineResult(ok=True, text=MALFORMED_TEXT), EngineResult(ok=True, text=PASS_TEXT))
        verdict = ask(engine, prompt="THE PROMPT")
        self.assertTrue(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(len(engine.calls), 2)
        retry = engine.calls[1]
        self.assertEqual(retry["log_dir"], LOG_DIR / "retry")
        self.assertEqual(retry["agent"], AGENT_REVIEWER)
        self.assertEqual(retry["model_alias"], "fast")
        self.assertEqual(retry["workdir"], WORKDIR)
        self.assertEqual(retry["timeout_s"], 30)
        self.assertTrue(retry["prompt"].startswith("THE PROMPT"))
        self.assertIn(REVIEW_FORMAT, retry["prompt"])

    def test_malformed_then_fail_on_retry(self):
        engine = FakeEngine(EngineResult(ok=True, text=MALFORMED_TEXT), EngineResult(ok=True, text=FAIL_TEXT))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.reasons, ["retry.py is missing", "no test covers the timeout"])

    def test_malformed_twice(self):
        engine = FakeEngine(EngineResult(ok=True, text=MALFORMED_TEXT), EngineResult(ok=True, text="Still fine."))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertFalse(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["review output had no VERDICT line"])
        self.assertEqual(len(engine.calls), 2)

    def test_malformed_twice_keeps_the_agent_text(self):
        engine = FakeEngine(EngineResult(ok=True, text=MALFORMED_TEXT), EngineResult(ok=True, text="Still fine."))
        self.assertEqual(ask(engine).raw, "Still fine.")

    def test_malformed_twice_keeps_raw_stdout_when_the_text_is_blank(self):
        engine = FakeEngine(
            EngineResult(ok=True, text=MALFORMED_TEXT),
            EngineResult(ok=True, text=" \n", raw_stdout='{"type":"step"}'),
        )
        verdict = ask(engine)
        self.assertEqual(verdict.reasons, ["review output had no VERDICT line"])
        self.assertEqual(verdict.raw, '{"type":"step"}')

    def test_empty_output_twice(self):
        engine = FakeEngine(EngineResult(ok=True, text=""), EngineResult(ok=True, text=""))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.reasons, ["review output had no VERDICT line"])

    def test_engine_timeout(self):
        engine = FakeEngine(EngineResult(ok=False, text="", timed_out=True))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertEqual(len(verdict.reasons), 1)
        self.assertIn("timed out", verdict.reasons[0])
        self.assertEqual(len(engine.calls), 1)

    def test_engine_exit_code(self):
        engine = FakeEngine(EngineResult(ok=False, text="", returncode=3))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertIn("exit code 3", verdict.reasons[0])
        self.assertEqual(len(engine.calls), 1)

    def test_engine_start_error(self):
        engine = FakeEngine(EngineResult(ok=False, text="", error="opencode: command not found"))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertIn("opencode: command not found", verdict.reasons[0])

    def test_engine_failure_never_passes_even_with_a_pass_line(self):
        engine = FakeEngine(EngineResult(ok=False, text=PASS_TEXT, raw_stdout=PASS_TEXT, returncode=1))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertIn("exit code 1", verdict.reasons[0])

    def test_engine_failure_keeps_the_agent_text(self):
        engine = FakeEngine(EngineResult(ok=False, text="partial answer", raw_stdout="{}", returncode=1))
        self.assertEqual(ask(engine).raw, "partial answer")

    def test_engine_failure_with_blank_text_keeps_raw_stdout(self):
        engine = FakeEngine(EngineResult(ok=False, text="   \n", raw_stdout="OOM killed", returncode=137))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertIn("exit code 137", verdict.reasons[0])
        self.assertEqual(verdict.raw, "OOM killed")

    def test_engine_failure_on_the_retry(self):
        engine = FakeEngine(EngineResult(ok=True, text=MALFORMED_TEXT), EngineResult(ok=False, text="", timed_out=True))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertIn("timed out", verdict.reasons[0])
        self.assertEqual(len(engine.calls), 2)

    def test_verdict_only_in_raw_stdout(self):
        raw = '{"type":"x","part":{"body":"REASONS:\\n- file missing\\nVERDICT: FAIL"}}'
        engine = FakeEngine(EngineResult(ok=True, text="", raw_stdout=raw))
        verdict = ask(engine)
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["file missing"])
        self.assertEqual(len(engine.calls), 1)

    def test_pass_only_in_raw_stdout(self):
        raw = '{"part":{"body":"REASONS:\\n- all met\\nVERDICT: PASS"}}'
        engine = FakeEngine(EngineResult(ok=True, text="no marker here", raw_stdout=raw))
        self.assertTrue(ask(engine).passed)

    def test_verdict_followed_by_more_keys_on_its_json_line_is_used(self):
        # The text part of a JSON stream line is rarely the last key: time stamps and ids follow it.
        raw = (
            '{"type":"step_start","part":{"id":"prt_1"}}\n'
            '{"type":"text","part":{"id":"prt_2","text":"REASONS:\\n- all met\\nVERDICT: PASS",'
            '"time":{"start":1764460800000,"end":1764460801000}}}\n'
            '{"type":"step_finish","part":{"reason":"stop"}}\n'
        )
        self.assertEqual(json.loads(raw.splitlines()[1])["part"]["text"], "REASONS:\n- all met\nVERDICT: PASS")
        engine = FakeEngine(EngineResult(ok=True, text="", raw_stdout=raw))
        verdict = ask(engine)
        self.assertTrue(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["all met"])
        self.assertEqual(verdict.raw, raw)
        self.assertEqual(len(engine.calls), 1)

    def test_format_echoed_from_the_brief_is_not_a_verdict(self):
        prompt = build_review_prompt(make_task())
        echo = json.dumps({"tool": "read", "output": prompt}) + "\n" + json.dumps({"text": MALFORMED_TEXT})
        engine = FakeEngine(
            EngineResult(ok=True, text=MALFORMED_TEXT, raw_stdout=echo),
            EngineResult(ok=True, text=prompt + "\n" + MALFORMED_TEXT, raw_stdout=echo),
        )
        verdict = ask(engine, prompt=prompt)
        self.assertEqual(len(engine.calls), 2)
        self.assertFalse(verdict.passed)
        self.assertFalse(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["review output had no VERDICT line"])

    def test_real_verdict_after_an_echoed_format_is_used(self):
        prompt = build_review_prompt(make_task())
        engine = FakeEngine(EngineResult(ok=True, text=prompt + "\n" + PASS_TEXT))
        verdict = ask(engine, prompt=prompt)
        self.assertTrue(verdict.passed)
        self.assertEqual(len(engine.calls), 1)

    def test_verdict_without_reasons_after_an_echoed_brief_is_used(self):
        prompt = build_review_prompt(make_task())
        for line, passed in (("VERDICT: PASS", True), ("VERDICT: FAIL", False)):
            text = prompt + "\nI checked every criterion.\n" + line + "\n"
            engine = FakeEngine(EngineResult(ok=True, text=text))
            verdict = ask(engine, prompt=prompt)
            self.assertEqual(verdict.passed, passed, line)
            self.assertTrue(verdict.well_formed, line)
            self.assertEqual(verdict.reasons, [], line)
            self.assertEqual(verdict.raw, text, line)
            self.assertEqual(len(engine.calls), 1, line)

    def test_verdict_without_reasons_after_an_echo_in_raw_stdout_is_used(self):
        prompt = build_review_prompt(make_task())
        raw = json.dumps({"tool": "read", "output": prompt}) + "\n" + json.dumps({"text": "All met.\nVERDICT: PASS"})
        engine = FakeEngine(EngineResult(ok=True, text="", raw_stdout=raw))
        verdict = ask(engine, prompt=prompt)
        self.assertTrue(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, [])
        self.assertEqual(len(engine.calls), 1)

    def test_reply_with_placeholder_reasons_is_not_a_verdict(self):
        prompt = build_review_prompt(make_task())
        for line in ("VERDICT: PASS", "VERDICT: FAIL"):
            text = "REASONS:\n- <one reason per line>\n" + line + "\n"
            engine = FakeEngine(EngineResult(ok=True, text=text), EngineResult(ok=True, text=prompt + "\n" + text))
            verdict = ask(engine, prompt=prompt)
            self.assertEqual(len(engine.calls), 2, line)
            self.assertFalse(verdict.passed, line)
            self.assertFalse(verdict.well_formed, line)
            self.assertEqual(verdict.reasons, ["review output had no VERDICT line"], line)

    def assert_asked_twice_without_a_verdict(self, engine, verdict, label=""):
        self.assertEqual(len(engine.calls), 2, label)
        self.assertFalse(verdict.passed, label)
        self.assertFalse(verdict.well_formed, label)
        self.assertEqual(verdict.reasons, ["review output had no VERDICT line"], label)

    def test_line_numbered_echo_of_the_brief_is_not_a_verdict(self):
        # The default prompt mode is file-reference: the reviewer reads the brief through a tool,
        # and the tool output (with line numbers) is part of the raw stream.
        prompt = build_review_prompt(make_task())
        echo = json.dumps({"tool": "read", "output": numbered(prompt)}) + "\n" + json.dumps({"text": MALFORMED_TEXT})
        engine = FakeEngine(
            EngineResult(ok=True, text=MALFORMED_TEXT, raw_stdout=echo),
            EngineResult(ok=True, text=MALFORMED_TEXT, raw_stdout=echo),
        )
        verdict = ask(engine, prompt=prompt)
        self.assert_asked_twice_without_a_verdict(engine, verdict)
        self.assertEqual(verdict.raw, MALFORMED_TEXT)
        self.assertTrue(engine.calls[1]["prompt"].startswith(prompt))
        self.assertTrue(engine.calls[1]["prompt"].endswith(REVIEW_FORMAT))

    def test_prefixed_echoes_of_the_brief_are_not_a_verdict(self):
        prompt = build_review_prompt(make_task())
        for prefix in ECHO_PREFIXES:
            echo = "\n".join(prefix + line for line in prompt.splitlines())
            engine = FakeEngine(
                EngineResult(ok=True, text=echo + "\n" + MALFORMED_TEXT),
                EngineResult(ok=True, text=echo.replace("\n", "\r\n") + "\r\n" + MALFORMED_TEXT),
            )
            self.assert_asked_twice_without_a_verdict(engine, ask(engine, prompt=prompt), repr(prefix))

    def test_prefixed_echoes_in_raw_stdout_are_not_a_verdict(self):
        prompt = build_review_prompt(make_task())
        for prefix in ECHO_PREFIXES:
            echo = "\n".join(prefix + line for line in prompt.splitlines())
            raw = json.dumps({"tool": "read", "output": echo}) + "\n" + json.dumps({"text": MALFORMED_TEXT})
            engine = FakeEngine(
                EngineResult(ok=True, text=MALFORMED_TEXT, raw_stdout=raw),
                EngineResult(ok=True, text="", raw_stdout=raw),
            )
            self.assert_asked_twice_without_a_verdict(engine, ask(engine, prompt=prompt), repr(prefix))

    def test_echo_cut_after_the_first_alternative_never_passes(self):
        # An echo that stops right after the example "VERDICT: PASS" must not count as a PASS.
        prompt = build_review_prompt(make_task())
        cut = prompt[: prompt.index("VERDICT: PASS") + len("VERDICT: PASS")]
        self.assertNotIn("VERDICT: FAIL", cut)
        echoes = [numbered(cut)] + ["\n".join(prefix + line for line in cut.splitlines()) for prefix in ECHO_PREFIXES]
        for echo in [cut] + echoes:
            text = echo + "\n" + MALFORMED_TEXT
            engine = FakeEngine(EngineResult(ok=True, text=text), EngineResult(ok=True, text=text))
            self.assert_asked_twice_without_a_verdict(engine, ask(engine, prompt=prompt), repr(echo[-60:]))

    def test_echo_cut_after_the_first_alternative_in_raw_stdout_never_passes(self):
        prompt = build_review_prompt(make_task())
        cut = prompt[: prompt.index("VERDICT: PASS") + len("VERDICT: PASS")]
        raw = json.dumps({"tool": "read", "output": numbered(cut)}) + "\n" + json.dumps({"text": MALFORMED_TEXT})
        engine = FakeEngine(
            EngineResult(ok=True, text=MALFORMED_TEXT, raw_stdout=raw),
            EngineResult(ok=True, text=MALFORMED_TEXT, raw_stdout=raw),
        )
        self.assert_asked_twice_without_a_verdict(engine, ask(engine, prompt=prompt))

    def test_real_verdict_after_a_prefixed_echo_is_used(self):
        prompt = build_review_prompt(make_task())
        for prefix in ECHO_PREFIXES:
            text = "\n".join(prefix + line for line in prompt.splitlines()) + "\n" + FAIL_TEXT
            engine = FakeEngine(EngineResult(ok=True, text=text))
            verdict = ask(engine, prompt=prompt)
            self.assertEqual(len(engine.calls), 1, repr(prefix))
            self.assertFalse(verdict.passed, repr(prefix))
            self.assertTrue(verdict.well_formed, repr(prefix))
            self.assertEqual(verdict.reasons, ["retry.py is missing", "no test covers the timeout"], repr(prefix))
            self.assertEqual(verdict.raw, text, repr(prefix))

    def test_numbered_reasons_are_kept(self):
        text = "REASONS:\n1. retry.py is missing\n2) no test covers the timeout\nVERDICT: FAIL\n"
        engine = FakeEngine(EngineResult(ok=True, text=text))
        verdict = ask(engine)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["retry.py is missing", "no test covers the timeout"])
        self.assertEqual(len(engine.calls), 1)

    def test_reason_that_ends_with_an_angle_bracket_term_is_kept(self):
        text = "REASONS:\n- met: the page has a title - <title>\n- met: returns List<int>\nVERDICT: PASS\n"
        engine = FakeEngine(EngineResult(ok=True, text=text))
        verdict = ask(engine)
        self.assertTrue(verdict.passed)
        self.assertEqual(verdict.reasons, ["met: the page has a title - <title>", "met: returns List<int>"])
        self.assertEqual(verdict.raw, text)
        self.assertEqual(len(engine.calls), 1)

    def test_real_verdict_after_a_line_numbered_echo_is_used(self):
        prompt = build_review_prompt(make_task())
        raw = json.dumps({"tool": "read", "output": numbered(prompt)}) + "\n" + json.dumps({"text": FAIL_TEXT})
        engine = FakeEngine(EngineResult(ok=True, text="", raw_stdout=raw))
        verdict = ask(engine, prompt=prompt)
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["retry.py is missing", "no test covers the timeout"])
        self.assertEqual(verdict.raw, raw)
        self.assertEqual(len(engine.calls), 1)

    def test_echo_of_the_retry_prompt_is_not_a_verdict(self):
        prompt = build_review_prompt(make_task())
        engine = FakeEngine(EngineResult(ok=True, text=MALFORMED_TEXT), EngineResult(ok=True, text=MALFORMED_TEXT))
        ask(engine, prompt=prompt)
        retry_prompt = engine.calls[1]["prompt"]
        engine = FakeEngine(
            EngineResult(ok=True, text=MALFORMED_TEXT),
            EngineResult(ok=True, text=retry_prompt + "\n" + MALFORMED_TEXT),
        )
        verdict = ask(engine, prompt=prompt)
        self.assertFalse(verdict.well_formed)
        self.assertEqual(verdict.reasons, ["review output had no VERDICT line"])

    def test_text_wins_over_raw_stdout(self):
        engine = FakeEngine(EngineResult(ok=True, text=FAIL_TEXT, raw_stdout="VERDICT: PASS"))
        self.assertFalse(ask(engine).passed)


class ReviewTaskTest(unittest.TestCase):
    def test_uses_the_review_prompt_and_the_review_timeout(self):
        site = make_site({"limits": {"review_timeout_s": 77}})
        engine = FakeEngine(EngineResult(ok=True, text=PASS_TEXT))
        task = make_task()
        verdict = review_task(engine, site, task, "fast", WORKDIR, LOG_DIR, check_summary="[PASS] command: pytest")
        self.assertTrue(verdict.passed)
        call = engine.calls[0]
        self.assertEqual(call["agent"], AGENT_REVIEWER)
        self.assertEqual(call["model_alias"], "fast")
        self.assertEqual(call["workdir"], WORKDIR)
        self.assertEqual(call["log_dir"], LOG_DIR)
        self.assertEqual(call["timeout_s"], 77)
        self.assertEqual(call["prompt"], build_review_prompt(task, check_summary="[PASS] command: pytest"))

    def test_without_a_summary_the_brief_says_that_the_checks_passed(self):
        # The wiring calls review_task without a summary, and only after the checks passed.
        engine = FakeEngine(EngineResult(ok=True, text=PASS_TEXT))
        review_task(engine, make_site(), make_task(), "fast", WORKDIR, LOG_DIR)
        prompt = engine.calls[0]["prompt"]
        self.assertNotIn("No check results were given", prompt)
        self.assertIn("The harness ran every check command. Each one exited with code 0.", prompt)
        self.assertIn("Do not run the check commands again.", prompt)

    def test_fail_is_returned(self):
        engine = FakeEngine(EngineResult(ok=True, text=FAIL_TEXT))
        verdict = review_task(engine, make_site(), make_task(), "strong", WORKDIR, LOG_DIR)
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.reasons, ["retry.py is missing", "no test covers the timeout"])


if __name__ == "__main__":
    unittest.main()
