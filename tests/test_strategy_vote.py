"""Tests for the vote strategy (llmmanager.strategies.vote)."""

from __future__ import annotations

import _thread
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from llmmanager.contracts import (
    AGENT_REVIEWER,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_VOTE,
    CheckItem,
    CheckReport,
    EngineResult,
    RunContext,
    Task,
)
from llmmanager.strategies import vote
from llmmanager.verdict import parse_marker
from tests.support import make_site


def reply(answer: str, reasoning: str = "I read the files.") -> str:
    return "%s\nANSWER: %s" % (reasoning, answer)


class FakeEngine:
    """Thread-safe engine fake. ``replies[i]`` is what sample i + 1 gets (found through its log folder).

    A reply is the session's final text, an ``EngineResult``, an exception to raise,
    or a function that is called inside the session and returns one of those.
    ``gate`` is an optional ``threading.Barrier`` every call waits on: it proves that
    many calls really are inside ``run_agent`` at the same time.
    """

    def __init__(self, replies: list[Any], gate: threading.Barrier | None = None) -> None:
        self.replies = replies
        self.gate = gate
        self.calls: list[dict[str, Any]] = []
        self.max_active = 0
        self._active = 0
        self._lock = threading.Lock()

    def run_agent(self, *, agent, model_alias, prompt, workdir, timeout_s, log_dir=None, variant=""):
        assert log_dir is not None, "the vote strategy gives every sample its own log folder"
        index = int(log_dir.name.split("-")[1]) - 1
        with self._lock:
            self._active += 1
            self.max_active = max(self.max_active, self._active)
            self.calls.append(
                {
                    "index": index,
                    "agent": agent,
                    "model": model_alias,
                    "prompt": prompt,
                    "workdir": workdir,
                    "timeout_s": timeout_s,
                    "log_dir": log_dir,
                    "variant": variant,
                }
            )
        try:
            if self.gate is not None:
                self.gate.wait(timeout=10)
                time.sleep(0.05)  # stay active long enough for any extra call to be counted
            value = self.replies[index]
            if callable(value):
                value = value()
            if isinstance(value, Exception):
                raise value
            if isinstance(value, EngineResult):
                return value
            return EngineResult(ok=True, text=value, returncode=0, duration_s=1.5)
        finally:
            with self._lock:
                self._active -= 1

    def by_index(self) -> dict[int, dict[str, Any]]:
        return dict((call["index"], call) for call in self.calls)


class VoteTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.workdir = root / "work"
        self.workdir.mkdir()
        self.run_dir = root / "run"
        self.task_dir = self.run_dir / "tasks" / "q1"  # not created: the strategy must create it
        self.checker_calls: list[Path] = []
        self.failing_checks: list[str] = []
        self.checker_raises: Exception | None = None

    def checker(self, task: Task, workdir: Path) -> CheckReport:
        """Deliverables are looked up in the folder; a command fails when it is in ``failing_checks``."""
        self.checker_calls.append(Path(workdir))
        if self.checker_raises is not None:
            raise self.checker_raises
        items = []
        for name in task.deliverables:
            found = (Path(workdir) / name).is_file()
            items.append(CheckItem("deliverable", name, found, "" if found else "missing"))
        for command in task.checks:
            failing = command in self.failing_checks
            items.append(CheckItem("command", command, not failing, "exit code 1" if failing else ""))
        return CheckReport(items)

    def make_task(self, **fields: Any) -> Task:
        values: dict[str, Any] = dict(
            id="q1",
            title="Leak cause",
            goal="Is the memory leak caused by the cache in app/cache.py? Answer yes or no.",
            criteria=["The answer is supported by the code."],
            strategy=STRATEGY_VOTE,
        )
        values.update(fields)
        return Task(**values)

    def make_ctx(self, engine: FakeEngine, limits: dict[str, Any] | None = None) -> RunContext:
        def reviewer(task, model_alias, workdir, log_dir):
            raise AssertionError("vote must not call the cross-reviewer")

        return RunContext(
            site=make_site({"limits": limits or {}}),
            engine=engine,
            run_id="20261130-120000",
            run_dir=self.run_dir,
            checker=self.checker,
            reviewer=reviewer,
            git_for=lambda path: None,
            log=lambda line: None,
        )

    def run_vote(self, replies: list[Any], task: Task | None = None, limits: dict[str, Any] | None = None):
        engine = FakeEngine(replies)
        result = vote.execute(task or self.make_task(), self.make_ctx(engine, limits), self.workdir, self.task_dir)
        return result, engine

    def answer_md(self) -> str:
        return (self.task_dir / "answer.md").read_text(encoding="utf-8")


