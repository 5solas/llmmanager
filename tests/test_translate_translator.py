"""Tests for the Gemma translator client, validation, chunking and circuit breaker."""

from __future__ import annotations

import copy
import socket
import threading
import time
import unittest
from typing import Any
from unittest.mock import patch

import httpx

from llmmanager.site import DEFAULT_TRANSLATION, ModelSpec
from llmmanager.translate.mask import mask, split_chunks
from llmmanager.translate.translator import SYSTEM_PROMPTS, Translator, polarity_ok, strip_thought
from tests.fakes.fake_openai_server import FakeOpenAIServer


def _make_spec(
    base_url: str,
    *,
    model_id: str = "gemma-4-26b",
    output: int = 8192,
    sampling: dict[str, Any] | None = None,
) -> ModelSpec:
    return ModelSpec(
        alias="fast",
        provider_id="corp",
        base_url=base_url,
        model_id=model_id,
        context=131072,
        output=output,
        family="gemma",
        sampling=dict(sampling) if sampling is not None else {},
    )


def _make_translation(**overrides: Any) -> dict[str, Any]:
    config = copy.deepcopy(DEFAULT_TRANSLATION)
    for section, values in overrides.items():
        if isinstance(values, dict) and isinstance(config.get(section), dict):
            config[section].update(values)
        else:
            config[section] = values
    return config


def _completion(content: str | None, *, finish_reason: str = "stop", model: str = "gemma-4-26b") -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
    }


