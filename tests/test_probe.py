"""Tests for httpapi, probe, and the `probe` CLI command."""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from llmmanager import httpapi, probe
from llmmanager.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, main
from llmmanager.errors import LlmManagerError
from tests.fakes.fake_openai_server import FakeOpenAIServer
from tests.fakes.fake_proxy import FakeProxy
from tests.support import example_site_dict, make_site


def _checks_by_name(checks):
    return {check.name: check for check in checks}


def _site_for_server(base_url: str, *, strong_overrides=None, fast_overrides=None):
    strong = {"base_url": base_url, "api_key_env": ""}
    fast = {"base_url": base_url, "api_key_env": ""}
    if strong_overrides:
        strong.update(strong_overrides)
    if fast_overrides:
        fast.update(fast_overrides)
    return make_site({"models": {"strong": strong, "fast": fast}})


class HttpApiTest(unittest.TestCase):
    def test_get_and_post_json_success(self):
        with FakeOpenAIServer() as server:
            models_resp = httpapi.get_json(server.base_url + "/models", timeout=5)
            self.assertIn("data", models_resp)
            chat_resp = httpapi.post_json(
                server.base_url + "/chat/completions",
                {"model": "nemotron-3.5-super-vl", "messages": [{"role": "user", "content": "hi"}]},
                timeout=5,
            )
            self.assertEqual(chat_resp["choices"][0]["message"]["content"], "OK")
            # No Authorization header when api_key is empty.
            self.assertNotIn("authorization", server.headers_seen[0])

    def test_authorization_header_only_when_key_present(self):
        with FakeOpenAIServer(require_key="secret-token") as server:
            with self.assertRaises(httpapi.HttpError) as ctx:
                httpapi.get_json(server.base_url + "/models", api_key="", timeout=5)
            self.assertIsInstance(ctx.exception, LlmManagerError)
            self.assertEqual(ctx.exception.status, 401)

            data = httpapi.get_json(server.base_url + "/models", api_key="secret-token", timeout=5)
            self.assertIn("data", data)
            self.assertEqual(server.headers_seen[-1].get("authorization"), "Bearer secret-token")

    def test_http_error_status(self):
        with FakeOpenAIServer(fail_status=503) as server:
            with self.assertRaises(httpapi.HttpError) as ctx:
                httpapi.get_json(server.base_url + "/models", timeout=5)
            self.assertEqual(ctx.exception.status, 503)

    def test_non_json_body_raises_http_error(self):
        with FakeOpenAIServer(non_json_body="<html>bad gateway</html>") as server:
            with self.assertRaises(httpapi.HttpError) as ctx:
                httpapi.get_json(server.base_url + "/models", timeout=5)
            self.assertEqual(ctx.exception.status, 200)

    def test_timeout_raises_http_error(self):
        with FakeOpenAIServer(delay_s=0.4) as server:
            with self.assertRaises(httpapi.HttpError) as ctx:
                httpapi.get_json(server.base_url + "/models", timeout=0.05)
            self.assertIsNone(ctx.exception.status)

    def test_connection_failure_raises_http_error(self):
        server = FakeOpenAIServer()
        server.start()
        dead_url = server.base_url
        server.close()
        with self.assertRaises(httpapi.HttpError) as ctx:
            httpapi.get_json(dead_url + "/models", timeout=2)
        self.assertIsNone(ctx.exception.status)

    def test_list_models_and_chat_merges_extra_top_level(self):
        with FakeOpenAIServer() as server:
            site = _site_for_server(server.base_url)
            spec = site.model("strong")
            models = httpapi.list_models(spec, timeout=5)
            self.assertEqual([m["id"] for m in models], ["nemotron-3.5-super-vl", "gemma-4-26b"])

            response = httpapi.chat(
                spec,
                [{"role": "user", "content": "hello"}],
                extra={"chat_template_kwargs": {"enable_thinking": True}, "top_k": 64},
                max_tokens=32,
                timeout=5,
            )
            self.assertEqual(response["choices"][0]["message"]["content"], "OK")
            sent = server.requests[-1]
            self.assertEqual(sent["model"], spec.model_id)
            self.assertEqual(sent["max_tokens"], 32)
            self.assertEqual(sent["top_k"], 64)
            self.assertEqual(sent["chat_template_kwargs"], {"enable_thinking": True})

    def test_malformed_urls_raise_http_error(self):
        bad_urls = (
            "llm.corp.example/v1/models",
            "//host/v1/models",
            "http://[::1/v1/models",
            "http://a..b:8000/v1/models",
            "http://서버:8000/v1/models",
            "http://host/모델/v1/models",
        )
        for bad_url in bad_urls:
            with self.subTest(url=bad_url):
                with self.assertRaises(httpapi.HttpError) as ctx:
                    httpapi.get_json(bad_url, timeout=2)
                self.assertIsNone(ctx.exception.status)
                self.assertNotIn("\n", str(ctx.exception))
                str(ctx.exception).encode("ascii")

    def test_malformed_api_key_raises_http_error_without_leaking_key(self):
        with FakeOpenAIServer() as server:
            for bad_key in ("sk-secret\r", "sk-secret\n", "비밀키-secret"):
                with self.subTest(api_key=bad_key):
                    with self.assertRaises(httpapi.HttpError) as ctx:
                        httpapi.get_json(server.base_url + "/models", api_key=bad_key, timeout=2)
                    self.assertIsNone(ctx.exception.status)
                    self.assertNotIn("sk-secret", str(ctx.exception))
                    self.assertNotIn("\n", str(ctx.exception))
                    str(ctx.exception).encode("ascii")

    def test_loopback_bypasses_proxy_environment(self):
        with FakeOpenAIServer() as server:
            proxy_env = {
                "http_proxy": "http://127.0.0.1:1",
                "HTTP_PROXY": "http://127.0.0.1:1",
                "https_proxy": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1",
            }
            with mock.patch.dict(os.environ, proxy_env, clear=False):
                os.environ.pop("no_proxy", None)
                os.environ.pop("NO_PROXY", None)
                with mock.patch.object(urllib.request, "_opener", None):
                    with mock.patch.object(urllib.request, "proxy_bypass", return_value=False):
                        data = httpapi.get_json(server.base_url + "/models", timeout=5)
                        self.assertIn("data", data)
                        site = _site_for_server(server.base_url)
                        checks = probe.probe_model(site.model("strong"), timeout=5)
                        self.assertTrue(all(check.status == "ok" for check in checks), checks)

    def test_localized_os_error_uses_plain_english_reason(self):
        korean_refused = ConnectionRefusedError(10061, "대상 컴퓨터에서 연결을 거부했으므로 연결하지 못했습니다")
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError(korean_refused)):
            with self.assertRaises(httpapi.HttpError) as ctx:
                httpapi.get_json("http://llm.corp.example:8000/v1/models", timeout=2)
        message = str(ctx.exception)
        message.encode("ascii")
        self.assertIn("connection refused", message.lower())
        self.assertNotIn("?", message)

        korean_unreach = OSError(errno.EHOSTUNREACH, "호스트에 도달할 수 없습니다")
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError(korean_unreach)):
            with self.assertRaises(httpapi.HttpError) as ctx:
                httpapi.get_json("http://llm.corp.example:8000/v1/models", timeout=2)
        message = str(ctx.exception)
        message.encode("ascii")
        self.assertIn("no route to host", message.lower())
        self.assertNotIn("?", message)


