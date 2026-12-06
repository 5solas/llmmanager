"""A stand-in for a running translation proxy: answers GET /llmm/health and GET /v1/models on 127.0.0.1."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class FakeProxy:
    def __init__(
        self,
        *,
        fingerprint: str,
        user: str,
        models: list[dict[str, Any]] | None = None,
        port: int = 0,
        chat_text: str | None = None,
    ) -> None:
        self.fingerprint = fingerprint
        self.user = user
        self.models = models if models is not None else []
        self.chat_text = chat_text
        self._port = port
        self._server: ThreadingHTTPServer | None = None
        self.port = 0

    def __enter__(self) -> FakeProxy:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path == "/llmm/health":
                    self._send(200, {"ok": True, "fingerprint": owner.fingerprint, "user": owner.user})
                elif self.path == "/v1/models":
                    self._send(200, {"data": owner.models})
                else:
                    self._send(404, {"error": "no"})

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if owner.chat_text is None:
                    self._send(404, {"error": "no"})
                else:
                    self._send(200, {"choices": [{"message": {"content": owner.chat_text}}]})

        self._server = ThreadingHTTPServer(("127.0.0.1", self._port), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
