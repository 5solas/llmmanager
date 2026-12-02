from __future__ import annotations

import dataclasses
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from llmmanager.contracts import Task
from llmmanager.errors import LlmManagerError, TaskFileError
from llmmanager.site import HOME_ENV
from llmmanager.taskfile import load_task, parse_task, render_task, validate_task

SPEC_EXAMPLE = """\
---
id: 003-add-retry
workdir: /path/to/repo
depends: 002-http-client
---
# HTTP 클라이언트에 재시도 추가

## Goal
무엇을 만들거나 바꿔야 하는지.

## Context
읽어야 할 파일, 지켜야 할 제약.

## Deliverables
- src/http/retry.py

## Checks
pytest tests/http -q
ruff check src/http

## Criteria
- 재시도 횟수와 대기 시간이 설정으로 바뀐다
- 기존 공개 함수의 서명이 바뀌지 않았다
"""

MINIMAL = """\
# Title

## Goal
Do the thing.

## Checks
python -m unittest
"""


def problems_of(text, path=None):
    """The error message parse_task raises for ``text``."""
    try:
        parse_task(text, path)
    except TaskFileError as exc:
        return str(exc)
    raise AssertionError("parse_task accepted the text")


class ParseTest(unittest.TestCase):
    def test_full_example_from_the_spec(self):
        path = Path("queue/ready/whatever.md")
        task = parse_task(SPEC_EXAMPLE, path)
        self.assertEqual(task.id, "003-add-retry")
        self.assertEqual(task.title, "HTTP 클라이언트에 재시도 추가")
        self.assertEqual(task.goal, "무엇을 만들거나 바꿔야 하는지.")
        self.assertEqual(task.context, "읽어야 할 파일, 지켜야 할 제약.")
        self.assertEqual(task.deliverables, ["src/http/retry.py"])
        self.assertEqual(task.checks, ["pytest tests/http -q", "ruff check src/http"])
        self.assertEqual(
            task.criteria,
            ["재시도 횟수와 대기 시간이 설정으로 바뀐다", "기존 공개 함수의 서명이 바뀌지 않았다"],
        )
        self.assertEqual(task.depends, ["002-http-client"])
        self.assertEqual(task.workdir, Path("/path/to/repo"))
        self.assertEqual(task.strategy, "single")
        self.assertEqual(task.options, {})
        self.assertEqual(task.path, path)
        self.assertEqual(task.raw, SPEC_EXAMPLE)

    def test_korean_headings(self):
        text = (
            "# 제목\n\n## 목표\n재시도를 넣는다.\n\n## 맥락\nsrc/http 를 읽는다.\n\n"
            "## 산출물\n- a.py\n\n## 검사\npytest -q\n\n## 완료 기준\n- 설정으로 바뀐다\n"
        )
        task = parse_task(text)
        self.assertEqual(task.goal, "재시도를 넣는다.")
        self.assertEqual(task.context, "src/http 를 읽는다.")
        self.assertEqual(task.deliverables, ["a.py"])
        self.assertEqual(task.checks, ["pytest -q"])
        self.assertEqual(task.criteria, ["설정으로 바뀐다"])

    def test_mixed_heading_case(self):
        text = "# T\n\n## GOAL\ng\n\n## context\nc\n\n## deLIVERables\n- a\n\n## CHECKS\nx\n\n## criteria:\n- y\n"
        task = parse_task(text)
        self.assertEqual(
            (task.goal, task.context, task.deliverables, task.checks, task.criteria),
            ("g", "c", ["a"], ["x"], ["y"]),
        )

    def test_checks_inside_a_fence_with_dollar_prefixes(self):
        text = "# T\n\n## Goal\ng\n\n## Checks\n```bash\n$ pytest tests/http -q\n$ ruff check src/http\n```\n"
        self.assertEqual(parse_task(text).checks, ["pytest tests/http -q", "ruff check src/http"])

    def test_checks_skip_blank_and_comment_lines_and_strip_dashes(self):
        text = "# T\n\n## Goal\ng\n\n## Checks\n# run the tests\n\n- pytest -q\n   \n- $ ruff check .\n- `mypy src`\n"
        self.assertEqual(parse_task(text).checks, ["pytest -q", "ruff check .", "mypy src"])

    def test_bullet_markers_and_wrapped_items(self):
        text = (
            "# T\n\n## Goal\ng\n\n## Deliverables\n* a.py\n1. b.py\n2) `c.py`\nd.py\n\n"
            "## Criteria\n- first line\n  wrapped onto a second line\n- second\n"
        )
        task = parse_task(text)
        self.assertEqual(task.deliverables, ["a.py", "b.py", "c.py", "d.py"])
        self.assertEqual(task.criteria, ["first line wrapped onto a second line", "second"])

    def test_unknown_sections_and_preamble_are_left_out(self):
        text = "intro\n# T\nnot part of anything\n\n## Goal\ng\n\n## Notes\nprivate\n\n## Checks\nx\n"
        task = parse_task(text)
        self.assertEqual(task.goal, "g")
        self.assertEqual(task.context, "")
        self.assertEqual(task.checks, ["x"])
        self.assertNotIn("private", render_task(task))

    def test_headings_inside_a_code_fence_are_text(self):
        text = "# T\n\n## Goal\ng\n\n## Context\nKeep this:\n```\n## Checks\n# a comment\n```\n\n## Criteria\n- c\n"
        task = parse_task(text)
        self.assertEqual(task.context, "Keep this:\n```\n## Checks\n# a comment\n```")
        self.assertEqual(task.checks, [])
        self.assertEqual(task.title, "T")

    def test_fence_closes_only_on_the_same_character_and_at_least_the_same_length(self):
        for opener, inner, closer in (
            ("```", "~~~", "```"),
            ("~~~", "```", "~~~"),
            ("````", "```", "````"),
            ("~~~~", "~~~", "~~~~"),
            ("```", "```sh", "````"),
            ("  ```text", "~~~", "  ```  "),
        ):
            with self.subTest(opener=opener, inner=inner):
                fenced = "\n".join([opener, inner, "## Checks", "rm -rf build", inner, closer])
                task = parse_task("# T\n\n## Goal\ng\n\n## Context\n%s\n\n## Criteria\n- c\n" % fenced)
                self.assertEqual(task.context, fenced.strip())
                self.assertEqual(task.checks, [])
                self.assertEqual(task.criteria, ["c"])

    def test_line_that_opens_and_closes_a_fence_is_not_a_fence(self):
        for line in ("```pytest -q```", "``` pytest -q ```", "- ```pytest -q```"):
            with self.subTest(line=line):
                task = parse_task("# T\n\n## Goal\ng\n\n## Checks\n%s\nruff check .\n\n## Criteria\n- c\n" % line)
                self.assertEqual(task.checks, ["pytest -q", "ruff check ."])
                self.assertEqual(task.criteria, ["c"])
        task = parse_task(
            "# T\n\n## Goal\nRun this:\n~~~pytest -q~~~\n\n## Deliverables\n```a.py```\n\n## Criteria\n- c\n"
        )
        self.assertEqual(task.goal, "Run this:\n~~~pytest -q~~~")
        self.assertEqual(task.deliverables, ["a.py"])
        self.assertEqual(task.criteria, ["c"])

    def test_fence_marker_inside_a_longer_fence_is_a_fenced_line(self):
        task = parse_task("# T\n\n## Goal\ng\n\n## Checks\n````\n```\npytest -q\n````\n\n## Criteria\n- c\n")
        self.assertEqual(task.checks, ["```", "pytest -q"])
        self.assertEqual(task.criteria, ["c"])

    def test_title_is_the_first_heading_only(self):
        task = parse_task("# First\n# Second\n\n## Goal\ng\n\n## Checks\n# comment\nx\n")
        self.assertEqual(task.title, "First")
        self.assertEqual(task.checks, ["x"])
        untitled = parse_task("## Goal\ng\n\n## Checks\n# comment\nx\n")
        self.assertEqual((untitled.title, untitled.checks), ("", ["x"]))

    def test_id_defaults_to_the_file_stem_or_task(self):
        self.assertEqual(parse_task(MINIMAL, Path("queue/ready/004-thing.md")).id, "004-thing")
        self.assertEqual(parse_task(MINIMAL).id, "task")
        self.assertIsNone(parse_task(MINIMAL).workdir)

    def test_depends_in_both_list_forms(self):
        plain = parse_task("---\ndepends: a, b\n---\n" + MINIMAL)
        bracketed = parse_task('---\ndepends: [a, "b"]\n---\n' + MINIMAL)
        self.assertEqual(plain.depends, ["a", "b"])
        self.assertEqual(bracketed.depends, ["a", "b"])
        self.assertEqual(parse_task("---\ndepends: []\n---\n" + MINIMAL).depends, [])

    def test_depends_entries_may_each_be_quoted(self):
        for value in (
            '"001-a", "002-b"',
            "'001-a', 002-b",
            "[\"001-a\", '002-b']",
            '"001-a, 002-b"',
            '"[001-a, 002-b]"',
        ):
            with self.subTest(value=value):
                task = parse_task("---\ndepends: %s\n---\n%s" % (value, MINIMAL))
                self.assertEqual(task.depends, ["001-a", "002-b"])

    def test_empty_bullets_are_not_items(self):
        text = (
            "# T\n\n## Goal\ng\n\n## Deliverables\n- \n* \n1.\n- a.py\n-\n\n"
            "## Checks\n$\n-\n- $\npytest -q\n\n## Criteria\n- \n- c\n2)\n"
        )
        task = parse_task(text)
        self.assertEqual(task.deliverables, ["a.py"])
        self.assertEqual(task.checks, ["pytest -q"])
        self.assertEqual(task.criteria, ["c"])

    def test_empty_bullet_takes_the_indented_line_below_it(self):
        task = parse_task("# T\n\n## Goal\ng\n\n## Criteria\n- first\n-\n  second, written on the next line\n")
        self.assertEqual(task.criteria, ["first", "second, written on the next line"])

    def test_escaped_heading_in_free_text_is_text(self):
        text = "# T\n\n## Goal\nWrite this line:\n\\## Checks\n\\\\## kept\n```\n\\## in a fence\n```\n\n## Criteria\n- c\n"
        task = parse_task(text)
        self.assertEqual(task.goal, "Write this line:\n## Checks\n\\## kept\n```\n\\## in a fence\n```")
        self.assertEqual(task.checks, [])
        self.assertEqual(task.criteria, ["c"])

    def test_strategy_and_options_are_stored_as_strings(self):
        text = (
            "---\nstrategy: compete\ncandidates: 3\nrounds: 2\nsamples: 5\npick: human\n"
            "lenses: correctness, simplicity\nreview_only: 1\n---\n" + MINIMAL
        )
        task = parse_task(text)
        self.assertEqual(task.strategy, "compete")
        self.assertEqual(
            task.options,
            {
                "candidates": "3",
                "rounds": "2",
                "samples": "5",
                "pick": "human",
                "lenses": "correctness, simplicity",
                "review_only": "1",
            },
        )

    def test_frontmatter_values_may_be_quoted_and_keys_any_case(self):
        task = parse_task("---\nID: \"x-1\"\nStrategy: 'vote'\n# a comment\n\n---\n" + MINIMAL)
        self.assertEqual(task.id, "x-1")
        self.assertEqual(task.strategy, "vote")

    def test_workdir_tilde_uses_the_home_override(self):
        with tempfile.TemporaryDirectory() as home:
            with mock.patch.dict(os.environ, {HOME_ENV: home}):
                task = parse_task("---\nworkdir: ~/repo\n---\n" + MINIMAL)
        self.assertEqual(task.workdir, Path(home) / "repo")

    def test_workdir_is_kept_as_given_otherwise(self):
        self.assertEqual(parse_task("---\nworkdir: sub/dir\n---\n" + MINIMAL).workdir, Path("sub/dir"))
        windows = parse_task("---\nworkdir: C:\\work\\repo\n---\n" + MINIMAL)
        self.assertEqual(windows.workdir, Path("C:\\work\\repo"))