class NormalizeAnswerTest(unittest.TestCase):
    def test_casefolds(self) -> None:
        self.assertEqual(vote.normalize_answer("YES"), "yes")

    def test_collapses_whitespace(self) -> None:
        self.assertEqual(vote.normalize_answer("  the   cache\tmodule \n"), "the cache module")

    def test_strips_surrounding_punctuation_and_quotes(self) -> None:
        for text in ("Yes.", '"yes"', "'Yes'!", "**yes**", "`yes`", "(yes)", "yes ."):
            self.assertEqual(vote.normalize_answer(text), "yes", text)

    def test_keeps_punctuation_inside_the_answer(self) -> None:
        self.assertEqual(vote.normalize_answer("app/cache.py."), "app/cache.py")
        self.assertEqual(vote.normalize_answer("3.14"), "3.14")

    def test_keeps_characters_that_change_the_meaning(self) -> None:
        self.assertEqual(vote.normalize_answer("-1"), "-1")
        self.assertEqual(vote.normalize_answer("C++"), "c++")
        self.assertEqual(vote.normalize_answer("50%"), "50%")

    def test_only_punctuation_is_empty(self) -> None:
        self.assertEqual(vote.normalize_answer(' "..." '), "")


class VoteDecisionTest(VoteTestCase):
    def test_unanimous(self) -> None:
        result, engine = self.run_vote([reply("yes"), reply("yes"), reply("yes")])
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.task_id, "q1")
        self.assertEqual(result.strategy, STRATEGY_VOTE)
        self.assertEqual(result.reason, "")
        self.assertEqual(result.extra["answer"], "yes")
        self.assertEqual(result.extra["tally"], {"yes": 3})
        self.assertNotIn("needs_human", result.extra)
        self.assertEqual(len(engine.calls), 3)

    def test_two_of_three(self) -> None:
        result, _ = self.run_vote([reply("no"), reply("yes"), reply("no")])
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["answer"], "no")
        self.assertEqual(result.extra["tally"], {"no": 2, "yes": 1})

    def test_three_different_answers_need_a_human(self) -> None:
        result, _ = self.run_vote([reply("yes"), reply("no"), reply("maybe")])
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no agreement")
        self.assertIs(result.extra["needs_human"], True)
        self.assertEqual(result.extra["answer"], "")
        self.assertEqual(result.extra["tally"], {"yes": 1, "no": 1, "maybe": 1})
        self.assertIn("합의 없음", self.answer_md())

    def test_sample_without_answer_line_is_invalid(self) -> None:
        result, _ = self.run_vote([reply("yes"), "I could not decide.", reply("yes")])
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["tally"], {"yes": 2})
        self.assertEqual([a.failure for a in result.attempts], ["", "no ANSWER line", ""])
        self.assertIn("답 없음", self.answer_md())

    def test_majority_is_counted_over_all_requested_samples(self) -> None:
        # The only valid answer is 1 of 3: not a majority.
        result, _ = self.run_vote([reply("yes"), "nothing", "nothing"])
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no agreement")
        self.assertIs(result.extra["needs_human"], True)
        self.assertEqual(result.extra["tally"], {"yes": 1})

    def test_exactly_half_is_not_a_majority(self) -> None:
        task = self.make_task(options={"samples": "4"})
        result, _ = self.run_vote([reply("yes"), reply("yes"), reply("no"), "nothing"], task)
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.extra["tally"], {"yes": 2, "no": 1})

    def test_normalization_merges_answers(self) -> None:
        result, _ = self.run_vote([reply("Yes."), reply("yes"), reply("no")])
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["answer"], "Yes.")
        self.assertEqual(result.extra["tally"], {"Yes.": 2, "no": 1})

    def test_answer_made_of_punctuation_only_is_invalid(self) -> None:
        result, _ = self.run_vote([reply("..."), reply("..."), reply("...")])
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.extra["tally"], {})

    def format_line(self) -> str:
        """The ``ANSWER: <...>`` example exactly as the brief shows it to the model."""
        prompt = vote.build_prompt(self.make_task())
        lines = [line for line in prompt.splitlines() if "ANSWER:" in line]
        self.assertEqual(len(lines), 1, lines)
        return lines[0][lines[0].index("ANSWER:") :]

    def test_echoed_format_placeholder_is_not_an_answer(self) -> None:
        echo = "I read the files.\n" + self.format_line()
        task = self.make_task(deliverables=["answer.txt"])
        result, _ = self.run_vote([echo, echo, echo], task)
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no agreement")
        self.assertIs(result.extra["needs_human"], True)
        self.assertEqual(result.extra["answer"], "")
        self.assertEqual(result.extra["tally"], {})
        self.assertEqual([a.failure for a in result.attempts], ["no ANSWER line"] * 3)
        self.assertEqual(list(self.workdir.iterdir()), [])
        text = self.answer_md()
        self.assertIn("합의 없음", text)
        self.assertIn("| (답 없음) | 3 |", text)

    def test_two_placeholder_echoes_do_not_outvote_a_real_answer(self) -> None:
        echo = "Reasoning.\n" + self.format_line()
        result, _ = self.run_vote([echo, reply("yes"), echo])
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.extra["tally"], {"yes": 1})
        self.assertEqual([a.failure for a in result.attempts], ["no ANSWER line", "", "no ANSWER line"])

    def test_answer_is_found_next_to_an_echoed_brief(self) -> None:
        # The engine's text can hold the brief the agent read, before or after its reply.
        brief = vote.build_prompt(self.make_task())
        example = self.format_line()
        before = brief + "\n" + example + "\n" + reply("yes")
        after = reply("yes") + "\n" + brief + "\n" + example
        result, _ = self.run_vote([before, after, reply("no")])
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["tally"], {"yes": 2, "no": 1})

    def test_answer_is_read_from_raw_stdout_when_there_is_no_text(self) -> None:
        raw = EngineResult(ok=True, text="", raw_stdout='{"part": "reasoning\\nANSWER: yes"}', returncode=0)
        result, _ = self.run_vote([raw, reply("yes"), reply("no")])
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["tally"], {"yes": 2, "no": 1})

    def test_engine_failures_are_invalid_samples(self) -> None:
        timed_out = EngineResult(ok=False, text="", timed_out=True)
        crashed = EngineResult(ok=False, text="boom", returncode=3)
        result, _ = self.run_vote([timed_out, crashed, reply("yes")])
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual([a.engine_ok for a in result.attempts], [False, False, True])
        self.assertEqual([a.failure for a in result.attempts], ["timed out", "exit code 3", ""])

    def test_answer_of_a_failed_session_does_not_count(self) -> None:
        # A session that timed out, exited non-zero or could not start is an invalid sample, whatever it printed.
        timed_out = EngineResult(ok=False, text=reply("yes"), timed_out=True)
        crashed = EngineResult(ok=False, text=reply("yes"), returncode=1)
        not_started = EngineResult(ok=False, text="", raw_stdout=reply("yes"), error="command not found: opencode")
        task = self.make_task(options={"samples": "5"})
        result, _ = self.run_vote([timed_out, crashed, not_started, reply("yes"), reply("yes")], task)
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no agreement")
        self.assertEqual(result.extra["tally"], {"yes": 2})
        self.assertEqual([a.engine_ok for a in result.attempts], [False, False, False, True, True])
        self.assertEqual(
            [a.failure for a in result.attempts],
            ["timed out", "exit code 1", "command not found: opencode", "", ""],
        )
        self.assertIn("| (답 없음) | 3 |", self.answer_md())

    def test_engine_exception_fails_only_that_sample(self) -> None:
        result, _ = self.run_vote([RuntimeError("engine exploded"), reply("yes"), reply("yes")])
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["tally"], {"yes": 2})
        self.assertFalse(result.attempts[0].engine_ok)
        self.assertIn("engine exploded", result.attempts[0].failure)

    def test_samples_option(self) -> None:
        task = self.make_task(options={"samples": "5"})
        result, engine = self.run_vote([reply("a"), reply("b"), reply("a"), reply("b"), reply("a")], task)
        self.assertEqual(len(engine.calls), 5)
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["tally"], {"a": 3, "b": 2})
        self.assertEqual(len(result.attempts), 5)

    def test_samples_option_may_be_an_int(self) -> None:
        # Command line flags set ints; task files set strings.
        task = self.make_task(options={"samples": 5})
        result, engine = self.run_vote([reply("a")] * 5, task)
        self.assertEqual(len(engine.calls), 5)
        self.assertEqual(result.extra["tally"], {"a": 5})


