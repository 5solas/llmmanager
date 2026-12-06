"""Tests for the OmO Native generator (plan W1-18)."""

from __future__ import annotations

import json
import unittest
from typing import Any

from llmmanager.contracts import AGENT_OMO, KIND_DOC, KIND_JSON_MERGE, Artifact
from llmmanager.invocation import invocation_text
from llmmanager.render import omo
from tests.support import make_site

LLMM = invocation_text(make_site())

STRONG_REF = "corp/nemotron-3.5-super-vl"
FAST_REF = "corp/gemma-4-26b"

AGENTS = ("explore", "librarian", "plan-consultant", "plan-reviewer")
CATEGORIES = (
    "quick",
    "unspecified-low",
    "unspecified-high",
    "deep-low",
    "deep-high",
    "ultrabrain",
    "architect",
    "artistry",
    "visual-engineering",
    "writing",
)
HIGH_REASONING = {
    ("agents", "plan-consultant"),
    ("agents", "plan-reviewer"),
    ("categories", "deep-high"),
    ("categories", "ultrabrain"),
    ("categories", "architect"),
}


def by_relpath(artifacts: list[Artifact]) -> dict[str, Artifact]:
    return {artifact.relpath: artifact for artifact in artifacts}


def config(overrides: Any = None) -> Artifact:
    return by_relpath(omo.build(make_site(overrides)))["omo/omo.jsonc"]


def setup_doc(overrides: Any = None) -> Artifact:
    return by_relpath(omo.build(make_site(overrides)))["omo/SETUP.md"]


def json_part(content: str) -> Any:
    """Parse what follows the leading ``//`` comment lines."""
    lines = content.split("\n")
    while lines and lines[0].startswith("//"):
        lines.pop(0)
    return json.loads("\n".join(lines))


def entries(managed: dict[str, Any]) -> dict[Any, dict[str, Any]]:
    """Every agent and category entry, keyed by (section, name)."""
    result = {}
    for section in ("agents", "categories"):
        for name, entry in managed[section].items():
            result[(section, name)] = entry
    return result


class ArtifactListTest(unittest.TestCase):
    def test_two_artifacts_with_kinds_and_dests(self):
        artifacts = omo.build(make_site())
        self.assertEqual([a.relpath for a in artifacts], ["omo/omo.jsonc", "omo/SETUP.md"])
        self.assertTrue(all(a.agent == AGENT_OMO for a in artifacts))
        cfg, doc = artifacts
        self.assertEqual(cfg.kind, KIND_JSON_MERGE)
        self.assertEqual(cfg.dest, "~/.omo/omo.jsonc")
        self.assertEqual(doc.kind, KIND_DOC)
        self.assertEqual(doc.dest, "")
        self.assertIsNone(doc.managed)

    def test_dest_follows_omo_dir(self):
        self.assertEqual(config({"paths": {"omo_dir": "/srv/omo/"}}).dest, "/srv/omo/omo.jsonc")

    def test_dest_strips_a_trailing_backslash_from_omo_dir(self):
        for omo_dir in ("C:\\Users\\x\\.omo\\", "C:\\Users\\x\\.omo", "C:\\Users\\x\\.omo\\/"):
            self.assertEqual(
                config({"paths": {"omo_dir": omo_dir}}).dest,
                "C:\\Users\\x\\.omo/omo.jsonc",
                omo_dir,
            )

    def test_generated_text_uses_lf_and_ends_with_newline(self):
        for artifact in omo.build(make_site()):
            self.assertNotIn("\r", artifact.content, artifact.relpath)
            self.assertTrue(artifact.content.endswith("\n"), artifact.relpath)


