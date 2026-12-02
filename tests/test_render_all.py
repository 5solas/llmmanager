from __future__ import annotations

import argparse
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from llmmanager.contracts import (
    AGENT_DOCS,
    AGENT_HERMES,
    AGENT_OMO,
    AGENT_OPENCODE,
    AGENT_SKILLS,
    KIND_DOC,
    KIND_HERMES_SET,
    KIND_JSON_MERGE,
    KIND_OWNED,
    Artifact,
    HermesSetting,
)
from llmmanager.errors import LlmManagerError
from tests.support import REPO_ROOT, example_site_dict, make_site


def opencode_builder(site):
    return [
        Artifact(
            agent=AGENT_OPENCODE,
            relpath="opencode/opencode.jsonc",
            content="// header\n{}\n",
            kind=KIND_JSON_MERGE,
            dest="~/.config/opencode/opencode.jsonc",
            managed={"model": "corp/strong"},
            note="permissions key spelling was read from one page only",
        ),
        Artifact(
            agent=AGENT_OPENCODE,
            relpath="opencode/agents/llmm-worker.md",
            content="worker\n",
            kind=KIND_OWNED,
            dest="~/.config/opencode/agents/llmm-worker.md",
        ),
    ]


def hermes_builder(site):
    settings = [
        HermesSetting("model.provider", "custom"),
        HermesSetting("delegation.model", "nemotron", verified=False, note="key read from a summary only"),
        HermesSetting("skills.external_dirs", ["~/.agents/skills"], verified=False),
    ]
    return [
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/config.yaml",
            content="# yaml\n",
            kind=KIND_HERMES_SET,
            dest="~/.hermes/config.yaml",
            managed=settings,
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/cron-examples.md",
            content="cron\n",
            kind=KIND_DOC,
            note="the gateway must be running",
        ),
    ]


FAKE_BUILDERS = [opencode_builder, hermes_builder]


def owned(relpath, dest, agent=AGENT_SKILLS):
    return Artifact(agent=agent, relpath=relpath, content="x\n", kind=KIND_OWNED, dest=dest)


def site_check_items(text):
    """The on-site check list of an INSTALL.md as [(note, [the lines saying where it applies])]."""
    section = text.split("## 사내 확인 필요", 1)[1].split("\n## ", 1)[0]
    items = []
    for line in section.splitlines():
        if line.startswith("- "):
            items.append((line[2:], []))
        elif line.startswith("  - "):
            items[-1][1].append(line[4:])
    return items