class VoteSessionTest(VoteTestCase):
    def test_models_alternate(self) -> None:
        task = self.make_task(options={"samples": "4"})
        result, engine = self.run_vote([reply("x")] * 4, task)
        calls = engine.by_index()
        self.assertEqual([calls[i]["model"] for i in range(4)], ["strong", "fast", "strong", "fast"])
        self.assertEqual([a.model_alias for a in result.attempts], ["strong", "fast", "strong", "fast"])

    def test_one_attempt_record_per_sample(self) -> None:
        result, _ = self.run_vote([reply("yes"), reply("yes"), reply("no")])
        self.assertEqual([a.number for a in result.attempts], [1, 2, 3])
        self.assertTrue(all(a.engine_ok for a in result.attempts))
        self.assertEqual([a.duration_s for a in result.attempts], [1.5, 1.5, 1.5])

    def test_sessions_are_read_only_reviewer_sessions(self) -> None:
        _, engine = self.run_vote([reply("yes")] * 3, limits={"review_timeout_s": 77})
        calls = engine.by_index()
        self.assertEqual(sorted(calls), [0, 1, 2])
        for index, call in calls.items():
            self.assertEqual(call["agent"], AGENT_REVIEWER)
            self.assertEqual(call["timeout_s"], 77)
            self.assertEqual(call["workdir"], self.workdir)
            self.assertEqual(call["variant"], "")
            self.assertEqual(call["log_dir"], self.task_dir / ("sample-%d" % (index + 1)))

    def test_every_sample_gets_the_same_prompt(self) -> None:
        task = self.make_task(context="The service restarts every night.")
        _, engine = self.run_vote([reply("yes")] * 3, task)
        prompts = set(call["prompt"] for call in engine.calls)
        self.assertEqual(len(prompts), 1)
        prompt = prompts.pop()
        self.assertIn(task.goal, prompt)
        self.assertIn("The service restarts every night.", prompt)
        self.assertIn("ANSWER: <short answer>", prompt)
        self.assertIn("single word", prompt)
        self.assertNotIn("{{", prompt)

    def test_prompt_itself_is_never_read_as_an_answer(self) -> None:
        # Raw output may echo the brief; its format line must not look like an answer.
        prompt = vote.build_prompt(self.make_task())
        self.assertIsNone(parse_marker(prompt, "ANSWER"))

    def test_concurrency_limit_is_respected(self) -> None:
        # Each call waits until a second call is inside run_agent, so two do run together.
        engine = FakeEngine([reply("yes")] * 4, gate=threading.Barrier(2))
        task = self.make_task(options={"samples": "4"})
        result = vote.execute(task, self.make_ctx(engine, {"concurrency": 2}), self.workdir, self.task_dir)
        self.assertEqual(result.extra["tally"], {"yes": 4})
        self.assertEqual(engine.max_active, 2)

    def test_concurrency_one_runs_samples_one_at_a_time(self) -> None:
        result, engine = self.run_vote([reply("yes")] * 3, limits={"concurrency": 1})
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(engine.max_active, 1)


