"""Tests for the OpenCode config generator (llmmanager.render.opencode)."""

from __future__ import annotations

import json
import unittest
from typing import Any, Dict, List, Tuple

from llmmanager.brief import REVIEW_FORMAT
from llmmanager.contracts import AGENT_OPENCODE, KIND_JSON_MERGE, KIND_OWNED
from llmmanager.errors import SiteError
from llmmanager.render.opencode import build
from tests.support import make_site

DENIED_SHELL = ["git push *", "git reset --hard *", "git clean *", "rm -rf /*", "sudo *"]

AGENT_FILES = ["llmm-worker", "llmm-reviewer", "llmm-planner"]
COMMAND_FILES = ["llmm-spec", "llmm-split", "llmm-verify", "llmm-review"]

EXPECTED_RELPATHS = (
    ["opencode/opencode.jsonc", "opencode/llmm-protocol.md"]
    + ["opencode/agents/%s.md" % name for name in AGENT_FILES]
    + ["opencode/commands/%s.md" % name for name in COMMAND_FILES]
)

TWO_PROVIDERS = {
    "models": {
        "fast": {"provider_id": "edge", "base_url": "http://edge:9000/v1", "api_key_env": ""},
    }
}


def by_relpath(site) -> Dict[str, Any]:
    return {artifact.relpath: artifact for artifact in build(site)}


def config_of(site) -> Dict[str, Any]:
    return by_relpath(site)["opencode/opencode.jsonc"].managed


def models_of(site) -> Dict[str, Any]:
    """Model entries of every provider, keyed by alias."""
    found: Dict[str, Any] = {}
    for provider in config_of(site)["providers"].values():
        found.update(provider["models"])
    return found


def _value(text: str) -> Any:
    if text.startswith('"'):
        return json.loads(text)
    return int(text) if text.isdigit() else text


def parse_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    """Line-based reader for the simple YAML these files use: scalars and one list of flat maps."""
    lines = text.split("\n")
    if lines[0] != "---":
        raise AssertionError("file does not start with frontmatter: %r" % lines[0])
    end = lines.index("---", 1)
    data: Dict[str, Any] = {}
    items: List[Dict[str, Any]] = []
    for line in lines[1:end]:
        if line.startswith("#"):
            continue
        if line.startswith("  - "):
            key, value = line[4:].split(": ", 1)
            items.append({key: _value(value)})
        elif line.startswith("    "):
            key, value = line[4:].split(": ", 1)
            items[-1][key] = _value(value)
        elif line.endswith(":"):
            items = []
            data[line[:-1]] = items
        else:
            key, value = line.split(": ", 1)
            data[key] = _value(value)
    return data, "\n".join(lines[end + 1 :])


