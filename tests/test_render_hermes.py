"""Tests for llmmanager.render.hermes."""

from __future__ import annotations

import json
import re
import unittest
from typing import Any

from llmmanager import __version__
from llmmanager.contracts import (
    AGENT_HERMES,
    KIND_DOC,
    KIND_HERMES_SET,
    KIND_OWNED,
    Artifact,
    HermesSetting,
)
from llmmanager.errors import SiteError
from llmmanager.invocation import invocation_text
from llmmanager.render import hermes
from tests.support import make_site

LLMM = invocation_text(make_site())

TWO_PROVIDERS = {
    "models": {
        "fast": {
            "provider_id": "corp-fast",
            "base_url": "http://fast-host:9000/v1",
            "api_key_env": "FAST_LLM_API_KEY",
        }
    }
}

STRONG_ID = "nemotron-3.5-super-vl"
FAST_ID = "gemma-4-26b"
BASE_URL = "http://CHANGE-ME:8000/v1"

KEYS_ONE_PROVIDER = [
    "model.provider",
    "model.default",
    "model.base_url",
    "model.api_mode",
    "model.key_env",
    "model.context_length",
    "auxiliary.vision.model",
    "auxiliary.vision.base_url",
    "auxiliary.web_extract.model",
    "auxiliary.web_extract.base_url",
    "auxiliary.session_search.model",
    "auxiliary.session_search.base_url",
    "auxiliary.title_generation.model",
    "auxiliary.title_generation.base_url",
    "auxiliary.compression.model",
    "auxiliary.compression.base_url",
    "compression.enabled",
    "compression.threshold",
    "compression.protect_last_n",
    "delegation.model",
    "delegation.base_url",
    "delegation.max_iterations",
    "delegation.max_concurrent_children",
    "agent.max_turns",
    "agent.tool_use_enforcement",
    "skills.external_dirs",
]

PROVIDER_KEYS = [
    "providers.corp-fast.base_url",
    "providers.corp-fast.key_env",
    "providers.corp-fast.api_mode",
]

DELEGATION_KEYS = [
    "delegation.model",
    "delegation.base_url",
    "delegation.max_iterations",
    "delegation.max_concurrent_children",
]

# Leaf keys the design appendix (section 7, Hermes) and the research file allow per section.
ALLOWED_LEAVES = {
    "model": {"default", "provider", "base_url", "api_mode", "key_env", "context_length"},
    "providers": {"base_url", "key_env", "api_mode"},
    "auxiliary": {"model", "base_url"},
    "compression": {"enabled", "threshold", "protect_last_n"},
    "delegation": {"model", "base_url", "max_iterations", "max_concurrent_children"},
    "agent": {"max_turns", "tool_use_enforcement"},
    "skills": {"external_dirs"},
}
AUXILIARY_TASKS = {"vision", "web_extract", "session_search", "title_generation", "compression"}


def by_relpath(artifacts: list[Artifact]) -> dict[str, Artifact]:
    return {artifact.relpath: artifact for artifact in artifacts}


def config_artifact(site) -> Artifact:
    return by_relpath(hermes.build(site))["hermes/config.yaml"]


def settings_map(site) -> dict[str, HermesSetting]:
    settings = config_artifact(site).managed
    keys = [setting.key for setting in settings]
    assert len(keys) == len(set(keys)), "duplicate setting keys: %r" % (keys,)
    return {setting.key: setting for setting in settings}


def provider_site(provider_id: str):
    """A two-provider site whose fast model is on the provider named ``provider_id``."""
    return make_site({"models": {"fast": dict(TWO_PROVIDERS["models"]["fast"], provider_id=provider_id)}})


