"""Unit tests for streaming and proxy-test options on FakeOpenAIServer."""

from __future__ import annotations

import gzip
import json
import time
import unittest
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

import httpx

from tests.fakes.fake_openai_server import FakeOpenAIServer


def _chunk(content: str, finish_reason: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-stream-1",
        "object": "chat.completion.chunk",
        "choices": [
            {
                "index": 0,
                "delta": {"content": content},
                "finish_reason": finish_reason,
            }
        ],
    }


class FakeServerStreamTest(unittest.TestCase):
    def test_chat_stream_emits_sse_and_done(self) -> None:
        chunks = [
            _chunk("안녕"),
            _chunk("하세요", finish_reason="stop"),
            {"id": "chatcmpl-stream-1", "object": "chat.completion.chunk", "choices": [], "usage": {"total_tokens": 5}},
        ]
        with FakeOpenAIServer(chat_stream=chunks) as server:
            with httpx.Client() as client:
                response = client.post(
                    server.base_url + "/chat/completions",
                    json={
                        "model": "nemotron-3.5-super-vl",
                        "messages": [{"role": "user", "content": "hi"}],
                        "stream": True,
                    },
                )
            self.assertEqual(response.status_code, 200)
            self.assertIn("text/event-stream", response.headers.get("content-type", ""))
            raw_events = [block for block in response.text.split("\n\n") if block]
            self.assertEqual(len(raw_events), 4)
            self.assertTrue(all(block.startswith("data: ") for block in raw_events))
            self.assertEqual(json.loads(raw_events[0].removeprefix("data: ")), chunks[0])
            self.assertEqual(json.loads(raw_events[1].removeprefix("data: ")), chunks[1])
            self.assertEqual(json.loads(raw_events[2].removeprefix("data: ")), chunks[2])
            self.assertEqual(raw_events[3], "data: [DONE]")

    def test_first_chunk_delay_and_chunk_delay(self) -> None:
        chunks = [_chunk("a"), _chunk("b", finish_reason="stop")]
        with FakeOpenAIServer(chat_stream=chunks, first_chunk_delay=0.12, chunk_delay=0.06) as server:
            start = time.monotonic()
            with httpx.Client() as client:
                with client.stream(
                    "POST",
                    server.base_url + "/chat/completions",
                    json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                ) as response:
                    lines = [line for line in response.iter_lines() if line]
            elapsed = time.monotonic() - start
            self.assertGreaterEqual(elapsed, 0.16)
            self.assertEqual(lines[-1], "data: [DONE]")

    def test_gzip_response_header_and_body(self) -> None:
        with FakeOpenAIServer(chat_content="compressed hello", gzip=True) as server:
            req = urllib_request.Request(
                server.base_url + "/chat/completions",
                data=json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Accept-Encoding": "gzip"},
                method="POST",
            )
            with urllib_request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.headers.get("Content-Encoding"), "gzip")
                raw = resp.read()
            decoded = json.loads(gzip.decompress(raw).decode("utf-8"))
            self.assertEqual(decoded["choices"][0]["message"]["content"], "compressed hello")

        # Streaming with gzip also sets Content-Encoding: gzip and decompresses cleanly via httpx
        with FakeOpenAIServer(chat_stream=[_chunk("hello", finish_reason="stop")], gzip=True) as server:
            with httpx.Client() as client:
                response = client.post(
                    server.base_url + "/chat/completions",
                    json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                )
            self.assertEqual(response.headers.get("content-encoding"), "gzip")
            self.assertIn("data: [DONE]", response.text)
            self.assertIn("hello", response.text)

    def test_drop_after_cuts_connection_after_n_chunks(self) -> None:
        chunks = [_chunk("1"), _chunk("2"), _chunk("3"), _chunk("4", finish_reason="stop")]
        with FakeOpenAIServer(chat_stream=chunks, drop_after=2) as server:
            received: list[str] = []
            with httpx.Client() as client:
                with self.assertRaises(httpx.RemoteProtocolError):
                    with client.stream(
                        "POST",
                        server.base_url + "/chat/completions",
                        json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                    ) as response:
                        for line in response.iter_lines():
                            if line.startswith("data: "):
                                received.append(line)
            self.assertEqual(len(received), 2)
            self.assertNotIn("data: [DONE]", received)

    def test_error_event_after_emits_error_and_stops(self) -> None:
        chunks = [_chunk("1"), _chunk("2"), _chunk("3", finish_reason="stop")]
        with FakeOpenAIServer(chat_stream=chunks, error_event_after=1) as server:
            with httpx.Client() as client:
                response = client.post(
                    server.base_url + "/chat/completions",
                    json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                )
            data_lines = [line for line in response.text.splitlines() if line.startswith("data: ")]
            self.assertEqual(len(data_lines), 2)
            self.assertEqual(json.loads(data_lines[0].removeprefix("data: "))["choices"][0]["delta"]["content"], "1")
            error_payload = json.loads(data_lines[1].removeprefix("data: "))
            self.assertIn("error", error_payload)
            self.assertNotIn("data: [DONE]", data_lines)

    def test_responder_varies_by_model_and_records_request_headers(self) -> None:
        def route_by_model(body: dict[str, Any]) -> dict[str, Any] | list[dict[str, Any]]:
            model = body.get("model")
            if model == "gemma-4-26b":
                return {
                    "id": "chatcmpl-tr",
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": "EN: hello"}, "finish_reason": "stop"}
                    ],
                }
            return [_chunk("streamed from " + str(model), finish_reason="stop")]

        with FakeOpenAIServer(responder=route_by_model) as server:
            with httpx.Client() as client:
                tr_resp = client.post(
                    server.base_url + "/chat/completions",
                    headers={"X-Custom-Trace": "trace-1", "Authorization": "Bearer tok"},
                    json={"model": "gemma-4-26b", "messages": [{"role": "user", "content": "안녕"}]},
                )
                main_resp = client.post(
                    server.base_url + "/chat/completions",
                    headers={"X-Custom-Trace": "trace-2"},
                    json={
                        "model": "nemotron-3.5-super-vl",
                        "messages": [{"role": "user", "content": "hello"}],
                        "stream": True,
                    },
                )

            self.assertEqual(tr_resp.json()["choices"][0]["message"]["content"], "EN: hello")
            self.assertIn("streamed from nemotron-3.5-super-vl", main_resp.text)
            self.assertIn("data: [DONE]", main_resp.text)

            self.assertEqual(len(server.request_headers), 2)
            self.assertEqual(server.request_headers[0].get("x-custom-trace"), "trace-1")
            self.assertEqual(server.request_headers[0].get("authorization"), "Bearer tok")
            self.assertEqual(server.request_headers[1].get("x-custom-trace"), "trace-2")
            self.assertEqual(len(server.requests), 2)

    def test_stream_closed_event_set_when_client_disconnects(self) -> None:
        chunks = [_chunk("chunk-%d " % index * 50) for index in range(200)]
        with FakeOpenAIServer(chat_stream=chunks, chunk_delay=0.01) as server:
            self.assertFalse(server.stream_closed.is_set())
            with httpx.Client() as client:
                with client.stream(
                    "POST",
                    server.base_url + "/chat/completions",
                    json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                ) as response:
                    iterator = response.iter_lines()
                    first_line = next(iterator)
                    self.assertTrue(first_line.startswith("data: "))
                # Exiting the stream context closes the client socket mid-stream.
            self.assertTrue(server.stream_closed.wait(timeout=3.0))

    def test_status_option_overrides_response_status(self) -> None:
        with FakeOpenAIServer(status=503) as server:
            req = urllib_request.Request(
                server.base_url + "/chat/completions",
                data=json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib_error.HTTPError) as ctx:
                urllib_request.urlopen(req, timeout=5)
            try:
                self.assertEqual(ctx.exception.code, 503)
            finally:
                ctx.exception.close()

    def test_chat_stream_callable_builds_chunks_from_request(self) -> None:
        def make_chunks(body: dict[str, Any]) -> list[dict[str, Any]]:
            model = str(body.get("model", ""))
            return [_chunk("hello " + model, finish_reason="stop")]

        with FakeOpenAIServer(chat_stream=make_chunks) as server:
            with httpx.Client() as client:
                response = client.post(
                    server.base_url + "/chat/completions",
                    json={"model": "demo-model", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                )
            self.assertIn("hello demo-model", response.text)
            self.assertIn("data: [DONE]", response.text)


if __name__ == "__main__":
    unittest.main()