class ManagedConfigTest(unittest.TestCase):
    def test_exact_top_level_key_set(self):
        self.assertEqual(
            set(config().managed),
            {"$schema", "model_profile", "agents", "categories", "task"},
        )

    def test_schema_url_is_the_documented_one(self):
        self.assertEqual(
            config().managed["$schema"],
            "https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/assets/omo.schema.json",
        )

    def test_every_builtin_agent_and_category_is_overridden(self):
        managed = config().managed
        self.assertEqual(set(managed["agents"]), set(AGENTS))
        self.assertEqual(len(managed["agents"]), 4)
        self.assertEqual(set(managed["categories"]), set(CATEGORIES))
        self.assertEqual(len(managed["categories"]), 10)
        for key, entry in entries(managed).items():
            self.assertTrue(entry["models"], key)

    def test_only_verified_entry_keys_are_emitted(self):
        managed = config().managed
        for key, entry in entries(managed).items():
            self.assertLessEqual(set(entry), {"models", "reasoning"}, key)
        self.assertEqual(set(managed["task"]), {"default_concurrency"})

    def test_refs_follow_the_site(self):
        site = make_site()
        self.assertEqual(site.omo_model_ref("strong"), STRONG_REF)
        self.assertEqual(site.omo_model_ref("fast"), FAST_REF)
        managed = config().managed
        self.assertEqual(managed["model_profile"], STRONG_REF)
        for name in ("explore", "librarian"):
            self.assertEqual(managed["agents"][name]["models"], [FAST_REF, STRONG_REF], name)
        for name in ("plan-consultant", "plan-reviewer"):
            self.assertEqual(managed["agents"][name]["models"], [STRONG_REF], name)
        self.assertEqual(managed["categories"]["quick"]["models"], [FAST_REF, STRONG_REF])
        for name in CATEGORIES[1:]:
            self.assertEqual(managed["categories"][name]["models"], [STRONG_REF, FAST_REF], name)

    def test_refs_follow_omo_refs_overrides(self):
        managed = config({"omo": {"refs": {"strong": "vllm/big", "fast": "vllm/small"}}}).managed
        self.assertEqual(managed["model_profile"], "vllm/big")
        self.assertEqual(managed["agents"]["explore"]["models"], ["vllm/small", "vllm/big"])
        self.assertEqual(managed["agents"]["plan-reviewer"]["models"], ["vllm/big"])
        self.assertEqual(managed["categories"]["quick"]["models"], ["vllm/small", "vllm/big"])
        self.assertEqual(managed["categories"]["writing"]["models"], ["vllm/big", "vllm/small"])
        self.assertNotIn(STRONG_REF, json.dumps(managed))
        self.assertNotIn(FAST_REF, json.dumps(managed))

    def test_one_overridden_ref_leaves_the_other_default(self):
        managed = config({"omo": {"refs": {"fast": "vllm/small"}}}).managed
        self.assertEqual(managed["categories"]["deep-low"]["models"], [STRONG_REF, "vllm/small"])

    def test_refs_use_each_models_own_provider(self):
        managed = config({"models": {"fast": {"provider_id": "edge", "base_url": "http://edge:9000/v1"}}}).managed
        self.assertEqual(managed["agents"]["librarian"]["models"], ["edge/gemma-4-26b", STRONG_REF])

    def test_high_reasoning_for_a_toggle_strong_model(self):
        for key, entry in entries(config().managed).items():
            if key in HIGH_REASONING:
                self.assertEqual(entry.get("reasoning"), "high", key)
            else:
                self.assertNotIn("reasoning", entry, key)

    def test_reasoning_omitted_for_a_non_toggle_strong_model(self):
        for thinking in ("off", "none"):
            artifact = config({"models": {"strong": {"thinking": thinking}}})
            for key, entry in entries(artifact.managed).items():
                self.assertNotIn("reasoning", entry, (thinking, key))
            self.assertNotIn('"reasoning"', artifact.content)

    def test_reasoning_ignores_the_fast_models_thinking(self):
        managed = config({"models": {"fast": {"thinking": "toggle"}}}).managed
        self.assertEqual(
            {key for key, entry in entries(managed).items() if "reasoning" in entry},
            HIGH_REASONING,
        )

    def test_concurrency_comes_from_the_site(self):
        self.assertEqual(config().managed["task"], {"default_concurrency": 2})
        managed = config({"limits": {"concurrency": 5}}).managed
        self.assertEqual(managed["task"], {"default_concurrency": 5})


class ConfigContentTest(unittest.TestCase):
    def test_managed_equals_the_json_part_of_content(self):
        for overrides in (None, {"models": {"strong": {"thinking": "off"}}}):
            artifact = config(overrides)
            self.assertEqual(json_part(artifact.content), artifact.managed)
            self.assertEqual(json.loads(json.dumps(artifact.managed)), artifact.managed)

    def test_header_comment_holds_the_fingerprint_line(self):
        site = make_site()
        content = by_relpath(omo.build(site))["omo/omo.jsonc"].content
        header = []
        for line in content.split("\n"):
            if not line.startswith("//"):
                break
            header.append(line)
        self.assertTrue(header[0].startswith("// llmmanager"))
        self.assertIn("// " + site.fingerprint_line(), header)

    def test_header_names_the_command_that_updates_installed_files(self):
        header = [line for line in config().content.split("\n") if line.startswith("//")]
        commands = [line for line in header if LLMM in line]
        self.assertEqual(len(commands), 1, header)
        self.assertIn("`%s install`" % LLMM, commands[0])
        self.assertNotIn("llmmanager render", "\n".join(header))

    def test_model_profile_note_says_to_confirm_the_placement_with_omo_doctor(self):
        for overrides in (None, {"models": {"strong": {"thinking": "off"}}}):
            note = config(overrides).note
            start = note.index("`model_profile`")
            end = note.index("`reasoning`") if "`reasoning`" in note else len(note)
            part = note[start:end]
            self.assertIn("최상위", part)
            self.assertIn("`omo doctor --models`", part)

    def test_note_is_korean(self):
        self.assertTrue(any("가" <= ch <= "힣" for ch in config().note))

    def test_note_lists_what_must_be_verified_on_site(self):
        note = config().note
        self.assertIn("model_profile", note)
        self.assertIn("omo doctor --models", note)
        self.assertIn("reasoning", note)

    def test_note_says_to_delete_a_model_key_left_next_to_the_chain(self):
        # Only `models` is managed, and the merge keeps every key it does not manage: a `model` the
        # user set earlier on one of these entries stays, and the docs do not say which of the two is used.
        for overrides in (None, {"models": {"strong": {"thinking": "off"}}}):
            note = config(overrides).note
            leftover = [part for part in note.split("니다. ") if "`model` 키" in part]
            self.assertEqual(len(leftover), 1, note)
            self.assertIn("에이전트·카테고리 항목", leftover[0])
            self.assertIn("지웁", leftover[0])
            self.assertIn("`model`과 `models`가 함께 있을 때", note)

    def test_note_does_not_mention_reasoning_when_it_is_not_emitted(self):
        self.assertNotIn("reasoning", config({"models": {"strong": {"thinking": "off"}}}).note)