class RenderAllTest(unittest.TestCase):
    def setUp(self):
        from llmmanager import render

        self.render = render
        self.site = make_site()

    def test_collects_builders_in_order_and_appends_install_doc(self):
        seen = []

        def spy(site):
            seen.append(site)
            return opencode_builder(site)

        artifacts = self.render.render_all(self.site, [spy, hermes_builder])
        self.assertEqual(seen, [self.site])
        self.assertEqual(
            [a.relpath for a in artifacts],
            [
                "opencode/opencode.jsonc",
                "opencode/agents/llmm-worker.md",
                "hermes/config.yaml",
                "hermes/cron-examples.md",
                "INSTALL.md",
            ],
        )
        install = artifacts[-1]
        self.assertEqual(install.kind, KIND_DOC)
        self.assertEqual(install.agent, AGENT_DOCS)
        self.assertEqual(install.dest, "")

    def test_duplicate_relpath_is_an_error(self):
        def clash(site):
            return [owned("opencode/agents/llmm-worker.md", "~/elsewhere/worker.md", AGENT_OPENCODE)]

        with self.assertRaises(LlmManagerError) as caught:
            self.render.render_all(self.site, [opencode_builder, clash])
        self.assertIn("opencode/agents/llmm-worker.md", str(caught.exception))

    def test_builder_may_not_produce_install_md(self):
        def clash(site):
            return [Artifact(agent=AGENT_DOCS, relpath="INSTALL.md", content="mine\n", kind=KIND_DOC)]

        with self.assertRaises(LlmManagerError) as caught:
            self.render.render_all(self.site, [clash])
        self.assertIn("INSTALL.md", str(caught.exception))

    def test_duplicate_dest_of_installable_artifacts_is_an_error(self):
        def skills(site):
            return [
                owned("skills/llmm-vote/SKILL.md", "~/.agents/skills/llmm-vote/SKILL.md"),
                owned("omo/skills/llmm-vote/SKILL.md", "~/.agents/skills/llmm-vote/SKILL.md", AGENT_OMO),
            ]

        with self.assertRaises(LlmManagerError) as caught:
            self.render.render_all(self.site, [skills])
        message = str(caught.exception)
        self.assertIn("~/.agents/skills/llmm-vote/SKILL.md", message)
        self.assertIn("skills/llmm-vote/SKILL.md", message)
        self.assertIn("omo/skills/llmm-vote/SKILL.md", message)
        self.assertNotIn("\n", message)

    def test_same_dest_written_with_other_separators_is_still_a_duplicate(self):
        def skills(site):
            return [
                owned("a/SKILL.md", "~/.agents/skills/a/SKILL.md"),
                owned("b/SKILL.md", "~\\.agents\\skills\\a\\SKILL.md"),
            ]

        if sys.platform != "win32":
            self.skipTest("backslash is a separator only on Windows")
        with self.assertRaises(LlmManagerError):
            self.render.render_all(self.site, [skills])

    def test_docs_without_dest_never_clash(self):
        def docs(site):
            return [
                Artifact(agent=AGENT_DOCS, relpath="a.md", content="a\n", kind=KIND_DOC),
                Artifact(agent=AGENT_DOCS, relpath="b.md", content="b\n", kind=KIND_DOC),
            ]

        artifacts = self.render.render_all(self.site, [docs])
        self.assertEqual([a.relpath for a in artifacts], ["a.md", "b.md", "INSTALL.md"])

    def test_default_builders_are_the_four_renderers_in_order(self):
        calls = []
        fakes = {}
        for name in ("opencode", "hermes", "omo", "shared"):
            module = types.ModuleType("llmmanager.render.%s" % name)

            def build(site, _name=name):
                calls.append(_name)
                return [Artifact(agent=AGENT_DOCS, relpath="%s.md" % _name, content="x\n", kind=KIND_DOC)]

            module.__dict__["build"] = build
            fakes[module.__name__] = module
        with mock.patch.dict(sys.modules, fakes):
            artifacts = self.render.render_all(self.site)
        self.assertEqual(calls, ["opencode", "hermes", "omo", "shared"])
        self.assertEqual(
            [a.relpath for a in artifacts],
            ["opencode.md", "hermes.md", "omo.md", "shared.md", "INSTALL.md"],
        )

    def test_importing_render_does_not_import_the_renderers(self):
        code = (
            "import sys, llmmanager.render, llmmanager.commands.render\n"
            "names = ['opencode', 'hermes', 'omo', 'shared']\n"
            "loaded = [n for n in names if 'llmmanager.render.' + n in sys.modules]\n"
            "sys.exit(1 if loaded else 0)\n"
        )
        done = subprocess.run([sys.executable, "-c", code], cwd=str(REPO_ROOT))
        self.assertEqual(done.returncode, 0)


class WriteOutTest(unittest.TestCase):
    def setUp(self):
        from llmmanager import render

        self.render = render
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_writes_every_artifact_under_out_dir_and_returns_paths(self):
        out = self.tmp / "nested" / "out"
        artifacts = self.render.render_all(make_site(), FAKE_BUILDERS)
        paths = self.render.write_out(artifacts, out)
        self.assertEqual(paths, [out.joinpath(*a.relpath.split("/")) for a in artifacts])
        for artifact, path in zip(artifacts, paths, strict=True):
            self.assertEqual(path.read_text(encoding="utf-8"), artifact.content)
        self.assertTrue((out / "opencode" / "agents" / "llmm-worker.md").is_file())
        self.assertTrue((out / "INSTALL.md").is_file())

    def test_files_have_lf_newlines_and_utf8(self):
        artifact = Artifact(agent=AGENT_DOCS, relpath="docs/guide.md", content="첫 줄\r\n둘째 줄\n", kind=KIND_DOC)
        (path,) = self.render.write_out([artifact], self.tmp)
        self.assertEqual(path.read_bytes(), "첫 줄\n둘째 줄\n".encode())

    def test_rendered_install_md_has_no_carriage_returns_on_disk(self):
        artifacts = self.render.render_all(make_site(), FAKE_BUILDERS)
        paths = self.render.write_out(artifacts, self.tmp)
        for path in paths:
            self.assertNotIn(b"\r", path.read_bytes())

    def test_overwrites_an_earlier_render(self):
        first = Artifact(agent=AGENT_DOCS, relpath="a.md", content="old old old\n", kind=KIND_DOC)
        second = Artifact(agent=AGENT_DOCS, relpath="a.md", content="new\n", kind=KIND_DOC)
        self.render.write_out([first], self.tmp)
        self.render.write_out([second], self.tmp)
        self.assertEqual((self.tmp / "a.md").read_bytes(), b"new\n")

    def test_unwritable_out_dir_is_a_clean_error(self):
        blocker = self.tmp / "out"
        blocker.write_text("i am a file", encoding="utf-8")
        artifact = Artifact(agent=AGENT_DOCS, relpath="a.md", content="a\n", kind=KIND_DOC)
        with self.assertRaises(LlmManagerError) as caught:
            self.render.write_out([artifact], blocker)
        self.assertIn("a.md", str(caught.exception))
        self.assertEqual(blocker.read_text(encoding="utf-8"), "i am a file")


