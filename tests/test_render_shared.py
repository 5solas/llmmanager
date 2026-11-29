from __future__ import annotations

import re
import unittest
from typing import Dict, List, Tuple

from llmmanager import assets
from llmmanager.contracts import AGENT_DOCS, AGENT_OMO, AGENT_SKILLS, KIND_DOC, KIND_OWNED
from llmmanager.render import shared
from tests.support import make_site

SKILL_NAMES = [
    "llmm-stepwise",
    "llmm-split",
    "llmm-debug",
    "llmm-verify-before-done",
    "llmm-compete",
    "llmm-refine",
    "llmm-vote",
    "llmm-panel-review",
]

# The syntax from the plan's "Fixed names", with single spaces.
CLI_LINES = {
    "llmm-compete": "python -m llmmanager compete TASK.md [--site F] [--workdir DIR] [--candidates N] [--pick model|human]",
    "llmm-refine": "python -m llmmanager refine TASK.md [--site F] [--workdir DIR] [--rounds N]",
    "llmm-vote": "python -m llmmanager vote TASK.md [--site F] [--workdir DIR] [--samples N]",
    "llmm-panel-review": "python -m llmmanager panel TASK.md [--site F] [--workdir DIR]",
}

CLI_COMMANDS = {
    "probe", "render", "install", "restore", "plan", "run", "verify", "status",
    "report", "feedback", "compete", "refine", "vote", "panel",
}


def split_frontmatter(text: str) -> Tuple[Dict[str, str], List[str]]:
    """Tiny line-based reader: returns the frontmatter fields and the body lines."""
    lines = text.split("\n")
    if lines[0] != "---":
        raise AssertionError("file does not start with frontmatter: %r" % lines[0])
    end = lines.index("---", 1)
    fields: Dict[str, str] = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(": ")
        if not sep or key != key.strip() or not key:
            raise AssertionError("not a flat 'key: value' line: %r" % line)
        fields[key] = value
    body = lines[end + 1 :]
    if body and body[-1] == "":
        body = body[:-1]  # the final newline
    return fields, body


def fenced_blocks(body: List[str]) -> List[List[str]]:
    blocks: List[List[str]] = []
    current = None
    for line in body:
        if line.startswith("```"):
            if current is None:
                current = []
            else:
                blocks.append(current)
                current = None
        elif current is not None:
            current.append(line)
    return blocks


def numbered_steps(body: List[str]) -> List[Tuple[int, str]]:
    """The number and the lowercased text of every numbered step line, in file order."""
    steps: List[Tuple[int, str]] = []
    for line in body:
        match = re.match(r"^(\d+)\. (.*)$", line)
        if match:
            steps.append((int(match.group(1)), match.group(2).lower()))
    return steps


def step_number(steps: List[Tuple[int, str]], pattern: str, after: int = 0) -> int:
    """The number of the first step past ``after`` whose text matches the regex ``pattern``."""
    for number, text in steps:
        if number > after and re.search(pattern, text):
            return number
    raise AssertionError("no numbered step after step %d matches %r" % (after, pattern))


class SharedRenderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.site = make_site()
        self.artifacts = shared.build(self.site)
        self.by_relpath = {a.relpath: a for a in self.artifacts}

    def skill(self, name: str):
        return self.by_relpath["skills/%s/SKILL.md" % name]

    def skill_artifacts(self):
        return [a for a in self.artifacts if a.relpath.endswith("/SKILL.md")]

    def steps(self, name: str) -> List[Tuple[int, str]]:
        _fields, body = split_frontmatter(self.skill(name).content)
        return numbered_steps(body)

    # ---- artifact list ----------------------------------------------------

    def test_sixteen_skill_artifacts_and_one_template(self) -> None:
        self.assertEqual(len(self.skill_artifacts()), 16)
        self.assertEqual(len(self.artifacts), 17)
        self.assertEqual(len(self.by_relpath), 17)  # relpaths are unique

    def test_skill_dests_for_both_destinations(self) -> None:
        for name in SKILL_NAMES:
            common = self.skill(name)
            self.assertEqual(common.agent, AGENT_SKILLS)
            self.assertEqual(common.kind, KIND_OWNED)
            self.assertEqual(common.dest, "~/.agents/skills/%s/SKILL.md" % name)
            self.assertIsNone(common.managed)

            omo = self.by_relpath["omo/skills/%s/SKILL.md" % name]
            self.assertEqual(omo.agent, AGENT_OMO)
            self.assertEqual(omo.kind, KIND_OWNED)
            self.assertEqual(omo.dest, "~/.omo/agent/skills/%s/SKILL.md" % name)
            self.assertEqual(omo.content, common.content)

    def test_dests_follow_the_site_paths(self) -> None:
        site = make_site({"paths": {"skills_dir": "~/team/skills/", "omo_dir": "/opt/omo"}})
        by_relpath = {a.relpath: a for a in shared.build(site)}
        self.assertEqual(by_relpath["skills/llmm-debug/SKILL.md"].dest, "~/team/skills/llmm-debug/SKILL.md")
        self.assertEqual(by_relpath["omo/skills/llmm-debug/SKILL.md"].dest, "/opt/omo/agent/skills/llmm-debug/SKILL.md")

    def test_installable_dests_are_unique(self) -> None:
        dests = [a.dest for a in self.skill_artifacts()]
        self.assertEqual(len(set(dests)), 16)

    def test_omo_skill_location_is_flagged_for_verification(self) -> None:
        # The research file does not confirm ~/.omo/agent/skills as a load path.
        notes = set()
        for name in SKILL_NAMES:
            note = self.by_relpath["omo/skills/%s/SKILL.md" % name].note
            self.assertIn("~/.omo/agent/skills/", note)
            notes.add(note)
            self.assertEqual(self.skill(name).note, "")
        self.assertEqual(len(notes), 1)  # one identical note, so INSTALL.md can list it once

    def test_assets_hold_exactly_the_eight_skills(self) -> None:
        expected = sorted("skills/%s/SKILL.md" % name for name in SKILL_NAMES)
        self.assertEqual(assets.list_names("skills"), expected)

    # ---- content common to every artifact ---------------------------------

    def test_every_artifact_has_fingerprint_and_clean_text(self) -> None:
        for artifact in self.artifacts:
            self.assertIn(self.site.fingerprint_line(), artifact.content, artifact.relpath)
            self.assertNotIn("{{", artifact.content, artifact.relpath)
            self.assertNotIn("\r", artifact.content, artifact.relpath)
            self.assertTrue(artifact.content.endswith("\n"), artifact.relpath)
            self.assertFalse(artifact.content.endswith("\n\n"), artifact.relpath)

    def test_only_known_cli_commands_are_mentioned(self) -> None:
        for artifact in self.artifacts:
            for command in re.findall(r"python -m llmmanager (\S+)", artifact.content):
                self.assertIn(command, CLI_COMMANDS, artifact.relpath)

    # ---- skill file format ------------------------------------------------

    def test_frontmatter_name_and_description(self) -> None:
        for name in SKILL_NAMES:
            fields, _body = split_frontmatter(self.skill(name).content)
            self.assertEqual(sorted(fields), ["description", "name"], name)
            self.assertEqual(fields["name"], name)
            description = fields["description"]
            self.assertTrue(description.strip(), name)
            self.assertEqual(description, description.strip(), name)
            # One sentence that is a plain YAML scalar without quoting.
            self.assertTrue(description.endswith("."), name)
            self.assertEqual(description.count(". "), 0, name)
            self.assertNotIn(": ", description, name)
            self.assertNotIn(" #", description, name)
            self.assertRegex(description, r"^[A-Za-z]", name)
            self.assertIn("when", description.lower(), name)

    def test_bodies_are_short_english_numbered_steps(self) -> None:
        for name in SKILL_NAMES:
            content = self.skill(name).content
            _fields, body = split_frontmatter(content)
            self.assertLess(len(body), 60, name)
            self.assertTrue(content.isascii(), name)
            self.assertTrue(any(re.match(r"^1\. ", line) for line in body), name)
            self.assertTrue(any(re.match(r"^2\. ", line) for line in body), name)
            self.assertEqual(sum(1 for line in body if line.startswith("```")) % 2, 0, name)

    # ---- strategy skills --------------------------------------------------

    def test_strategy_skills_contain_their_exact_cli_line(self) -> None:
        for name, line in CLI_LINES.items():
            self.assertIn(line, self.skill(name).content, name)

    def test_strategy_skills_have_tool_section_then_plain_procedure(self) -> None:
        for name in CLI_LINES:
            _fields, body = split_frontmatter(self.skill(name).content)
            tool = body.index("## 1. Use the tool")
            plain = body.index("## 2. Without the tool")
            self.assertLess(tool, plain, name)
            cli = next(i for i, line in enumerate(body) if CLI_LINES[name] in line)
            self.assertTrue(tool < cli < plain, name)
            # The plain procedure is real numbered steps of its own.
            self.assertTrue(any(re.match(r"^3\. ", line) for line in body[plain:]), name)

    def test_strategy_skills_show_a_minimal_valid_task_file(self) -> None:
        for name in CLI_LINES:
            _fields, body = split_frontmatter(self.skill(name).content)
            tool = body.index("## 1. Use the tool")
            plain = body.index("## 2. Without the tool")
            blocks = fenced_blocks(body[tool:plain])
            self.assertEqual(len(blocks), 1, name)
            example = blocks[0]
            self.assertTrue(example[0].startswith("# "), name)
            self.assertIn("## Goal", example, name)
            goal_text = example[example.index("## Goal") + 1]
            self.assertTrue(goal_text.strip(), name)
            # A task needs checks, or criteria when it has no checks.
            self.assertTrue("## Checks" in example or "## Criteria" in example, name)
            headings = [line for line in example if line.startswith("## ")]
            for heading in headings:
                self.assertIn(heading, ["## Goal", "## Context", "## Deliverables", "## Checks", "## Criteria"], name)

    def test_strategy_skills_name_their_result_file(self) -> None:
        expected = {
            "llmm-compete": "comparison.md",
            "llmm-refine": "critique-",
            "llmm-vote": "answer.md",
            "llmm-panel-review": "panel.md",
        }
        for name, result_file in expected.items():
            self.assertIn(result_file, self.skill(name).content, name)

    def test_fixed_reply_endings_match_the_parsers(self) -> None:
        self.assertIn("WINNER: <letter>", self.skill("llmm-compete").content)
        self.assertIn("ANSWER: <short answer>", self.skill("llmm-vote").content)
        for name in ("llmm-refine", "llmm-panel-review"):
            content = self.skill(name).content
            self.assertIn("VERDICT: PASS", content, name)
            self.assertIn("VERDICT: FAIL", content, name)

    # ---- procedure skills -------------------------------------------------

    def test_stepwise_plans_checks_and_compares_with_the_request(self) -> None:
        content = self.skill("llmm-stepwise").content.lower()
        for phrase in ("write a plan", "one step", "check the step", "original request", "new session"):
            self.assertIn(phrase, content, phrase)

    def test_stepwise_repeats_the_step_and_its_check_before_the_fresh_look(self) -> None:
        # The title also says "repeat", so only the numbered steps count.
        steps = self.steps("llmm-stepwise")
        plan = step_number(steps, r"write a plan")
        check = step_number(steps, r"check the step", after=plan)
        repeat = step_number(steps, r"^repeat\b", after=check)
        fresh = step_number(steps, r"new session", after=repeat)
        self.assertTrue(plan < check < repeat < fresh)
        # The repeated range holds the step that does the work and the step that checks it.
        match = re.search(r"^repeat (\d+) to (\d+)\b", dict(steps)[repeat])
        self.assertIsNotNone(match)
        first, last = int(match.group(1)), int(match.group(2))
        self.assertTrue(plan < first < check <= last < repeat, (first, last))

    def test_split_teaches_the_task_file_format(self) -> None:
        content = self.skill("llmm-split").content
        _fields, body = split_frontmatter(content)
        blocks = fenced_blocks(body)
        self.assertEqual(len(blocks), 1)
        example = blocks[0]
        self.assertEqual(example[0], "---")
        end = example.index("---", 1)
        keys = [line.partition(": ")[0] for line in example[1:end]]
        self.assertEqual(keys, ["id", "workdir", "depends"])
        self.assertTrue(example[end + 1].startswith("# "))
        for heading in ("## Goal", "## Context", "## Deliverables", "## Checks", "## Criteria"):
            self.assertIn(heading, example)
        lowered = content.lower()
        self.assertIn("one deliverable", lowered)
        self.assertIn("queue/draft/", content)
        self.assertIn("python -m llmmanager plan REQUEST.md [--site F] [--workdir DIR]", content)

    def test_split_uses_the_queue_folder_of_the_site(self) -> None:
        site = make_site({"queue_dir": "work/q"})
        by_relpath = {a.relpath: a for a in shared.build(site)}
        content = by_relpath["skills/llmm-split/SKILL.md"].content
        self.assertIn("work/q/draft/", content)
        self.assertIn("work/q/ready/", content)

    def test_split_requires_a_check_command_or_criteria_for_each_task(self) -> None:
        steps = self.steps("llmm-split")
        requiring = [
            text for _number, text in steps
            if "each task" in text and "check command" in text and "criteria" in text
        ]
        self.assertEqual(len(requiring), 1, steps)
        # The format rule that makes the step checkable in the file itself.
        _fields, body = split_frontmatter(self.skill("llmm-split").content)
        self.assertIn("- A task without `Checks` must have `Criteria`.", body)

    def test_debug_stops_after_two_failed_fixes(self) -> None:
        content = self.skill("llmm-debug").content.lower()
        for phrase in ("reproduce", "full error", "one hypothesis", "smallest change", "two failed fixes", "report"):
            self.assertIn(phrase, content, phrase)

    def test_debug_runs_the_failing_command_again_after_the_change(self) -> None:
        steps = self.steps("llmm-debug")
        reproduce = step_number(steps, r"reproduce")
        change = step_number(steps, r"smallest change", after=reproduce)
        rerun = step_number(steps, r"\brun\b.*\bagain\b", after=change)
        stop = step_number(steps, r"two failed fixes", after=rerun)
        report = step_number(steps, r"^report\b", after=stop)
        self.assertTrue(reproduce < change < rerun < stop < report)

    def test_verify_before_done_runs_checks_then_reviewer(self) -> None:
        content = self.skill("llmm-verify-before-done").content
        self.assertIn("python -m llmmanager verify TASK.md [--site F] [--workdir DIR]", content)
        self.assertIn("llmm-reviewer", content)
        lowered = content.lower()
        checks = lowered.index("run every check")
        output = lowered.index("show the output")
        reviewer = lowered.index("llmm-reviewer")
        self.assertTrue(checks < output < reviewer)

    def test_verify_before_done_says_done_only_as_the_last_step(self) -> None:
        # The title and the rules also mention "done", so only the numbered steps count.
        steps = self.steps("llmm-verify-before-done")
        numbers = [number for number, _text in steps]
        saying_done = [number for number, text in steps if re.search(r"^only (now|then) say done\b", text)]
        self.assertEqual(saying_done, [numbers[-1]], steps)
        # The reviewer is called in a step of its own, before the step that says done.
        self.assertLess(step_number(steps, r"\breviewer\b"), saying_done[0])

    # ---- template ---------------------------------------------------------

    def test_template_is_a_doc_artifact(self) -> None:
        template = self.by_relpath["templates/AGENTS.md"]
        self.assertEqual(template.kind, KIND_DOC)
        self.assertEqual(template.agent, AGENT_DOCS)
        self.assertEqual(template.dest, "")
        self.assertIsNone(template.managed)

    def test_template_has_sections_to_fill_and_work_rules(self) -> None:
        content = self.by_relpath["templates/AGENTS.md"].content
        for heading in (
            "## Build command",
            "## Test command",
            "## Lint command",
            "## Forbidden actions",
            "## Folder map",
            "## Tool arguments",
            "## Work rules",
        ):
            self.assertIn(heading, content.split("\n"), heading)
        self.assertIn("<fill in", content)
        rules = content[content.index("## Work rules") :].lower()
        for phrase in ("plan of 3 to 5", "one step", "run the check", "two failed fixes"):
            self.assertIn(phrase, rules, phrase)


if __name__ == "__main__":
    unittest.main()