class ArtifactListTests(unittest.TestCase):
    def setUp(self):
        self.site = make_site()
        self.artifacts = build(self.site)

    def test_relpaths_kinds_and_agent(self):
        self.assertEqual([a.relpath for a in self.artifacts], EXPECTED_RELPATHS)
        for artifact in self.artifacts:
            self.assertEqual(artifact.agent, AGENT_OPENCODE)
            expected = KIND_JSON_MERGE if artifact.relpath.endswith(".jsonc") else KIND_OWNED
            self.assertEqual(artifact.kind, expected, artifact.relpath)
            if artifact.kind == KIND_OWNED:
                self.assertIsNone(artifact.managed)

    def test_destinations(self):
        dests = {a.relpath: a.dest for a in self.artifacts}
        self.assertEqual(dests["opencode/opencode.jsonc"], "~/.config/opencode/opencode.jsonc")
        self.assertEqual(dests["opencode/llmm-protocol.md"], "~/.config/opencode/llmm-protocol.md")
        for name in AGENT_FILES:
            self.assertEqual(dests["opencode/agents/%s.md" % name], "~/.config/opencode/agents/%s.md" % name)
        for name in COMMAND_FILES:
            self.assertEqual(dests["opencode/commands/%s.md" % name], "~/.config/opencode/commands/%s.md" % name)

    def test_destinations_follow_site_paths(self):
        site = make_site({"paths": {"opencode_dir": "~/oc/", "opencode_config": "~/oc/custom.jsonc"}})
        artifacts = by_relpath(site)
        self.assertEqual(artifacts["opencode/opencode.jsonc"].dest, "~/oc/custom.jsonc")
        self.assertEqual(artifacts["opencode/agents/llmm-worker.md"].dest, "~/oc/agents/llmm-worker.md")
        self.assertEqual(artifacts["opencode/commands/llmm-spec.md"].dest, "~/oc/commands/llmm-spec.md")
        self.assertEqual(artifacts["opencode/opencode.jsonc"].managed["instructions"], ["~/oc/llmm-protocol.md"])

    def test_fingerprint_in_every_artifact(self):
        line = self.site.fingerprint_line()
        for artifact in self.artifacts:
            self.assertIn(line, artifact.content, artifact.relpath)

    def test_notes_are_korean_and_only_on_files_to_verify_on_site(self):
        noted = {a.relpath: a.note for a in self.artifacts if a.note}
        self.assertEqual(set(noted), {"opencode/opencode.jsonc", "opencode/commands/llmm-verify.md"})
        for relpath, note in noted.items():
            self.assertTrue(any("가" <= char <= "힣" for char in note), relpath)

    def test_content_is_clean_text(self):
        for artifact in self.artifacts:
            self.assertNotIn("\r", artifact.content, artifact.relpath)
            self.assertTrue(artifact.content.endswith("\n"), artifact.relpath)
            self.assertNotIn("{{", artifact.content, artifact.relpath)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.site = make_site()
        self.artifact = by_relpath(self.site)["opencode/opencode.jsonc"]
        self.config = self.artifact.managed

    def test_managed_equals_json_part_of_content(self):
        lines = self.artifact.content.split("\n")
        header = [line for line in lines if line.startswith("//")]
        rest = lines[len(header) :]
        self.assertTrue(header[0].startswith("// llmmanager"))
        self.assertIn("// " + self.site.fingerprint_line(), header)
        self.assertEqual(lines[: len(header)], header)
        self.assertEqual(json.loads("\n".join(rest)), self.config)
        self.assertEqual(json.loads(json.dumps(self.config)), self.config)
        self.assertIn('\n  "model"', self.artifact.content)

    def test_exact_top_level_keys(self):
        self.assertEqual(
            set(self.config),
            {"$schema", "model", "providers", "agents", "instructions", "skills", "compaction", "permissions"},
        )
        self.assertEqual(self.config["$schema"], "https://opencode.ai/config.json")
        self.assertEqual(self.config["model"], "corp/strong")
        self.assertEqual(self.config["instructions"], ["~/.config/opencode/llmm-protocol.md"])
        self.assertEqual(self.config["skills"], ["~/.agents/skills"])
        self.assertEqual(self.config["compaction"], {"auto": True, "buffer": "20%"})

    def test_skills_follow_site_path(self):
        site = make_site({"paths": {"skills_dir": "~/team/llmm-skills"}})
        artifact = by_relpath(site)["opencode/opencode.jsonc"]
        self.assertEqual(artifact.managed["skills"], ["~/team/llmm-skills"])
        self.assertIn('"skills": [\n    "~/team/llmm-skills"\n  ]', artifact.content)

    def test_nested_keys_are_verified_ones(self):
        for provider in self.config["providers"].values():
            self.assertEqual(set(provider), {"name", "package", "settings", "models"})
            self.assertLessEqual(set(provider["settings"]), {"baseURL", "apiKey"})
            for model in provider["models"].values():
                self.assertLessEqual(
                    set(model), {"modelID", "name", "capabilities", "limit", "body", "variants"}
                )
                self.assertEqual(set(model["capabilities"]), {"tools", "input", "output"})
                self.assertEqual(set(model["limit"]), {"context", "output"})
                for variant in model.get("variants", []):
                    self.assertEqual(set(variant), {"id", "body"})
        for agent in self.config["agents"].values():
            self.assertEqual(set(agent), {"model"})
        for rule in self.config["permissions"]:
            self.assertEqual(set(rule), {"action", "resource", "effect"})

    def test_one_provider_holds_both_models(self):
        providers = self.config["providers"]
        self.assertEqual(list(providers), ["corp"])
        corp = providers["corp"]
        self.assertEqual(corp["name"], "corp")
        self.assertEqual(corp["package"], "@opencode/ai/providers/openai-compatible")
        self.assertEqual(
            corp["settings"], {"baseURL": "http://CHANGE-ME:8000/v1", "apiKey": "{env:CORP_LLM_API_KEY}"}
        )
        self.assertEqual(list(corp["models"]), ["strong", "fast"])

    def test_two_providers(self):
        site = make_site(TWO_PROVIDERS)
        config = config_of(site)
        self.assertEqual(list(config["providers"]), ["corp", "edge"])
        self.assertEqual(list(config["providers"]["corp"]["models"]), ["strong"])
        self.assertEqual(list(config["providers"]["edge"]["models"]), ["fast"])
        self.assertEqual(config["providers"]["edge"]["settings"], {"baseURL": "http://edge:9000/v1"})
        self.assertEqual(config["agents"]["explore"], {"model": "edge/fast"})

    def test_api_key_omitted_without_env_name(self):
        site = make_site({"models": {"strong": {"api_key_env": ""}, "fast": {"api_key_env": ""}}})
        settings = config_of(site)["providers"]["corp"]["settings"]
        self.assertEqual(settings, {"baseURL": "http://CHANGE-ME:8000/v1"})

    def test_model_entry_values(self):
        strong = models_of(self.site)["strong"]
        self.assertEqual(strong["modelID"], "nemotron-3.5-super-vl")
        self.assertEqual(strong["name"], "Nemotron 3.5 Super VL")
        self.assertEqual(strong["limit"], {"context": 131072, "output": 16384})
        self.assertEqual(strong["capabilities"]["tools"], True)
        self.assertEqual(strong["capabilities"]["output"], ["text"])
        self.assertEqual(strong["body"], {"temperature": 1.0, "top_p": 0.95})

    def test_image_capability_follows_image_input(self):
        site = make_site({"models": {"fast": {"image_input": False}}})
        models = models_of(site)
        self.assertEqual(models["strong"]["capabilities"]["input"], ["text", "image"])
        self.assertEqual(models["fast"]["capabilities"]["input"], ["text"])

    def test_off_model_body_disables_thinking(self):
        fast = models_of(self.site)["fast"]
        self.assertEqual(
            fast["body"],
            {"temperature": 1.0, "top_p": 0.95, "top_k": 64, "chat_template_kwargs": {"enable_thinking": False}},
        )
        self.assertNotIn("variants", fast)

    def test_none_model_sends_nothing_about_thinking(self):
        site = make_site({"models": {"fast": {"thinking": "none"}}})
        fast = models_of(site)["fast"]
        self.assertEqual(fast["body"], {"temperature": 1.0, "top_p": 0.95, "top_k": 64})
        self.assertNotIn("variants", fast)

    def test_variants_for_toggle_nemotron(self):
        variants = models_of(self.site)["strong"]["variants"]
        kwargs = {v["id"]: v["body"]["chat_template_kwargs"] for v in variants}
        self.assertEqual(
            kwargs,
            {
                "think": {"enable_thinking": True},
                "fast": {"enable_thinking": False},
                "medium": {"enable_thinking": True, "medium_effort": True},
            },
        )
        for variant in variants:
            self.assertEqual(variant["body"]["temperature"], 1.0)
            self.assertEqual(variant["body"]["top_p"], 0.95)

    def test_medium_variant_only_for_nemotron(self):
        site = make_site({"models": {"fast": {"thinking": "toggle"}}})
        variants = models_of(site)["fast"]["variants"]
        self.assertEqual([v["id"] for v in variants], ["think", "fast"])

    def test_no_variants_when_strong_does_not_toggle(self):
        site = make_site({"models": {"strong": {"thinking": "none"}}})
        self.assertNotIn("variants", models_of(site)["strong"])
        self.assertEqual(config_of(site)["agents"]["build"], {"model": "corp/strong"})

    def test_builtin_agents_follow_roles(self):
        agents = self.config["agents"]
        self.assertEqual(set(agents), {"build", "plan", "explore", "title", "compaction"})
        self.assertEqual(agents["build"], {"model": "corp/strong#think"})
        self.assertEqual(agents["plan"], {"model": "corp/strong#think"})
        self.assertEqual(agents["explore"], {"model": "corp/fast"})
        self.assertEqual(agents["title"], {"model": "corp/fast"})
        for agent in agents.values():
            self.assertNotIn("system", agent)

    def test_builtin_agents_follow_changed_roles(self):
        site = make_site({"roles": {"plan": "fast", "explore": "strong", "title": "strong"}})
        agents = config_of(site)["agents"]
        self.assertEqual(agents["build"], {"model": "corp/strong#think"})
        self.assertEqual(agents["plan"], {"model": "corp/fast"})
        self.assertEqual(agents["explore"], {"model": "corp/strong"})
        self.assertEqual(agents["title"], {"model": "corp/strong"})

    def test_top_level_model_and_build_follow_execute_role(self):
        config = config_of(make_site({"roles": {"execute": "fast"}}))
        self.assertEqual(config["model"], "corp/fast")
        self.assertEqual(config["agents"]["build"], {"model": "corp/fast"})
        # Only the execute role moved: plan stays on the default model.
        self.assertEqual(config["agents"]["plan"], {"model": "corp/strong#think"})

    def test_top_level_model_has_no_variant_but_build_thinks(self):
        site = make_site({"roles": {"execute": "fast"}, "models": {"fast": {"thinking": "toggle"}}})
        config = config_of(site)
        self.assertEqual(config["model"], "corp/fast")
        self.assertEqual(config["agents"]["build"], {"model": "corp/fast#think"})

    def test_top_level_model_uses_the_execute_models_provider(self):
        config = config_of(make_site(dict(TWO_PROVIDERS, roles={"execute": "fast"})))
        self.assertEqual(config["model"], "edge/fast")
        self.assertEqual(config["agents"]["build"], {"model": "edge/fast"})

    def test_explore_and_title_follow_their_own_roles(self):
        agents = config_of(make_site({"roles": {"explore": "strong", "title": "fast"}}))["agents"]
        self.assertEqual(agents["explore"], {"model": "corp/strong"})
        self.assertEqual(agents["title"], {"model": "corp/fast"})

        swapped = config_of(make_site({"roles": {"explore": "fast", "title": "strong"}}))["agents"]
        self.assertEqual(swapped["explore"], {"model": "corp/fast"})
        self.assertEqual(swapped["title"], {"model": "corp/strong"})

    def test_compaction_follows_role_model(self):
        self.assertEqual(self.site.role_model("compaction"), "fast")
        self.assertEqual(self.config["agents"]["compaction"], {"model": "corp/fast"})

        smaller = make_site({"models": {"fast": {"context": 65536}}})
        self.assertEqual(smaller.role_model("compaction"), "strong")
        self.assertEqual(config_of(smaller)["agents"]["compaction"], {"model": "corp/strong"})

        pinned = make_site({"roles": {"compaction": "strong"}})
        self.assertEqual(config_of(pinned)["agents"]["compaction"], {"model": "corp/strong"})

    def test_global_permissions(self):
        rules = self.config["permissions"]
        self.assertEqual(rules[0], {"action": "external_directory", "resource": "*", "effect": "ask"})
        self.assertEqual(
            rules[1:], [{"action": "shell", "resource": pattern, "effect": "deny"} for pattern in DENIED_SHELL]
        )

    def test_note_names_only_what_to_verify_on_site(self):
        self.assertIn("instructions", self.artifact.note)
        self.assertIn("~", self.artifact.note)
        # How variant bodies are built is a design choice, not something to check on site.
        self.assertNotIn("variants", self.artifact.note)
        self.assertNotIn("skills", self.artifact.note)