class SetupDocTest(unittest.TestCase):
    def test_contains_both_refs_and_the_check_command(self):
        content = setup_doc().content
        self.assertIn(STRONG_REF, content)
        self.assertIn(FAST_REF, content)
        self.assertIn("omo doctor --models", content)

    def test_refs_follow_omo_refs_overrides(self):
        content = setup_doc({"omo": {"refs": {"strong": "vllm/big", "fast": "vllm/small"}}}).content
        self.assertIn("vllm/big", content)
        self.assertIn("vllm/small", content)
        self.assertNotIn(STRONG_REF, content)
        self.assertNotIn(FAST_REF, content)

    def test_explains_registration_and_the_default_model(self):
        content = setup_doc().content
        for text in (
            "omo setup",
            "models.json",
            "/login",
            "omo.refs",
            "/model",
            "settings.json",
            "defaultProvider",
            "defaultModel",
        ):
            self.assertIn(text, content, text)

    def test_lists_the_values_needed_to_register_each_model(self):
        site = make_site(
            {"models": {"fast": {"provider_id": "edge", "base_url": "http://edge:9000/v1", "api_key_env": ""}}}
        )
        content = by_relpath(omo.build(site))["omo/SETUP.md"].content
        for alias in ("strong", "fast"):
            spec = site.model(alias)
            for value in (spec.provider_id, spec.base_url, spec.model_id, str(spec.context), str(spec.output)):
                self.assertIn(value, content, (alias, value))
        self.assertIn("CORP_LLM_API_KEY", content)

    def test_is_korean_with_the_fingerprint_and_no_leftover_placeholders(self):
        site = make_site()
        content = by_relpath(omo.build(site))["omo/SETUP.md"].content
        self.assertIn(site.fingerprint_line(), content)
        self.assertTrue(any("가" <= ch <= "힣" for ch in content))
        self.assertNotIn("{{", content)

    def test_paths_follow_omo_dir(self):
        content = setup_doc({"paths": {"omo_dir": "/srv/omo"}}).content
        self.assertIn("/srv/omo/agent/models.json", content)
        self.assertNotIn("~/.omo", content)

    def test_paths_strip_a_trailing_backslash_from_omo_dir(self):
        content = setup_doc({"paths": {"omo_dir": "C:\\Users\\x\\.omo\\"}}).content
        self.assertIn("C:\\Users\\x\\.omo/agent/models.json", content)
        self.assertIn("C:\\Users\\x\\.omo/agent/settings.json", content)
        self.assertNotIn("\\/", content)

    def test_says_llmmanager_does_not_write_models_json_and_why(self):
        lines = [line for line in setup_doc().content.split("\n") if "llmmanager는" in line]
        self.assertTrue(
            any(
                "~/.omo/agent/models.json" in line
                and "만들지 않습니다" in line
                and "키 이름이 공식 문서에 없기 때문" in line
                for line in lines
            ),
            lines,
        )

    def test_says_to_remove_an_old_model_key_that_install_keeps_next_to_the_chain(self):
        paragraphs = [part for part in setup_doc().content.split("\n\n") if "`model` 키" in part]
        self.assertEqual(len(paragraphs), 1, paragraphs)
        note = paragraphs[0]
        for text in (
            "에이전트",
            "카테고리",
            "`install`",
            "`models` 체인",
            "문서에 없습니다",
            "지우고",
            "`omo doctor --models`",
        ):
            self.assertIn(text, note, text)

    def test_states_the_generic_prompt_caveat_for_unsupported_models(self):
        lines = [line for line in setup_doc().content.split("\n") if "일반 프롬프트" in line]
        self.assertTrue(
            any("지원 목록 밖의 모델" in line and "지원하지 않는다" in line for line in lines),
            lines,
        )


if __name__ == "__main__":
    unittest.main()
