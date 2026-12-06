import json
import os
import tempfile
import unittest
from pathlib import Path

from llmmanager.errors import SiteError
from llmmanager.invocation import invocation_text
from llmmanager.site import (
    ALIAS_FAST,
    ALIAS_STRONG,
    FINGERPRINT_MARKER,
    HOME_ENV,
    expand_path,
    load_site,
    site_from_dict,
)
from tests.support import example_site_dict, make_site


class SiteDefaultsTest(unittest.TestCase):
    def test_example_file_is_valid(self):
        site = make_site()
        self.assertEqual(site.model(ALIAS_STRONG).model_id, "nemotron-3.5-super-vl")
        self.assertEqual(site.model(ALIAS_FAST).thinking, "off")

    def test_minimal_file_gets_defaults(self):
        data = {
            "models": {
                "strong": {"base_url": "http://h/v1/", "model_id": "a", "context": 100000, "output": 8000},
                "fast": {"base_url": "http://h/v1", "model_id": "b", "context": 100000, "output": 8000},
            }
        }
        site = site_from_dict(data)
        self.assertEqual(site.model("strong").base_url, "http://h/v1")
        self.assertEqual(site.model("strong").provider_id, "corp")
        self.assertEqual(site.limit("max_attempts"), 3)
        self.assertEqual(site.roles["review"], "opposite")
        self.assertEqual(site.engines["opencode"]["prompt_mode"], "file-reference")
        self.assertEqual(site.paths["hermes_dir"], "~/.hermes")

    def test_partial_engine_override_keeps_other_defaults(self):
        site = make_site({"engines": {"opencode": {"output": "text"}}})
        self.assertEqual(site.engines["opencode"]["output"], "text")
        self.assertIn("{prompt}", site.engines["opencode"]["command"])


class SiteRolesTest(unittest.TestCase):
    def test_review_is_the_opposite_model(self):
        site = make_site()
        self.assertEqual(site.role_model("review", worked_by="strong"), "fast")
        self.assertEqual(site.role_model("review", worked_by="fast"), "strong")

    def test_review_needs_worked_by(self):
        with self.assertRaises(SiteError):
            make_site().role_model("review")

    def test_compaction_auto_uses_fast_only_when_context_is_large_enough(self):
        equal = make_site()
        self.assertEqual(equal.role_model("compaction"), "fast")
        smaller = make_site({"models": {"fast": {"context": 65536}}})
        self.assertEqual(smaller.role_model("compaction"), "strong")

    def test_attempt_order_is_padded_and_cut_to_max_attempts(self):
        self.assertEqual(make_site().attempt_order(), ["strong", "strong", "fast"])
        longer = make_site({"limits": {"max_attempts": 5}})
        self.assertEqual(longer.attempt_order(), ["strong", "strong", "fast", "fast", "fast"])
        shorter = make_site({"limits": {"max_attempts": 1}})
        self.assertEqual(shorter.attempt_order(), ["strong"])


class SiteRefsTest(unittest.TestCase):
    def test_opencode_ref_uses_alias_and_variant(self):
        site = make_site()
        self.assertEqual(site.opencode_model_ref("strong"), "corp/strong")
        self.assertEqual(site.opencode_model_ref("strong", "think"), "corp/strong#think")

    def test_omo_ref_defaults_to_server_model_id_and_can_be_overridden(self):
        self.assertEqual(make_site().omo_model_ref("fast"), "corp/gemma-4-26b")
        site = make_site({"omo": {"refs": {"fast": "mycorp/gemma"}}})
        self.assertEqual(site.omo_model_ref("fast"), "mycorp/gemma")

    def test_one_provider_when_endpoint_is_shared(self):
        providers = make_site().providers()
        self.assertEqual(len(providers), 1)
        self.assertEqual([m.alias for m in providers[0].models], ["strong", "fast"])

    def test_two_providers_when_ids_differ(self):
        site = make_site({"models": {"fast": {"provider_id": "corp2", "base_url": "http://other/v1"}}})
        self.assertEqual([p.id for p in site.providers()], ["corp", "corp2"])

    def test_api_key_comes_from_named_env_variable(self):
        spec = make_site().model("strong")
        self.assertEqual(spec.api_key({"CORP_LLM_API_KEY": "k"}), "k")
        self.assertEqual(spec.api_key({}), "")