class InstallDocTest(unittest.TestCase):
    def setUp(self):
        from llmmanager.render import installdoc

        self.site = make_site()
        self.artifacts = opencode_builder(self.site) + hermes_builder(self.site)
        self.doc = installdoc.build(self.site, self.artifacts)
        self.text = self.doc.content

    def test_is_a_doc_artifact_named_install_md(self):
        self.assertEqual(self.doc.relpath, "INSTALL.md")
        self.assertEqual(self.doc.kind, KIND_DOC)
        self.assertEqual(self.doc.agent, AGENT_DOCS)
        self.assertEqual(self.doc.dest, "")
        self.assertIsNone(self.doc.managed)
        self.assertTrue(self.text.endswith("\n"))
        self.assertNotIn("\r", self.text)

    def test_carries_the_site_fingerprint(self):
        self.assertIn(self.site.fingerprint_line(), self.text)

    def test_table_lists_every_artifact_with_dest_and_kind_in_plain_words(self):
        rows = {}
        for line in self.text.splitlines():
            if line.startswith("| `"):
                cells = [cell.strip() for cell in line.strip("|").split("|")]
                rows[cells[0].strip("`")] = cells
        self.assertEqual(set(rows), {a.relpath for a in self.artifacts})
        self.assertIn("~/.config/opencode/opencode.jsonc", rows["opencode/opencode.jsonc"][1])
        self.assertIn("~/.hermes/config.yaml", rows["hermes/config.yaml"][1])
        self.assertNotIn("~", rows["hermes/cron-examples.md"][1])
        kinds = {relpath: cells[2] for relpath, cells in rows.items()}
        self.assertEqual(len(set(kinds.values())), 4)
        for words in kinds.values():
            self.assertNotIn(words, (KIND_OWNED, KIND_JSON_MERGE, KIND_HERMES_SET, KIND_DOC))
        self.assertIn("병합", kinds["opencode/opencode.jsonc"])
        self.assertIn("교체", kinds["opencode/agents/llmm-worker.md"])
        self.assertIn("hermes config set", kinds["hermes/config.yaml"])
        self.assertIn("설치하지 않", kinds["hermes/cron-examples.md"])

    def test_table_marks_what_needs_checking_on_site(self):
        status = {}
        for line in self.text.splitlines():
            if line.startswith("| `"):
                cells = [cell.strip() for cell in line.strip("|").split("|")]
                status[cells[0].strip("`")] = cells[3]
        self.assertEqual(status["opencode/opencode.jsonc"], "사내 확인 필요")
        self.assertEqual(status["hermes/config.yaml"], "사내 확인 필요")
        self.assertEqual(status["hermes/cron-examples.md"], "사내 확인 필요")
        self.assertEqual(status["opencode/agents/llmm-worker.md"], "문서로 확인됨")

    def test_recommended_way_is_dry_run_then_install(self):
        dry = self.text.index("python -m llmmanager install --dry-run")
        real = self.text.index("python -m llmmanager install\n")
        self.assertLess(dry, real)

    def test_manual_way_comes_after_the_recommended_way_and_before_the_checks(self):
        recommended = self.text.index("python -m llmmanager install\n")
        manual = self.text.index("\n## 수동 방법\n")
        checks = self.text.index("hermes config check")
        self.assertLess(recommended, manual)
        self.assertLess(manual, checks)

    def test_manual_way_says_to_back_up_and_how_to_place_each_kind_by_hand(self):
        section = self.text.split("\n## 수동 방법\n", 1)[1].split("\n## ", 1)[0]
        intro = "\n".join(line for line in section.splitlines() if not line.startswith("- "))
        self.assertIn("백업", intro)
        steps = {}
        for line in section.splitlines():
            if line.startswith("- "):
                label, _, how = line[2:].partition(":")
                steps[label.strip()] = how.strip()
        table_labels = set()
        for line in self.text.splitlines():
            if line.startswith("| `"):
                cells = [cell.strip() for cell in line.strip("|").split("|")]
                table_labels.add(cells[2].partition(":")[0].strip())
        self.assertEqual(len(table_labels), 4)
        self.assertEqual(set(steps), table_labels)
        for how in steps.values():
            self.assertTrue(how)
        by_kind = {}
        for artifact in self.artifacts:
            for line in self.text.splitlines():
                if line.startswith("| `%s` " % artifact.relpath):
                    cells = [cell.strip() for cell in line.strip("|").split("|")]
                    by_kind[artifact.kind] = steps[cells[2].partition(":")[0].strip()]
        self.assertIn("복사", by_kind[KIND_OWNED])
        self.assertIn("덮어", by_kind[KIND_OWNED])
        self.assertIn("나머지 키", by_kind[KIND_JSON_MERGE])
        self.assertIn("hermes config set", by_kind[KIND_HERMES_SET])
        self.assertIn("복사하지 않", by_kind[KIND_DOC])

    def test_manual_way_is_present_without_any_artifacts(self):
        from llmmanager.render import installdoc

        text = installdoc.build(self.site, []).content
        section = text.split("\n## 수동 방법\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(len([line for line in section.splitlines() if line.startswith("- ")]), 4)

    def test_check_commands(self):
        self.assertIn("hermes config check", self.text)
        self.assertIn("omo doctor --models", self.text)
        smoke = [line for line in self.text.splitlines() if line.startswith("opencode run --agent llmm-worker")]
        self.assertEqual(len(smoke), 1)
        self.assertIn("--model %s" % self.site.opencode_model_ref("strong"), smoke[0])

    def test_smoke_call_follows_the_execute_role(self):
        from llmmanager.render import installdoc

        site = make_site({"roles": {"execute": "fast"}})
        text = installdoc.build(site, []).content
        self.assertIn("--model %s" % site.opencode_model_ref("fast"), text)

    def before_use_section(self):
        """The step that makes the tool usable from a project folder, without its heading line."""
        (heading,) = [line for line in self.text.splitlines() if line.startswith("## 에이전트를 쓰기 전에")]
        return self.text.split("\n%s\n" % heading, 1)[1].split("\n## ", 1)[0]

    def test_step_before_the_agents_are_used_comes_after_installing_and_before_the_checks(self):
        section = self.before_use_section()
        start = self.text.index(section)
        self.assertLess(self.text.index("\n## 수동 방법\n"), start)
        self.assertLess(start, self.text.index("\n## 설치 후 확인\n"))
        self.assertIn("프로젝트 폴더", section)
        self.assertIn("python -m llmmanager", section)

    def test_step_before_the_agents_are_used_gives_the_install_and_the_pythonpath_way(self):
        section = self.before_use_section()
        lines = section.splitlines()
        pip = lines.index("pip install -e .")
        (setx,) = [index for index, line in enumerate(lines) if line.startswith('setx PYTHONPATH "')]
        (export,) = [index for index, line in enumerate(lines) if line.startswith('export PYTHONPATH="')]
        self.assertLess(pip, setx)
        self.assertLess(pip, export)
        headings = [line for line in lines if line.startswith("### ")][:2]
        self.assertIn("권장", headings[0])
        self.assertIn("대안", headings[1])
        self.assertLess(lines.index(headings[0]), pip)
        self.assertLess(pip, lines.index(headings[1]))
        self.assertLess(lines.index(headings[1]), min(setx, export))
        # The recommended way can fail where pip cannot fetch setuptools.
        (caveat,) = [line for line in lines[pip : lines.index(headings[1])] if "setuptools" in line]
        self.assertIn("대안", caveat)
        self.assertIn("~/.bashrc", section)

    def test_step_before_the_agents_are_used_says_where_the_site_file_is_looked_up(self):
        section = self.before_use_section()
        numbered = [line for line in section.splitlines() if line[:1].isdigit() and line[1:3] == ". "]
        self.assertEqual(len(numbered), 4, numbered)
        for line, text in zip(numbered, ("`--site", "현재 폴더", "`LLMMANAGER_SITE`", "도구 폴더"), strict=True):
            self.assertIn(text, line)
        for line in numbered[1:]:
            if "LLMMANAGER_SITE" not in line:
                self.assertIn("`site.json`", line)

    def test_restore_command(self):
        self.assertIn("python -m llmmanager restore", self.text)

    def test_site_check_list_has_every_note_and_every_unverified_setting(self):
        items = site_check_items(self.text)
        self.assertEqual(len(items), 4)
        places = dict(items)
        self.assertEqual(places["permissions key spelling was read from one page only"], ["`opencode/opencode.jsonc`"])
        self.assertEqual(places["the gateway must be running"], ["`hermes/cron-examples.md`"])
        (delegation,) = places["key read from a summary only"]
        self.assertIn("`hermes/config.yaml`", delegation)
        self.assertIn("`delegation.model`", delegation)
        (unnoted,) = [where for note, where in items if any("skills.external_dirs" in line for line in where)]
        self.assertEqual(len(unnoted), 1)
        self.assertIn("`hermes/config.yaml`", unnoted[0])
        self.assertNotIn("model.provider", self.text.split("## 사내 확인 필요", 1)[1])

    def test_note_shared_by_several_files_is_printed_once_with_those_files(self):
        from llmmanager.render import installdoc

        shared = "설치 후 OmO Native의 스킬 목록에 `llmm-` 스킬이 보이는지 확인합니다."
        other = "경로의 ~ 가 풀리지 않으면 절대 경로로 바꿉니다."
        names = ["llmm-vote", "llmm-refine", "llmm-split"]
        artifacts = []
        for name in names:
            artifact = owned("omo/skills/%s/SKILL.md" % name, "~/.omo/agent/skills/%s/SKILL.md" % name, AGENT_OMO)
            artifact.note = shared
            artifacts.append(artifact)
        artifacts[1].note = "설치 후 OmO Native의 스킬 목록에\n`llmm-` 스킬이 보이는지 확인합니다.  "
        last = owned("opencode/llmm-protocol.md", "~/.config/opencode/llmm-protocol.md", AGENT_OPENCODE)
        last.note = other
        text = installdoc.build(self.site, artifacts + [last]).content
        self.assertEqual(
            site_check_items(text),
            [
                (shared, ["`omo/skills/%s/SKILL.md`" % name for name in names]),
                (other, ["`opencode/llmm-protocol.md`"]),
            ],
        )
        self.assertEqual(text.count(shared), 1)

    def test_settings_with_the_same_note_are_one_item_listing_their_keys(self):
        from llmmanager.render import installdoc

        note = "키 이름을 요약 문서에서만 확인했습니다."
        settings = [
            HermesSetting("model.provider", "custom"),
            HermesSetting("delegation.model", "nemotron", verified=False, note=note),
            HermesSetting("delegation.base_url", "http://127.0.0.1/v1", verified=False, note=note),
            HermesSetting("providers.b.api_mode", "chat_completions", verified=False),
            HermesSetting("skills.external_dirs", ["~/.agents/skills"], verified=False),
        ]
        artifact = Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/config.yaml",
            content="# yaml\n",
            kind=KIND_HERMES_SET,
            dest="~/.hermes/config.yaml",
            managed=settings,
        )
        items = site_check_items(installdoc.build(self.site, [artifact]).content)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0][0], note)
        for where in (items[0][1], items[1][1]):
            self.assertEqual(len(where), 1)
            self.assertIn("`hermes/config.yaml`", where[0])
        self.assertIn("`delegation.model`", items[0][1][0])
        self.assertIn("`delegation.base_url`", items[0][1][0])
        self.assertIn("`providers.b.api_mode`", items[1][1][0])
        self.assertIn("`skills.external_dirs`", items[1][1][0])
        self.assertIn("hermes config check", items[1][0])

    def test_verified_setting_with_a_note_is_listed_because_only_an_empty_note_means_verified(self):
        from llmmanager.render import installdoc

        note = "api_key는 쓰지 않습니다. 환경 변수 CORP_KEY를 설정하세요."
        settings = [
            HermesSetting("model.provider", "custom"),
            HermesSetting("auxiliary.vision.base_url", "http://127.0.0.1/v1", note=note),
            HermesSetting("compression.enabled", True, note="  "),
        ]
        artifact = Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/config.yaml",
            content="# yaml\n",
            kind=KIND_HERMES_SET,
            dest="~/.hermes/config.yaml",
            managed=settings,
        )
        text = installdoc.build(self.site, [artifact]).content
        ((listed, where),) = site_check_items(text)
        self.assertEqual(listed, note)
        self.assertEqual(len(where), 1)
        self.assertIn("`auxiliary.vision.base_url`", where[0])
        self.assertNotIn("compression.enabled", text)
        (row,) = [line for line in text.splitlines() if line.startswith("| `hermes/config.yaml`")]
        self.assertIn("사내 확인 필요", row)

    def test_multi_line_note_stays_one_list_item(self):
        from llmmanager.render import installdoc

        artifact = Artifact(
            agent=AGENT_OMO,
            relpath="omo/omo.jsonc",
            content="{}\n",
            kind=KIND_JSON_MERGE,
            dest="~/.omo/omo.jsonc",
            managed={},
            note="first line\nsecond line",
        )
        text = installdoc.build(self.site, [artifact]).content
        self.assertIn("first line second line", text)

    def test_no_notes_says_nothing_to_check(self):
        from llmmanager.render import installdoc

        artifact = owned("skills/a/SKILL.md", "~/.agents/skills/a/SKILL.md")
        text = installdoc.build(self.site, [artifact]).content
        section = text.split("## 사내 확인 필요", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("- ")], [])
        self.assertIn("없습니다", section)

    def test_is_written_in_korean(self):
        hangul = [ch for ch in self.text if "가" <= ch <= "힣"]
        self.assertGreater(len(hangul), 200)


class RenderCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.site_file = self.tmp / "site.json"
        self.site_file.write_text(json.dumps(example_site_dict()), encoding="utf-8")

    def run_command(self, argv):
        from llmmanager.commands import render as command

        parser = argparse.ArgumentParser(prog="llmmanager")
        command.register(parser.add_subparsers(dest="command"))
        args = parser.parse_args(argv)
        out = io.StringIO()
        with mock.patch("llmmanager.render._default_builders", return_value=FAKE_BUILDERS):
            with contextlib.redirect_stdout(out):
                code = args.func(args)
        return code, out.getvalue()

    def test_writes_into_out_and_prints_count_and_folder(self):
        out_dir = self.tmp / "generated"
        code, printed = self.run_command(["render", "--site", str(self.site_file), "--out", str(out_dir)])
        self.assertEqual(code, 0)
        written = sorted(p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*") if p.is_file())
        self.assertEqual(
            written,
            [
                "INSTALL.md",
                "hermes/config.yaml",
                "hermes/cron-examples.md",
                "opencode/agents/llmm-worker.md",
                "opencode/opencode.jsonc",
            ],
        )
        self.assertIn("5", printed)
        self.assertIn(str(out_dir), printed)
        self.assertTrue(printed.isascii())
        install = (out_dir / "INSTALL.md").read_text(encoding="utf-8")
        self.assertIn("opencode/opencode.jsonc", install)

    def test_out_defaults_to_out(self):
        from llmmanager.commands import render as command

        parser = argparse.ArgumentParser(prog="llmmanager")
        command.register(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["render"])
        self.assertEqual(args.out, "out")
        self.assertEqual(args.site, "site.json")

    def test_missing_site_file_is_a_clean_error(self):
        with self.assertRaises(LlmManagerError):
            self.run_command(["render", "--site", str(self.tmp / "absent.json"), "--out", str(self.tmp / "o")])
        self.assertFalse((self.tmp / "o").exists())


if __name__ == "__main__":
    unittest.main()
