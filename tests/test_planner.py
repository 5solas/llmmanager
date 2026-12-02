from __future__ import annotations

import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path

from llmmanager.contracts import AGENT_PLANNER, EngineResult, Task
from llmmanager.errors import LlmManagerError, TaskFileError
from llmmanager.planner import PlanOutcome, build_plan_prompt, plan_request
from tests.support import make_site

REQUEST = "Add retry with backoff to the HTTP client and document it."
VALID = "# Add retry\n\n## Goal\nAdd a retry function.\n\n## Checks\npython -m unittest tests.test_retry\n"
INVALID = "# Add retry\n\nNo sections here.\n"


def fake_parse(text, path):
    """Stands in for taskfile.parse_task: a file without a Goal section is rejected."""
    if "## Goal" not in text:
        raise TaskFileError("%s: missing section: Goal" % path)
    return Task(id=path.stem, title=path.stem, goal="goal", path=path, raw=text)


class FakeEngine:
    """Writes the given files into the draft folder, as the planner agent would, and records the call."""

    def __init__(self, draft, files=None, result=None):
        self.draft = draft
        self.files = files or {}
        self.result = result or EngineResult(ok=True, text="done", returncode=0)
        self.calls = []

    def run_agent(self, **kwargs):
        self.calls.append(kwargs)
        for name, content in self.files.items():
            data = content if isinstance(content, bytes) else content.encode("utf-8")
            (self.draft / name).write_bytes(data)
        return self.result


class PlannerTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.queue = self.root / "queue"
        self.draft = self.queue / "draft"
        self.workdir = self.root / "work"
        self.workdir.mkdir()
        self.log_dir = self.root / "logs" / "plan"
        self.site = make_site()

    def plan(self, engine, site=None, parse=fake_parse, request=REQUEST):
        return plan_request(
            engine, site or self.site, request, self.queue, workdir=self.workdir, log_dir=self.log_dir, parse=parse
        )