class ProtocolTests(unittest.TestCase):
    def test_protocol(self):
        site = make_site()
        content = by_relpath(site)["opencode/llmm-protocol.md"].content
        self.assertEqual(content.split("\n")[0], "<!-- %s -->" % site.fingerprint_line())
        for expected in ("3 to 5", "one step at a time", "check", "two", "llmm-reviewer", "/llmm-verify"):
            self.assertIn(expected, content)


class AgentFileTests(unittest.TestCase):
    def setUp(self):
        self.site = make_site()
        artifacts = by_relpath(self.site)
        self.parsed = {
            name: parse_frontmatter(artifacts["opencode/agents/%s.md" % name].content) for name in AGENT_FILES
        }

    def test_frontmatter_shape(self):
        allowed = {"description", "mode", "model", "steps", "permissions"}
        for name, (meta, body) in self.parsed.items():
            self.assertLessEqual(set(meta), allowed, name)
            self.assertTrue(meta["description"], name)
            self.assertIn(meta["mode"], ("primary", "subagent", "all"), name)
            self.assertTrue(meta["permissions"], name)
            for rule in meta["permissions"]:
                self.assertEqual(list(rule), ["action", "resource", "effect"], name)
                self.assertIn(rule["effect"], ("allow", "ask", "deny"), name)
            self.assertTrue(body.strip(), name)

    def test_frontmatter_text_is_the_verified_form(self):
        content = by_relpath(self.site)["opencode/agents/llmm-reviewer.md"].content
        expected = "\n".join(
            [
                "---",
                "# " + self.site.fingerprint_line(),
                "description: Read-only reviewer that judges work against its criteria",
                "mode: all",
                "model: corp/fast",
                "permissions:",
                "  - action: edit",
                '    resource: "*"',
                "    effect: deny",
                "---",
                "",
            ]
        )
        self.assertTrue(content.startswith(expected), content[:400])

    def test_worker(self):
        meta, body = self.parsed["llmm-worker"]
        self.assertEqual(meta["mode"], "primary")
        self.assertEqual(meta["model"], "corp/strong#think")
        self.assertEqual(meta["steps"], 60)
        self.assertEqual(
            meta["permissions"],
            [{"action": "shell", "resource": pattern, "effect": "deny"} for pattern in DENIED_SHELL],
        )
        self.assertIn("DONE", body)
        self.assertIn("BLOCKED:", body)

    def test_worker_steps_and_model_follow_site(self):
        site = make_site({"limits": {"agent_steps": 25}, "roles": {"execute": "fast"}})
        meta, body = parse_frontmatter(by_relpath(site)["opencode/agents/llmm-worker.md"].content)
        self.assertEqual(meta["steps"], 25)
        self.assertEqual(meta["model"], "corp/fast")
        self.assertIn("25", body)

    def test_reviewer_denies_edit_and_allows_shell(self):
        meta, body = self.parsed["llmm-reviewer"]
        self.assertEqual(meta["mode"], "all")
        self.assertEqual(meta["model"], "corp/fast")
        self.assertNotIn("steps", meta)
        self.assertEqual(meta["permissions"], [{"action": "edit", "resource": "*", "effect": "deny"}])
        self.assertIn(REVIEW_FORMAT, body)

    def test_reviewer_model_is_the_fast_alias_on_its_provider(self):
        meta, _ = parse_frontmatter(by_relpath(make_site(TWO_PROVIDERS))["opencode/agents/llmm-reviewer.md"].content)
        self.assertEqual(meta["model"], "edge/fast")

    def test_planner_edit_rules_end_with_the_allow_rule(self):
        meta, body = self.parsed["llmm-planner"]
        self.assertEqual(meta["mode"], "primary")
        self.assertEqual(meta["model"], "corp/strong#think")
        self.assertNotIn("steps", meta)
        self.assertEqual(
            meta["permissions"],
            [
                {"action": "shell", "resource": "*", "effect": "deny"},
                {"action": "edit", "resource": "*", "effect": "deny"},
                {"action": "edit", "resource": "*queue/draft/*", "effect": "allow"},
            ],
        )
        self.assertIn("queue/draft", body)
        for heading in ("## Goal", "## Deliverables", "## Checks", "## Criteria"):
            self.assertIn(heading, body)

    def test_planner_follows_plan_role_and_queue_dir(self):
        site = make_site({"roles": {"plan": "fast"}, "queue_dir": ".\\work\\q\\"})
        meta, body = parse_frontmatter(by_relpath(site)["opencode/agents/llmm-planner.md"].content)
        self.assertEqual(meta["model"], "corp/fast")
        self.assertEqual(meta["permissions"][-1], {"action": "edit", "resource": "*work/q/draft/*", "effect": "allow"})
        self.assertIn("work/q/draft", body)

    def test_model_line_is_plain_for_every_allowed_provider_id_character(self):
        site = make_site({"models": {"strong": {"provider_id": "My-corp_2"}, "fast": {"provider_id": "My-corp_2"}}})
        artifacts = by_relpath(site)
        self.assertIn("\nmodel: My-corp_2/strong#think\n", artifacts["opencode/agents/llmm-worker.md"].content)
        self.assertIn("\nmodel: My-corp_2/fast\n", artifacts["opencode/agents/llmm-reviewer.md"].content)


