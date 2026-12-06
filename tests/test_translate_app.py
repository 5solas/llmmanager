"""Integration tests for the translating proxy ASGI app (fake upstream and fake translator only)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import socket
import tempfile
import threading
import time
import unittest
from collections.abc import AsyncIterator, Callable, MutableMapping
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import uvicorn

from llmmanager.site import Site
from llmmanager.translate.app import HEALTH_PATH, create_app, parse_sse
from llmmanager.translate.cache import TranslationCache
from llmmanager.translate.common import NOTICE_TEXT, PassthroughAborted, SseEvent
from llmmanager.translate.log import ProxyLog
from llmmanager.translate.translator import SYSTEM_PROMPTS, Translator
from tests.fakes.fake_openai_server import FakeOpenAIServer
from tests.support import make_site

ALIAS = "nemotron-ko"
INTERNAL = "nemotron-en"
STRONG_ID = "nemotron-3.5-super-vl"
KEY_ENV = "LLMM_TEST_STRONG_KEY"

KO_QUESTION = "이 저장소의 테스트를 실행하고 실패하는 부분을 알려 주세요."
KO_ANSWER = "네, 확인했습니다. 요청하신 테스트를 실행했고 실패한 부분을 아래에 정리해 드리겠습니다."
EN_ANSWER = "Sure, I ran the tests in this repository and here is a summary of the failures you asked about."
REWRITE_PROMPT_START = "Rewrite your previous answer in Korean."

_PLACEHOLDER_RE = re.compile(r"⟦\d+⟧")
_HANGUL_RE = re.compile(r"[가-힣]")


# ---------------------------------------------------------------- fakes


def translator_reply(body: dict[str, Any]) -> dict[str, Any]:
    """Fake Gemma: deterministic per source text, keeps placeholders, passes validation."""
    system = body["messages"][0]["content"]
    source = body["messages"][1]["content"]
    placeholders = " ".join(_PLACEHOLDER_RE.findall(source))
    digest = hashlib.md5(source.encode("utf-8")).hexdigest()[:8]
    if system == SYSTEM_PROMPTS["en-ko"]:
        text = "한국어로 옮긴 답변입니다. " * (len(source) // 8 + 2)
    else:
        text = "Translated %s, not only " % digest + "text " * (len(source) // 4 + 1)
    content = (text.strip() + " " + placeholders).strip()
    return {
        "id": "chatcmpl-tr",
        "object": "chat.completion",
        "model": body.get("model", ""),
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
    }


def stream_chunks(text: str, *, pieces: int = 3, chunk_id: str = "chatcmpl-up") -> list[dict[str, Any]]:
    head = {"id": chunk_id, "object": "chat.completion.chunk", "created": 111, "model": STRONG_ID}
    chunks: list[dict[str, Any]] = [
        dict(head, choices=[{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}])
    ]
    step = max(1, len(text) // pieces + 1)
    for start in range(0, len(text), step):
        part = text[start : start + step]
        chunks.append(dict(head, choices=[{"index": 0, "delta": {"content": part}, "finish_reason": None}]))
    chunks.append(dict(head, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]))
    chunks.append(dict(head, choices=[], usage={"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}))
    return chunks


def completion(text: str, model: str = STRONG_ID) -> dict[str, Any]:
    return {
        "id": "chatcmpl-up",
        "object": "chat.completion",
        "created": 111,
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
    }


def answering(text: str) -> Callable[[dict[str, Any]], dict[str, Any] | list[dict[str, Any]]]:
    def respond(body: Any) -> dict[str, Any] | list[dict[str, Any]]:
        if not isinstance(body, dict):
            return completion(text)
        if body.get("stream") is True:
            return stream_chunks(text)
        return completion(text, body.get("model", STRONG_ID))

    return respond


def user_texts(body: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for message in body.get("messages", []):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            out.append(content if isinstance(content, str) else json.dumps(content, ensure_ascii=False))
    return out


async def _aiter(data: bytes) -> AsyncIterator[bytes]:
    yield data


async def events_of(data: bytes) -> list[SseEvent]:
    return [event async for event in parse_sse(_aiter(data))]


def data_of(event: SseEvent) -> dict[str, Any]:
    assert event.data is not None, event.raw
    return event.data


def content_of(events: list[SseEvent]) -> str:
    parts: list[str] = []
    for event in events:
        data = event.data
        if isinstance(data, dict) and data.get("choices"):
            delta = data["choices"][0].get("delta") or {}
            if isinstance(delta.get("content"), str):
                parts.append(delta["content"])
    return "".join(parts)


class UvicornThread:
    """Runs an ASGI app with uvicorn on a real loopback socket in a background thread."""

    def __init__(self, app: Any) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True)
        self.base_url = "http://127.0.0.1:%d" % self.port

    def __enter__(self) -> UvicornThread:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.sock.close()


# ---------------------------------------------------------------- base


class ProxyTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.warn = io.StringIO()
        self.log = ProxyLog(self.tmp / "proxy", False, self.warn)
        self.cache = TranslationCache(None)
        self.addCleanup(self.cache.close)

    def server(self, **kwargs: Any) -> FakeOpenAIServer:
        fake = FakeOpenAIServer(**kwargs).start()
        self.addCleanup(fake.close)
        return fake

    def translator_server(self, **kwargs: Any) -> FakeOpenAIServer:
        kwargs.setdefault("responder", translator_reply)
        return self.server(**kwargs)

    def make_site(
        self,
        upstream_url: str,
        translator_url: str,
        translation: dict[str, Any] | None = None,
    ) -> Site:
        section: dict[str, Any] = {"enabled": True, "upstream": {"keepalive_s": 15}}
        for key, value in (translation or {}).items():
            section[key] = value
        return make_site(
            {
                "models": {
                    "strong": {"base_url": upstream_url, "api_key_env": KEY_ENV},
                    "fast": {"base_url": translator_url, "provider_id": "corpfast", "api_key_env": ""},
                },
                "translation": section,
            }
        )

    async def asgi(self, site: Site, *, client: httpx.AsyncClient | None = None, **kwargs: Any) -> Any:
        upstream_client = client or httpx.AsyncClient(trust_env=False)
        self.addAsyncCleanup(upstream_client.aclose)
        app = create_app(site, cache=self.cache, log=self.log, client=upstream_client, user="tester", **kwargs)
        proxy = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy", timeout=60)
        self.addAsyncCleanup(proxy.aclose)
        return proxy

    def records(self) -> list[dict[str, Any]]:
        folder = self.tmp / "proxy"
        lines: list[dict[str, Any]] = []
        for path in sorted(folder.glob("proxy-*.jsonl")):
            for raw in path.read_text(encoding="utf-8").splitlines():
                if raw.strip():
                    lines.append(json.loads(raw))
        return lines

    def wait_records(self, count: int, timeout: float = 5.0) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while True:
            recs = self.records()
            if len(recs) >= count or time.monotonic() > deadline:
                return recs
            time.sleep(0.02)

    @staticmethod
    def chat(content: Any, *, model: str = ALIAS, stream: bool = False, **extra: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": "You are a coding agent."},
                {"role": "user", "content": content},
            ],
            "stream": stream,
        }
        body.update(extra)
        return body


# ---------------------------------------------------------------- parser


class ParseSseTest(unittest.IsolatedAsyncioTestCase):
    async def test_split_anywhere_keeps_raw_bytes(self) -> None:
        wire = b'data: {"a": 1}\n\n: keep-alive\r\n\r\ndata:{"b": "\xed\x95\x9c"}\r\n\r\nevent: x\ndata: [DONE]\n\n'
        for size in (1, 2, 3, 7, len(wire)):

            async def chunks(size: int = size) -> AsyncIterator[bytes]:
                for start in range(0, len(wire), size):
                    yield wire[start : start + size]

            events = [event async for event in parse_sse(chunks())]
            self.assertEqual(b"".join(event.raw for event in events), wire, size)
            self.assertEqual([event.data for event in events], [{"a": 1}, None, {"b": "한"}, None])
            self.assertEqual([event.comment for event in events], [False, True, False, False])
            self.assertEqual([event.done for event in events], [False, False, False, True])

    async def test_unterminated_tail_and_multiline_data(self) -> None:
        events = await events_of(b'data: {"a":\ndata: 2}\n\ndata: {"tail": true}')
        self.assertEqual(events[0].data, {"a": 2})
        self.assertEqual(events[1].data, {"tail": True})
        self.assertTrue(events[1].raw.endswith(b"\n\n"))

    async def test_non_json_data_has_no_payload(self) -> None:
        events = await events_of(b"data: not json\n\n")
        self.assertIsNone(events[0].data)
        self.assertFalse(events[0].done)
        self.assertFalse(events[0].comment)


# ---------------------------------------------------------------- routing and headers


class RoutingTest(ProxyTestCase):
    async def test_passthrough_other_models_and_paths(self) -> None:
        seen: list[httpx.Request] = []
        sse_reply = b'data: {"x": 1}\n\ndata: [DONE]\n\n'

        async def handler(request: httpx.Request) -> httpx.Response:
            await request.aread()
            seen.append(request)
            if request.url.path.endswith("/chat/completions"):
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_reply)
            return httpx.Response(404, json={"error": {"message": "nope"}})

        site = self.make_site("http://up.test/v1", "http://tr.test/v1")
        proxy = await self.asgi(site, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        raw = b'{"model":  "gemma-4-26b",\n "messages": [{"role":"user","content":"\xec\x95\x88\xeb\x85\x95"}], "stream": true}'
        reply = await proxy.post("/v1/chat/completions", content=raw, headers={"content-type": "application/json"})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.content, sse_reply)
        self.assertEqual(seen[0].content, raw)
        self.assertEqual(str(seen[0].url), "http://up.test/v1/chat/completions")

        reply = await proxy.get("/v1/files?limit=2&order=desc")
        self.assertEqual(reply.status_code, 404)
        self.assertEqual(reply.json(), {"error": {"message": "nope"}})
        self.assertEqual(str(seen[1].url), "http://up.test/v1/files?limit=2&order=desc")
        self.assertEqual(seen[1].method, "GET")

        reply = await proxy.request("DELETE", "/other/path", content=b"abc")
        self.assertEqual(str(seen[2].url), "http://up.test/other/path")
        self.assertEqual(seen[2].content, b"abc")

        await proxy.get("/v1/files/a%2Fb%20c?q=x%2Fy")
        self.assertEqual(seen[3].url.raw_path, b"/v1/files/a%2Fb%20c?q=x%2Fy")
        self.assertEqual([r["kind"] for r in self.records()], ["pass"] * 4)

    async def test_passthrough_midstream_failure_aborts(self) -> None:
        async def body() -> AsyncIterator[bytes]:
            yield b'data: {"a": 1}\n\n'
            raise httpx.ReadError("boom")

        async def handler(request: httpx.Request) -> httpx.Response:
            await request.aread()
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

        site = self.make_site("http://up.test/v1", "http://tr.test/v1")
        proxy = await self.asgi(site, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with self.assertRaises(PassthroughAborted):  # ASGITransport re-raises what makes a server drop the socket
            await proxy.post("/v1/chat/completions", json=self.chat("hi", model="other", stream=True))
        self.assertEqual(self.records()[0]["error"], "upstream-midstream:ReadError")

    async def test_health_methods(self) -> None:
        site = self.make_site("http://127.0.0.1:9/v1", "http://127.0.0.1:9/v1")
        proxy = await self.asgi(site)
        head = await proxy.head(HEALTH_PATH)
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.content, b"")
        for method in ("POST", "PUT", "DELETE"):
            reply = await proxy.request(method, HEALTH_PATH)
            self.assertEqual(reply.status_code, 405)
            self.assertEqual(reply.headers["allow"], "GET, HEAD")
            self.assertEqual(reply.json()["error"]["type"], "llmm_proxy")

    async def test_auth_forwarded_and_added(self) -> None:
        upstream = self.server(responder=answering("ok"))
        site = self.make_site(upstream.base_url, "http://127.0.0.1:9/v1")
        proxy = await self.asgi(site)
        with patch.dict("os.environ", {KEY_ENV: "site-key"}):
            await proxy.post(
                "/v1/chat/completions",
                json=self.chat("hello", model="other"),
                headers={"Authorization": "Bearer client-key"},
            )
            await proxy.post("/v1/chat/completions", json=self.chat("hello", model="other"))
        self.assertEqual(upstream.request_headers[0]["authorization"], "Bearer client-key")
        self.assertEqual(upstream.request_headers[1]["authorization"], "Bearer site-key")
        with patch.dict("os.environ", {KEY_ENV: ""}):
            await proxy.post("/v1/chat/completions", json=self.chat("hello", model="other"))
        self.assertNotIn("authorization", upstream.request_headers[2])

    async def test_headers_stripped(self) -> None:
        upstream = self.server(responder=answering("ok"))
        site = self.make_site(upstream.base_url, "http://127.0.0.1:9/v1")
        proxy = await self.asgi(site)
        await proxy.post(
            "/v1/chat/completions",
            json=self.chat("hello", model="other"),
            headers={
                "Connection": "x-drop",
                "X-Drop": "1",
                "Keep-Alive": "timeout=5",
                "TE": "trailers",
                "Trailer": "x-t",
                "Upgrade": "h2c",
                "Proxy-Authorization": "Basic abc",
                "Proxy-Authenticate": "Basic",
                "Accept-Encoding": "gzip, br",
                "X-Custom": "keep",
            },
        )
        seen = upstream.request_headers[0]
        self.assertEqual(seen["host"], "127.0.0.1:%d" % upstream.port)
        self.assertEqual(seen["accept-encoding"], "identity")
        for name in ("x-drop", "keep-alive", "te", "trailer", "upgrade", "proxy-authorization", "proxy-authenticate"):
            self.assertNotIn(name, seen)
        self.assertEqual(seen["x-custom"], "keep")

    async def test_gzip_upstream(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER), gzip=True)
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat("hello", model="other"))
        self.assertEqual(reply.status_code, 200)
        self.assertNotIn("content-encoding", reply.headers)
        self.assertEqual(reply.json()["choices"][0]["message"]["content"], KO_ANSWER)

        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        self.assertNotIn("content-encoding", reply.headers)
        self.assertEqual(content_of(await events_of(reply.content)), KO_ANSWER)

    async def test_models_lists_aliases(self) -> None:
        upstream = self.server()
        site = self.make_site(upstream.base_url, "http://127.0.0.1:9/v1")
        proxy = await self.asgi(site)
        reply = await proxy.get("/v1/models")
        self.assertEqual(reply.status_code, 200)
        entries = {entry["id"]: entry for entry in reply.json()["data"]}
        self.assertIn(STRONG_ID, entries)
        for alias in (ALIAS, INTERNAL):
            self.assertEqual(entries[alias]["max_model_len"], 131072)
            self.assertEqual(entries[alias]["object"], "model")

        failing = self.server(fail_status=503)
        proxy = await self.asgi(self.make_site(failing.base_url, "http://127.0.0.1:9/v1"))
        self.assertEqual((await proxy.get("/v1/models")).status_code, 503)

    async def test_health_payload(self) -> None:
        upstream = self.server(responder=answering("ok"))
        site = self.make_site(upstream.base_url, "http://127.0.0.1:9/v1")
        proxy = await self.asgi(site)
        await proxy.post("/v1/chat/completions", json=self.chat("hello", model="other"))
        payload = (await proxy.get(HEALTH_PATH)).json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["fingerprint"], site.fingerprint)
        self.assertEqual(payload["user"], "tester")
        self.assertEqual(payload["alias"], ALIAS)
        self.assertEqual(payload["internal_alias"], INTERNAL)
        self.assertIs(payload["upstream_ok"], True)
        self.assertIsInstance(payload["version"], str)
        self.assertIsInstance(payload["since"], str)
        self.assertEqual(
            set(payload["counts"]), {"requests", "input_failed", "breaker_open", "remedy_failed", "upstream_errors"}
        )
        self.assertEqual(payload["counts"]["requests"], 1)

    async def test_upstream_connect_failure_is_502(self) -> None:
        site = self.make_site("http://127.0.0.1:9/v1", "http://127.0.0.1:9/v1")
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat("hello", model="other"))
        self.assertEqual(reply.status_code, 502)
        self.assertEqual(reply.json()["error"]["type"], "llmm_proxy")
        self.assertIn("upstream", self.records()[0]["error"])


# ---------------------------------------------------------------- input translation


class InputTest(ProxyTestCase):
    async def test_rewrite_request_shape_input(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        body = self.chat(KO_QUESTION, temperature=0.7, extra_key={"a": 1})
        reply = await proxy.post("/v1/chat/completions", json=body)
        self.assertEqual(reply.status_code, 200)
        sent = upstream.requests[0]
        self.assertEqual(sent["model"], STRONG_ID)
        self.assertEqual(list(sent), ["model", "messages", "stream", "temperature", "extra_key"])
        self.assertTrue(sent["messages"][1]["content"].startswith("Translated "))
        self.assertIn("The user reads Korean.", sent["messages"][0]["content"])
        self.assertTrue(sent["messages"][0]["content"].startswith("You are a coding agent.\n\n"))

    async def test_translator_failure_fails_open(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        for options, reason in (({"fail_status": 500}, "http-500"), ({"delay_s": 1.0}, "timeout")):
            translator = self.translator_server(**options)
            site = self.make_site(upstream.base_url, translator.base_url, {"input": {"timeout_s": 0.3}})
            proxy = await self.asgi(site)
            reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION))
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(user_texts(upstream.requests[-1]), [KO_QUESTION])
            self.assertEqual(self.records()[-1]["input"], "failed:" + reason)
            self.assertIn("(%s)" % reason, self.warn.getvalue())

    async def test_tool_loop_reuses_failed_bytes(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        calls: list[int] = []

        def flaky(body: dict[str, Any]) -> dict[str, Any]:
            calls.append(1)
            if len(calls) == 1:
                return {"choices": []}
            return translator_reply(body)

        translator = self.translator_server(responder=flaky)
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        first = self.chat(KO_QUESTION)
        await proxy.post("/v1/chat/completions", json=first)
        loop = dict(first)
        loop["messages"] = [
            *first["messages"],
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "t", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "결과"},
        ]
        await proxy.post("/v1/chat/completions", json=loop)
        self.assertEqual(len(calls), 1)
        self.assertEqual(user_texts(upstream.requests[0]), [KO_QUESTION])
        self.assertEqual(user_texts(upstream.requests[1]), [KO_QUESTION])
        self.assertEqual(upstream.requests[1]["messages"][2:], loop["messages"][2:])
        self.assertEqual(self.records()[0]["input"], "failed:empty")
        self.assertEqual(self.records()[1]["history_uncached"], 1)

    async def test_breaker_skips_translator(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server(fail_status=500)
        site = self.make_site(upstream.base_url, translator.base_url, {"input": {"breaker_failures": 2}})
        proxy = await self.asgi(site)
        for index in range(3):
            await proxy.post("/v1/chat/completions", json=self.chat("%s 번호 %d" % (KO_QUESTION, index)))
        self.assertEqual(len(translator.request_headers), 2)
        self.assertEqual(self.records()[2]["input"], "failed:circuit-open")
        counts = (await proxy.get(HEALTH_PATH)).json()["counts"]
        self.assertEqual(counts["breaker_open"], 1)
        self.assertEqual(counts["input_failed"], 3)

    async def test_three_turns_stable_bytes(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        turns = [
            KO_QUESTION,
            "두 번째 요청입니다. 실패한 테스트를 고쳐 주세요.",
            "세 번째 요청입니다. 결과를 요약해 주세요.",
        ]
        messages: list[dict[str, Any]] = [{"role": "system", "content": "You are a coding agent."}]
        for turn in turns:
            messages.append({"role": "user", "content": turn})
            await proxy.post("/v1/chat/completions", json={"model": ALIAS, "messages": messages})
            messages.append({"role": "assistant", "content": KO_ANSWER})
        self.assertEqual(len(translator.requests), 3)
        sent = [user_texts(body) for body in upstream.requests]
        self.assertEqual(sent[1][0], sent[0][0])
        self.assertEqual(sent[2][:2], sent[1][:2])
        self.assertTrue(all(not _HANGUL_RE.search(text) for text in sent[2]))
        self.assertEqual(
            [json.dumps(body["messages"][0], ensure_ascii=False) for body in upstream.requests[1:]],
            [json.dumps(upstream.requests[0]["messages"][0], ensure_ascii=False)] * 2,
        )
        self.assertEqual([r["input"] for r in self.records()], ["translated"] * 3)
        self.assertEqual(self.records()[2]["history_replaced"], 2)

    async def test_concurrent_same_text_one_translation(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server(delay_s=0.5)
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        replies = await asyncio.gather(
            proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION)),
            proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION)),
        )
        self.assertEqual([reply.status_code for reply in replies], [200, 200])
        self.assertEqual(len(translator.request_headers), 1)
        self.assertEqual(user_texts(upstream.requests[0]), user_texts(upstream.requests[1]))
        self.assertTrue(user_texts(upstream.requests[0])[0].startswith("Translated "))

    async def test_internal_alias_no_enforcement(self) -> None:
        upstream = self.server(responder=answering(EN_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        first = self.chat("!en " + KO_QUESTION)
        await proxy.post("/v1/chat/completions", json=first)
        internal = {
            "model": INTERNAL,
            "messages": [
                *first["messages"],
                {"role": "assistant", "content": EN_ANSWER},
                {"role": "user", "content": "Summarize the conversation so far in a few short paragraphs please."},
            ],
            "stream": False,
        }
        reply = await proxy.post("/v1/chat/completions", json=internal)
        self.assertEqual(reply.json()["choices"][0]["message"]["content"], EN_ANSWER)
        self.assertEqual(len(translator.requests), 1)
        sent = upstream.requests[1]
        self.assertEqual(sent["model"], STRONG_ID)
        self.assertEqual(sent["messages"][0], {"role": "system", "content": "You are a coding agent."})
        self.assertEqual(user_texts(sent)[0], user_texts(upstream.requests[0])[0])
        record = self.records()[1]
        self.assertEqual(record["kind"], "internal")
        self.assertIsNone(record["answer"])
        self.assertEqual(record["history_replaced"], 1)

    async def test_opt_out_turn(self) -> None:
        upstream = self.server(responder=answering(EN_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat("!en " + KO_QUESTION, stream=True))
        self.assertEqual(content_of(await events_of(reply.content)), EN_ANSWER)
        sent = upstream.requests[0]
        self.assertTrue(user_texts(sent)[0].startswith("Translated "))
        self.assertNotIn("!en", user_texts(sent)[0])
        self.assertEqual(sent["messages"][0]["content"], "You are a coding agent.")
        record = self.records()[0]
        self.assertTrue(record["opt_out"])
        self.assertTrue(record["korean_turn"])
        self.assertEqual(record["answer"], "not-judged:opt-out")
        self.assertEqual(len(translator.requests), 1)

    async def test_odd_message_shapes(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        bodies: list[Any] = [
            {"model": ALIAS},
            {"model": ALIAS, "messages": "안녕하세요 반갑습니다"},
            {"model": ALIAS, "messages": []},
            {"model": ALIAS, "messages": [1, None, "x", {"role": "user"}, {"content": "역할 없음"}]},
            {
                "model": ALIAS,
                "messages": [
                    {"role": "user", "content": None},
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                            {"type": "text"},
                            {"type": "text", "text": 5},
                            "plain",
                            {"type": "text", "text": KO_QUESTION},
                        ],
                    },
                ],
                "n": "2",
                "stream": "yes",
            },
            [{"model": ALIAS}],
        ]
        for body in bodies:
            reply = await proxy.post("/v1/chat/completions", json=body)
            self.assertEqual(reply.status_code, 200, body)
        parts = upstream.requests[4]["messages"][-1]["content"]
        self.assertEqual(parts[0], bodies[4]["messages"][1]["content"][0])
        self.assertEqual(parts[1:4], bodies[4]["messages"][1]["content"][1:4])
        self.assertTrue(parts[4]["text"].startswith("Translated "))
        self.assertEqual(upstream.requests[5], [{"model": ALIAS}])

        bad = await proxy.post("/v1/chat/completions", content=b'{"model": "nemotron-ko", broken')
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.records()[-1]["kind"], "pass")

    async def test_low_hangul_latest_with_korean_history(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        latest = "Please run the failing parser tests in the repository again and report back, 감사"
        body = {
            "model": ALIAS,
            "messages": [
                {"role": "user", "content": KO_QUESTION},
                {"role": "assistant", "content": KO_ANSWER},
                {"role": "user", "content": latest},
            ],
        }
        await proxy.post("/v1/chat/completions", json=body)
        record = self.records()[0]
        self.assertEqual(record["input"], "skipped-low-hangul")
        self.assertEqual(record["history_uncached"], 1)
        self.assertEqual(translator.requests, [])
        self.assertEqual(user_texts(upstream.requests[0])[-1], latest)

    async def test_100kb_korean_input(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        paragraph = (
            "이 문단은 긴 한국어 입력을 시험하기 위한 문장입니다. 번역기는 조각으로 나누어 처리해야 합니다. " * 6
        )
        text = "\n\n".join([paragraph.strip()] * 400)
        self.assertGreaterEqual(len(text.encode("utf-8")), 100 * 1024)
        started = time.monotonic()
        reply = await proxy.post("/v1/chat/completions", json=self.chat(text))
        self.assertEqual(reply.status_code, 200)
        self.assertLess(time.monotonic() - started, 30)
        self.assertGreater(len(translator.requests), 1)
        self.assertFalse(_HANGUL_RE.search(user_texts(upstream.requests[0])[0]))
        self.assertEqual(self.records()[0]["input"], "translated")
        self.assertEqual(self.records()[0]["input_chars"], len(text))


# ---------------------------------------------------------------- answers


class AnswerTest(ProxyTestCase):
    async def test_korean_stream_bytes_identical(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        expected = b"".join(
            b"data: " + json.dumps(chunk, ensure_ascii=False).encode("utf-8") + b"\n\n"
            for chunk in stream_chunks(KO_ANSWER)
        )
        self.assertEqual(reply.content, expected + b"data: [DONE]\n\n")
        self.assertEqual(self.records()[0]["answer"], "korean")

    async def test_english_stream_translated(self) -> None:
        upstream = self.server(responder=answering(EN_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        events = await events_of(reply.content)
        self.assertTrue(content_of(events).startswith("한국어로 옮긴 답변입니다."))
        self.assertTrue(events[-1].done)
        self.assertEqual(data_of(events[-2])["usage"]["total_tokens"], 12)
        self.assertEqual(data_of(events[-3])["choices"][0]["finish_reason"], "stop")
        record = self.records()[0]
        self.assertEqual((record["answer"], record["remedy"]), ("english", "translated"))

    async def test_sse_framing_variants(self) -> None:
        chunks = stream_chunks(KO_ANSWER, pieces=4)
        encoded = [json.dumps(chunk, ensure_ascii=False).encode("utf-8") for chunk in chunks]
        wire = (
            b"data: " + encoded[0] + b"\n\n" + b"data: " + encoded[1] + b"\n\n" + b"data: " + encoded[2] + b"\n\n",
            b"data:" + encoded[3][:9],
            encoded[3][9:] + b"\r",
            b"\n\r\n" + b"data: " + encoded[4] + b"\r\n\r\n",
            b"data: " + encoded[5] + b"\n\ndata: " + encoded[6] + b"\n",
            b"\ndata: [DONE]\n\n",
        )

        async def body() -> AsyncIterator[bytes]:
            for piece in wire:
                yield piece
                await asyncio.sleep(0)

        async def handler(request: httpx.Request) -> httpx.Response:
            await request.aread()
            if request.url.host == "tr.test":
                return httpx.Response(200, json=translator_reply(json.loads(request.content)))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

        site = self.make_site("http://up.test/v1", "http://tr.test/v1")
        proxy = await self.asgi(site, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        self.assertEqual(reply.content, b"".join(wire))
        events = await events_of(reply.content)
        self.assertEqual(len(events), len(chunks) + 1)
        self.assertEqual([event.data for event in events[:-1]], chunks)
        self.assertEqual(self.records()[0]["answer"], "korean")

    async def test_keepalive_steady_stream_while_buffered(self) -> None:
        chunks = stream_chunks(EN_ANSWER * 10, pieces=30)

        async def body() -> AsyncIterator[bytes]:
            for chunk in chunks:
                yield b"data: " + json.dumps(chunk).encode("utf-8") + b"\n\n"
                await asyncio.sleep(0.04)  # a steady token flow, faster than the tick
            yield b"data: [DONE]\n\n"

        async def handler(request: httpx.Request) -> httpx.Response:
            await request.aread()
            if request.url.host == "tr.test":
                return httpx.Response(200, json=translator_reply(json.loads(request.content)))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

        site = self.make_site(
            "http://up.test/v1", "http://tr.test/v1", {"upstream": {"keepalive_s": 0.2}, "answer": {"hold_chars": 20}}
        )
        proxy = await self.asgi(site, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        events = await events_of(reply.content)
        keepalives = sum(1 for event in events if event.comment)
        self.assertGreaterEqual(keepalives, 3)  # about 1.3 s buffered at keepalive_s 0.2
        record = self.records()[0]
        self.assertEqual(record["keepalives"], keepalives)
        self.assertEqual(record["remedy"], "translated")

    async def test_stream_ending_without_done_still_remedied(self) -> None:
        wire = b"".join(
            b"data: " + json.dumps(chunk, ensure_ascii=False).encode("utf-8") + b"\n\n"
            for chunk in stream_chunks(EN_ANSWER)
        )

        async def handler(request: httpx.Request) -> httpx.Response:
            await request.aread()
            if request.url.host == "tr.test":
                return httpx.Response(200, json=translator_reply(json.loads(request.content)))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=wire)

        site = self.make_site("http://up.test/v1", "http://tr.test/v1")
        proxy = await self.asgi(site, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        events = await events_of(reply.content)
        self.assertTrue(content_of(events).startswith("한국어로 옮긴 답변입니다."))
        self.assertTrue(events[-1].done)
        self.assertEqual(data_of(events[-2])["usage"]["total_tokens"], 12)
        self.assertEqual(sum(1 for event in events if event.done), 1)
        self.assertEqual(self.records()[0]["remedy"], "translated")

    async def test_stream_request_upstream_json_error(self) -> None:
        upstream = self.server(responder=lambda body: {"error": {"message": "slow down", "code": 429}}, status=429)
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        self.assertEqual(reply.status_code, 429)
        self.assertEqual(reply.json(), {"error": {"message": "slow down", "code": 429}})
        record = self.records()[0]
        self.assertEqual(record["upstream_status"], 429)
        self.assertIsNone(record["answer"])
        self.assertEqual(record["remedy"], "off")

    async def test_nonstreaming_english_corrected(self) -> None:
        upstream = self.server(responder=answering(EN_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION))
        data = reply.json()
        expected = completion(EN_ANSWER)
        self.assertTrue(data["choices"][0]["message"]["content"].startswith("한국어로 옮긴 답변입니다."))
        self.assertEqual(data["id"], expected["id"])
        self.assertEqual(data["usage"], expected["usage"])
        self.assertEqual(data["choices"][0]["finish_reason"], "stop")
        self.assertEqual(self.records()[0]["remedy"], "translated")

    async def test_n_greater_than_one_not_judged(self) -> None:
        upstream = self.server(responder=answering(EN_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, n=2))
        self.assertEqual(reply.json()["choices"][0]["message"]["content"], EN_ANSWER)
        self.assertEqual(len(translator.requests), 1)
        self.assertTrue(user_texts(upstream.requests[0])[0].startswith("Translated "))
        self.assertEqual(self.records()[0]["answer"], "not-judged:n>1")

    async def test_rewrite_request_shape(self) -> None:
        tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]

        def respond(body: dict[str, Any]) -> list[dict[str, Any]]:
            last = body["messages"][-1]["content"]
            if isinstance(last, str) and last.startswith(REWRITE_PROMPT_START):
                return stream_chunks(KO_ANSWER, chunk_id="chatcmpl-rewrite")
            return stream_chunks(EN_ANSWER)

        upstream = self.server(responder=respond)
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url, {"answer": {"remedy": "rewrite"}})
        proxy = await self.asgi(site)
        body = self.chat(KO_QUESTION, stream=True, tools=tools, chat_template_kwargs={"enable_thinking": True})
        client_headers = {"Authorization": "Bearer client-key", "X-Custom": "client"}
        with patch.dict("os.environ", {KEY_ENV: "site-key"}):
            reply = await proxy.post("/v1/chat/completions", json=body, headers=client_headers)
        events = await events_of(reply.content)
        self.assertEqual(upstream.request_headers[0]["authorization"], "Bearer client-key")
        self.assertEqual(upstream.request_headers[0]["x-custom"], "client")
        self.assertEqual(upstream.request_headers[1]["authorization"], "Bearer site-key")
        self.assertNotIn("x-custom", upstream.request_headers[1])
        self.assertEqual(self.records()[0]["remedy"], "rewritten", self.warn.getvalue())
        self.assertEqual(content_of(events), KO_ANSWER)
        self.assertEqual(len(upstream.requests), 2)
        second = upstream.requests[1]
        self.assertEqual(second["tools"], tools)
        self.assertEqual(second["tool_choice"], "none")
        self.assertIs(second["chat_template_kwargs"]["enable_thinking"], False)
        self.assertEqual(second["messages"][-2], {"role": "assistant", "content": EN_ANSWER})
        self.assertEqual(second["messages"][:-2], upstream.requests[0]["messages"])
        ids = {event.data["id"] for event in events if isinstance(event.data, dict)}
        self.assertEqual(ids, {"chatcmpl-up"})
        self.assertTrue(events[-1].done)
        self.assertEqual(data_of(events[-2])["usage"]["total_tokens"], 12)
        self.assertEqual(self.records()[0]["remedy"], "rewritten")
        self.assertEqual(len(translator.requests), 1)

    async def test_rewrite_nonstream_uses_own_credentials(self) -> None:
        def respond(body: dict[str, Any]) -> dict[str, Any]:
            last = body["messages"][-1]["content"]
            rewrite = isinstance(last, str) and last.startswith(REWRITE_PROMPT_START)
            return completion(KO_ANSWER if rewrite else EN_ANSWER)

        upstream = self.server(responder=respond)
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url, {"answer": {"remedy": "rewrite"}})
        proxy = await self.asgi(site)
        with patch.dict("os.environ", {KEY_ENV: ""}):
            reply = await proxy.post(
                "/v1/chat/completions",
                json=self.chat(KO_QUESTION),
                headers={"Authorization": "Bearer client-key", "X-Custom": "client"},
            )
        self.assertEqual(reply.json()["choices"][0]["message"]["content"], KO_ANSWER)
        self.assertEqual(upstream.request_headers[0]["authorization"], "Bearer client-key")
        self.assertNotIn("authorization", upstream.request_headers[1])
        self.assertNotIn("x-custom", upstream.request_headers[1])
        self.assertIs(upstream.requests[1]["stream"], False)
        self.assertEqual(self.records()[0]["remedy"], "rewritten")

    async def test_rewrite_in_english_falls_back_to_original(self) -> None:
        upstream = self.server(responder=answering(EN_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url, {"answer": {"remedy": "rewrite"}})
        proxy = await self.asgi(site)
        reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        self.assertEqual(content_of(await events_of(reply.content)), EN_ANSWER)
        self.assertTrue(self.records()[0]["remedy"].startswith("failed:"))

    async def test_health_counts_independent_of_notice(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server(fail_status=500)
        for notice in (False, True):
            self.log.counts.clear()
            self.warn.seek(0)
            self.warn.truncate()
            site = self.make_site(upstream.base_url, translator.base_url, {"answer": {"failure_notice": notice}})
            proxy = await self.asgi(site)
            reply = await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
            text = content_of(await events_of(reply.content))
            self.assertEqual(text, (NOTICE_TEXT if notice else "") + KO_ANSWER)
            counts = (await proxy.get(HEALTH_PATH)).json()["counts"]
            self.assertEqual(counts["input_failed"], 1)
            self.assertIn("입력 번역 실패(http-500)", self.warn.getvalue())

    async def test_log_line_fields(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        proxy = await self.asgi(site)
        await proxy.post("/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True))
        record = self.records()[0]
        for key in (
            "ts",
            "rid",
            "ms_total",
            "translate_ms",
            "input_share",
            "input_parts_skipped_payload",
            "history_replaced",
            "history_uncached",
            "answer_share",
            "hold_ms",
            "mid_switch",
            "keepalives",
            "error",
        ):
            self.assertIn(key, record)
        self.assertEqual(record["model"], ALIAS)
        self.assertEqual(record["kind"], "alias")
        self.assertIs(record["stream"], True)
        self.assertEqual(record["path"], "/v1/chat/completions")
        self.assertEqual(record["upstream_status"], 200)
        self.assertIs(record["korean_turn"], True)
        self.assertEqual(record["input"], "translated")
        self.assertEqual(record["input_chars"], len(KO_QUESTION))
        self.assertEqual(record["input_parts_translated"], 1)
        self.assertEqual(record["answer"], "korean")
        self.assertEqual(record["remedy"], "off")
        self.assertEqual(record["input_text_len"], len(KO_QUESTION))
        self.assertNotIn("input_text", record)
        self.assertIsNone(record["error"])


# ---------------------------------------------------------------- disconnects and timing


class _SpyTranslator(Translator):
    cancelled = False

    async def translate_many(self, texts: list[str], direction: Any, deadline: float) -> Any:
        try:
            return await super().translate_many(texts, direction, deadline)
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class StreamSocketTest(ProxyTestCase):
    async def test_slow_first_chunk_over_5s(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER), first_chunk_delay=5.5)
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url)
        app = create_app(site, cache=self.cache, log=self.log, user="tester")
        with UvicornThread(app) as server:
            async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                reply = await client.post(
                    server.base_url + "/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True)
                )
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(content_of(await events_of(reply.content)), KO_ANSWER)

    async def test_keepalive_during_buffer(self) -> None:
        upstream = self.server(responder=answering(EN_ANSWER), chunk_delay=0.25)

        def slow_reply(body: dict[str, Any]) -> dict[str, Any]:
            if body["messages"][0]["content"] == SYSTEM_PROMPTS["en-ko"]:
                time.sleep(0.6)
            return translator_reply(body)

        translator = self.translator_server(responder=slow_reply)
        site = self.make_site(
            upstream.base_url,
            translator.base_url,
            {"upstream": {"keepalive_s": 0.2}, "answer": {"hold_chars": 20}},
        )
        app = create_app(site, cache=self.cache, log=self.log, user="tester")
        with UvicornThread(app) as server:
            async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                async with client.stream(
                    "POST", server.base_url + "/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True)
                ) as reply:
                    events = [event async for event in parse_sse(reply.aiter_bytes())]
        keepalives = [event for event in events if event.comment]
        self.assertGreaterEqual(len(keepalives), 2)
        self.assertTrue(content_of(events).startswith("한국어로 옮긴 답변입니다."))
        self.assertTrue(events[-1].done)
        record = self.wait_records(1)[0]
        self.assertEqual(record["keepalives"], len(keepalives))
        self.assertEqual(record["remedy"], "translated")

    async def test_client_disconnect_cancels(self) -> None:
        upstream = self.server(responder=lambda body: stream_chunks(KO_ANSWER * 3, pieces=40), chunk_delay=0.2)
        translator = self.translator_server()
        site = self.make_site(
            upstream.base_url,
            translator.base_url,
            {"upstream": {"keepalive_s": 0.2}, "answer": {"hold_chars": 100000, "hold_max_s": 60}},
        )
        app = create_app(site, cache=self.cache, log=self.log, user="tester")
        with UvicornThread(app) as server:
            async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                async with client.stream(
                    "POST", server.base_url + "/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True)
                ) as reply:
                    received = b""
                    async for piece in reply.aiter_bytes():
                        received += piece
                        if b"keep-alive" in received:
                            break
            closed = await asyncio.to_thread(upstream.stream_closed.wait, 10)
            self.assertTrue(closed)
            record = self.wait_records(1)[0]
        self.assertEqual(record["error"], "client-disconnected")
        self.assertNotIn(b"\xeb\x84\xa4", received)  # held Korean content never reached the client

    async def test_client_disconnect_cancels_translation(self) -> None:
        upstream = self.server(responder=answering(KO_ANSWER))
        translator = self.translator_server(delay_s=3.0)
        site = self.make_site(upstream.base_url, translator.base_url)
        client = httpx.AsyncClient(trust_env=False)
        self.addAsyncCleanup(client.aclose)
        spy = _SpyTranslator(site.model("fast"), site.translation, client, None)
        app = create_app(site, cache=self.cache, log=self.log, translator=spy, client=client, user="tester")
        body = json.dumps(self.chat(KO_QUESTION, stream=True)).encode("utf-8")
        gone = asyncio.Event()
        sent: list[MutableMapping[str, Any]] = []
        delivered = False

        async def receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/v1/chat/completions",
            "raw_path": b"/v1/chat/completions",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8790),
        }
        started = time.monotonic()
        call = asyncio.create_task(app(scope, receive, send))
        await asyncio.sleep(0.3)
        gone.set()
        await asyncio.wait_for(call, 5)
        self.assertLess(time.monotonic() - started, 2.5)
        for _ in range(100):  # the shared single-flight task is cancelled without being awaited
            if spy.cancelled:
                break
            await asyncio.sleep(0.01)
        self.assertTrue(spy.cancelled)
        self.assertEqual(upstream.requests, [])
        record = self.records()[0]
        self.assertEqual(record["input"], "failed:cancelled")
        self.assertEqual(record["error"], "client-disconnected")

    async def test_upstream_drop_during_hold(self) -> None:
        upstream = self.server(responder=lambda body: stream_chunks(KO_ANSWER * 3, pieces=6), drop_after=3)
        translator = self.translator_server()
        site = self.make_site(upstream.base_url, translator.base_url, {"answer": {"hold_chars": 100000}})
        app = create_app(site, cache=self.cache, log=self.log, user="tester")
        with UvicornThread(app) as server:
            async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                reply = await client.post(
                    server.base_url + "/v1/chat/completions", json=self.chat(KO_QUESTION, stream=True)
                )
            record = self.wait_records(1)[0]
        events = await events_of(reply.content)
        chunks = stream_chunks(KO_ANSWER * 3, pieces=6)
        self.assertEqual([event.data for event in events[:3]], chunks[:3])
        self.assertEqual(data_of(events[3])["error"]["type"], "llmm_proxy")
        self.assertEqual(len(events), 4)
        self.assertTrue(record["error"].startswith("upstream-midstream:"))


if __name__ == "__main__":
    unittest.main()