class SiteValidationTest(unittest.TestCase):
    def assert_problem(self, data, fragment):
        with self.assertRaises(SiteError) as ctx:
            site_from_dict(data)
        self.assertTrue(
            any(fragment in p for p in ctx.exception.problems),
            "expected a problem containing %r, got %r" % (fragment, ctx.exception.problems),
        )

    def test_all_problems_are_reported_together(self):
        data = example_site_dict()
        data["models"]["strong"]["context"] = 0
        data["limits"]["max_attempts"] = 0
        with self.assertRaises(SiteError) as ctx:
            site_from_dict(data)
        self.assertGreaterEqual(len(ctx.exception.problems), 2)

    def test_missing_model(self):
        data = example_site_dict()
        del data["models"]["fast"]
        self.assert_problem(data, "models.fast")

    def test_output_must_be_smaller_than_context(self):
        data = example_site_dict()
        data["models"]["fast"]["output"] = data["models"]["fast"]["context"]
        self.assert_problem(data, "output must be smaller")

    def test_unknown_keys_are_rejected(self):
        data = example_site_dict()
        data["limits"]["typo"] = 1
        self.assert_problem(data, "limits.typo")

    def test_bad_role_value(self):
        data = example_site_dict()
        data["roles"]["plan"] = "opposite"
        self.assert_problem(data, "roles.plan")

    def test_shared_provider_id_with_different_endpoints(self):
        data = example_site_dict()
        data["models"]["fast"]["base_url"] = "http://other/v1"
        self.assert_problem(data, "different provider_id")

    def test_provider_id_with_a_dot_is_rejected(self):
        data = example_site_dict()
        data["models"]["strong"]["provider_id"] = "corp.main"
        self.assert_problem(data, "provider_id may only contain")

    def test_provider_id_that_ends_with_a_line_break_is_rejected(self):
        for bad in ("corp\n", "corp\r\n", "\ncorp", "corp "):
            data = example_site_dict()
            data["models"]["strong"]["provider_id"] = bad
            data["models"]["fast"]["provider_id"] = bad
            self.assert_problem(data, "models.strong.provider_id may only contain")
            self.assert_problem(data, "models.fast.provider_id may only contain")

    def test_engine_command_needs_prompt_placeholder(self):
        data = example_site_dict()
        data["engines"]["opencode"]["command"] = ["opencode", "run"]
        self.assert_problem(data, "{prompt}")

    def test_newer_version_is_rejected(self):
        data = example_site_dict()
        data["version"] = 99
        self.assert_problem(data, "newer")

    def test_not_an_object(self):
        with self.assertRaises(SiteError):
            site_from_dict([])


class SiteFileTest(unittest.TestCase):
    def test_load_site_reads_utf8_with_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "site.json"
            path.write_text(json.dumps(example_site_dict()), encoding="utf-8-sig")
            self.assertEqual(load_site(path).model("fast").family, "gemma")

    def test_missing_file_message_mentions_the_example(self):
        with self.assertRaises(SiteError) as ctx:
            load_site(Path("does-not-exist") / "site.json")
        self.assertIn("site.example.json", str(ctx.exception))

    def test_invalid_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "site.json"
            path.write_text("{ not json", encoding="utf-8")
            with self.assertRaises(SiteError):
                load_site(path)


class SiteIdentityTest(unittest.TestCase):
    def test_fingerprint_changes_with_content_and_ignores_key_order(self):
        data = example_site_dict()
        reordered = dict(reversed(list(data.items())))
        self.assertEqual(site_from_dict(data).fingerprint, site_from_dict(reordered).fingerprint)
        changed = make_site({"limits": {"max_attempts": 2}})
        self.assertNotEqual(site_from_dict(data).fingerprint, changed.fingerprint)

    def test_fingerprint_line(self):
        site = make_site()
        self.assertEqual(site.fingerprint_line(), "%s %s" % (FINGERPRINT_MARKER, site.fingerprint))
        self.assertEqual(len(site.fingerprint), 16)


class PathsTest(unittest.TestCase):
    def test_home_override(self):
        env = {HOME_ENV: os.path.join("X", "home")}
        self.assertEqual(expand_path("~/.hermes", env), Path("X") / "home" / ".hermes")
        self.assertEqual(make_site().path("omo_dir", env), Path("X") / "home" / ".omo")

    def test_non_home_paths_are_unchanged(self):
        self.assertEqual(expand_path("relative/dir", {}), Path("relative/dir"))