class ProviderIdGuardTests(unittest.TestCase):
    """The id is written unquoted, so nothing is generated for an id outside the allowed characters."""

    def test_site_file_id_ending_in_a_line_break_is_refused(self):
        # Whichever of the site file check and build() refuses it, no artifact comes out.
        overrides = {"models": {"strong": {"provider_id": "corp\n"}, "fast": {"provider_id": "corp\n"}}}
        with self.assertRaises(SiteError) as caught:
            build(make_site(overrides))
        self.assertIn("provider_id", str(caught.exception))

    def test_build_refuses_ids_outside_the_allowed_characters(self):
        for bad in ("corp\n", "\ncorp", "corp\r", "corp: a", "corp a", "corp.a", "a/b", "a#b", "회사", ""):
            site = make_site()
            for spec in site.models.values():
                spec.provider_id = bad
            with self.assertRaises(SiteError, msg=repr(bad)) as caught:
                build(site)
            self.assertEqual(
                caught.exception.problems,
                [
                    "models.strong.provider_id may only contain letters, digits, '-' and '_'",
                    "models.fast.provider_id may only contain letters, digits, '-' and '_'",
                ],
                repr(bad),
            )

    def test_build_names_only_the_model_with_the_bad_id(self):
        site = make_site(TWO_PROVIDERS)
        site.models["fast"].provider_id = "edge\n"
        with self.assertRaises(SiteError) as caught:
            build(site)
        self.assertEqual(
            caught.exception.problems, ["models.fast.provider_id may only contain letters, digits, '-' and '_'"]
        )

    def test_allowed_ids_still_give_one_plain_model_reference(self):
        for overrides in (None, TWO_PROVIDERS, {"models": {"strong": {"provider_id": "A-b_9"}}}):
            for artifact in build(make_site(overrides)):
                if not artifact.relpath.startswith("opencode/agents/"):
                    continue
                meta, _ = parse_frontmatter(artifact.content)
                self.assertRegex(meta["model"], r"\A[A-Za-z0-9_-]+/(strong|fast)(#think)?\Z", artifact.relpath)