class VoteInterruptTest(VoteTestCase):
    def test_interrupt_cancels_queued_samples_and_is_raised(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        released: list[bool] = []
        threads_before = set(threading.enumerate())

        def interrupted() -> str:
            time.sleep(0.3)  # let the main thread queue every sample and start waiting
            _thread.interrupt_main()  # what Ctrl+C does: KeyboardInterrupt in the main thread
            # This session is still running when the interrupt arrives.
            released.append(release.wait(timeout=5))
            return reply("yes")

        engine = FakeEngine([interrupted, reply("yes"), reply("yes")])
        with self.assertRaises(KeyboardInterrupt):
            vote.execute(self.make_task(), self.make_ctx(engine, {"concurrency": 1}), self.workdir, self.task_dir)
        release.set()
        for thread in set(threading.enumerate()) - threads_before:
            thread.join(timeout=10)
        self.assertEqual(released, [True], "the interrupt must not wait for the running session")
        self.assertEqual([call["index"] for call in engine.calls], [0])
        self.assertFalse((self.task_dir / "answer.md").exists())

    def test_no_sample_starts_after_an_interrupt_that_also_ends_the_running_session(self) -> None:
        # On Windows the agent processes share the console, so Ctrl+C ends them too:
        # the session returns at once and its pool thread is free while the interrupt is pending.
        threads_before = set(threading.enumerate())

        def killed() -> EngineResult:
            time.sleep(0.3)  # let the main thread start waiting for the samples
            _thread.interrupt_main()
            return EngineResult(ok=False, text="", returncode=1)

        engine = FakeEngine([killed, reply("yes"), reply("yes")])
        with self.assertRaises(KeyboardInterrupt):
            vote.execute(self.make_task(), self.make_ctx(engine, {"concurrency": 1}), self.workdir, self.task_dir)
        for thread in set(threading.enumerate()) - threads_before:
            thread.join(timeout=10)
        self.assertEqual([call["index"] for call in engine.calls], [0])
        self.assertFalse((self.task_dir / "answer.md").exists())

    def test_freed_worker_starts_nothing_after_an_interrupt(self) -> None:
        # Two sessions run together. Ctrl+C ends one of them; the other keeps running.
        both_running = threading.Barrier(2)
        release = threading.Event()
        self.addCleanup(release.set)
        threads_before = set(threading.enumerate())

        def killed() -> EngineResult:
            both_running.wait(timeout=10)
            time.sleep(0.3)  # let the main thread start waiting for the samples
            _thread.interrupt_main()
            return EngineResult(ok=False, text="", returncode=1)

        def still_running() -> str:
            both_running.wait(timeout=10)
            release.wait(timeout=5)
            return reply("yes")

        engine = FakeEngine([killed, still_running] + [reply("yes")] * 4)
        task = self.make_task(options={"samples": 6})
        with self.assertRaises(KeyboardInterrupt):
            vote.execute(task, self.make_ctx(engine, {"concurrency": 2}), self.workdir, self.task_dir)
        release.set()
        for thread in set(threading.enumerate()) - threads_before:
            thread.join(timeout=10)
        self.assertEqual(sorted(call["index"] for call in engine.calls), [0, 1])
        self.assertFalse((self.task_dir / "answer.md").exists())

    def test_interrupt_kills_the_running_sessions(self) -> None:
        both_running = threading.Barrier(2)
        release = threading.Event()
        self.addCleanup(release.set)
        ended: list[bool] = []
        threads_before = set(threading.enumerate())

        def interrupting() -> str:
            both_running.wait(timeout=10)
            time.sleep(0.3)  # let the main thread start waiting for the samples
            _thread.interrupt_main()
            ended.append(release.wait(timeout=5))  # stays blocked: the fake kill below ends nothing
            return reply("yes")

        def blocked() -> str:
            both_running.wait(timeout=10)
            ended.append(release.wait(timeout=5))
            return reply("yes")

        engine = FakeEngine([interrupting, blocked] + [reply("yes")] * 2)
        task = self.make_task(options={"samples": 4})
        with mock.patch("llmmanager.proc.kill_all") as kill_all:
            with self.assertRaises(KeyboardInterrupt):
                vote.execute(task, self.make_ctx(engine, {"concurrency": 2}), self.workdir, self.task_dir)
        ended_at_interrupt = list(ended)
        release.set()
        for thread in set(threading.enumerate()) - threads_before:
            thread.join(timeout=10)
        kill_all.assert_called_once_with()
        self.assertEqual(ended_at_interrupt, [], "the interrupt must not wait for the running sessions")
        self.assertEqual(sorted(call["index"] for call in engine.calls), [0, 1])


class VoteFilesTest(VoteTestCase):
    def test_answer_md_with_a_majority(self) -> None:
        self.run_vote(
            [
                reply("Yes.", "The cache never evicts."),
                reply("yes", "No eviction in put()."),
                reply("no", "Looks fine."),
            ]
        )
        text = self.answer_md()
        for heading in ("## 질문", "## 결정", "## 집계", "## 표본"):
            self.assertIn(heading, text)
        self.assertIn("Is the memory leak caused by the cache", text)
        self.assertIn("| Yes. | 2 |", text)
        self.assertIn("| no | 1 |", text)
        self.assertNotIn("합의 없음", text)
        for fragment in ("strong", "fast", "The cache never evicts.", "No eviction in put().", "Looks fine."):
            self.assertIn(fragment, text)
        for number in (1, 2, 3):
            self.assertIn("### 표본 %d" % number, text)
            self.assertIn("- 로그 폴더: sample-%d\n" % number, text)
        self.assertNotIn("sample-0", text)

    def test_answer_file_is_reported(self) -> None:
        for replies in ([reply("yes")] * 3, [reply("yes"), reply("no"), reply("maybe")]):
            result, _ = self.run_vote(replies)
            self.assertEqual(result.extra["answer_file"], str(self.task_dir / "answer.md"))
            self.assertTrue(os.path.isabs(result.extra["answer_file"]))

    def test_answer_file_is_absolute_for_a_relative_task_folder(self) -> None:
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(str(self.run_dir.parent))
        engine = FakeEngine([reply("yes")] * 3)
        result = vote.execute(self.make_task(), self.make_ctx(engine), self.workdir, Path("run") / "tasks" / "q1")
        self.assertTrue(os.path.isabs(result.extra["answer_file"]))
        self.assertTrue(os.path.samefile(result.extra["answer_file"], str(self.task_dir / "answer.md")))

    def test_answer_md_is_written_without_agreement(self) -> None:
        self.run_vote([reply("yes", "Reason one."), reply("no", "Reason two."), "No decision here."])
        text = self.answer_md()
        self.assertIn("합의 없음", text)
        self.assertIn("| yes | 1 |", text)
        self.assertIn("| no | 1 |", text)
        for fragment in ("Reason one.", "Reason two.", "No decision here."):
            self.assertIn(fragment, text)

    def test_single_deliverable_gets_the_winning_answer(self) -> None:
        task = self.make_task(deliverables=["out/answer.txt"])
        self.run_vote([reply("Yes."), reply("yes"), reply("no")], task)
        self.assertEqual((self.workdir / "out" / "answer.txt").read_text(encoding="utf-8"), "Yes.\n")

    def test_deliverable_is_not_written_without_agreement(self) -> None:
        task = self.make_task(deliverables=["answer.txt"])
        self.run_vote([reply("yes"), reply("no"), reply("maybe")], task)
        self.assertEqual(list(self.workdir.iterdir()), [])

    def test_several_deliverables_are_not_written_so_the_task_fails(self) -> None:
        # One answer cannot fill two files, and a listed file that is missing never passes.
        task = self.make_task(deliverables=["a.txt", "b.txt"])
        result, _ = self.run_vote([reply("yes")] * 3, task)
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "deliverable check failed: a.txt")
        self.assertEqual(result.extra["answer"], "yes")
        self.assertEqual(list(self.workdir.iterdir()), [])

    def test_no_deliverable_leaves_the_work_folder_alone(self) -> None:
        self.run_vote([reply("yes")] * 3)
        self.assertEqual(list(self.workdir.iterdir()), [])