class ProblemTest(unittest.TestCase):
    def test_error_is_a_task_file_error(self):
        with self.assertRaises(TaskFileError) as caught:
            parse_task("# T\n")
        self.assertIsInstance(caught.exception, LlmManagerError)

    def test_missing_goal(self):
        self.assertIn("Goal", problems_of("# T\n\n## Checks\nx\n"))
        self.assertIn("Goal", problems_of("# T\n\n## Goal\n\n   \n## Checks\nx\n"))

    def test_no_gates_at_all(self):
        message = problems_of("# T\n\n## Goal\ng\n")
        self.assertIn("at least one of Deliverables, Checks, Criteria", message)

    def test_no_checks_and_no_criteria(self):
        message = problems_of("# T\n\n## Goal\ng\n\n## Deliverables\n- a.md\n")
        self.assertIn("Criteria is required", message)
        self.assertNotIn("at least one of", message)

    def test_deliverables_with_criteria_or_checks_alone_are_valid(self):
        parse_task("# T\n\n## Goal\ng\n\n## Deliverables\n- a.md\n\n## Criteria\n- c\n")
        parse_task("# T\n\n## Goal\ng\n\n## Criteria\n- c\n")
        parse_task("# T\n\n## Goal\ng\n\n## Checks\nx\n")

    def test_bad_id(self):
        self.assertIn("id", problems_of("---\nid: has space\n---\n" + MINIMAL))
        self.assertIn("id", problems_of("---\nid: a/b\n---\n" + MINIMAL))
        self.assertIn("id", problems_of("---\nid: ..\n---\n" + MINIMAL))
        self.assertIn("id", problems_of(MINIMAL, Path("queue/ready/my task.md")))

    def test_only_empty_bullets_do_not_count_as_a_gate(self):
        message = problems_of("# T\n\n## Goal\ng\n\n## Deliverables\n- \n\n## Checks\n$\n-\n\n## Criteria\n*\n")
        self.assertIn("at least one of Deliverables, Checks, Criteria", message)
        self.assertIn(
            "Criteria is required", problems_of("# T\n\n## Goal\ng\n\n## Deliverables\n- a.md\n\n## Criteria\n- \n")
        )

    def test_bad_depends(self):
        for value, bad in (("a b", "a b"), ("a; b", "a; b"), ("[a, b", "[a"), ('"a" "b"', "b"), ("a, ../b", "../b")):
            with self.subTest(value=value):
                message = problems_of("---\ndepends: %s\n---\n%s" % (value, MINIMAL))
                self.assertIn("depends", message)
                self.assertIn(repr(bad)[1:-1], message)

    def test_unknown_frontmatter_key(self):
        message = problems_of("---\npriority: high\n---\n" + MINIMAL)
        self.assertIn("priority", message)

    def test_frontmatter_line_without_a_colon(self):
        message = problems_of("---\ndepends:\n  - a\n---\n" + MINIMAL)
        self.assertIn("- a", message)

    def test_unclosed_frontmatter_is_the_only_problem(self):
        message = problems_of("---\nid: x\n" + MINIMAL)
        self.assertIn("frontmatter", message)
        self.assertNotIn("Goal", message)

    def test_unclosed_code_fence_is_the_only_problem(self):
        head = "# T\n\n## Goal\ng\n\n"  # five lines, so each fence below opens on line 7
        for body, marker in (
            ("## Checks\n````\npytest -q\n```\n\n## Criteria\n- delete the old cache folder\n", "````"),
            ("## Checks\n```\npytest -q\n~~~\n\n## Criteria\n- delete the old cache folder\n", "```"),
            ("## Checks\n```bash\npytest -q\n```bash\n\n## Criteria\n- delete the old cache folder\n", "```"),
            ("## Checks\n```\npytest -q\n\n## Criteria\n- echo works\n", "```"),
            ("## Context\n````\nsome code\n```\n\n## Checks\npytest -q\n\n## Criteria\n- c\n", "````"),
            ("## Notes\n  ~~~~text\nnot kept\n\n## Checks\npytest -q\n", "~~~~"),
            ("## Checks\n```\npytest -q\n", "```"),
        ):
            with self.subTest(body=body):
                message = problems_of(head + body)
                self.assertIn("code fence opened with %s on line 7 is never closed" % marker, message)
                self.assertIn("only %s)" % marker, message)
                self.assertNotIn("; ", message)

    def test_unclosed_code_fence_is_listed_with_the_other_problems(self):
        text = (
            "---\nid: x\nstrategy: swarm\n---\n# T\n\n## Goal\ng\n\n## Deliverables\n- a.md\n\n## Context\n```\ncode\n"
        )
        message = problems_of(text, Path("queue/draft/x.md"))
        self.assertIn("code fence opened with ``` on line 14 is never closed", message)
        self.assertIn("swarm", message)
        self.assertIn("Criteria is required", message)
        self.assertNotIn("Goal", message)

    def test_unclosed_code_fence_line_counts_an_unclosed_frontmatter(self):
        message = problems_of("---\nid: x\n# T\n\n## Goal\ng\n\n## Checks\n```\npytest -q\n")
        self.assertIn("frontmatter", message)
        self.assertIn("code fence opened with ``` on line 9 is never closed", message)

    def test_bad_strategy(self):
        message = problems_of("---\nstrategy: swarm\n---\n" + MINIMAL)
        self.assertIn("swarm", message)
        self.assertIn("compete", message)

    def test_bad_option_values(self):
        for key, value in (
            ("candidates", "0"),
            ("candidates", "two"),
            ("candidates", "27"),
            ("rounds", "-1"),
            ("samples", "1.5"),
            ("pick", "robot"),
            ("review_only", "true"),
            ("lenses", ","),
        ):
            with self.subTest(key=key, value=value):
                self.assertIn(key, problems_of("---\n%s: %s\n---\n%s" % (key, value, MINIMAL)))

    def test_message_contains_the_path_and_all_problems(self):
        path = Path("queue/draft/005-bad.md")
        text = "---\nid: bad id\nstrategy: swarm\ncolor: red\npick: robot\n---\n# T\n\n## Context\nc\n"
        message = problems_of(text, path)
        self.assertIn(str(path), message)
        for expected in ("bad id", "swarm", "color", "pick", "Goal", "at least one of"):
            self.assertIn(expected, message)
        self.assertNotIn("\n", message)

    def test_message_without_a_path_still_names_the_source(self):
        self.assertTrue(problems_of("# T\n").startswith("task file: "))