class PlanRequestFilesTest(PlannerTestCase):
    def test_creates_the_draft_folder(self):
        self.assertFalse(self.draft.exists())
        self.plan(FakeEngine(self.draft))
        self.assertTrue(self.draft.is_dir())

    def test_queue_folder_that_cannot_be_created_is_a_one_line_error_before_the_planner_runs(self):
        self.queue.write_bytes(b"a file where the folder should be")
        engine = FakeEngine(self.draft)
        with self.assertRaises(LlmManagerError) as caught:
            self.plan(engine)
        message = str(caught.exception)
        self.assertNotIn("\n", message)
        for part in ("cannot create queue folder", str(self.queue), "queue_dir"):
            self.assertIn(part, message)
        self.assertEqual(engine.calls, [])

    def test_valid_new_files_are_listed_in_file_name_order(self):
        engine = FakeEngine(self.draft, {"002-docs.md": VALID, "001-retry.md": VALID})
        outcome = self.plan(engine)
        self.assertIsInstance(outcome, PlanOutcome)
        self.assertEqual(outcome.created, [self.draft / "001-retry.md", self.draft / "002-docs.md"])
        self.assertEqual(outcome.invalid, [])
        self.assertTrue(outcome.engine_ok)
        self.assertIn("2 valid", outcome.message)

    def test_parse_receives_the_file_text_and_its_path(self):
        seen = []

        def recording_parse(text, path):
            seen.append((text, path))
            return fake_parse(text, path)

        self.plan(FakeEngine(self.draft, {"001-retry.md": VALID}), parse=recording_parse)
        self.assertEqual(seen, [(VALID, self.draft / "001-retry.md")])

    def test_invalid_file_is_reported_with_its_error_and_stays_in_draft(self):
        engine = FakeEngine(self.draft, {"001-retry.md": VALID, "002-broken.md": INVALID, "003-docs.md": VALID})
        outcome = self.plan(engine)
        self.assertEqual(outcome.created, [self.draft / "001-retry.md", self.draft / "003-docs.md"])
        self.assertEqual(len(outcome.invalid), 1)
        path, error = outcome.invalid[0]
        self.assertEqual(path, self.draft / "002-broken.md")
        self.assertIn("missing section: Goal", error)
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_text(encoding="utf-8"), INVALID)
        self.assertIn("1 invalid", outcome.message)

    def test_file_that_is_not_utf8_is_reported_as_invalid(self):
        engine = FakeEngine(self.draft, {"001-retry.md": VALID, "002-binary.md": b"\xff\xfe\x00# x"})
        outcome = self.plan(engine)
        self.assertEqual(outcome.created, [self.draft / "001-retry.md"])
        self.assertEqual([path for path, _ in outcome.invalid], [self.draft / "002-binary.md"])
        self.assertTrue(outcome.invalid[0][1])

    def test_pre_existing_drafts_are_not_reported(self):
        self.draft.mkdir(parents=True)
        (self.draft / "001-old.md").write_text(VALID, encoding="utf-8")
        (self.draft / "002-old-broken.md").write_text(INVALID, encoding="utf-8")
        outcome = self.plan(FakeEngine(self.draft, {"003-new.md": VALID}))
        self.assertEqual(outcome.created, [self.draft / "003-new.md"])
        self.assertEqual(outcome.invalid, [])

    def test_rewritten_draft_that_no_longer_parses_is_reported(self):
        self.draft.mkdir(parents=True)
        (self.draft / "001-a.md").write_text(VALID, encoding="utf-8")
        outcome = self.plan(FakeEngine(self.draft, {"001-a.md": INVALID}))
        self.assertEqual(outcome.created, [])
        self.assertEqual([path for path, _ in outcome.invalid], [self.draft / "001-a.md"])
        self.assertIn("missing section: Goal", outcome.invalid[0][1])
        self.assertNotIn("no new task files", outcome.message)
        self.assertIn("1 invalid", outcome.message)
        self.assertIn("rewritten over an existing draft: 001-a.md", outcome.message)

    def test_rewritten_draft_that_parses_is_listed_as_created(self):
        self.draft.mkdir(parents=True)
        (self.draft / "001-a.md").write_text(VALID, encoding="utf-8")
        outcome = self.plan(FakeEngine(self.draft, {"001-a.md": VALID + "\n## Criteria\n- It retries.\n"}))
        self.assertEqual(outcome.created, [self.draft / "001-a.md"])
        self.assertEqual(outcome.invalid, [])
        self.assertIn("1 valid", outcome.message)
        self.assertIn("rewritten over an existing draft: 001-a.md", outcome.message)

    def test_draft_rewritten_with_the_same_text_is_listed_as_created(self):
        self.draft.mkdir(parents=True)
        old = self.draft / "001-a.md"
        old.write_bytes(VALID.encode("utf-8"))
        os.utime(str(old), (1000000000, 1000000000))  # written long before this session
        outcome = self.plan(FakeEngine(self.draft, {"001-a.md": VALID}))
        self.assertEqual(outcome.created, [old])
        self.assertIn("rewritten over an existing draft: 001-a.md", outcome.message)

    def test_only_the_rewritten_and_the_new_drafts_are_reported(self):
        self.draft.mkdir(parents=True)
        (self.draft / "001-old.md").write_text(INVALID, encoding="utf-8")
        (self.draft / "002-b.md").write_text(VALID, encoding="utf-8")
        (self.draft / "003-c.md").write_text(VALID, encoding="utf-8")
        engine = FakeEngine(self.draft, {"002-b.md": INVALID, "003-c.md": VALID + "more\n", "004-new.md": VALID})
        outcome = self.plan(engine)
        self.assertEqual(outcome.created, [self.draft / "003-c.md", self.draft / "004-new.md"])
        self.assertEqual([path for path, _ in outcome.invalid], [self.draft / "002-b.md"])
        self.assertIn("3 new or rewritten task file(s)", outcome.message)
        self.assertIn("rewritten over an existing draft: 002-b.md, 003-c.md", outcome.message)
        self.assertNotIn("001-old.md", outcome.message)

    def test_message_does_not_mention_rewriting_when_every_file_is_new(self):
        self.draft.mkdir(parents=True)
        (self.draft / "001-old.md").write_text(VALID, encoding="utf-8")
        outcome = self.plan(FakeEngine(self.draft, {"002-new.md": VALID}))
        self.assertIn("1 new task file(s)", outcome.message)
        self.assertNotIn("rewritten", outcome.message)

    def test_files_that_are_not_markdown_are_ignored(self):
        outcome = self.plan(FakeEngine(self.draft, {"notes.txt": "x", "001-retry.md": VALID}))
        self.assertEqual(outcome.created, [self.draft / "001-retry.md"])
        self.assertEqual(outcome.invalid, [])

    def test_no_new_files_is_said_in_the_message(self):
        self.draft.mkdir(parents=True)
        (self.draft / "001-old.md").write_text(VALID, encoding="utf-8")
        outcome = self.plan(FakeEngine(self.draft))
        self.assertTrue(outcome.engine_ok)
        self.assertEqual((outcome.created, outcome.invalid), ([], []))
        self.assertIn("no new task files", outcome.message)

    def test_default_parse_is_taskfile_parse_task_imported_lazily(self):
        module = types.ModuleType("llmmanager.taskfile")
        module.__dict__["parse_task"] = fake_parse
        saved = sys.modules.get("llmmanager.taskfile")
        sys.modules["llmmanager.taskfile"] = module

        def restore():
            if saved is None:
                sys.modules.pop("llmmanager.taskfile", None)
            else:
                sys.modules["llmmanager.taskfile"] = saved

        self.addCleanup(restore)
        engine = FakeEngine(self.draft, {"001-retry.md": VALID, "002-broken.md": INVALID})
        outcome = self.plan(engine, parse=None)
        self.assertEqual(outcome.created, [self.draft / "001-retry.md"])
        self.assertEqual([path for path, _ in outcome.invalid], [self.draft / "002-broken.md"])