def parse_generated_yaml(text: str) -> dict[tuple[str, ...], Any]:
    """Read the generated YAML subset (nested maps, JSON scalars, block lists) into key paths.

    A mapping key is a plain word or a double-quoted string, as a YAML reader takes it.
    """
    values: dict[tuple[str, ...], Any] = {}
    opened: list[tuple[str, ...]] = []
    path: tuple[str, ...] = ()
    for line in text.splitlines():
        body = line.strip()
        if not body or body.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent % 2:
            raise AssertionError("odd indent: %r" % line)
        if body.startswith("- "):
            values.setdefault(path, []).append(json.loads(body[2:]))
            continue
        if body.startswith('"'):
            key, end = json.JSONDecoder().raw_decode(body)
            colon, rest = body[end : end + 1], body[end + 1 :]
        else:
            key, colon, rest = body.partition(":")
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_-]*$", key):
                raise AssertionError("key is not a plain YAML word and is not quoted: %r" % line)
            if key.lower() in ("true", "false", "null", "yes", "no", "on", "off", "y", "n"):
                raise AssertionError("YAML does not read this unquoted key as a string: %r" % line)
        if colon != ":":
            raise AssertionError("not a mapping line: %r" % line)
        if rest and not rest.startswith(" "):
            raise AssertionError("no space after the colon: %r" % line)
        path = path[: indent // 2] + (key,)
        if path in values or path in opened:
            raise AssertionError("key appears twice: %r" % (path,))
        if rest.strip():
            values[path] = json.loads(rest.strip())
        else:
            opened.append(path)
    return values


class ArtifactListTests(unittest.TestCase):
    def test_artifacts_kinds_and_destinations(self):
        artifacts = hermes.build(make_site())
        self.assertEqual(
            [(a.relpath, a.kind, a.dest) for a in artifacts],
            [
                ("hermes/config.yaml", KIND_HERMES_SET, "~/.hermes/config.yaml"),
                (
                    "hermes/skills/llmmanager-run/SKILL.md",
                    KIND_OWNED,
                    "~/.hermes/skills/llmmanager/llmmanager-run/SKILL.md",
                ),
                ("hermes/cron-examples.md", KIND_DOC, ""),
                ("hermes/SOUL-addendum.md", KIND_DOC, ""),
                ("hermes/NOTES.md", KIND_DOC, ""),
            ],
        )
        for artifact in artifacts:
            self.assertEqual(artifact.agent, AGENT_HERMES)

    def test_only_the_settings_artifact_has_managed(self):
        for artifact in hermes.build(make_site()):
            if artifact.kind == KIND_HERMES_SET:
                self.assertIsInstance(artifact.managed, list)
                for setting in artifact.managed:
                    self.assertIsInstance(setting, HermesSetting)
            else:
                self.assertIsNone(artifact.managed)

    def test_destinations_follow_the_hermes_dir_path(self):
        artifacts = by_relpath(hermes.build(make_site({"paths": {"hermes_dir": "/srv/hermes/"}})))
        self.assertEqual(artifacts["hermes/config.yaml"].dest, "/srv/hermes/config.yaml")
        self.assertEqual(
            artifacts["hermes/skills/llmmanager-run/SKILL.md"].dest,
            "/srv/hermes/skills/llmmanager/llmmanager-run/SKILL.md",
        )

    def test_every_content_uses_lf_and_ends_with_a_newline(self):
        for artifact in hermes.build(make_site()):
            self.assertNotIn("\r", artifact.content, artifact.relpath)
            self.assertTrue(artifact.content.endswith("\n"), artifact.relpath)
            self.assertFalse(artifact.content.endswith("\n\n"), artifact.relpath)

    def test_build_is_deterministic(self):
        self.assertEqual(hermes.build(make_site()), hermes.build(make_site()))


class SettingsTests(unittest.TestCase):
    def test_keys_and_order_for_one_provider(self):
        settings = config_artifact(make_site()).managed
        self.assertEqual([setting.key for setting in settings], KEYS_ONE_PROVIDER)

    def test_model_settings_come_from_the_strong_model(self):
        settings = settings_map(make_site())
        self.assertEqual(settings["model.provider"].value, "custom")
        self.assertEqual(settings["model.default"].value, STRONG_ID)
        self.assertEqual(settings["model.base_url"].value, BASE_URL)
        self.assertEqual(settings["model.key_env"].value, "CORP_LLM_API_KEY")
        self.assertEqual(settings["model.context_length"].value, 131072)

    def test_key_env_is_left_out_without_an_env_name(self):
        site = make_site({"models": {"strong": {"api_key_env": ""}, "fast": {"api_key_env": ""}}})
        settings = settings_map(site)
        self.assertNotIn("model.key_env", settings)
        self.assertEqual(settings["auxiliary.vision.base_url"].note, "")

    def test_auxiliary_models_follow_the_default_roles(self):
        settings = settings_map(make_site(TWO_PROVIDERS))
        expected = {
            "vision": (STRONG_ID, BASE_URL),
            "web_extract": (FAST_ID, "http://fast-host:9000/v1"),
            "session_search": (FAST_ID, "http://fast-host:9000/v1"),
            "title_generation": (FAST_ID, "http://fast-host:9000/v1"),
            "compression": (FAST_ID, "http://fast-host:9000/v1"),
        }
        for task, (model_id, base_url) in expected.items():
            self.assertEqual(settings["auxiliary.%s.model" % task].value, model_id, task)
            self.assertEqual(settings["auxiliary.%s.base_url" % task].value, base_url, task)

    def test_auxiliary_models_follow_changed_roles(self):
        site = make_site({"roles": {"vision": "fast", "explore": "strong", "title": "strong", "compaction": "strong"}})
        settings = settings_map(site)
        self.assertEqual(settings["auxiliary.vision.model"].value, FAST_ID)
        self.assertEqual(settings["auxiliary.web_extract.model"].value, STRONG_ID)
        self.assertEqual(settings["auxiliary.session_search.model"].value, STRONG_ID)
        self.assertEqual(settings["auxiliary.title_generation.model"].value, STRONG_ID)
        self.assertEqual(settings["auxiliary.compression.model"].value, STRONG_ID)

    def test_auxiliary_api_key_is_never_written_and_the_note_names_the_env_var(self):
        settings = settings_map(make_site(TWO_PROVIDERS))
        self.assertFalse([key for key in settings if key.endswith(".api_key")])
        self.assertIn("CORP_LLM_API_KEY", settings["auxiliary.vision.base_url"].note)
        self.assertIn("FAST_LLM_API_KEY", settings["auxiliary.web_extract.base_url"].note)
        self.assertTrue(settings["auxiliary.vision.base_url"].verified)

    def test_auxiliary_key_notes_are_one_text_per_env_var(self):
        settings = settings_map(make_site(TWO_PROVIDERS))
        notes = [setting.note for key, setting in settings.items() if key.startswith("auxiliary.") and setting.note]
        self.assertEqual(len(notes), 5)
        self.assertEqual(len(set(notes)), 2)
        for note in notes:
            self.assertIn("api_key", note)

    def test_compression_settings(self):
        settings = settings_map(make_site())
        self.assertIs(settings["compression.enabled"].value, True)
        self.assertEqual(settings["compression.threshold"].value, 0.75)
        self.assertEqual(settings["compression.threshold"].note, "")
        self.assertEqual(settings["compression.protect_last_n"].value, 20)

    def test_delegation_settings_come_from_the_site(self):
        site = make_site(
            {
                "roles": {"delegate": "fast"},
                "limits": {"hermes_delegation_max_iterations": 33, "concurrency": 5},
            }
        )
        settings = settings_map(site)
        self.assertEqual(settings["delegation.model"].value, FAST_ID)
        self.assertEqual(settings["delegation.base_url"].value, BASE_URL)
        self.assertEqual(settings["delegation.max_iterations"].value, 33)
        self.assertEqual(settings["delegation.max_concurrent_children"].value, 5)

    def test_delegation_defaults_to_the_strong_model(self):
        settings = settings_map(make_site(TWO_PROVIDERS))
        self.assertEqual(settings["delegation.model"].value, STRONG_ID)
        self.assertEqual(settings["delegation.base_url"].value, BASE_URL)
        self.assertEqual(settings["delegation.max_iterations"].value, 60)
        self.assertEqual(settings["delegation.max_concurrent_children"].value, 2)

    def test_agent_settings(self):
        settings = settings_map(make_site({"limits": {"hermes_max_turns": 77}}))
        self.assertEqual(settings["agent.max_turns"].value, 77)
        self.assertIs(settings["agent.tool_use_enforcement"].value, True)
        self.assertEqual(settings_map(make_site())["agent.max_turns"].value, 150)

    def test_skills_external_dirs_is_the_site_skills_dir(self):
        self.assertEqual(settings_map(make_site())["skills.external_dirs"].value, ["~/.agents/skills"])
        site = make_site({"paths": {"skills_dir": "/opt/skills"}})
        self.assertEqual(settings_map(site)["skills.external_dirs"].value, ["/opt/skills"])

    def test_unverified_keys_are_flagged_with_a_note(self):
        settings = settings_map(make_site())
        unverified = [key for key, setting in settings.items() if not setting.verified]
        self.assertEqual(unverified, DELEGATION_KEYS + ["skills.external_dirs"])
        for key in unverified:
            self.assertTrue(settings[key].note, key)
        self.assertIn("config.yaml", settings["skills.external_dirs"].note)

    def test_values_are_plain_json_types(self):
        for overrides in (None, TWO_PROVIDERS):
            for setting in config_artifact(make_site(overrides)).managed:
                self.assertIn(type(setting.value), (str, int, float, bool, list), setting.key)
                if isinstance(setting.value, list):
                    for item in setting.value:
                        self.assertIs(type(item), str, setting.key)
                self.assertEqual(json.loads(json.dumps(setting.value)), setting.value)
                self.assertIs(type(setting.verified), bool)
                self.assertIs(type(setting.note), str)

    def test_only_allowed_keys_are_emitted(self):
        for overrides in (None, TWO_PROVIDERS):
            for setting in config_artifact(make_site(overrides)).managed:
                parts = setting.key.split(".")
                self.assertIn(parts[0], ALLOWED_LEAVES, setting.key)
                self.assertIn(parts[-1], ALLOWED_LEAVES[parts[0]], setting.key)
                if parts[0] == "auxiliary":
                    self.assertEqual(len(parts), 3, setting.key)
                    self.assertIn(parts[1], AUXILIARY_TASKS, setting.key)
                elif parts[0] == "providers":
                    self.assertEqual(len(parts), 3, setting.key)
                else:
                    self.assertEqual(len(parts), 2, setting.key)


class ProvidersTests(unittest.TestCase):
    def test_one_provider_emits_no_providers_keys(self):
        artifact = config_artifact(make_site())
        self.assertFalse([s.key for s in artifact.managed if s.key.startswith("providers")])
        self.assertNotIn("providers:", artifact.content)

    def test_two_providers_emit_the_fast_provider(self):
        artifact = config_artifact(make_site(TWO_PROVIDERS))
        keys = [setting.key for setting in artifact.managed]
        self.assertEqual(keys, KEYS_ONE_PROVIDER[:6] + PROVIDER_KEYS + KEYS_ONE_PROVIDER[6:])
        settings = {setting.key: setting for setting in artifact.managed}
        self.assertEqual(settings["providers.corp-fast.base_url"].value, "http://fast-host:9000/v1")
        self.assertEqual(settings["providers.corp-fast.key_env"].value, "FAST_LLM_API_KEY")
        self.assertEqual(settings["providers.corp-fast.api_mode"].value, "chat_completions")
        for key in PROVIDER_KEYS:
            self.assertFalse(settings[key].verified, key)
            self.assertIn("hermes config check", settings[key].note, key)

    def test_two_providers_without_a_key_env_emit_no_provider_key_env(self):
        overrides = {"models": {"fast": dict(TWO_PROVIDERS["models"]["fast"], api_key_env="")}}
        settings = settings_map(make_site(overrides))
        self.assertIn("providers.corp-fast.base_url", settings)
        self.assertNotIn("providers.corp-fast.key_env", settings)


class ProviderIdCharacterTests(unittest.TestCase):
    """The site file allows letters, digits, '-' and '_' in provider_id; YAML reads some of those as non-strings."""

    LEAVES = ["base_url", "key_env", "api_mode"]
    VALUES = {
        "base_url": "http://fast-host:9000/v1",
        "key_env": "FAST_LLM_API_KEY",
        "api_mode": "chat_completions",
    }

    def provider_settings(self, provider_id: str) -> list[HermesSetting]:
        settings = config_artifact(provider_site(provider_id)).managed
        return [setting for setting in settings if setting.key.startswith("providers.")]

    def yaml_providers(self, provider_id: str) -> dict[tuple[str, ...], Any]:
        parsed = parse_generated_yaml(config_artifact(provider_site(provider_id)).content)
        return {path: value for path, value in parsed.items() if path[0] == "providers"}

    def test_a_provider_id_yaml_would_not_read_as_a_string_is_quoted(self):
        for provider_id in ("123", "1e3", "true", "No", "null", "-x"):
            content = config_artifact(provider_site(provider_id)).content
            self.assertIn('\n  "%s":\n' % provider_id, content, provider_id)
            self.assertEqual(
                self.yaml_providers(provider_id),
                {("providers", provider_id, leaf): self.VALUES[leaf] for leaf in self.LEAVES},
                provider_id,
            )

    def test_a_provider_id_ending_in_a_line_break_stays_a_one_line_key(self):
        # The site check uses `$`, which also matches before a trailing line break.
        try:
            site = provider_site("corp\n")
        except SiteError:
            self.skipTest("the site file rejects this provider id")
        self.assertIn('\n  "corp\\n":\n', config_artifact(site).content)
        self.assertEqual(
            self.yaml_providers("corp\n"),
            {("providers", "corp\n", leaf): self.VALUES[leaf] for leaf in self.LEAVES},
        )

    def test_a_quoted_key_is_one_line_and_reads_back_as_the_name(self):
        for name in ("corp\n", "a\rb", "a\tb", 'a"b', "a\\b", "123"):
            key = hermes._yaml_key(name)
            self.assertNotRegex(key, r"[\r\n\t]", repr(name))
            self.assertEqual(json.loads(key), name)

    def test_plain_provider_ids_are_written_unchanged(self):
        for provider_id in ("corp-fast", "vllm_2", "Fast"):
            settings = self.provider_settings(provider_id)
            self.assertEqual(
                [setting.key for setting in settings],
                ["providers.%s.%s" % (provider_id, leaf) for leaf in self.LEAVES],
            )
            self.assertIn("\n  %s:\n" % provider_id, config_artifact(provider_site(provider_id)).content)


class CompactionTests(unittest.TestCase):
    def test_auto_role_uses_fast_when_its_context_is_not_smaller(self):
        site = make_site()
        self.assertEqual(site.role_model("compaction"), "fast")
        self.assertEqual(settings_map(site)["auxiliary.compression.model"].value, FAST_ID)

    def test_auto_role_never_picks_a_model_smaller_than_strong(self):
        site = make_site({"models": {"fast": {"context": 65536}}})
        self.assertEqual(site.role_model("compaction"), "strong")
        settings = settings_map(site)
        self.assertEqual(settings["auxiliary.compression.model"].value, STRONG_ID)
        self.assertEqual(settings["auxiliary.compression.base_url"].value, BASE_URL)

    def test_a_forced_smaller_compaction_model_is_not_emitted(self):
        site = make_site({"models": {"fast": {"context": 65536}}, "roles": {"compaction": "fast"}})
        artifact = config_artifact(site)
        keys = [setting.key for setting in artifact.managed]
        self.assertNotIn("auxiliary.compression.model", keys)
        self.assertNotIn("auxiliary.compression.base_url", keys)
        self.assertIn("auxiliary.title_generation.model", keys)
        self.assertIn("compression.enabled", keys)
        self.assertIn("auxiliary.compression", artifact.note)
        self.assertIn("roles.compaction", artifact.note)

    def test_the_note_does_not_mention_a_skipped_compression_model_by_default(self):
        self.assertNotIn("auxiliary.compression", config_artifact(make_site()).note)


class YamlContentTests(unittest.TestCase):
    def test_first_line_is_a_comment_with_the_fingerprint(self):
        site = make_site()
        first = config_artifact(site).content.splitlines()[0]
        self.assertEqual(first, "# " + site.fingerprint_line())

    def test_yaml_holds_every_key_path_with_its_value(self):
        for overrides in (None, TWO_PROVIDERS):
            artifact = config_artifact(make_site(overrides))
            parsed = parse_generated_yaml(artifact.content)
            expected = {tuple(setting.key.split(".")): setting.value for setting in artifact.managed}
            self.assertEqual(parsed, expected)

    def test_yaml_is_nested_under_top_level_sections(self):
        content = config_artifact(make_site(TWO_PROVIDERS)).content
        top_level = [line[:-1] for line in content.splitlines() if re.match(r"^[a-z_]+:$", line)]
        self.assertEqual(top_level, ["model", "providers", "auxiliary", "compression", "delegation", "agent", "skills"])
        self.assertIn('\n  provider: "custom"\n', content)
        self.assertIn("\n  corp-fast:\n", content)
        self.assertIn('\n  vision:\n    model: "%s"\n' % STRONG_ID, content)
        self.assertIn("\n  enabled: true\n", content)
        self.assertIn("\n  threshold: 0.75\n", content)
        self.assertIn('\n  external_dirs:\n    - "~/.agents/skills"\n', content)

    def test_notes_are_comments_above_their_key(self):
        artifact = config_artifact(make_site(TWO_PROVIDERS))
        lines = artifact.content.splitlines()
        for setting in artifact.managed:
            if not setting.note:
                continue
            leaf = setting.key.split(".")[-1]
            indent = "  " * (setting.key.count("."))
            matches = [
                index
                for index, line in enumerate(lines)
                if line.startswith(indent + "# ")
                and setting.note in line
                and lines[index + 1].startswith(indent + leaf + ":")
            ]
            self.assertTrue(matches, setting.key)

    def test_unverified_keys_are_marked_in_the_yaml(self):
        artifact = config_artifact(make_site(TWO_PROVIDERS))
        lines = artifact.content.splitlines()
        for setting in artifact.managed:
            leaf = setting.key.split(".")[-1]
            indent = "  " * (setting.key.count("."))
            index = next(
                i
                for i, line in enumerate(lines)
                if line.startswith(indent + leaf + ":") and self._path_at(lines, i) == setting.key
            )
            marked = lines[index - 1].startswith(indent + "# UNVERIFIED")
            self.assertEqual(marked, not setting.verified, setting.key)

    @staticmethod
    def _path_at(lines: list[str], index: int) -> str:
        parts = [lines[index].strip().split(":")[0]]
        depth = (len(lines[index]) - len(lines[index].lstrip(" "))) // 2
        for line in reversed(lines[:index]):
            if depth == 0:
                break
            body = line.strip()
            if not body or body.startswith("#") or body.startswith("- "):
                continue
            line_depth = (len(line) - len(line.lstrip(" "))) // 2
            if line_depth == depth - 1:
                parts.insert(0, body.split(":")[0])
                depth -= 1
        return ".".join(parts)

    def test_header_says_how_to_check(self):
        self.assertIn("hermes config check", config_artifact(make_site()).content.split("\nmodel:")[0])


class NoteTests(unittest.TestCase):
    """Notes are printed in the Korean INSTALL.md and only name what must be checked or done on site."""

    SITES = (
        None,
        TWO_PROVIDERS,
        {"models": {"fast": {"context": 65536}}, "roles": {"compaction": "fast"}},
    )

    def test_every_note_is_korean(self):
        for overrides in self.SITES:
            for artifact in hermes.build(make_site(overrides)):
                notes = [(artifact.relpath, artifact.note)]
                if artifact.kind == KIND_HERMES_SET:
                    notes += [(setting.key, setting.note) for setting in artifact.managed]
                for where, note in notes:
                    if note:
                        self.assertRegex(note, "[가-힣]", where)
                        self.assertNotIn("\n", note, where)

    def test_config_note_does_not_repeat_what_the_setting_notes_say(self):
        for overrides in (None, TWO_PROVIDERS):
            self.assertEqual(config_artifact(make_site(overrides)).note, "")

    def test_files_with_nothing_to_check_have_no_note(self):
        artifacts = by_relpath(hermes.build(make_site()))
        self.assertEqual(artifacts["hermes/skills/llmmanager-run/SKILL.md"].note, "")
        self.assertEqual(artifacts["hermes/SOUL-addendum.md"].note, "")
        self.assertTrue(artifacts["hermes/cron-examples.md"].note)
        self.assertIn("hermes -z", artifacts["hermes/cron-examples.md"].note)


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.content = by_relpath(hermes.build(make_site()))["hermes/skills/llmmanager-run/SKILL.md"].content

    def test_frontmatter_fields(self):
        lines = self.content.splitlines()
        self.assertEqual(lines[0], "---")
        end = lines.index("---", 1)
        fields = {}
        for line in lines[1:end]:
            key, colon, value = line.partition(":")
            self.assertTrue(colon, line)
            fields[key] = value.strip()
        self.assertEqual(list(fields), ["name", "description", "version"])
        self.assertEqual(fields["name"], "llmmanager-run")
        self.assertTrue(fields["description"])
        self.assertEqual(fields["version"], __version__)

    def test_body_gives_the_two_exact_commands_in_order(self):
        run_at = self.content.index("`%s run`" % LLMM)
        report_at = self.content.index("`%s report`" % LLMM)
        self.assertLess(run_at, report_at)

    def steps(self):
        """Numbered step lines of the skill, as (number, text)."""
        found = []
        for line in self.content.splitlines():
            number, dot, text = line.partition(". ")
            if dot and number.isdigit():
                found.append((int(number), text))
        return found

    def step(self, phrase):
        matches = [(number, text) for number, text in self.steps() if phrase in text]
        self.assertEqual(len(matches), 1, phrase)
        return matches[0]

    def test_steps_are_numbered_in_order(self):
        numbers = [number for number, _ in self.steps()]
        self.assertEqual(numbers, list(range(1, len(numbers) + 1)))

    def test_no_report_when_the_run_command_started_no_run(self):
        # `run` creates no run for an empty queue or a failed preflight; `report` would then show an older run.
        run_at, _ = self.step("`%s run`" % LLMM)
        report_at, _ = self.step("`%s report`" % LLMM)
        empty_at, empty = self.step("`no ready tasks`")
        missing_at, missing = self.step("If there is no line that starts with `run:`")
        self.assertTrue(run_at < empty_at < report_at, self.steps())
        self.assertTrue(run_at < missing_at < report_at, self.steps())
        for text in (empty, missing):
            self.assertIn("stop", text)
            self.assertIn("Do not run the report command", text)
        self.assertIn("exact error text", missing)

    def test_the_report_must_be_about_this_run(self):
        report_at, _ = self.step("`%s report`" % LLMM)
        id_at, _ = self.step("is the run id of this run")
        check_at, check = self.step("older run")
        summary_at, _ = self.step("report summary in Korean")
        self.assertTrue(id_at < report_at < check_at < summary_at, self.steps())
        self.assertIn("step %d" % id_at, check)
        self.assertIn("stop", check)

    def test_summary_gives_all_four_counts_of_the_report(self):
        _, counts = self.step("counts")
        for word in ("passed", "failed", "skipped", "error"):
            self.assertIn(word, counts)

    def test_body_rules(self):
        body = self.content.split("---", 2)[2]
        self.assertIn("Korean", body)
        self.assertIn("Do not rewrite", body)
        self.assertIn("Do not retry", body)
        self.assertIn("error text", body)
        self.assertNotIn("{{", self.content)

    def test_body_is_short_english(self):
        self.assertTrue(all(ord(char) < 128 for char in self.content))
        self.assertLess(len(self.content.splitlines()), 60)


class DocTests(unittest.TestCase):
    def setUp(self):
        self.artifacts = by_relpath(hermes.build(make_site()))

    def test_cron_examples(self):
        content = self.artifacts["hermes/cron-examples.md"].content
        command = next(line for line in content.splitlines() if line.startswith("hermes cron create"))
        self.assertTrue(command.startswith('hermes cron create "0 22 * * 1-5" "'), command)
        self.assertIn("--skill llmmanager-run", command)
        self.assertRegex(command, r"--workdir /\S+")
        self.assertIn("--workdir <", content)
        self.assertIn('hermes -z "', content)
        self.assertIn("게이트웨이", content)
        self.assertIn("~/.hermes/skills/llmmanager/llmmanager-run/SKILL.md", content)
        self.assertNotIn("{{", content)

    def test_cron_workdir_is_the_folder_that_holds_the_queue(self):
        # `llmmanager run` finds the queue and runs folders from the folder it starts in.
        content = self.artifacts["hermes/cron-examples.md"].content
        command = next(line for line in content.splitlines() if line.startswith("hermes cron create"))
        found = re.search(r"--workdir (\S+)", command)
        self.assertIsNotNone(found, command)
        assert found is not None
        workdir = found.group(1)
        self.assertNotIn("project", workdir)
        self.assertIn("\ncd %s\n" % workdir, content)
        self.assertIn("--workdir <대기열 폴더", content)
        for text in ("`queue_dir`", "`runs_dir`", "명령을 시작한 폴더"):
            self.assertIn(text, content)

    def test_cron_examples_say_the_generated_call_does_not_depend_on_hermes_python(self):
        content = self.artifacts["hermes/cron-examples.md"].content
        (line,) = [line for line in content.splitlines() if "uv가 그 경로에 있어야 한다" in line]
        self.assertIn("Hermes", line)
        self.assertIn("INSTALL.md", line)
        self.assertIn(LLMM + " run", content)

    def test_cron_examples_say_task_files_name_their_own_work_folders(self):
        content = self.artifacts["hermes/cron-examples.md"].content
        (line,) = [line for line in content.splitlines() if "`workdir:`" in line]
        self.assertIn("작업 파일", line)
        self.assertIn("절대 경로", line)

    def test_cron_examples_follow_the_hermes_dir_path(self):
        site = make_site({"paths": {"hermes_dir": "/srv/hermes"}})
        content = by_relpath(hermes.build(site))["hermes/cron-examples.md"].content
        self.assertIn("/srv/hermes/skills/llmmanager/llmmanager-run/SKILL.md", content)

    def test_notes_doc_covers_what_is_tuned_by_hand(self):
        artifact = self.artifacts["hermes/NOTES.md"]
        content = artifact.content
        self.assertRegex(content, "[가-힣]")
        self.assertIn("타임아웃", content)
        self.assertIn("도구 묶음", content)
        self.assertIn("`hermes tools`", content)
        self.assertIn("`hermes config check`", content)
        self.assertIn("`~/.hermes/config.yaml`", content)
        self.assertIn("512K", content)
        self.assertNotIn("{{", content)
        self.assertRegex(artifact.note, "[가-힣]")

    def test_notes_doc_follows_the_hermes_dir_path(self):
        site = make_site({"paths": {"hermes_dir": "/srv/hermes"}})
        content = by_relpath(hermes.build(site))["hermes/NOTES.md"].content
        self.assertIn("`/srv/hermes/config.yaml`", content)

    def test_timeouts_and_toolsets_are_not_generated(self):
        for overrides in (None, TWO_PROVIDERS):
            artifact = config_artifact(make_site(overrides))
            for setting in artifact.managed:
                self.assertNotIn("timeout", setting.key)
                self.assertNotIn("toolset", setting.key)
            self.assertNotIn("timeout", artifact.content.lower())
            self.assertNotIn("toolset", artifact.content.lower())
            self.assertNotIn("toolset", artifact.note.lower())

    def test_soul_addendum_is_a_short_english_protocol(self):
        content = self.artifacts["hermes/SOUL-addendum.md"].content
        self.assertTrue(all(ord(char) < 128 for char in content))
        rules = [line for line in content.splitlines() if re.match(r"^\d+\. ", line)]
        self.assertGreaterEqual(len(rules), 8)
        self.assertLessEqual(len(rules), 10)
        self.assertIn("plan", content)
        self.assertIn("check", content)
        self.assertIn("llmmanager-run", content)


if __name__ == "__main__":
    unittest.main()