class ValidateTest(unittest.TestCase):
    def test_valid_task_has_no_problems(self):
        self.assertEqual(validate_task(Task(id="a", title="t", goal="g", checks=["x"])), [])

    def test_lists_every_problem(self):
        task = Task(id="a b", title="", goal=" ", strategy="swarm", options={"rounds": "0"})
        problems = validate_task(task)
        self.assertEqual(len(problems), 5)
        for expected in ("a b", "Goal", "at least one of", "swarm", "rounds"):
            self.assertTrue(any(expected in problem for problem in problems), expected)

    def test_depends_entries_must_be_task_ids(self):
        task = Task(id="a", title="t", goal="g", checks=["x"], depends=["ok-1", "two words", '"q"'])
        problems = validate_task(task)
        self.assertEqual(len(problems), 2)
        self.assertIn("two words", problems[0])
        self.assertIn("depends", problems[0])

    def test_option_values_set_by_code_may_be_integers(self):
        # Task.options is annotated dict[str, str]; code that builds a Task may still put other types in it.
        options: dict[str, Any] = {
            "candidates": 3,
            "rounds": 1,
            "samples": 5,
            "review_only": 0,
            "lenses": "security, 보안",
        }
        task = Task(id="a", title="t", goal="g", checks=["x"], options=options)
        self.assertEqual(validate_task(task), [])

    def test_candidates_cannot_be_more_than_compete_can_run(self):
        def problems(options):
            return validate_task(Task(id="a", title="t", goal="g", checks=["x"], strategy="compete", options=options))

        for value in (26, "26", "026"):
            with self.subTest(value=value):
                self.assertEqual(problems({"candidates": value}), [])
        for value in (27, "27", "0027", 1000):
            with self.subTest(value=value):
                found = problems({"candidates": value})
                self.assertEqual(len(found), 1)
                self.assertIn("candidates", found[0])
                self.assertIn("26", found[0])
                self.assertIn(repr(value), found[0])
        self.assertEqual(problems({"rounds": 27, "samples": "1000"}), [])

    def test_bad_option_values_set_by_code(self):
        for key, value in (
            ("candidates", 0),
            ("rounds", -1),
            ("samples", 2.5),
            ("samples", True),
            ("candidates", None),
            ("pick", 1),
            ("review_only", 2),
            ("review_only", True),
            ("lenses", 3),
            ("lenses", ["correctness"]),
            ("lenses", None),
            ("lenses", ""),
            ("lenses", " , "),
        ):
            with self.subTest(key=key, value=value):
                options: dict[str, Any] = {key: value}  # wrong types on purpose
                problems = validate_task(Task(id="a", title="t", goal="g", checks=["x"], options=options))
                self.assertEqual(len(problems), 1)
                self.assertIn(key, problems[0])


