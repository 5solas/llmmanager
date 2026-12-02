from __future__ import annotations

import re
import unittest
from typing import Dict, List, Tuple

from llmmanager import assets
from llmmanager.contracts import AGENT_DOCS, AGENT_OMO, AGENT_SKILLS, KIND_DOC, KIND_OWNED
from llmmanager.render import shared
from llmmanager.verdict import parse_marker, parse_verdict
from tests.support import make_site

SKILL_NAMES = [
    "llmm-draft",
    "llmm-stepwise",
    "llmm-split",
    "llmm-debug",
    "llmm-verify-before-done",
    "llmm-compete",
    "llmm-refine",
    "llmm-vote",
    "llmm-panel-review",
]

# The syntax from the plan's "Fixed names", without the padding that aligns the block there.
FIXED_CLI = {
    "probe": "python -m llmmanager probe [--site F] [--timeout N] [--json]",
    "render": "python -m llmmanager render [--site F] [--out DIR]",
    "install": "python -m llmmanager install [--site F] [--dry-run] [--only opencode,hermes,omo,skills]",
    "restore": "python -m llmmanager restore [--site F] [--list] [--backup NAME]",
    "plan": "python -m llmmanager plan REQUEST.md [--site F] [--workdir DIR]",
    "run": "python -m llmmanager run [--site F] [--only ID ...] [--base REF] [--skip-preflight] [--stop-on-failure]",
    "verify": "python -m llmmanager verify TASK.md [--site F] [--workdir DIR]",
    "status": "python -m llmmanager status [--site F] [--run ID]",
    "report": "python -m llmmanager report [--site F] [--run ID]",
    "feedback": "python -m llmmanager feedback [--site F] [--run ID] [--out FILE]",
    "compete": "python -m llmmanager compete TASK.md [--site F] [--workdir DIR] [--candidates N] [--pick model|human]",
    "refine": "python -m llmmanager refine TASK.md [--site F] [--workdir DIR] [--rounds N]",
    "vote": "python -m llmmanager vote TASK.md [--site F] [--workdir DIR] [--samples N]",
    "panel": "python -m llmmanager panel TASK.md [--site F] [--workdir DIR]",
}

CLI_LINES = {
    "llmm-compete": FIXED_CLI["compete"],
    "llmm-refine": FIXED_CLI["refine"],
    "llmm-vote": FIXED_CLI["vote"],
    "llmm-panel-review": FIXED_CLI["panel"],
}