class ProbeTest(unittest.TestCase):
    def test_all_ok_both_models(self):
        with FakeOpenAIServer(tool_mode="structured", thinking="toggle", image_ok=True) as server:
            site = _site_for_server(server.base_url)
            results = probe.probe_site(site, timeout=5)
            self.assertEqual(list(results.keys()), ["strong", "fast"])
            self.assertFalse(probe.has_failures(results))
            for alias, checks in results.items():
                self.assertEqual(
                    [c.name for c in checks], ["models", "chat", "tools", "thinking", "image", "reasoning_replay"]
                )
                for check in checks:
                    self.assertEqual(check.status, "ok", (alias, check))

            # Verify thinking toggle sent both True and False and image sent a data: URL.
            thinking_values = [
                req["chat_template_kwargs"]["enable_thinking"]
                for req in server.requests
                if isinstance(req.get("chat_template_kwargs"), dict)
                and "enable_thinking" in req["chat_template_kwargs"]
            ]
            self.assertIn(True, thinking_values)
            self.assertIn(False, thinking_values)
            image_urls = [
                part["image_url"]["url"]
                for req in server.requests
                for msg in req.get("messages", [])
                if isinstance(msg.get("content"), list)
                for part in msg["content"]
                if isinstance(part, dict) and part.get("type") == "image_url"
            ]
            self.assertTrue(image_urls)
            self.assertTrue(all(url.startswith("data:image/png;base64,") for url in image_urls))

    def test_wrong_model_id_fails_with_suggestion_and_continues(self):
        with FakeOpenAIServer(
            models=[{"id": "actual-model-a", "max_model_len": 131072}, {"id": "actual-model-b", "max_model_len": 65536}]
        ) as server:
            site = _site_for_server(server.base_url)
            checks = probe.probe_model(site.model("strong"), timeout=5)
            self.assertEqual(
                [c.name for c in checks], ["models", "chat", "tools", "thinking", "image", "reasoning_replay"]
            )
            by_name = _checks_by_name(checks)
            self.assertEqual(by_name["models"].status, "fail")
            self.assertIn("actual-model-a", by_name["models"].detail + by_name["models"].suggestion)
            self.assertIn("actual-model-b", by_name["models"].detail + by_name["models"].suggestion)
            self.assertTrue(by_name["models"].suggestion)
            # Subsequent checks still ran and succeeded.
            self.assertEqual(by_name["chat"].status, "ok")
            self.assertEqual(by_name["tools"].status, "ok")

    def test_context_larger_than_server_warns_with_server_value(self):
        with FakeOpenAIServer(models=[{"id": "nemotron-3.5-super-vl", "max_model_len": 65536}]) as server:
            site = _site_for_server(server.base_url, strong_overrides={"context": 131072})
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["models"].status, "warn")
            self.assertIn("65536", by_name["models"].suggestion)
            self.assertFalse(probe.has_failures({"strong": list(by_name.values())}))

    def test_missing_max_model_len_warns(self):
        with FakeOpenAIServer(models=[{"id": "nemotron-3.5-super-vl"}]) as server:
            site = _site_for_server(server.base_url)
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["models"].status, "warn")
            self.assertIn("server does not report its context limit", by_name["models"].detail)

    def test_chat_accepts_reasoning_only_content(self):
        with FakeOpenAIServer(chat_content="", thinking="always") as server:
            site = _site_for_server(server.base_url)
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["chat"].status, "ok")

    def test_chat_empty_content_and_no_reasoning_fails(self):
        with FakeOpenAIServer(chat_content="", thinking="never") as server:
            site = _site_for_server(server.base_url)
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["chat"].status, "fail")

    def test_tool_call_as_text_fails_with_vllm_suggestion(self):
        with FakeOpenAIServer(tool_mode="text") as server:
            site = _site_for_server(server.base_url)
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["tools"].status, "fail")
            self.assertIn(
                "enable server-side tool-call parsing (vLLM: --enable-auto-tool-choice --tool-call-parser ...)",
                by_name["tools"].suggestion,
            )

    def test_no_tool_call_fails_with_vllm_suggestion(self):
        with FakeOpenAIServer(tool_mode="none") as server:
            site = _site_for_server(server.base_url)
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["tools"].status, "fail")
            self.assertIn(
                "enable server-side tool-call parsing (vLLM: --enable-auto-tool-choice --tool-call-parser ...)",
                by_name["tools"].suggestion,
            )

    def test_thinking_toggle_always_or_never_warns(self):
        for mode in ("always", "never"):
            with self.subTest(server_thinking=mode):
                with FakeOpenAIServer(thinking=mode) as server:
                    site = _site_for_server(server.base_url, strong_overrides={"thinking": "toggle"})
                    by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
                    self.assertEqual(by_name["thinking"].status, "warn")
                    self.assertTrue(by_name["thinking"].detail)

    def test_thinking_legacy_reasoning_content_field_ok(self):
        with FakeOpenAIServer(thinking="toggle", reasoning_field="reasoning_content") as server:
            site = _site_for_server(server.base_url, strong_overrides={"thinking": "toggle"})
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["thinking"].status, "ok")

    def test_thinking_off_warns_when_reasoning_appears(self):
        with FakeOpenAIServer(thinking="always") as server:
            site = _site_for_server(server.base_url, fast_overrides={"thinking": "off"})
            by_name = _checks_by_name(probe.probe_model(site.model("fast"), timeout=5))
            self.assertEqual(by_name["thinking"].status, "warn")

    def test_thinking_none_skips(self):
        with FakeOpenAIServer() as server:
            site = _site_for_server(server.base_url, strong_overrides={"thinking": "none"})
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["thinking"].status, "skip")

    def test_reasoning_replay_all_accepted_ok(self):
        with FakeOpenAIServer() as server:
            site = _site_for_server(server.base_url)
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["reasoning_replay"].status, "ok")
            replays = [
                req["messages"][1]
                for req in server.requests
                if len(req.get("messages", [])) == 3 and req["messages"][1].get("role") == "assistant"
            ]
            self.assertEqual(len(replays), 3)

    def test_reasoning_replay_both_rejected_singles_accepted_warns(self):
        with FakeOpenAIServer(reject_dual_reasoning=True) as server:
            site = _site_for_server(server.base_url)
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            check = by_name["reasoning_replay"]
            self.assertEqual(check.status, "warn")
            self.assertIn("duplicate field reasoning_content", check.detail)
            self.assertIn("agents must replay only reasoning_content", check.suggestion)
            self.assertIn("docs/usage-ko.md", check.suggestion)

    def test_reasoning_replay_singles_rejected_warns_no_replay(self):
        with FakeOpenAIServer(reject_any_reasoning=True) as server:
            site = _site_for_server(server.base_url)
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            check = by_name["reasoning_replay"]
            self.assertEqual(check.status, "warn")
            self.assertIn("must not replay reasoning at all", check.suggestion)

    def test_reasoning_replay_skipped_when_thinking_none(self):
        with FakeOpenAIServer() as server:
            site = _site_for_server(server.base_url, strong_overrides={"thinking": "none"})
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["reasoning_replay"].status, "skip")

    def test_image_rejected_fails(self):
        with FakeOpenAIServer(image_ok=False) as server:
            site = _site_for_server(server.base_url, strong_overrides={"image_input": True})
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["image"].status, "fail")

    def test_image_disabled_skips(self):
        with FakeOpenAIServer(image_ok=False) as server:
            site = _site_for_server(server.base_url, strong_overrides={"image_input": False})
            by_name = _checks_by_name(probe.probe_model(site.model("strong"), timeout=5))
            self.assertEqual(by_name["image"].status, "skip")

    def test_server_down_all_fail_without_exception(self):
        server = FakeOpenAIServer()
        server.start()
        dead_url = server.base_url
        server.close()

        site = _site_for_server(dead_url)
        checks = probe.probe_model(site.model("strong"), timeout=2)
        self.assertEqual([c.name for c in checks], ["models", "chat", "tools", "thinking", "image", "reasoning_replay"])
        for check in checks:
            self.assertEqual(check.status, "fail", check)
        self.assertTrue(probe.has_failures({"strong": checks}))

    def test_api_key_required_missing_fails_and_present_passes(self):
        with FakeOpenAIServer(require_key="corp-secret") as server:
            site = _site_for_server(
                server.base_url,
                strong_overrides={"api_key_env": "TEST_PROBE_API_KEY"},
                fast_overrides={"api_key_env": "TEST_PROBE_API_KEY"},
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TEST_PROBE_API_KEY", None)
                missing_checks = probe.probe_model(site.model("strong"), timeout=5)
                for check in missing_checks:
                    self.assertEqual(check.status, "fail", check)

            with mock.patch.dict(os.environ, {"TEST_PROBE_API_KEY": "corp-secret"}, clear=False):
                present_checks = probe.probe_model(site.model("strong"), timeout=5)
                for check in present_checks:
                    self.assertEqual(check.status, "ok", check)

    def test_format_report_ascii_table(self):
        results = {
            "strong": [
                probe.ProbeCheck("models", "ok", "model ok"),
                probe.ProbeCheck("tools", "fail", "tool leaked in text", "enable tool parser"),
            ]
        }
        report = probe.format_report(results)
        report.encode("ascii")  # must be pure ASCII
        self.assertIn("strong", report)
        self.assertIn("models", report)
        self.assertIn("tools", report)
        self.assertIn("enable tool parser", report)


class ProbeCommandTest(unittest.TestCase):
    def setUp(self):
        # Whether uv is on PATH depends on the machine; the tests that want the warning patch it themselves.
        patcher = mock.patch("llmmanager.commands.probe.uv_warning", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_site_file(self, folder: Path, base_url: str) -> Path:
        data = example_site_dict()
        for alias in ("strong", "fast"):
            data["models"][alias]["base_url"] = base_url
            data["models"][alias]["api_key_env"] = ""
        path = folder / "site.json"
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return path

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_probe_command_json_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            with FakeOpenAIServer() as server:
                site_path = self._write_site_file(Path(tmp), server.base_url)
                code, out, err = self._run_cli(["probe", "--site", str(site_path), "--timeout", "5", "--json"])
                self.assertEqual(code, EXIT_OK, err)
                parsed = json.loads(out)
                self.assertIn("strong", parsed)
                self.assertIn("fast", parsed)
                self.assertEqual(len(parsed["strong"]), 6)
                self.assertTrue(all(item["status"] == "ok" for item in parsed["strong"]))

    def test_probe_command_json_failure_exit_code_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            with FakeOpenAIServer(tool_mode="text") as server:
                site_path = self._write_site_file(Path(tmp), server.base_url)
                code, out, err = self._run_cli(["probe", "--site", str(site_path), "--timeout", "5", "--json"])
                self.assertEqual(code, EXIT_FAILED, err)
                parsed = json.loads(out)
                strong_tools = [c for c in parsed["strong"] if c["name"] == "tools"][0]
                self.assertEqual(strong_tools["status"], "fail")

    def test_probe_command_table_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            with FakeOpenAIServer() as server:
                site_path = self._write_site_file(Path(tmp), server.base_url)
                code, out, err = self._run_cli(["probe", "--site", str(site_path), "--timeout", "5"])
                self.assertEqual(code, EXIT_OK, err)
                out.encode("ascii")
                self.assertIn("strong", out)
                self.assertIn("fast", out)

    def test_probe_command_bad_timeout_exits_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            site_path = self._write_site_file(Path(tmp), "http://127.0.0.1:1/v1")
            code, _, err = self._run_cli(["probe", "--site", str(site_path), "--timeout", "0"])
            self.assertEqual(code, EXIT_USAGE)
            self.assertIn("timeout", err.lower())

    def test_probe_command_malformed_url_reports_failures_and_probes_second_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            with FakeOpenAIServer() as server:
                data = example_site_dict()
                data["models"]["strong"]["provider_id"] = "bad"
                data["models"]["strong"]["base_url"] = "llm.corp.example/v1"
                data["models"]["strong"]["api_key_env"] = ""
                data["models"]["fast"]["provider_id"] = "good"
                data["models"]["fast"]["base_url"] = server.base_url
                data["models"]["fast"]["api_key_env"] = ""
                site_path = Path(tmp) / "site.json"
                site_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

                code, out, err = self._run_cli(["probe", "--site", str(site_path), "--timeout", "5", "--json"])
                self.assertEqual(code, EXIT_FAILED, err)
                parsed = json.loads(out)
                self.assertEqual(len(parsed["strong"]), 6)
                self.assertTrue(all(item["status"] == "fail" for item in parsed["strong"]), parsed["strong"])
                self.assertTrue(all("base_url" in item["suggestion"] for item in parsed["strong"]), parsed["strong"])
                self.assertTrue(all(item["status"] == "ok" for item in parsed["fast"]), parsed["fast"])

    def test_probe_command_emits_progress_to_stderr_while_probing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with FakeOpenAIServer() as server:
                site_path = self._write_site_file(Path(tmp), server.base_url)
                code, out, err = self._run_cli(["probe", "--site", str(site_path), "--timeout", "5", "--json"])
                self.assertEqual(code, EXIT_OK)
                # stdout remains valid JSON while stderr shows ASCII progress per model and check.
                json.loads(out)
                err.encode("ascii")
                self.assertIn("strong", err)
                self.assertIn("fast", err)
                self.assertIn("strong/models", err)
                self.assertIn("fast/image", err)

    def test_probe_site_calls_progress_callback_after_each_check(self):
        with FakeOpenAIServer() as server:
            site = _site_for_server(server.base_url)
            events = []
            probe.probe_site(site, timeout=5, progress=events.append)
            self.assertEqual(len(events), 14)  # 2 model headers + 12 checks
            self.assertTrue(events[0].startswith("probing strong"))
            self.assertIn("strong/models: ok", events[1])
            self.assertTrue(events[7].startswith("probing fast"))
            self.assertIn("fast/reasoning_replay: ok", events[-1])

    def test_uv_warning_goes_to_stderr_with_json(self):
        with tempfile.TemporaryDirectory() as tmp, FakeOpenAIServer() as server:
            site_path = self._write_site_file(Path(tmp), server.base_url)
            with mock.patch("llmmanager.commands.probe.uv_warning", return_value="uv를 찾지 못했습니다"):
                code, out, err = self._run_cli(["probe", "--site", str(site_path), "--timeout", "5", "--json"])
            self.assertEqual(code, EXIT_OK, err)
            json.loads(out)
            self.assertIn("uv를 찾지 못했습니다", err)
            self.assertNotIn("uv를", out)

    def test_uv_warning_is_printed_in_the_table_output(self):
        with tempfile.TemporaryDirectory() as tmp, FakeOpenAIServer() as server:
            site_path = self._write_site_file(Path(tmp), server.base_url)
            with mock.patch("llmmanager.commands.probe.uv_warning", return_value="uv를 찾지 못했습니다"):
                code, out, err = self._run_cli(["probe", "--site", str(site_path), "--timeout", "5"])
            self.assertEqual(code, EXIT_OK, err)
            self.assertIn("uv를 찾지 못했습니다", out)


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ProbeTranslationTest(unittest.TestCase):
    def _site(self, server, port):
        return make_site(
            {
                "models": {
                    "strong": {"base_url": server.base_url, "api_key_env": ""},
                    "fast": {"base_url": server.base_url, "api_key_env": ""},
                },
                "translation": {"enabled": True, "listen_port": port},
            }
        )

    def _translation_checks(self, site):
        results = probe.probe_site(site, timeout=5)
        self.assertIn("translation", results)
        return results, _checks_by_name(results["translation"])

    def test_probe_translation_section(self):
        with FakeOpenAIServer() as server:
            site = self._site(server, _free_port())
            results, checks = self._translation_checks(site)
            self.assertEqual(checks["translator"].status, "ok")
            self.assertEqual(checks["proxy"].status, "skip")
            self.assertIn("프록시 꺼짐", checks["proxy"].detail)
            self.assertFalse(probe.has_failures(results))
            self.assertIn("프록시 꺼짐", probe.format_report(results))

    def test_translation_section_absent_when_disabled(self):
        with FakeOpenAIServer() as server:
            site = _site_for_server(server.base_url)
            self.assertNotIn("translation", probe.probe_site(site, timeout=5))

    def test_probe_warns_about_a_proxy_of_another_site(self):
        port = _free_port()
        with FakeOpenAIServer() as server, FakeProxy(fingerprint="another-site", user="someone", port=port):
            _, checks = self._translation_checks(self._site(server, port))
        self.assertEqual(checks["proxy"].status, "warn")
        self.assertIn("another-site", checks["proxy"].detail)

    def test_probe_checks_alias_models_and_hermes_context(self):
        port = _free_port()
        site_models = [{"id": "nemotron-ko", "max_model_len": 131072}, {"id": "nemotron-en", "max_model_len": 32768}]
        with FakeOpenAIServer() as server:
            site = self._site(server, port)
            with FakeProxy(fingerprint=site.fingerprint, user=probe_user(), models=site_models, port=port):
                results, checks = self._translation_checks(site)
        self.assertEqual(checks["proxy"].status, "ok")
        self.assertEqual(checks["proxy-models"].status, "warn")
        self.assertIn("64K", checks["proxy-models"].detail)
        self.assertIn("nemotron-en=32768", checks["proxy-models"].detail)
        self.assertFalse(probe.has_failures(results))

    def test_probe_reports_a_missing_alias(self):
        port = _free_port()
        with FakeOpenAIServer() as server:
            site = self._site(server, port)
            with FakeProxy(fingerprint=site.fingerprint, user=probe_user(), models=[{"id": "nemotron-ko"}], port=port):
                _, checks = self._translation_checks(site)
        self.assertEqual(checks["proxy-models"].status, "warn")
        self.assertIn("nemotron-en", checks["proxy-models"].detail)

    def test_translator_failure_counts_as_failure(self):
        with FakeOpenAIServer() as upstream, FakeOpenAIServer(fail_status=500) as translator:
            site = make_site(
                {
                    "models": {
                        "strong": {"base_url": upstream.base_url, "api_key_env": "", "provider_id": "up"},
                        "fast": {"base_url": translator.base_url, "api_key_env": "", "provider_id": "tr"},
                    },
                    "translation": {"enabled": True, "listen_port": _free_port()},
                }
            )
            results, checks = self._translation_checks(site)
        self.assertEqual(checks["translator"].status, "fail")
        self.assertTrue(probe.has_failures(results))

    def test_probe_works_without_httpx(self):
        with FakeOpenAIServer() as server, _blocked_import("httpx"):
            _, checks = self._translation_checks(self._site(server, _free_port()))
            inside = set(sys.modules) - {"httpx"}
        self.assertEqual(checks["translator"].status, "ok")
        # Modules first imported while httpx was blocked stay imported (no duplicate module objects later).
        self.assertLessEqual(inside, set(sys.modules))


@contextlib.contextmanager
def _blocked_import(name):
    """Make ``import name`` fail, touching only ``name`` and its submodules in ``sys.modules``."""
    saved = {key: sys.modules.pop(key) for key in list(sys.modules) if key == name or key.startswith(name + ".")}
    modules: dict[str, Any] = sys.modules
    modules[name] = None  # a None entry makes ``import name`` raise ImportError
    try:
        yield
    finally:
        sys.modules.pop(name, None)
        sys.modules.update(saved)


def probe_user() -> str:
    from llmmanager.translate import check

    return check.current_user()


if __name__ == "__main__":
    unittest.main()