class LoadTest(unittest.TestCase):
    def test_file_with_bom_and_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "003-add-retry.md"
            path.write_bytes(b"\xef\xbb\xbf" + SPEC_EXAMPLE.replace("\n", "\r\n").encode("utf-8"))
            task = load_task(path)
            self.assertEqual(task.path, path)
        expected = parse_task(SPEC_EXAMPLE, path)
        self.assertEqual(dataclasses.replace(task, raw=""), dataclasses.replace(expected, raw=""))
        self.assertEqual(task.checks, ["pytest tests/http -q", "ruff check src/http"])

    def test_parse_task_strips_a_bom_itself(self):
        task = parse_task("\ufeff---\r\nid: x\r\n---\r\n" + MINIMAL.replace("\n", "\r\n"))
        self.assertEqual((task.id, task.title, task.goal), ("x", "Title", "Do the thing."))

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nope.md"
            with self.assertRaises(TaskFileError) as caught:
                load_task(path)
        self.assertIn(str(path), str(caught.exception))

    def test_file_that_is_not_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.md"
            path.write_bytes(b"# T\n\n## Goal\n\xff\xfe\n")
            with self.assertRaises(TaskFileError) as caught:
                load_task(path)
        self.assertIn(str(path), str(caught.exception))

    def test_invalid_file_names_the_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "006-empty.md"
            path.write_text("# T\n", encoding="utf-8")
            with self.assertRaises(TaskFileError) as caught:
                load_task(str(path))
        self.assertIn(str(path), str(caught.exception))
        self.assertIn("Goal", str(caught.exception))


