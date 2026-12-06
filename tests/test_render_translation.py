"""Tests for wiring the translation proxy into the rendered agent configs (design 5.6, 5.9)."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from llmmanager import brief, taskfile, verdict
from llmmanager.commands import install as install_cmd
from llmmanager.contracts import Artifact
from llmmanager.engine import build_command
from llmmanager.install.jsonmerge import merge_managed
from llmmanager.invocation import invocation_text
from llmmanager.render import korean_rule, render_all
from llmmanager.site import HOME_ENV, Site, site_from_dict
from tests.support import RENDER_BASELINE_DIR, example_site_dict, make_site, normalize_render, render_normalized

PROXY = "http://127.0.0.1:8790/v1"
LLMM = invocation_text(make_site())


def on(**changes: Any) -> Site:
    """The example site with the proxy switched on; ``changes`` are translation keys."""
    return make_site({"translation": dict({"enabled": True}, **changes)})


def no_section_site() -> Site:
    """The example site built from a dict that has no ``translation`` key at all."""
    data = example_site_dict()
    data.pop("translation", None)
    return site_from_dict(data)


def render(site: Site) -> dict[str, Artifact]:
    return {artifact.relpath: artifact for artifact in render_all(site)}


def text_of(site: Site, relpath: str) -> str:
    return render(site)[relpath].content


def settings_of(site: Site) -> dict[str, Any]:
    managed = render(site)["hermes/config.yaml"].managed
    return {setting.key: setting.value for setting in managed}


def config_of(site: Site) -> dict[str, Any]:
    return render(site)["opencode/opencode.jsonc"].managed


class DisabledTest(unittest.TestCase):
    def test_disabled_matches_baseline(self) -> None:
        cases = {
            "no section": no_section_site(),
            "enabled false": make_site({"translation": {"enabled": False}}),
            "enabled false with hermes_cron proxy": make_site(
                {"translation": {"enabled": False, "hermes_cron": "proxy"}}
            ),
        }
        baseline = {
            path.relative_to(RENDER_BASELINE_DIR).as_posix(): path.read_bytes()
            for path in RENDER_BASELINE_DIR.rglob("*")
            if path.is_file()
        }
        for name, site in cases.items():
            with self.subTest(name):
                got = {rel: text.encode("utf-8") for rel, text in render_normalized(site).items()}
                self.assertEqual(sorted(got), sorted(baseline))
                for rel in baseline:
                    self.assertEqual(got[rel], baseline[rel], rel)

    def test_baseline_has_no_machine_values(self) -> None:
        for path in RENDER_BASELINE_DIR.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"\r", path.read_bytes(), path.name)


class OpenCodeTest(unittest.TestCase):
    def test_proxy_provider_and_models(self) -> None:
        provider = config_of(on())["providers"]["llmm-ko"]
        self.assertEqual(provider["settings"]["baseURL"], PROXY)
        self.assertEqual(provider["settings"]["apiKey"], "{env:CORP_LLM_API_KEY}")
        self.assertEqual(provider["models"]["strong"]["modelID"], "nemotron-ko")
        self.assertEqual(provider["models"]["strong-internal"]["modelID"], "nemotron-en")
        self.assertIn("corp", config_of(on())["providers"])

    def test_interactive_refs_use_proxy_and_others_stay_direct(self) -> None:
        config = config_of(on())
        self.assertEqual(config["model"], "llmm-ko/strong")
        self.assertEqual(config["agents"]["build"]["model"], "llmm-ko/strong#think")
        self.assertEqual(config["agents"]["plan"]["model"], "llmm-ko/strong#think")
        self.assertEqual(config["agents"]["explore"]["model"], "corp/fast")
        self.assertEqual(config["agents"]["title"]["model"], "corp/fast")
        # compaction is "auto": the fast model here, so it stays direct.
        self.assertEqual(config["agents"]["compaction"]["model"], "corp/fast")

    def test_strong_compaction_uses_internal_alias_and_strong_explore_stays_direct(self) -> None:
        roles = {"compaction": "strong", "explore": "strong", "title": "strong"}
        config = config_of(make_site({"translation": {"enabled": True}, "roles": roles}))
        self.assertEqual(config["agents"]["compaction"]["model"], "llmm-ko/strong-internal")
        self.assertEqual(config["agents"]["explore"]["model"], "corp/strong")
        self.assertEqual(config["agents"]["title"]["model"], "corp/strong")

    def test_harness_agents_and_engine_stay_direct(self) -> None:
        site = on()
        files = render(site)
        for name in ("llmm-worker", "llmm-reviewer", "llmm-planner"):
            head = files["opencode/agents/%s.md" % name].content.split("---")[1]
            self.assertIn("model: corp/", head)
            self.assertNotIn("llmm-ko", head)
        self.assertEqual(site.opencode_model_ref("strong"), "corp/strong")
        argv = build_command(
            site,
            agent="llmm-worker",
            model_alias="strong",
            prompt_text="p",
            brief_path=Path("brief.md"),
        )
        self.assertIn("corp/strong", " ".join(argv))
        self.assertNotIn("llmm-ko", " ".join(argv))
        self.assertNotIn("8790", " ".join(argv))

    def test_disable_removes_managed_provider(self) -> None:
        enabled = config_of(on())
        disabled = config_of(make_site())
        merged, _ = merge_managed({"providers": {"mine": {"name": "mine"}}}, enabled, None)
        self.assertIn("llmm-ko", merged["providers"])
        merged, _ = merge_managed(merged, disabled, enabled)
        self.assertNotIn("llmm-ko", merged["providers"])
        self.assertIn("mine", merged["providers"])
        self.assertEqual(merged["model"], "corp/strong")

    def test_no_interactive_agent_file_is_rendered(self) -> None:
        for site in (make_site(), on(), on(rule_in_files=False)):
            self.assertFalse([rel for rel in render(site) if "llmm-chat" in rel])


class HermesTest(unittest.TestCase):
    def test_main_and_compression_go_through_proxy(self) -> None:
        values = settings_of(on())
        self.assertEqual(values["model.default"], "nemotron-ko")
        self.assertEqual(values["model.base_url"], PROXY)
        self.assertEqual(values["model.key_env"], "CORP_LLM_API_KEY")
        self.assertEqual(values["auxiliary.compression.model"], "nemotron-en")
        self.assertEqual(values["auxiliary.compression.base_url"], PROXY)

    def test_compression_present_even_with_small_compaction_model(self) -> None:
        base = {"models": {"fast": {"context": 65536}}, "roles": {"compaction": "fast"}}
        small = dict(base, translation={"enabled": True})
        self.assertIn("auxiliary.compression.model", settings_of(make_site(small)))
        off = base
        self.assertNotIn("auxiliary.compression.model", settings_of(make_site(off)))

    def test_other_auxiliary_and_delegation_stay_direct(self) -> None:
        values = settings_of(on())
        for key, value in values.items():
            if key.startswith(("auxiliary.", "delegation.")) and key.endswith("base_url"):
                if key != "auxiliary.compression.base_url":
                    self.assertEqual(value, "http://CHANGE-ME:8000/v1", key)
        self.assertEqual(values["delegation.model"], "nemotron-3.5-super-vl")


class HermesCronTest(unittest.TestCase):
    def test_direct_and_default_override_the_provider(self) -> None:
        for site in (on(), on(hermes_cron="direct")):
            cron = text_of(site, "hermes/cron-examples.md")
            self.assertIn("--provider corp --model nemotron-3.5-super-vl", cron)
            commands = [line for line in cron.splitlines() if line.startswith(("hermes cron create", "hermes -z"))]
            self.assertEqual(len(commands), 3)  # top example, the section's example, hermes -z
            for command in commands:
                self.assertTrue(command.endswith(" --provider corp --model nemotron-3.5-super-vl"), command)
            self.assertIn("http://CHANGE-ME:8000/v1", cron)
            self.assertIn("[현장 확인]", cron)
            self.assertNotIn("8790", cron)
            self.assertNotIn("nemotron-ko", cron)
            self.assertNotIn("proxy --health", text_of(site, "hermes/skills/llmmanager-run/SKILL.md"))

    def test_proxy_waits_for_health_first(self) -> None:
        site = on(hermes_cron="proxy")
        cron = text_of(site, "hermes/cron-examples.md")
        self.assertNotIn("--provider", cron)
        self.assertNotIn("--model", cron)
        self.assertTrue([line for line in cron.splitlines() if line.startswith("hermes -z")])
        self.assertIn("%s proxy --health" % LLMM, cron)
        skill = text_of(site, "hermes/skills/llmmanager-run/SKILL.md")
        steps = skill.split("## Steps\n\n")[1].split("\n## Rules")[0].strip().splitlines()
        self.assertTrue(steps[0].startswith("1. Run exactly this command: `%s proxy --health`" % LLMM))
        self.assertIn("is not running", steps[0])
        self.assertIn("and stop", steps[0])
        self.assertTrue(steps[1].startswith("2. Go to the folder"))
        self.assertIn("the run id from step 7", skill)
        self.assertIn("Run exactly this command: `%s report`" % LLMM, skill)

    def test_direct_provider_is_defined_whenever_enabled(self) -> None:
        for site in (on(), on(hermes_cron="proxy")):
            values = settings_of(site)
            self.assertEqual(values["providers.corp.base_url"], "http://CHANGE-ME:8000/v1")
            self.assertEqual(values["providers.corp.model"], "nemotron-3.5-super-vl")
            self.assertEqual(values["providers.corp.key_env"], "CORP_LLM_API_KEY")
        self.assertFalse([key for key in settings_of(make_site()) if key.startswith("providers.")])

    def test_config_is_the_same_for_both(self) -> None:
        direct, proxy = on(hermes_cron="direct"), on(hermes_cron="proxy")
        self.assertEqual(
            normalize_render(direct, text_of(direct, "hermes/config.yaml")),
            normalize_render(proxy, text_of(proxy, "hermes/config.yaml")),
        )


class OmoTest(unittest.TestCase):
    def test_omo_config_unchanged_and_setup_lists_the_proxy(self) -> None:
        self.assertEqual(
            render_normalized(on())["omo/omo.jsonc"],
            render_normalized(make_site())["omo/omo.jsonc"],
        )
        self.assertNotIn("llmm-ko", text_of(on(), "omo/omo.jsonc"))
        setup = text_of(on(), "omo/SETUP.md")
        for needle in ("llmm-ko", PROXY, "nemotron-ko", "nemotron-en", "/model", "%s proxy" % LLMM):
            self.assertIn(needle, setup)
        self.assertNotIn("{{", setup)
        # {{llmm}} inside the proxy section is filled whatever the order of fill's keywords.
        self.assertIn("`%s proxy`" % LLMM, setup)
        self.assertNotIn("llmm-ko", text_of(make_site(), "omo/SETUP.md"))


class KoreanRuleTest(unittest.TestCase):
    INSTRUCTION = make_site().translation["answer"]["instruction"]

    def assert_rule(self, text: str) -> None:
        self.assertIn(self.INSTRUCTION, text)
        for name in ("llmm-worker", "llmm-reviewer", "llmm-planner", "llmmanager run"):
            self.assertIn(name, text)
        self.assertIn("Keep these exactly in English", text)
        self.assertIn("`VERDICT: PASS`", text)

    def rule_files(self, site: Site) -> dict[str, str]:
        return {
            "hermes/SOUL-addendum.md": text_of(site, "hermes/SOUL-addendum.md"),
            "templates/AGENTS.md": text_of(site, "templates/AGENTS.md"),
        }

    def test_rule_in_interactive_files_only(self) -> None:
        site = on()
        for relpath, text in self.rule_files(site).items():
            with self.subTest(relpath):
                self.assert_rule(text)
        self.assertNotIn(self.INSTRUCTION, text_of(site, "opencode/llmm-protocol.md"))
        for name in ("llmm-worker", "llmm-reviewer", "llmm-planner"):
            self.assertNotIn(self.INSTRUCTION, text_of(site, "opencode/agents/%s.md" % name))

    def test_rule_off_leaves_no_trace(self) -> None:
        baseline = render_normalized(make_site())
        for site in (
            on(rule_in_files=False),
            make_site({"translation": {"enabled": True, "answer": {"enforce": False}}}),
        ):
            files = self.rule_files(site)
            for relpath in ("hermes/SOUL-addendum.md", "templates/AGENTS.md"):
                with self.subTest(relpath):
                    text = files[relpath]
                    self.assertNotIn("Korean", text.replace("in Korean", ""))
                    self.assertNotIn("{{", text)
                    self.assertEqual(normalize_render(site, text), baseline[relpath])

    def test_fill_drops_an_empty_placeholder_line(self) -> None:
        from llmmanager.assets import fill

        self.assertEqual(fill("a\n\n{{x}}\n\nb\n", x=""), "a\n\nb\n")
        self.assertEqual(fill("a\n\n{{x}}\n", x=""), "a\n")
        self.assertEqual(fill("a\n{{x}}\nb\n", x=""), "a\nb\n")
        self.assertEqual(fill("a\n\n{{x}}\n\nb\n", x="rule"), "a\n\nrule\n\nb\n")
        self.assertEqual(fill("a {{x}} b\n", x=""), "a  b\n")

    def test_harness_tokens_cover_parsers(self) -> None:
        tokens = korean_rule.harness_tokens()
        for token in (
            "VERDICT: PASS",
            "VERDICT: FAIL",
            "REASONS:",
            "ANSWER:",
            "WINNER:",
            "DONE",
            "BLOCKED:",
            "ASSUMPTION:",
            "PASS",
            "FAIL",
        ):
            self.assertIn(token, tokens)
        english = [name for name in taskfile._SECTIONS if name.isascii()]
        self.assertEqual(len(english), 5)
        for name in english:
            self.assertIn("## " + name.capitalize(), tokens)
        sentence = korean_rule.token_sentence()
        for token in tokens:
            self.assertIn("`%s`" % token, sentence)

    def test_tokens_follow_their_source_constants(self) -> None:
        with mock.patch.object(brief, "DONE_TOKEN", "FINISHED"):
            self.assertIn("FINISHED", korean_rule.harness_tokens())
            self.assertNotIn("DONE", korean_rule.harness_tokens())
        with mock.patch.object(verdict, "REASONS_TOKEN", "WHY:"):
            self.assertIn("WHY:", korean_rule.harness_tokens())
        with mock.patch.object(taskfile, "ENGLISH_SECTION_HEADINGS", ("Aim",)):
            self.assertIn("## Aim", korean_rule.harness_tokens())

    def test_parsers_accept_mixed_reviewer_output(self) -> None:
        # The reviewer format ends with the verdict line (REVIEW_FORMAT), so the Korean text goes before it.
        parsed = verdict.parse_verdict("검토 결과입니다.\nREASONS:\n- 문제 없음\nVERDICT: PASS")
        self.assertTrue(parsed.passed)
        self.assertEqual(parsed.reasons, ["문제 없음"])
        self.assertEqual(verdict.parse_marker("요약입니다.\nANSWER: 42", "ANSWER"), "42")


class InstallHintTest(unittest.TestCase):
    def run_install(self, site: Site) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            (home / ".config" / "opencode").mkdir(parents=True)
            out = io.StringIO()
            install_cmd.execute_install(
                site,
                only=["skills"],
                renderer=lambda s: [],
                run=mock.Mock(),
                env={HOME_ENV: str(home)},
                out=out,
            )
            return out.getvalue()

    def test_install_prints_proxy_hint(self) -> None:
        site = on()
        lines = self.run_install(site).rstrip("\n").splitlines()
        self.assertIn("%s proxy" % invocation_text(site), lines[-1])
        self.assertIn("띄우세요", lines[-1])

    def test_no_hint_when_disabled(self) -> None:
        self.assertNotIn("proxy", self.run_install(make_site()))


if __name__ == "__main__":
    unittest.main()
