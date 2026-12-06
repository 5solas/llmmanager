"""Dependency-free fake OpenAI-compatible HTTP server for local tests.

Starts a threaded HTTP server on ``127.0.0.1`` with an ephemeral port and
responds to ``GET /v1/models`` and ``POST /v1/chat/completions`` according to
constructor options. Reusable by unit and end-to-end tests.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEFAULT_MODELS: list[dict[str, Any]] = [
    {"id": "nemotron-3.5-super-vl", "object": "model", "max_model_len": 131072},
    {"id": "gemma-4-26b", "object": "model", "max_model_len": 131072},
]


def _has_image_part(messages: Any) -> bool:
    if not isinstance(messages, list):
        return False
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    return True
    return False


def _first_tool_info(tools: Any) -> tuple:
    if isinstance(tools, list) and tools and isinstance(tools[0], dict):
        func = tools[0].get("function")
        if isinstance(func, dict):
            name = func.get("name") or "tool"
            params = func.get("parameters")
            props = params.get("properties") if isinstance(params, dict) else None
            if isinstance(props, dict) and props:
                args = {key: 1 for key in props}
            else:
                args = {}
            return str(name), args
    return "tool", {}


class FakeOpenAIServer:
    """Context manager running a configurable fake OpenAI server on 127.0.0.1."""

    def __init__(
        self,
        *,
        models: list[dict[str, Any]] | None = None,
        require_key: str = "",
        tool_mode: str = "structured",
        thinking: str = "toggle",
        image_ok: bool = True,
        fail_status: int | None = None,
        reasoning_field: str = "reasoning",
        chat_content: str | None = "OK",
        non_json_body: str | None = None,
        delay_s: float = 0.0,
        reject_dual_reasoning: bool = False,
        reject_any_reasoning: bool = False,
    ) -> None:
        self.reject_dual_reasoning = reject_dual_reasoning
        self.reject_any_reasoning = reject_any_reasoning
        self.models: list[dict[str, Any]] = (
            [dict(entry) for entry in DEFAULT_MODELS] if models is None else [dict(entry) for entry in models]
        )
        self.require_key = require_key or ""
        self.tool_mode = tool_mode
        self.thinking = thinking
        self.image_ok = image_ok
        self.fail_status = fail_status
        self.reasoning_field = reasoning_field
        self.chat_content = chat_content
        self.non_json_body = non_json_body
        self.delay_s = delay_s

        self.requests: list[dict[str, Any]] = []
        self.headers_seen: list[dict[str, str]] = []
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0
        self.base_url: str = ""

    def _replay_error(self, messages: Any) -> str:
        """Return an error message when an assistant message carries rejected reasoning fields."""
        if not isinstance(messages, list):
            return ""
        for message in messages:
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            has_both = "reasoning" in message and "reasoning_content" in message
            has_any = "reasoning" in message or "reasoning_content" in message
            if self.reject_dual_reasoning and has_both:
                return "Failed to deserialize the JSON body: duplicate field reasoning_content"
            if self.reject_any_reasoning and has_any:
                return "unknown field in assistant message"
        return ""

    def start(self) -> FakeOpenAIServer:
        """Start listening on an ephemeral port on 127.0.0.1."""
        owner = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass

            def _send_raw(self, status: int, body: str, content_type: str = "text/plain") -> None:
                raw = body.encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass

            def _preflight(self) -> bool:
                with owner._lock:
                    owner.headers_seen.append({k.lower(): v for k, v in self.headers.items()})
                if owner.delay_s > 0:
                    time.sleep(owner.delay_s)
                if owner.require_key:
                    auth = self.headers.get("Authorization", "")
                    if auth != "Bearer %s" % owner.require_key:
                        self._send_json(401, {"error": {"message": "unauthorized"}})
                        return False
                if owner.fail_status is not None:
                    self._send_json(owner.fail_status, {"error": {"message": "forced error %d" % owner.fail_status}})
                    return False
                if owner.non_json_body is not None:
                    self._send_raw(200, owner.non_json_body)
                    return False
                return True

            def do_GET(self) -> None:
                if not self._preflight():
                    return
                if self.path == "/v1/models":
                    self._send_json(200, {"object": "list", "data": owner.models})
                    return
                self._send_json(404, {"error": {"message": "not found"}})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                if not self._preflight():
                    return
                if self.path != "/v1/chat/completions":
                    self._send_json(404, {"error": {"message": "not found"}})
                    return
                try:
                    body = json.loads(raw.decode("utf-8"))
                except ValueError:
                    self._send_json(400, {"error": {"message": "invalid JSON body"}})
                    return
                with owner._lock:
                    owner.requests.append(body)

                replay_error = owner._replay_error(body.get("messages"))
                if replay_error:
                    self._send_json(400, {"error": {"message": replay_error}})
                    return

                if _has_image_part(body.get("messages")):
                    if not owner.image_ok:
                        self._send_json(400, {"error": {"message": "image input rejected"}})
                        return
                    message: dict[str, Any] = {"role": "assistant", "content": "A tiny white image."}
                elif body.get("tools"):
                    tool_name, tool_args = _first_tool_info(body.get("tools"))
                    if owner.tool_mode == "structured":
                        message = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_fake_1",
                                    "type": "function",
                                    "function": {
                                        "name": tool_name,
                                        "arguments": json.dumps(tool_args),
                                    },
                                }
                            ],
                        }
                    elif owner.tool_mode == "text":
                        message = {
                            "role": "assistant",
                            "content": '<tool_call>{"name": "%s", "arguments": %s}</tool_call>'
                            % (tool_name, json.dumps(tool_args)),
                        }
                    else:
                        message = {
                            "role": "assistant",
                            "content": "No tool was called.",
                        }
                else:
                    message = {"role": "assistant", "content": owner.chat_content}
                    kwargs = body.get("chat_template_kwargs")
                    enable_thinking = kwargs.get("enable_thinking") if isinstance(kwargs, dict) else None
                    if owner.thinking == "toggle":
                        if enable_thinking is True:
                            message[owner.reasoning_field] = "Thinking step by step."
                    elif owner.thinking == "always":
                        message[owner.reasoning_field] = "Always thinking."

                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-fake",
                        "object": "chat.completion",
                        "model": body.get("model", ""),
                        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    },
                )

        class _QuietThreadingServer(ThreadingHTTPServer):
            daemon_threads = True

        self._server = _QuietThreadingServer(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_address[1]
        self.base_url = "http://127.0.0.1:%d/v1" % self.port
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self._thread.start()
        return self

    def close(self) -> None:
        """Stop the server and join its thread."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> FakeOpenAIServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