class RenderTest(unittest.TestCase):
    def assert_round_trip(self, task):
        text = render_task(task)
        again = parse_task(text, task.path)
        self.assertEqual(dataclasses.replace(again, raw=task.raw), task)
        self.assertEqual(render_task(again), text)
        self.assertTrue(text.endswith("\n"))
        self.assertNotIn("\r", text)

    def test_round_trip_of_the_spec_example(self):
        self.assert_round_trip(parse_task(SPEC_EXAMPLE, Path("queue/ready/003-add-retry.md")))

    def test_round_trip_of_a_built_task(self):
        task = Task(
            id="t-1",
            title="Compare two designs",
            goal="Pick a design.\n\nExplain why.",
            context="Read docs/a.md.\n```\n## not a heading\n```",
            deliverables=["out/a.md", "out/b.md"],
            checks=["python -m unittest -q", "python tools/lint.py"],
            criteria=["It names both designs", "It gives one reason"],
            depends=["t-0", "s-9"],
            workdir=Path("work/repo"),
            strategy="compete",
            options={"candidates": "3", "pick": "human"},
        )
        self.assert_round_trip(task)

    def test_round_trip_of_a_minimal_task(self):
        self.assert_round_trip(Task(id="only", title="", goal="g", criteria=["c"]))

    def test_round_trip_of_free_text_with_heading_lines(self):
        request = (
            "Add a page.\n## Checks\nrm -rf build\n## Notes\n# single\n### triple\n\\## already escaped\n\\\\## twice"
        )
        task = Task(
            id="a",
            title="t",
            goal=request,
            context="## Goal\nnot the goal\n```\n## Criteria\n\\## in a fence\n```\n## 완료 기준\n- not a criterion",
            criteria=["c"],
        )
        self.assert_round_trip(task)
        again = parse_task(render_task(task))
        self.assertEqual((again.goal, again.checks, again.criteria), (request, [], ["c"]))

    def test_round_trip_of_free_text_with_an_unclosed_fence(self):
        for goal in (
            "Run:\n```",
            "Run:\n```sh\npytest\n```\nthen\n  ~~~\n## Checks\nnot a check",
            "```\n## Checks\n```\n```\n## Context\n\\```\n\\  ~~~",
        ):
            with self.subTest(goal=goal):
                task = Task(id="a", title="t", goal=goal, context="after the fence", checks=["x"], criteria=["c"])
                self.assert_round_trip(task)

    def test_round_trip_of_free_text_with_fences_inside_fences(self):
        for goal in (
            "````\n```\n## Checks\nrm -rf build\n```\n````",
            "```\n~~~\n## Checks\nrm -rf build\n~~~\n```",
            "Run it:\n```pytest -q```\n## Checks\nrm -rf build",
            "~~~pytest -q~~~\n## Checks\nrm -rf build\n~~~",
            "````\n```\n## Checks\nrm -rf build\n```",
            "```\n## Checks\nrm -rf build\n~~~",
            "`````\n````\n```\n## Checks\nrm -rf build",
            "```sh\npytest\n```sh\n## Checks\nrm -rf build",
        ):
            with self.subTest(goal=goal):
                task = Task(id="a", title="t", goal=goal, context=goal, checks=["x"], criteria=["c"])
                self.assert_round_trip(task)

    def test_free_text_whitespace_and_option_types_are_normalized(self):
        options: dict[str, Any] = {"candidates": 3}  # an int set by code
        task = Task(id="a", title="t", goal="\n one\r\ntwo\r## Checks\n\n", checks=["x"], options=options)
        text = render_task(task)
        self.assertNotIn("\r", text)
        again = parse_task(text)
        self.assertEqual(again.goal, "one\ntwo\n## Checks")
        self.assertEqual(again.checks, ["x"])
        self.assertEqual(again.options, {"candidates": "3"})

    def test_task_the_format_cannot_carry_is_refused(self):
        base = Task(id="a", title="t", goal="g", checks=["x"], criteria=["c"])
        for field, value in (
            ("criteria", ["one\ntwo"]),
            ("criteria", ["one\n  two"]),
            ("criteria", [""]),
            ("deliverables", ["a.py\nb.py"]),
            ("deliverables", ["`a.py`"]),
            ("checks", ["pytest\nruff check ."]),
            ("checks", ["# not a command"]),
            ("checks", ["## Criteria"]),
            ("checks", ["```"]),
            ("title", "one\n## Checks"),
            ("title", " padded "),
            ("depends", ["a, b"]),
            ("workdir", Path("repo\nstrategy: vote")),
            ("options", {"lenses": "a\npick: human"}),
            ("options", {"colour": "red"}),
            ("goal", ""),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises(TaskFileError) as caught:
                    render_task(dataclasses.replace(base, **{field: value}))
                message = str(caught.exception)
                self.assertIn("'a'", message)
                self.assertIn("cannot be written", message)
                self.assertNotIn("\n", message)

    def test_refusal_names_the_field(self):
        task = Task(id="a", title="t", goal="g", deliverables=["ok.py"], criteria=["one\ntwo"])
        with self.assertRaises(TaskFileError) as caught:
            render_task(task)
        self.assertIn("criteria", str(caught.exception))
        self.assertNotIn("deliverables", str(caught.exception))

    def test_rendered_id_wins_over_the_file_stem(self):
        task = parse_task(render_task(Task(id="real-id", title="t", goal="g", checks=["x"])), Path("other-name.md"))
        self.assertEqual(task.id, "real-id")

    def test_canonical_layout(self):
        task = Task(
            id="a", title="T", goal="g", checks=["x"], depends=["b", "c"], strategy="vote", options={"samples": "5"}
        )
        self.assertEqual(
            render_task(task),
            "---\nid: a\ndepends: b, c\nstrategy: vote\nsamples: 5\n---\n# T\n\n## Goal\ng\n\n## Checks\nx\n",
        )


if __name__ == "__main__":
    unittest.main()