class VoteChecksTest(VoteTestCase):
    """An agreed answer does not waive the task's Checks and Deliverables (design 5.6)."""

    CHECK = "python verify_answer.py"

    def test_failing_check_fails_the_task_although_the_samples_agree(self) -> None:
        self.failing_checks = [self.CHECK]
        task = self.make_task(deliverables=["verdict.txt"], checks=[self.CHECK])
        result, _ = self.run_vote([reply("yes")] * 3, task)

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "command check failed: %s" % self.CHECK)
        # The samples did agree: this is not a question for a human to settle.
        self.assertEqual(result.extra["answer"], "yes")
        self.assertNotIn("needs_human", result.extra)
        self.assertEqual(self.checker_calls, [self.workdir])
        self.assertEqual([a.checks_ok for a in result.attempts], [False, False, False])
        checks_text = (self.task_dir / "checks.txt").read_text(encoding="utf-8")
        self.assertIn("[PASS] deliverable: verdict.txt", checks_text)
        self.assertIn("[FAIL] command: %s" % self.CHECK, checks_text)
        text = self.answer_md()
        self.assertIn("## 검사", text)
        self.assertIn("[FAIL] command: %s" % self.CHECK, text)

    def test_checks_run_after_the_answer_is_written_and_pass_the_task(self) -> None:
        task = self.make_task(deliverables=["verdict.txt"], checks=[self.CHECK])
        result, _ = self.run_vote([reply("yes"), reply("no"), reply("yes")], task)

        # The fake checker looks the deliverable up, so it ran after the answer was written.
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.reason, "")
        self.assertEqual(self.checker_calls, [self.workdir])
        # Recorded on the samples whose answer was checked.
        self.assertEqual([a.checks_ok for a in result.attempts], [True, None, True])
        self.assertIn("[PASS] command: %s" % self.CHECK, (self.task_dir / "checks.txt").read_text(encoding="utf-8"))
        self.assertNotIn("## 검사", self.answer_md())

    def test_checks_alone_are_run_too(self) -> None:
        self.failing_checks = [self.CHECK]
        result, _ = self.run_vote([reply("yes")] * 3, self.make_task(criteria=[], checks=[self.CHECK]))
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "command check failed: %s" % self.CHECK)

    def test_task_with_criteria_only_runs_no_checks(self) -> None:
        result, _ = self.run_vote([reply("yes")] * 3)
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(self.checker_calls, [])
        self.assertEqual([a.checks_ok for a in result.attempts], [None, None, None])
        self.assertFalse((self.task_dir / "checks.txt").exists())

    def test_checks_are_not_run_without_agreement(self) -> None:
        task = self.make_task(deliverables=["verdict.txt"], checks=[self.CHECK])
        result, _ = self.run_vote([reply("yes"), reply("no"), reply("maybe")], task)
        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no agreement")
        self.assertEqual(self.checker_calls, [])

    def test_checker_that_breaks_is_an_error_not_a_pass(self) -> None:
        self.checker_raises = RuntimeError("checker blew up")
        task = self.make_task(checks=[self.CHECK])
        result, _ = self.run_vote([reply("yes")] * 3, task)
        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("checker blew up", result.reason)
        self.assertEqual(result.extra["answer"], "yes")
        self.assertTrue((self.task_dir / "answer.md").is_file())


if __name__ == "__main__":
    unittest.main()