class PlanRequestEngineTest(PlannerTestCase):
    def test_engine_failure_with_no_files(self):
        result = EngineResult(ok=False, text="", returncode=3)
        outcome = self.plan(FakeEngine(self.draft, result=result))
        self.assertFalse(outcome.engine_ok)
        self.assertEqual((outcome.created, outcome.invalid), ([], []))
        self.assertIn("exit code 3", outcome.message)
        self.assertIn("no new task files", outcome.message)

    def test_timeout_is_named_in_the_message(self):
        result = EngineResult(ok=False, text="", timed_out=True)
        outcome = self.plan(FakeEngine(self.draft, result=result))
        self.assertFalse(outcome.engine_ok)
        self.assertIn("timed out after 900s", outcome.message)

    def test_start_failure_is_named_in_the_message(self):
        result = EngineResult(ok=False, text="", error="opencode: command not found")
        outcome = self.plan(FakeEngine(self.draft, result=result))
        self.assertIn("opencode: command not found", outcome.message)

    def test_files_written_before_an_engine_failure_are_still_checked(self):
        result = EngineResult(ok=False, text="", timed_out=True)
        engine = FakeEngine(self.draft, {"001-retry.md": VALID, "002-broken.md": INVALID}, result=result)
        outcome = self.plan(engine)
        self.assertFalse(outcome.engine_ok)
        self.assertEqual(outcome.created, [self.draft / "001-retry.md"])
        self.assertEqual([path for path, _ in outcome.invalid], [self.draft / "002-broken.md"])
        self.assertIn("timed out", outcome.message)

    def test_runs_the_planner_agent_on_the_plan_model_with_the_plan_time_limit(self):
        engine = FakeEngine(self.draft)
        self.plan(engine, site=make_site({"limits": {"plan_timeout_s": 77}}))
        self.assertEqual(len(engine.calls), 1)
        call = engine.calls[0]
        self.assertEqual(call["agent"], AGENT_PLANNER)
        self.assertEqual(call["model_alias"], "strong")
        self.assertEqual(call["variant"], "think")  # strong has thinking "toggle"
        self.assertEqual(call["timeout_s"], 77)
        self.assertEqual(call["workdir"], self.workdir)
        self.assertEqual(call["log_dir"], self.log_dir)
        self.assertEqual(call["prompt"], build_plan_prompt(REQUEST, self.draft, self.workdir))

    def test_no_think_variant_when_the_plan_model_cannot_toggle(self):
        engine = FakeEngine(self.draft)
        self.plan(engine, site=make_site({"roles": {"plan": "fast"}}))  # fast has thinking "off"
        self.assertEqual(engine.calls[0]["model_alias"], "fast")
        self.assertEqual(engine.calls[0]["variant"], "")