def _unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class TestTranslator(unittest.IsolatedAsyncioTestCase):
    async def test_request_body(self) -> None:
        source = "`a.py` 파일의 버그를 고쳐 주세요"
        expected_masked = mask(source, "ko-en").text

        with FakeOpenAIServer(responder=lambda body: _completion("Please fix the bug in ⟦0⟧.")) as server:
            spec = _make_spec(server.base_url, model_id="gemma-4-custom", output=4096, sampling={"top_p": 0.9})
            translation = _make_translation(input={"temperature": 0.2})

            async with httpx.AsyncClient(trust_env=False) as client:
                with_key = Translator(spec, translation, client, api_key="k")
                result_with_key = await with_key.translate(source, "ko-en", time.monotonic() + 10.0)
                self.assertTrue(result_with_key.ok)

                without_key = Translator(spec, translation, client, api_key=None)
                result_without_key = await without_key.translate(source, "ko-en", time.monotonic() + 10.0)
                self.assertTrue(result_without_key.ok)

        self.assertEqual(len(server.requests), 2)
        request_body = server.requests[0]
        self.assertEqual(request_body["model"], spec.model_id)
        self.assertIs(request_body["stream"], False)
        self.assertEqual(request_body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(request_body["temperature"], 0.2)
        self.assertEqual(request_body["max_tokens"], spec.output)
        self.assertEqual(request_body["top_p"], 0.9)
        self.assertEqual(
            request_body["messages"],
            [
                {"role": "system", "content": SYSTEM_PROMPTS["ko-en"]},
                {"role": "user", "content": expected_masked},
            ],
        )

        self.assertEqual(server.request_headers[0].get("authorization"), "Bearer k")
        self.assertNotIn("authorization", server.request_headers[1])

    async def test_strips_empty_thought_block(self) -> None:
        self.assertEqual(strip_thought("<|channel>thought\n<channel|>Fix the bug."), "Fix the bug.")

        with FakeOpenAIServer(
            responder=lambda body: _completion("<|channel>thought\n<channel|>Fix the bug.")
        ) as server:
            spec = _make_spec(server.base_url)
            async with httpx.AsyncClient(trust_env=False) as client:
                translator = Translator(spec, _make_translation(), client, api_key=None)
                result = await translator.translate("버그를 고쳐 줘.", "ko-en", time.monotonic() + 10.0)

        self.assertTrue(result.ok)
        self.assertEqual(result.text, "Fix the bug.")

    async def test_restores_placeholders(self) -> None:
        source = "`a.py` 고쳐"

        def responder(body: dict[str, Any]) -> dict[str, Any]:
            user_text = body["messages"][1]["content"]
            self.assertIn("⟦0⟧", user_text)
            self.assertNotIn("`a.py`", user_text)
            return _completion("Fix ⟦0⟧")

        with FakeOpenAIServer(responder=responder) as server:
            spec = _make_spec(server.base_url)
            async with httpx.AsyncClient(trust_env=False) as client:
                translator = Translator(spec, _make_translation(), client, api_key=None)
                result = await translator.translate(source, "ko-en", time.monotonic() + 10.0)

        self.assertTrue(result.ok)
        self.assertEqual(result.text, "Fix `a.py`")

    async def test_validation_failures(self) -> None:
        cases: list[tuple[str, str, str, dict[str, Any]]] = [
            (
                "empty",
                "버그를 고쳐 주세요",
                "empty",
                {"responder": lambda body: _completion("   ")},
            ),
            (
                "placeholder",
                "`a.py` 고쳐",
                "placeholder",
                {"responder": lambda body: _completion("Fix the file")},
            ),
            (
                "language",
                "이 버그를 고쳐 주세요",
                "language",
                {"responder": lambda body: _completion("이 버그를 고쳐 주세요")},
            ),
            (
                "length",
                "이 파일의 모든 함수를 검토하고 잘못된 로직을 수정해 주세요.",
                "length",
                {"responder": lambda body: _completion("Fix.")},
            ),
            (
                "truncated",
                "버그를 고쳐 주세요",
                "truncated",
                {"responder": lambda body: _completion("Please fix the bug", finish_reason="length")},
            ),
            (
                "http-500",
                "버그를 고쳐 주세요",
                "http-500",
                {"fail_status": 500},
            ),
        ]

        async with httpx.AsyncClient(trust_env=False) as client:
            for name, source, expected_reason, server_kwargs in cases:
                with self.subTest(case=name):
                    with FakeOpenAIServer(**server_kwargs) as server:
                        translator = Translator(_make_spec(server.base_url), _make_translation(), client, api_key=None)
                        result = await translator.translate(source, "ko-en", time.monotonic() + 10.0)
                    self.assertFalse(result.ok)
                    self.assertEqual(result.reason, expected_reason)
                    self.assertEqual(result.text, source)

            with self.subTest(case="connect"):
                closed_port = _unused_loopback_port()
                source = "버그를 고쳐 주세요"
                spec = _make_spec("http://127.0.0.1:%d/v1" % closed_port)
                translator = Translator(spec, _make_translation(), client, api_key=None)
                result = await translator.translate(source, "ko-en", time.monotonic() + 10.0)
                self.assertFalse(result.ok)
                self.assertEqual(result.reason, "connect")
                self.assertEqual(result.text, source)

            with self.subTest(case="en-ko-language"):
                source = "Please fix the bug in this function."
                with FakeOpenAIServer(responder=lambda body: _completion("Please fix the bug.")) as server:
                    translator = Translator(_make_spec(server.base_url), _make_translation(), client, api_key=None)
                    result = await translator.translate(source, "en-ko", time.monotonic() + 10.0)
                self.assertFalse(result.ok)
                self.assertEqual(result.reason, "language")
                self.assertEqual(result.text, source)

    async def test_language_check_ignores_masked_quotes(self) -> None:
        source = '"저장" 버튼 라벨을 바꿔'

        def responder(body: dict[str, Any]) -> dict[str, Any]:
            user_text = body["messages"][1]["content"]
            self.assertIn("⟦0⟧", user_text)
            return _completion("Change the ⟦0⟧ button label")

        with FakeOpenAIServer(responder=responder) as server:
            spec = _make_spec(server.base_url)
            async with httpx.AsyncClient(trust_env=False) as client:
                translator = Translator(spec, _make_translation(), client, api_key=None)
                result = await translator.translate(source, "ko-en", time.monotonic() + 10.0)

        self.assertTrue(result.ok)
        self.assertEqual(result.text, 'Change the "저장" button label')

    async def test_polarity(self) -> None:
        cases: list[tuple[str, str, bool, bool, str]] = [
            ("X는 고치지 마", "Fix X", True, False, "polarity"),
            ("X는 고치지 마", "Do not fix X", True, True, ""),
            ("Y만 바꿔", "Change Y", True, False, "polarity"),
            ("Y만 바꿔", "Change only Y", True, True, ""),
            ("만들어 줘", "Make it", True, True, ""),
            ("X는 고치지 마", "Fix X", False, True, ""),
        ]

        self.assertFalse(polarity_ok("X는 고치지 마", "Fix X"))
        self.assertTrue(polarity_ok("X는 고치지 마", "Do not fix X"))
        self.assertFalse(polarity_ok("Y만 바꿔", "Change Y"))
        self.assertTrue(polarity_ok("Y만 바꿔", "Change only Y"))
        self.assertTrue(polarity_ok("만들어 줘", "Make it"))

        async with httpx.AsyncClient(trust_env=False) as client:
            for source, reply, check_enabled, expect_ok, expect_reason in cases:
                with self.subTest(source=source, reply=reply, polarity_check=check_enabled):
                    with FakeOpenAIServer(responder=lambda body, r=reply: _completion(r)) as server:
                        translation = _make_translation(input={"polarity_check": check_enabled})
                        translator = Translator(_make_spec(server.base_url), translation, client, api_key=None)
                        result = await translator.translate(source, "ko-en", time.monotonic() + 10.0)
                    self.assertEqual(result.ok, expect_ok)
                    self.assertEqual(result.reason, expect_reason)
                    if expect_ok:
                        self.assertEqual(result.text, reply)
                    else:
                        self.assertEqual(result.text, source)

    async def test_long_input_chunked_and_deadline(self) -> None:
        paragraph = "한국어 문단 내용입니다. 번역기가 이 문단을 영어로 바꿉니다. " * 10
        paragraphs = ["문단 %03d: %s" % (index, paragraph) for index in range(120)]
        long_text = "\n\n".join(paragraphs)
        self.assertGreaterEqual(len(long_text.encode("utf-8")), 100_000)

        chunk_chars = 4000
        parallel = 3
        expected_chunks = split_chunks(mask(long_text, "ko-en").text, chunk_chars)
        self.assertGreater(len(expected_chunks), parallel * 2)

        lock = threading.Lock()
        in_flight = 0
        max_in_flight = 0

        def fast_responder(body: dict[str, Any]) -> dict[str, Any]:
            nonlocal in_flight, max_in_flight
            with lock:
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                time.sleep(0.015)
                user_text = body["messages"][1]["content"]
                return _completion(
                    "Translated chunk length %d. " % len(user_text) + ("english " * (len(user_text) // 16 + 1))
                )
            finally:
                with lock:
                    in_flight -= 1

        with FakeOpenAIServer(responder=fast_responder) as server:
            translation = _make_translation(input={"chunk_chars": chunk_chars, "parallel": parallel})
            async with httpx.AsyncClient(trust_env=False) as client:
                translator = Translator(_make_spec(server.base_url), translation, client, api_key=None)
                result = await translator.translate(long_text, "ko-en", time.monotonic() + 30.0)

        self.assertTrue(result.ok, msg=result.reason)
        self.assertEqual(len(server.requests), len(expected_chunks))
        self.assertLessEqual(max_in_flight, parallel)
        self.assertEqual(len(result.text.split("\n\n")), len(expected_chunks))

        def slow_responder(body: dict[str, Any]) -> dict[str, Any]:
            time.sleep(0.4)
            return _completion("Slow English translation text for chunk.")

        timeout_s = 0.2
        with FakeOpenAIServer(responder=slow_responder) as server:
            translation = _make_translation(input={"chunk_chars": chunk_chars, "parallel": parallel})
            async with httpx.AsyncClient(trust_env=False) as client:
                translator = Translator(_make_spec(server.base_url), translation, client, api_key=None)
                started = time.monotonic()
                timed_out = await translator.translate(long_text, "ko-en", started + timeout_s)
                elapsed = time.monotonic() - started

        self.assertFalse(timed_out.ok)
        self.assertEqual(timed_out.reason, "timeout")
        self.assertEqual(timed_out.text, long_text)
        self.assertLess(len(server.requests), len(expected_chunks))
        self.assertLess(elapsed, timeout_s + 1.0)

    async def test_breaker(self) -> None:
        clock = [100.0]
        should_fail = [True]
        failures: list[str] = []

        def responder(body: dict[str, Any]) -> dict[str, Any]:
            if should_fail[0]:
                return _completion("")
            return _completion("Please fix the bug.")

        with FakeOpenAIServer(responder=responder) as server:
            translation = _make_translation(input={"breaker_failures": 3, "breaker_s": 60})
            async with httpx.AsyncClient(trust_env=False) as client:
                translator = Translator(_make_spec(server.base_url), translation, client, api_key=None)
                translator.on_failure = failures.append

                with patch("llmmanager.translate.translator._now", side_effect=lambda: clock[0]):
                    for _ in range(3):
                        result = await translator.translate("버그를 고쳐 주세요", "ko-en", clock[0] + 10.0)
                        self.assertFalse(result.ok)
                        self.assertEqual(result.reason, "empty")

                    self.assertEqual(len(server.requests), 3)
                    self.assertTrue(translator.breaker_open(clock[0]))

                    blocked = await translator.translate("버그를 고쳐 주세요", "ko-en", clock[0] + 10.0)
                    self.assertFalse(blocked.ok)
                    self.assertEqual(blocked.reason, "circuit-open")
                    self.assertEqual(len(server.requests), 3)

                    clock[0] += 60.0
                    self.assertFalse(translator.breaker_open(clock[0]))
                    should_fail[0] = False

                    recovered = await translator.translate("버그를 고쳐 주세요", "ko-en", clock[0] + 10.0)
                    self.assertTrue(recovered.ok)
                    self.assertEqual(recovered.text, "Please fix the bug.")
                    self.assertEqual(len(server.requests), 4)

                    # Failure count was reset on success, so two failures do not reopen the breaker.
                    should_fail[0] = True
                    for _ in range(2):
                        res = await translator.translate("버그를 고쳐 주세요", "ko-en", clock[0] + 10.0)
                        self.assertFalse(res.ok)
                    self.assertFalse(translator.breaker_open(clock[0]))
                    self.assertEqual(len(server.requests), 6)

        self.assertEqual(failures[:4], ["empty", "empty", "empty", "circuit-open"])

    async def test_en_ko_masks_markup(self) -> None:
        source = (
            "<think>internal reasoning</think>\n"
            "Here is the patch:\n"
            "@@ -1,2 +1,2 @@\n"
            "-old_value = 1\n"
            "+new_value = 2\n"
            "Done."
        )

        def responder(body: dict[str, Any]) -> dict[str, Any]:
            self.assertEqual(body["messages"][0]["content"], SYSTEM_PROMPTS["en-ko"])
            user_text = body["messages"][1]["content"]
            self.assertNotIn("<think>", user_text)
            self.assertNotIn("internal reasoning", user_text)
            self.assertNotIn("-old_value = 1", user_text)
            self.assertNotIn("+new_value = 2", user_text)
            self.assertIn("⟦0⟧", user_text)
            self.assertIn("⟦1⟧", user_text)
            return _completion("⟦0⟧\n패치 내용입니다:\n⟦1⟧\n완료되었습니다.")

        with FakeOpenAIServer(responder=responder) as server:
            spec = _make_spec(server.base_url)
            async with httpx.AsyncClient(trust_env=False) as client:
                translator = Translator(spec, _make_translation(), client, api_key=None)
                result = await translator.translate(source, "en-ko", time.monotonic() + 10.0)

        self.assertTrue(result.ok, msg=result.reason)
        self.assertIn("<think>internal reasoning</think>", result.text)
        self.assertIn("@@ -1,2 +1,2 @@\n-old_value = 1\n+new_value = 2", result.text)
        self.assertIn("패치 내용입니다:", result.text)

    async def test_translate_many_deduplicates_and_respects_parallel(self) -> None:
        texts = ["첫 번째 문장을 고쳐 주세요", "두 번째 문장을 고쳐 주세요", "첫 번째 문장을 고쳐 주세요"]

        def responder(body: dict[str, Any]) -> dict[str, Any]:
            user_text = body["messages"][1]["content"]
            if "첫 번째" in user_text:
                return _completion("Please fix the first sentence.")
            return _completion("Please fix the second sentence.")

        with FakeOpenAIServer(responder=responder) as server:
            spec = _make_spec(server.base_url)
            async with httpx.AsyncClient(trust_env=False) as client:
                translator = Translator(spec, _make_translation(), client, api_key=None)
                results = await translator.translate_many(texts, "ko-en", time.monotonic() + 10.0)

        self.assertEqual(len(server.requests), 2)
        self.assertTrue(results[texts[0]].ok)
        self.assertEqual(results[texts[0]].text, "Please fix the first sentence.")
        self.assertTrue(results[texts[1]].ok)
        self.assertEqual(results[texts[1]].text, "Please fix the second sentence.")


if __name__ == "__main__":
    unittest.main()