class TranslationSectionTest(unittest.TestCase):
    def test_absent_section_is_disabled_defaults(self):
        site = make_site()
        self.assertIs(site.translation_enabled(), False)
        self.assertEqual(site.translation["answer"]["hold_chars"], 200)
        self.assertEqual(site.translation["upstream"]["read_timeout_s"], 600)
        self.assertEqual(site.translation["hermes_cron"], "direct")

    def test_nested_merge_keeps_defaults(self):
        site = make_site({"translation": {"enabled": True, "answer": {"remedy": "rewrite"}}})
        self.assertEqual(site.translation["answer"]["hold_chars"], 200)
        self.assertEqual(site.translation["answer"]["remedy"], "rewrite")

    def test_proxy_base_url(self):
        self.assertEqual(make_site().proxy_base_url(), "http://127.0.0.1:8790/v1")
        site = make_site({"translation": {"listen_host": "::1"}})
        self.assertEqual(site.proxy_base_url(), "http://[::1]:8790/v1")

    def test_agent_endpoint(self):
        on = make_site({"translation": {"enabled": True}})
        strong = on.model("strong")
        fast = on.model("fast")
        proxy = "http://127.0.0.1:8790/v1"
        self.assertEqual(on.agent_endpoint("strong", "interactive"), ("llmm-ko", proxy, "nemotron-ko"))
        self.assertEqual(on.agent_endpoint("strong", "internal"), ("llmm-ko", proxy, "nemotron-en"))
        self.assertEqual(on.agent_endpoint("strong", "direct"), ("corp", strong.base_url, strong.model_id))
        self.assertEqual(on.agent_endpoint("fast", "interactive"), ("corp", fast.base_url, fast.model_id))
        off = make_site()
        self.assertEqual(off.agent_endpoint("strong", "interactive"), ("corp", strong.base_url, strong.model_id))

    def test_rejects_bad_values(self):
        cases = [
            ("listen_host", {"listen_host": "0.0.0.0"}),
            ("listen_port", {"listen_port": 0}),
            ("listen_port", {"listen_port": 70000}),
            ("min_hangul_share", {"input": {"min_hangul_share": 1.5}}),
            ("parallel", {"input": {"parallel": 0}}),
            ("remedy", {"answer": {"remedy": "x"}}),
            ("translator", {"translator": "weak"}),
            ("hermes_cron", {"hermes_cron": "cron"}),
            ("provider_id", {"provider_id": "corp"}),
            ("alias", {"alias": "nemotron-3.5-super-vl"}),
            ("alias", {"alias": "same", "internal_alias": "same"}),
            ("bogus", {"answer": {"bogus": 1}}),
            ("read_timeout_s", {"upstream": {"read_timeout_s": -1}}),
        ]
        for key, section in cases:
            with self.subTest(section=section):
                with self.assertRaises(SiteError) as ctx:
                    make_site({"translation": section})
                self.assertIn(key, str(ctx.exception))

    def test_zero_read_timeout_allowed(self):
        site = make_site({"translation": {"upstream": {"read_timeout_s": 0}}})
        self.assertEqual(site.translation["upstream"]["read_timeout_s"], 0)

    def test_invocation_and_uv_path_keys(self):
        site = make_site({"invocation": ["{uv}", "run", "--project", "{tool_dir}", "llmmanager"], "uv_path": "/x/uv"})
        self.assertEqual(site.invocation[-1], "llmmanager")
        self.assertEqual(site.uv_path, "/x/uv")
        win = make_site({"uv_path": "C:\\tools\\uv.exe"})
        self.assertEqual(win.uv_path, "C:/tools/uv.exe")
        self.assertTrue(invocation_text(win).startswith("C:/tools/uv.exe "))
        for bad in ("llmmanager", ["{uv}", "run"], ["{uv}", 3, "llmmanager"], []):
            with self.subTest(invocation=bad):
                with self.assertRaises(SiteError) as ctx:
                    make_site({"invocation": bad})
                self.assertIn("invocation", str(ctx.exception))
        with self.assertRaises(SiteError):
            make_site({"uv_path": 5})

    def test_example_site_loads(self):
        data = example_site_dict()
        self.assertIs(data["translation"]["enabled"], False)
        self.assertIs(site_from_dict(data).translation_enabled(), False)


if __name__ == "__main__":
    unittest.main()