# Decision D4: the result file of each strategy command and the folders next to it.
RESULT_FILES = {
    "llmm-compete": r"the path of `comparison\.md`",
    "llmm-refine": r"the paths of the critique files `critique-1\.md`, `critique-2\.md` \.\.\.",
    "llmm-vote": r"the path of `answer\.md`",
    "llmm-panel-review": r"the path of `panel\.md`",
}
RUN_FOLDERS = {
    "llmm-compete": ["`cand-A`", "`cand-B`"],
    "llmm-refine": ["`attempt-1`", "`attempt-2`"],
    "llmm-vote": ["`sample-1`", "`sample-2`"],
    "llmm-panel-review": ["`attempt-1`"],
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

    def test_one_skill_artifact_per_skill_and_one_template(self) -> None:
        # The default skills folder is one OmO Native reads, so no OmO copy is made.
        self.assertEqual(len(self.skill_artifacts()), len(SKILL_NAMES))
        self.assertEqual(len(self.artifacts), len(SKILL_NAMES) + 1)
        self.assertEqual(len(self.by_relpath), len(SKILL_NAMES) + 1)  # relpaths are unique

    def test_skill_dests_in_the_common_folder_only(self) -> None:
        for name in SKILL_NAMES:
            common = self.skill(name)
            self.assertEqual(common.agent, AGENT_SKILLS)
            self.assertEqual(common.kind, KIND_OWNED)
            self.assertEqual(common.dest, "~/.agents/skills/%s/SKILL.md" % name)
            self.assertIsNone(common.managed)
            self.assertEqual(common.note, "")
            self.assertNotIn("omo/skills/%s/SKILL.md" % name, self.by_relpath)
        self.assertFalse([a for a in self.artifacts if a.agent == AGENT_OMO])

    def test_no_omo_copy_for_any_folder_omo_reads(self) -> None:
        for folder in ("~/.agents/skills/", "~/.config/opencode/skills", r"~\.agents\skills"):
            site = make_site({"paths": {"skills_dir": folder}})
            agents = {a.agent for a in shared.build(site)}
            self.assertNotIn(AGENT_OMO, agents, folder)

    def test_custom_skills_folder_is_also_copied_for_omo(self) -> None:
        site = make_site({"paths": {"skills_dir": "~/team/skills/", "omo_dir": "/opt/omo"}})
        by_relpath = {a.relpath: a for a in shared.build(site)}
        self.assertEqual(by_relpath["skills/llmm-debug/SKILL.md"].dest, "~/team/skills/llmm-debug/SKILL.md")
        notes = set()
        for name in SKILL_NAMES:
            common = by_relpath["skills/%s/SKILL.md" % name]
            omo = by_relpath["omo/skills/%s/SKILL.md" % name]
            self.assertEqual(omo.agent, AGENT_OMO)
            self.assertEqual(omo.kind, KIND_OWNED)
            self.assertEqual(omo.dest, "/opt/omo/agent/skills/%s/SKILL.md" % name)
            self.assertEqual(omo.content, common.content)
            self.assertIn("/opt/omo/agent/skills/", omo.note)
            self.assertIn("~/team/skills", omo.note)
            self.assertRegex(omo.note, "[가-힣]")  # Hangul: the note is printed in the Korean INSTALL.md
            notes.add(omo.note)
        self.assertEqual(len(notes), 1)  # one identical note, so INSTALL.md can list it once
        dests = [a.dest for a in by_relpath.values() if a.kind == KIND_OWNED]
        self.assertEqual(len(set(dests)), len(dests))

    def test_assets_hold_exactly_the_shared_skills(self) -> None:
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

    def test_every_cli_mention_matches_the_fixed_syntax(self) -> None:
        mentions = 0
        for artifact in self.artifacts:
            spans = re.findall(r"`(python -m llmmanager [^`\n]*)`", artifact.content)
            # Every mention is inline code, so none escapes the comparison below.
            self.assertEqual(len(spans), artifact.content.count("python -m llmmanager"), artifact.relpath)
            mentions += len(spans)
            for span in spans:
                command = span.split()[3]
                self.assertIn(command, FIXED_CLI, artifact.relpath)
                if "[" in span:
                    self.assertEqual(span, FIXED_CLI[command], artifact.relpath)
                else:  # an example call: only flags the command has
                    known = re.findall(r"--[a-z-]+", FIXED_CLI[command])
                    for flag in re.findall(r"--[a-z-]+", span):
                        self.assertIn(flag, known, span)
        self.assertGreaterEqual(mentions, 11)  # 7 syntax lines and 4 examples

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

    def tool_steps(self, name: str) -> List[str]:
        """The numbered steps of the "Use the tool" section, after the step that shows the command."""
        _fields, body = split_frontmatter(self.skill(name).content)
        section = body[body.index("## 1. Use the tool") : body.index("## 2. Without the tool")]
        cli = next(i for i, line in enumerate(section) if CLI_LINES[name] in line)
        return [line for line in section[cli:] if re.match(r"^\d+\. ", line)]

    def test_strategy_skills_say_the_command_prints_the_result_file(self) -> None:
        for name, wording in RESULT_FILES.items():
            pattern = r"^\d+\. The command prints %s" % wording
            printing = [line for line in self.tool_steps(name) if re.search(pattern, line)]
            self.assertEqual(len(printing), 1, name)
            self.assertRegex(printing[0], r"\. Read (that file|them)\.", name)

    def test_strategy_skills_name_the_folders_of_the_run(self) -> None:
        for name, folders in RUN_FOLDERS.items():
            naming = [line for line in self.tool_steps(name) if all(folder in line for folder in folders)]
            self.assertEqual(len(naming), 1, name)
            self.assertRegex(naming[0], r"\blogs? of each\b", name)

    def test_compete_and_refine_say_the_result_is_on_the_run_branch(self) -> None:
        # In a git repository the result is committed on the run branch; the project folder is left as it was.
        for name in ("llmm-compete", "llmm-refine"):
            steps = self.tool_steps(name)
            branch = [line for line in steps if "a line that starts with `branch:`" in line]
            self.assertEqual(len(branch), 1, name)
            self.assertIn("committed on that git branch only", branch[0], name)
            self.assertIn("The files in the project folder are unchanged.", branch[0], name)
            self.assertIn("The user merges that branch.", branch[0], name)
            telling = [line for line in steps if re.match(r"^\d+\. Tell the user\b", line)]
            self.assertEqual(len(telling), 1, name)
            self.assertIn("the name of the branch", telling[0], name)
            self.assertLess(steps.index(branch[0]), steps.index(telling[0]), name)

    def test_compete_pick_human_applies_nothing_only_when_two_or_more_candidates_pass(self) -> None:
        steps = self.tool_steps("llmm-compete")
        human = [line for line in steps if "`--pick human`" in line]
        self.assertEqual(len(human), 2, steps)
        waiting, single = human
        self.assertIn("two or more passing candidates nothing is applied", waiting)
        self.assertIn("`status: failed`", waiting)
        self.assertIn("`reason: awaiting human pick`", waiting)
        self.assertIn("not an error", waiting)
        self.assertIn("only one passing candidate", single)
        self.assertIn("that candidate is applied", single)

    def test_skill_text_never_reads_as_an_agent_judgment(self) -> None:
        # A skill an agent loads can be echoed into its output, like the brief.
        for name in SKILL_NAMES:
            content = self.skill(name).content
            self.assertFalse(parse_verdict(content).passed, name)
            self.assertIsNone(parse_marker(content, "ANSWER"), name)
            self.assertIsNone(parse_marker(content, "WINNER"), name)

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
            "## Python projects",
            "## Sub-agents",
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
        python = content[content.index("## Python projects") : content.index("## Sub-agents")]
        for phrase in ("3.14", "free-threaded", "_is_gil_enabled", "`ruff check .`", "`ty check`"):
            self.assertIn(phrase, python, phrase)
        self.assertIn("about 8", content[content.index("## Sub-agents") :])


if __name__ == "__main__":
    unittest.main()
