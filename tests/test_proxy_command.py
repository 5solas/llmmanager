"""Tests for the `proxy` command, `proxy cache` and llmmanager.translate.check (design 5.3, 5.9)."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from llmmanager.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, build_parser, main
from llmmanager.commands import proxy as proxy_command
from llmmanager.site import load_site
from llmmanager.translate import check
from llmmanager.translate.cache import TranslationCache, cache_key
from tests.fakes.fake_openai_server import FakeOpenAIServer
from tests.fakes.fake_proxy import FakeProxy
from tests.support import example_site_dict


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ProxyCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def write_site(self, *, enabled=True, port=None, strong_url=None, fast_url=None) -> Path:
        data = example_site_dict()
        data["paths"]["state_dir"] = str(self.dir / "state")
        for alias, url in (("strong", strong_url), ("fast", fast_url)):
            data["models"][alias]["api_key_env"] = ""
            if url:
                data["models"][alias]["base_url"] = url
                data["models"][alias]["provider_id"] = "corp-" + alias
        data["translation"] = dict(data.get("translation", {}), enabled=enabled)
        if port is not None:
            data["translation"]["listen_port"] = port
        path = self.dir / "site.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def fake_app_module(self):
        create_app = mock.Mock(return_value=object())
        patcher = mock.patch.object(proxy_command, "_load_create_app", return_value=create_app)
        patcher.start()
        self.addCleanup(patcher.stop)
        return create_app


class ParserTest(unittest.TestCase):
    def test_parser_registers_proxy_and_cache(self):
        parser = build_parser()
        serve = parser.parse_args(["proxy", "--port", "9000", "--check"])
        self.assertEqual(serve.requires, ("httpx", "starlette", "uvicorn"))
        self.assertEqual((serve.port, serve.check, serve.health), (9000, True, False))
        self.assertIsNone(serve.proxy_command)
        cache = parser.parse_args(["proxy", "cache", "--show", "abc"])
        self.assertEqual(cache.requires, ())
        self.assertEqual(cache.show, "abc")
        self.assertEqual(parser.parse_args(["proxy", "--site", "x.json", "cache", "--stats"]).site, "x.json")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["proxy", "--check", "--health"])


class ServeTest(ProxyCase):
    def test_disabled_exits_2(self):
        site = self.write_site(enabled=False)
        code, _, err = self.run_cli(["proxy", "--site", str(site)])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("꺼져", err)

    def test_port_in_use(self):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            site = self.write_site(port=holder.getsockname()[1])
            code, _, err = self.run_cli(["proxy", "--site", str(site)])
        self.assertEqual(code, EXIT_FAILED)
        self.assertIn("이미 쓰이", err)

    def test_port_in_use_by_a_proxy_names_user_and_fingerprint(self):
        with FakeProxy(fingerprint="f1ngerprint-of-another-site", user="otheruser") as proxy:
            site = self.write_site(port=proxy.port)
            code, _, err = self.run_cli(["proxy", "--site", str(site)])
        self.assertEqual(code, EXIT_FAILED)
        self.assertIn("otheruser", err)
        self.assertIn("f1ngerprint-of-another-site", err)

    def test_host_port_override_warns(self):
        self.fake_app_module()
        site = self.write_site(port=free_port())
        other = free_port()
        with mock.patch("uvicorn.run") as run:
            code, _, err = self.run_cli(["proxy", "--site", str(site), "--port", str(other)])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("어긋", err)
        self.assertEqual(run.call_args.kwargs["port"], other)

    def test_non_loopback_host_is_refused(self):
        site = self.write_site()
        code, _, err = self.run_cli(["proxy", "--site", str(site), "--host", "0.0.0.0"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("loopback", err)

    def test_startup_line(self):
        create_app = self.fake_app_module()
        port = free_port()
        site_path = self.write_site(port=port)
        site = load_site(site_path)
        with mock.patch("uvicorn.run") as run:
            code, out, _ = self.run_cli(["proxy", "--site", str(site_path)])
        self.assertEqual(code, EXIT_OK)
        run.assert_called_once()
        self.assertEqual(
            run.call_args.kwargs,
            {
                "host": "127.0.0.1",
                "port": port,
                "log_level": "warning",
                "server_header": False,
                "date_header": False,
                "timeout_graceful_shutdown": 5,
            },
        )
        create_app.assert_called_once()
        for expected in (
            "127.0.0.1:%d" % port,
            site.model("fast").model_id,
            "translation-cache.sqlite3",
            str(self.dir / "state" / "proxy"),
            site.fingerprint,
            site.model("strong").base_url,
        ):
            self.assertIn(expected, out)

    def test_cache_is_closed_when_create_app_raises(self):
        create_app = self.fake_app_module()
        create_app.side_effect = RuntimeError("boom")
        site = self.write_site(port=free_port())
        closed = []
        real_close = TranslationCache.close

        def spy(cache):
            closed.append(True)
            real_close(cache)

        with mock.patch.object(TranslationCache, "close", spy), mock.patch("uvicorn.run"):
            with self.assertRaises(RuntimeError):
                self.run_cli(["proxy", "--site", str(site)])
        self.assertEqual(closed, [True])

    def test_ctrl_c_exits_0(self):
        self.fake_app_module()
        site = self.write_site(port=free_port())
        with mock.patch("uvicorn.run", side_effect=KeyboardInterrupt):
            code, _, _ = self.run_cli(["proxy", "--site", str(site)])
        self.assertEqual(code, EXIT_OK)


class AbortLogFilterTest(unittest.TestCase):
    def record(self, exc):
        return logging.LogRecord(
            "uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI application", None, exc
        )

    def test_drops_only_passthrough_aborts(self):
        from llmmanager.translate.common import PassthroughAborted

        dropper = proxy_command.AbortedPassthroughFilter()
        try:
            raise PassthroughAborted("upstream body failed midway")
        except PassthroughAborted as exc:
            aborted = (type(exc), exc, exc.__traceback__)
        self.assertFalse(dropper.filter(self.record(aborted)))
        try:
            raise ValueError("real bug")
        except ValueError as exc:
            other = (type(exc), exc, exc.__traceback__)
        self.assertTrue(dropper.filter(self.record(other)))
        self.assertTrue(dropper.filter(self.record(None)))

    def test_serve_installs_the_filter_once(self):
        logger = logging.getLogger("uvicorn.error")
        before = list(logger.filters)
        self.addCleanup(setattr, logger, "filters", before)
        proxy_command.install_log_filter()
        proxy_command.install_log_filter()
        added = [f for f in logger.filters if isinstance(f, proxy_command.AbortedPassthroughFilter)]
        self.assertEqual(len(added), 1)


class PortCheckTest(unittest.TestCase):
    def test_localhost_checks_ipv4_and_ipv6(self):
        calls = []

        def fake(host, port):
            calls.append(host)
            return True

        with mock.patch.object(proxy_command, "_bind_ok", side_effect=fake):
            self.assertTrue(proxy_command._port_is_free("localhost", 8790))
        self.assertEqual(calls, ["127.0.0.1", "::1"])

    def test_localhost_busy_on_ipv6_is_not_free(self):
        with mock.patch.object(proxy_command, "_bind_ok", side_effect=lambda host, port: host != "::1"):
            self.assertFalse(proxy_command._port_is_free("localhost", 8790))

    def test_localhost_without_ipv6_checks_ipv4_only(self):
        def fake(host, port):
            if host == "::1":
                return None  # no IPv6 on this machine
            return True

        with mock.patch.object(proxy_command, "_bind_ok", side_effect=fake):
            self.assertTrue(proxy_command._port_is_free("localhost", 8790))

    @unittest.skipUnless(socket.has_ipv6, "no IPv6")
    def test_real_ipv6_holder_blocks_localhost(self):
        try:
            holder = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            holder.bind(("::1", 0))
        except OSError:
            self.skipTest("::1 is not available")
        with holder:
            holder.listen()
            port = holder.getsockname()[1]
            self.assertFalse(proxy_command._port_is_free("localhost", port))


class HealthTest(ProxyCase):
    def test_health(self):
        port = free_port()
        site_path = self.write_site(port=port)
        fingerprint = load_site(site_path).fingerprint
        code, out, _ = self.run_cli(["proxy", "--site", str(site_path), "--health"])
        self.assertEqual(code, EXIT_FAILED)
        self.assertIn("떠 있지 않", out)
        with FakeProxy(fingerprint=fingerprint, user="u", port=port):
            code, out, _ = self.run_cli(["proxy", "--site", str(site_path), "--health"])
            self.assertEqual(code, EXIT_OK, out)
        with FakeProxy(fingerprint="someone-elses", user="otheruser", port=port):
            code, out, _ = self.run_cli(["proxy", "--site", str(site_path), "--health"])
            self.assertEqual(code, EXIT_FAILED)
            self.assertIn("otheruser", out)


def translator_response(body):
    return {
        "choices": [
            {"finish_reason": "stop", "message": {"content": "<|channel>thought<channel|>Edit only this file."}}
        ]
    }


class CheckTest(ProxyCase):
    def test_check_runs_translator_once(self):
        with FakeOpenAIServer(responder=translator_response) as server:
            site = self.write_site(port=free_port(), strong_url=server.base_url, fast_url=server.base_url)
            code, out, err = self.run_cli(["proxy", "--site", str(site), "--check"])
        self.assertEqual(code, EXIT_OK, out + err)
        translate_calls = [r for r in server.requests if r.get("chat_template_kwargs") == {"enable_thinking": False}]
        self.assertEqual(len(translate_calls), 1)
        self.assertIn("번역 성공", out)
        self.assertIn("ms", out)
        self.assertIn("빈 블록 있음", out)
        self.assertIn("finish_reason: stop", out)
        self.assertIn("프록시 꺼짐", out)

    def test_check_fails_when_translator_returns_500(self):
        with FakeOpenAIServer() as upstream, FakeOpenAIServer(fail_status=500) as translator:
            site = self.write_site(port=free_port(), strong_url=upstream.base_url, fast_url=translator.base_url)
            code, out, err = self.run_cli(["proxy", "--site", str(site), "--check"])
        self.assertEqual(code, EXIT_FAILED, err)
        self.assertIn("[fail] translator", out)

    def test_check_sends_the_request_the_translator_sends(self):
        import asyncio

        import httpx

        from llmmanager.translate.translator import Translator

        with FakeOpenAIServer(responder=translator_response) as server:
            site_path = self.write_site(strong_url=server.base_url, fast_url=server.base_url)
            site = load_site(site_path)
            self.assertEqual(check.check_translator(site, timeout=5.0)[0][:4], "[ok]")

            async def translate():
                async with httpx.AsyncClient() as client:
                    translator = Translator(site.model("fast"), site.translation, client, None)
                    await translator.translate(check._PROBE_SENTENCE, "ko-en", time.monotonic() + 10)

            asyncio.run(translate())
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(server.requests[0], server.requests[1])

    def test_check_translator_function_returns_lines(self):
        with FakeOpenAIServer(responder=translator_response) as server:
            site = load_site(self.write_site(strong_url=server.base_url, fast_url=server.base_url))
            lines = check.check_translator(site, timeout=5.0)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("[ok] translator"))

    def test_a_silent_open_port_is_a_warning_not_off(self):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            site = load_site(self.write_site(port=holder.getsockname()[1]))
            same, lines = check.check_running_proxy(site, timeout=1.0)
            ok, message = check.health(site, timeout=1.0)
        self.assertFalse(same)
        self.assertIn("응답 없음", lines[0])
        self.assertTrue(lines[0].startswith("[warn]"))
        self.assertFalse(ok)
        self.assertIn("응답 없음", message)

    def test_check_running_proxy_compares_fingerprint(self):
        port = free_port()
        site = load_site(self.write_site(port=port))
        same, lines = check.check_running_proxy(site, timeout=5.0)
        self.assertIsNone(same)
        self.assertIn("프록시 꺼짐", lines[0])
        with FakeProxy(fingerprint="another", user=check.current_user(), port=port):
            same, lines = check.check_running_proxy(site, timeout=5.0)
        self.assertFalse(same)
        self.assertIn("다른 사이트", lines[0])


class CacheCommandTest(ProxyCase):
    def test_cache_subcommands(self):
        site_path = self.write_site()
        site = load_site(site_path)
        path = site.path("state_dir").resolve() / "translation-cache.sqlite3"
        path.parent.mkdir(parents=True)
        import asyncio

        async def fill():
            with TranslationCache(path) as cache:
                await cache.put(cache_key("ko-en", "m", "첫째 문장"), "ko-en", "첫째 문장", "First sentence")
                await cache.put(cache_key("ko-en", "m", "둘째 문장"), "ko-en", "둘째 문장", "Second sentence")

        asyncio.run(fill())
        base = ["proxy", "cache", "--site", str(site_path)]
        code, out, _ = self.run_cli(base + ["--stats"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("행 수: 2", out)
        code, out, _ = self.run_cli(base + ["--show", "첫째 문장"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("First sentence", out)
        self.assertNotIn("Second sentence", out)
        prefix = cache_key("ko-en", "m", "첫째 문장")[:8]
        code, out, _ = self.run_cli(base + ["--forget", prefix])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("삭제한 행: 1", out)
        code, out, _ = self.run_cli(base + ["--clear"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("삭제한 행: 1", out)
        code, out, _ = self.run_cli(base + ["--stats"])
        self.assertIn("행 수: 0", out)

    def test_forget_refuses_an_ambiguous_key_prefix(self):
        import asyncio

        site_path = self.write_site()
        path = load_site(site_path).path("state_dir").resolve() / "translation-cache.sqlite3"
        path.parent.mkdir(parents=True)

        async def fill():
            with TranslationCache(path) as cache:
                await cache.put("abcd1111", "ko-en", "하나", "One")
                await cache.put("abcd2222", "ko-en", "둘", "Two")

        asyncio.run(fill())
        base = ["proxy", "cache", "--site", str(site_path)]
        code, out, _ = self.run_cli(base + ["--forget", "abcd"])
        self.assertEqual(code, EXIT_FAILED)
        self.assertIn("abcd1111", out)
        self.assertIn("abcd2222", out)
        code, out, _ = self.run_cli(base + ["--stats"])
        self.assertIn("행 수: 2", out)
        code, out, _ = self.run_cli(base + ["--forget", "abcd1111"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("삭제한 행: 1", out)

    def test_cache_rejects_proxy_level_options(self):
        site_path = self.write_site()
        code, _, err = self.run_cli(["proxy", "--site", str(site_path), "--port", "1", "cache", "--stats"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("--port", err)

    def test_cache_without_a_file_does_not_create_one(self):
        site_path = self.write_site()
        code, out, _ = self.run_cli(["proxy", "cache", "--site", str(site_path), "--stats"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("캐시 파일이 없습니다", out)
        self.assertFalse((self.dir / "state").exists())


if __name__ == "__main__":
    unittest.main()