class PlanPromptTest(PlannerTestCase):
    def prompt(self, request=REQUEST):
        return build_plan_prompt(request, self.draft, self.workdir)

    def example(self):
        """The task file example inside the prompt."""
        found = re.search(r"^```markdown\n(.*?)^```$", self.prompt(), re.DOTALL | re.MULTILINE)
        self.assertIsNotNone(found, "the prompt has no fenced task file example")
        assert found is not None
        return found.group(1)

    def test_contains_the_request_and_both_absolute_folders(self):
        prompt = self.prompt()
        self.assertIn(REQUEST, prompt)
        self.assertIn(str(self.draft.resolve()), prompt)
        self.assertIn(str(self.workdir.resolve()), prompt)

    def test_relative_folders_are_written_as_absolute_paths(self):
        prompt = build_plan_prompt(REQUEST, Path("queue") / "draft", Path("work"))
        self.assertIn(str((Path("queue") / "draft").resolve()), prompt)
        self.assertIn("workdir: %s\n" % Path("work").resolve(), prompt)

    def test_contains_one_complete_format_example(self):
        example = self.example()
        self.assertTrue(example.startswith("---\nid: "))
        self.assertIn("workdir: %s\n" % self.workdir.resolve(), example)
        self.assertIn("\ndepends: ", example)
        self.assertRegex(example, r"(?m)^# \S")
        for heading in ("## Goal", "## Context", "## Deliverables", "## Checks", "## Criteria"):
            self.assertIn("\n%s\n" % heading, example)

    def test_example_parses_with_the_real_task_parser(self):
        try:
            from llmmanager.taskfile import parse_task
        except ImportError:
            self.skipTest("llmmanager.taskfile is not written yet")
        task = parse_task(self.example(), self.draft / "002-add-retry.md")
        self.assertEqual(task.id, "002-add-retry")
        self.assertEqual(task.depends, ["001-http-client"])
        self.assertEqual(task.workdir, self.workdir.resolve())
        self.assertTrue(task.goal and task.context)
        self.assertEqual(len(task.deliverables), 1)
        self.assertEqual(len(task.checks), 1)
        self.assertTrue(task.criteria)

    def test_contains_the_rules(self):
        prompt = self.prompt()
        for fragment in (
            "One deliverable per task",
            "3 to 10 tasks",
            "check commands or acceptance criteria",
            "one single command",
            "pipes",
            "&&",
            "NNN-short-name.md",
            "Do not change or delete a file that is already in the draft folder",
            "equal the file name without",
            "depends",
            "earlier",
            "workdir: %s" % self.workdir.resolve(),
            "Do not do the work itself",
            "Write only into the draft folder",
        ):
            self.assertIn(fragment, prompt)

    def test_example_check_command_follows_the_single_command_rule(self):
        checks = self.example().split("## Checks\n")[1].split("\n## ")[0].strip().splitlines()
        self.assertEqual(len(checks), 1)
        for forbidden in ("|", "&&", ";"):
            self.assertNotIn(forbidden, checks[0])

    def test_no_placeholder_is_left_and_request_text_is_kept_as_written(self):
        self.assertNotIn("{{", self.prompt())
        prompt = self.prompt(request="Explain the {{draft_dir}} and {{workdir}} placeholders.")
        self.assertIn("Explain the {{draft_dir}} and {{workdir}} placeholders.", prompt)

    def test_prompt_template_is_plain_ascii(self):
        from llmmanager import assets

        assets.read_text("prompts/plan.md").encode("ascii")


if __name__ == "__main__":
    unittest.main()