class CommandFileTests(unittest.TestCase):
    def setUp(self):
        self.site = make_site()
        artifacts = by_relpath(self.site)
        self.parsed = {
            name: parse_frontmatter(artifacts["opencode/commands/%s.md" % name].content) for name in COMMAND_FILES
        }

    def test_frontmatter_shape(self):
        for name, (meta, body) in self.parsed.items():
            self.assertLessEqual(set(meta), {"description", "agent", "subagent"}, name)
            self.assertTrue(meta["description"], name)
            self.assertIn("$ARGUMENTS", body, name)

    def test_spec(self):
        meta, body = self.parsed["llmm-spec"]
        self.assertEqual(set(meta), {"description"})
        for expected in ("Goal", "Non-goals", "Deliverables", "Check commands", "Acceptance criteria", "confirm"):
            self.assertIn(expected, body)

    def test_split(self):
        meta, body = self.parsed["llmm-split"]
        self.assertEqual(meta["agent"], "llmm-planner")
        self.assertNotIn("subagent", meta)
        self.assertIn("queue/draft", body)
        for heading in ("## Goal", "## Context", "## Deliverables", "## Checks", "## Criteria"):
            self.assertIn(heading, body)

    def test_split_follows_queue_dir(self):
        site = make_site({"queue_dir": "work/q"})
        content = by_relpath(site)["opencode/commands/llmm-split.md"].content
        self.assertIn("work/q/draft", content)

    def test_verify(self):
        meta, body = self.parsed["llmm-verify"]
        self.assertEqual(set(meta), {"description"})
        self.assertIn("!`python -m llmmanager verify $ARGUMENTS`", body)
        self.assertIn("fail", body.lower())
        self.assertIn("fix", body.lower())

    def test_review(self):
        meta, body = self.parsed["llmm-review"]
        self.assertEqual(meta["agent"], "llmm-reviewer")
        self.assertEqual(meta["subagent"], "true")
        self.assertIn(REVIEW_FORMAT, body)


if __name__ == "__main__":
    unittest.main()
