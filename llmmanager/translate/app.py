"""Translating proxy ASGI app: routing, input translation, Korean answer enforcement and SSE relay.

Only this module (and translator.py) imports httpx; starlette and uvicorn stay in this module and the
``proxy`` command, so other commands never load them.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import getpass
import json
import logging
import os
import re
import time
import urllib.parse
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine
from datetime import datetime
from functools import partial
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.types import Receive, Scope, Send

from llmmanager import __version__
from llmmanager.site import ModelSpec, Site
from llmmanager.translate.answer import AnswerJudge, judge_text, mid_switch
from llmmanager.translate.cache import TranslationCache, cache_key
from llmmanager.translate.common import (
    DONE,
    KEEPALIVE,
    NOTICE_TEXT,
    Direction,
    PassthroughAborted,
    RequestRecord,
    SseEvent,
    TranslateResult,
    sse_event,
)
from llmmanager.translate.hangul import hangul_share, is_hangul
from llmmanager.translate.log import ProxyLog
from llmmanager.translate.messages import (
    SegmentPlan,
    apply_translations,
    inject_instruction,
    is_structured_request,
    plan_segments,
    strip_opt_out,
)
from llmmanager.translate.translator import Translator

__all__ = ["HEALTH_PATH", "create_app", "parse_sse"]

logger = logging.getLogger(__name__)

HEALTH_PATH = "/llmm/health"
REWRITE_INSTRUCTION = (
    "Rewrite your previous answer in Korean. Keep code, paths, identifiers and commands as they are. "
    "Output only the rewritten answer."
)

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_LINE_END_RE = re.compile(rb"\r\n|\r|\n")
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_DIRECTION: contextvars.ContextVar[Direction] = contextvars.ContextVar("llmm_direction", default="ko-en")


class _ClientGone(Exception):
    """The client connection failed while writing."""


class _UpstreamAborted(Exception):
    """A relayed body broke midway; the client connection must be dropped, not ended cleanly."""


class _ReadFailed:
    def __init__(self, reason: str) -> None:
        self.reason = reason


_EOF = object()


# ---------------------------------------------------------------- SSE parsing


def _event_from_lines(raw: bytes, lines: list[bytes]) -> SseEvent:
    data_lines: list[bytes] = []
    only_comments = True
    for line in lines:
        if line.startswith(b":"):
            continue
        only_comments = False
        field, sep, value = line.partition(b":")
        if not sep:
            value = b""
        elif value.startswith(b" "):
            value = value[1:]
        if field == b"data":
            data_lines.append(value)
    if only_comments:
        return SseEvent(raw=raw, data=None, comment=True)
    if not data_lines:
        return SseEvent(raw=raw, data=None)
    payload = b"\n".join(data_lines)
    if payload.strip() == b"[DONE]":
        return SseEvent(raw=raw, data=None, done=True)
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except ValueError:
        return SseEvent(raw=raw, data=None)
    return SseEvent(raw=raw, data=parsed if isinstance(parsed, dict) else None)


async def parse_sse(chunks: AsyncIterator[bytes]) -> AsyncIterator[SseEvent]:
    """Split a byte stream into SSE events at any chunk boundary; ``raw`` keeps the original bytes.

    Accepts ``\\n``, ``\\r\\n`` and ``\\r`` line ends and ``data:`` with or without a space. A final event
    without its blank line is closed with one so later events cannot run into it.
    """
    buf = b""
    pos = 0
    lines: list[bytes] = []
    async for chunk in chunks:
        if not chunk:
            continue
        buf += chunk
        while True:
            match = _LINE_END_RE.search(buf, pos)
            if match is None or (match.group() == b"\r" and match.end() == len(buf)):
                break  # a lone trailing CR may be the first half of CRLF
            line = buf[pos : match.start()]
            pos = match.end()
            if line:
                lines.append(line)
                continue
            if lines:
                yield _event_from_lines(buf[:pos], lines)
                buf = buf[pos:]
                pos = 0
                lines = []
            # a blank line with no event stays in buf and travels with the next event's raw bytes
    if pos < len(buf):
        tail = buf[pos:].rstrip(b"\r\n")
        if tail:
            lines.append(tail)
    if lines:
        raw = buf
        if not raw.endswith((b"\n\n", b"\r\n\r\n", b"\r\r")):
            raw += b"\n" if raw.endswith((b"\n", b"\r")) else b"\n\n"
        yield _event_from_lines(raw, lines)


# ---------------------------------------------------------------- helpers


def _is_loopback(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in _LOOPBACK or host.startswith("127.")


def _error_body(message: str) -> bytes:
    return json.dumps({"error": {"message": message, "type": "llmm_proxy"}}, ensure_ascii=False).encode("utf-8")


def _reason_of(exc: BaseException) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connect"
    return type(exc).__name__


def _current_user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USER") or os.environ.get("USERNAME") or ""


def _last_user_text(body: dict[str, Any]) -> str:
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return ""
    last = messages[-1]
    if not isinstance(last, dict) or last.get("role") != "user":
        return ""
    content = last.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n\n".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        )
    return ""


def _remember_meta(meta: dict[str, Any], data: dict | None) -> None:
    if isinstance(data, dict):
        for key in ("id", "object", "created", "model"):
            if key not in meta and key in data:
                meta[key] = data[key]


def _delta_content(data: dict | None) -> str:
    if not isinstance(data, dict):
        return ""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return ""
    delta = choices[0].get("delta")
    content = delta.get("content") if isinstance(delta, dict) else None
    return content if isinstance(content, str) else ""


def _content_chunk(meta: dict[str, Any], text: str) -> SseEvent:
    payload = {key: meta[key] for key in ("id", "object", "created", "model") if key in meta}
    payload["choices"] = [{"index": 0, "delta": {"content": text}, "finish_reason": None}]
    return sse_event(payload)


def _is_synth_content(ev: SseEvent) -> bool:
    """A chunk AnswerJudge synthesizes: only ``delta.content`` and no finish reason."""
    data = ev.data
    if not isinstance(data, dict) or set(data) - {"id", "object", "created", "model", "choices"}:
        return False
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return False
    choice = choices[0]
    delta = choice.get("delta")
    return choice.get("finish_reason") is None and isinstance(delta, dict) and set(delta) == {"content"}


class _Batcher:
    """Collects texts asked for in the same loop turn into one ``translate_many`` call (one breaker count)."""

    def __init__(self, run: Callable[[list[str]], Coroutine[Any, Any, dict[str, TranslateResult]]]) -> None:
        self._run = run
        self._waiting: list[str] = []
        self._tasks: dict[str, asyncio.Task[dict[str, TranslateResult]]] = {}
        self._users: dict[asyncio.Task[dict[str, TranslateResult]], int] = {}

    async def get(self, text: str) -> TranslateResult:
        self._waiting.append(text)
        try:
            await asyncio.sleep(0)  # let the other segments of this request register first
        except asyncio.CancelledError:
            if text in self._waiting:
                self._waiting.remove(text)
            raise
        if text not in self._tasks:
            texts, self._waiting = self._waiting, []
            task = asyncio.create_task(self._run(texts))
            for item in texts:
                self._tasks[item] = task
            self._users[task] = len(texts)
        task = self._tasks[text]
        try:
            return (await asyncio.shield(task))[text]
        finally:
            self._users[task] -= 1
            if self._users[task] <= 0 and not task.done():
                task.cancel()


# ---------------------------------------------------------------- app state


class _Proxy:
    def __init__(
        self,
        site: Site,
        cache: TranslationCache,
        log: ProxyLog,
        translator: Translator | None,
        client: httpx.AsyncClient | None,
        user: str | None,
    ) -> None:
        self.site = site
        self.cache = cache
        self.log = log
        self.cfg = site.translation
        self.strong = site.model("strong")
        self.tspec = site.model(str(self.cfg["translator"]))
        self.user = user if user is not None else _current_user()
        self.since = datetime.now().astimezone().isoformat(timespec="seconds")
        self.upstream_ok: bool | None = None
        self._client = client
        self._owned: list[httpx.AsyncClient] = []
        self._translator = translator
        self._cache_warned = False
        if translator is not None:
            translator.on_failure = self._on_translate_failure
        upstream = self.cfg["upstream"]
        connect = float(upstream["connect_timeout_s"])
        read = float(upstream["read_timeout_s"])
        self.timeout = httpx.Timeout(connect=connect, read=read or None, write=connect, pool=connect)
        self.keepalive_s = float(upstream["keepalive_s"])
        self.tick_s = max(0.02, min(0.25, self.keepalive_s / 2))

    # ---- clients

    def _new_client(self, base_url: str) -> httpx.AsyncClient:
        client = httpx.AsyncClient(trust_env=not _is_loopback(base_url), timeout=self.timeout)
        self._owned.append(client)
        return client

    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = self._new_client(self.strong.base_url)
        return self._client

    def translator(self) -> Translator:
        if self._translator is None:
            client = self.client()
            # An app-owned client follows the upstream's proxy-environment rule; give the translator its own
            # when its host differs in loopback-ness. A caller-supplied client is shared as is.
            if client in self._owned and _is_loopback(self.tspec.base_url) != _is_loopback(self.strong.base_url):
                client = self._new_client(self.tspec.base_url)
            self._translator = Translator(self.tspec, self.cfg, client, self.tspec.api_key() or None)
            self._translator.on_failure = self._on_translate_failure
        return self._translator

    async def aclose(self) -> None:
        owned, self._owned = self._owned, []
        for client in owned:
            await client.aclose()

    # ---- warnings, cache

    def _on_translate_failure(self, reason: str) -> None:
        if _DIRECTION.get() == "en-ko":
            self.log.warn("답변 교정 실패(%s) — 영어 원본 전달" % reason)
        else:
            self.log.warn("입력 번역 실패(%s) — 원문 전달" % reason)

    def _cache_failed(self, exc: Exception) -> None:
        logger.debug("translation cache error", exc_info=True)
        if not self._cache_warned:
            self._cache_warned = True
            self.log.warn("번역 캐시 오류(%s) — 캐시 없이 계속" % type(exc).__name__)

    async def cache_get(self, keys: list[str]) -> dict[str, str]:
        try:
            return await self.cache.get_many(keys)
        except Exception as exc:
            self._cache_failed(exc)
            return {}

    async def cache_put(self, key: str, source: str, target: str) -> None:
        try:
            await self.cache.put(key, "ko-en", source, target)
        except Exception as exc:
            self._cache_failed(exc)

    # ---- translation

    async def _translate_many(
        self, texts: list[str], direction: Direction, deadline: float
    ) -> dict[str, TranslateResult]:
        _DIRECTION.set(direction)
        try:
            return await self.translator().translate_many(texts, direction, deadline)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("translator raised", exc_info=True)
            return {text: TranslateResult(ok=False, text=text, reason=_reason_of(exc)) for text in texts}

    async def translate_input(self, texts: list[str]) -> dict[str, TranslateResult]:
        """Translate new latest-message segments: single-flight per key, one batch per request."""
        deadline = time.monotonic() + float(self.cfg["input"]["timeout_s"])
        batcher = _Batcher(partial(self._translate_many, direction="ko-en", deadline=deadline))
        model_id = self.tspec.model_id

        async def make(text: str, key: str) -> TranslateResult:
            result = await batcher.get(text)
            if result.ok:
                await self.cache_put(key, text, result.text)
            return result

        keys = [cache_key("ko-en", model_id, text) for text in texts]
        results = await asyncio.gather(
            *(self.cache.once(key, partial(make, text, key)) for text, key in zip(texts, keys, strict=True))
        )
        return dict(zip(texts, results, strict=True))

    async def translate_answer(self, text: str) -> TranslateResult:
        deadline = time.monotonic() + float(self.cfg["answer"]["timeout_s"])
        return (await self._translate_many([text], "en-ko", deadline))[text]

    # ---- ASGI

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "fingerprint": self.site.fingerprint,
            "user": self.user,
            "alias": self.cfg["alias"],
            "internal_alias": self.cfg["internal_alias"],
            "upstream_ok": self.upstream_ok,
            "since": self.since,
            "counts": {
                name: int(self.log.counts.get(name, 0))
                for name in ("requests", "input_failed", "breaker_open", "remedy_failed", "upstream_errors")
            },
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        await _Exchange(self, scope, receive, send).run()


# ---------------------------------------------------------------- one request


class _Exchange:
    def __init__(self, proxy: _Proxy, scope: Scope, receive: Receive, send: Send) -> None:
        self.proxy = proxy
        self.scope = scope
        self.receive = receive
        self._send = send
        self.gone = asyncio.Event()
        self.started = False
        self.ended = False
        self.translating = False
        self.remedying = False
        self.last_sent = time.monotonic()
        self.path: str = scope.get("path", "") or "/"
        self.method: str = scope.get("method", "GET")
        self.rec = RequestRecord(
            ts=datetime.now().astimezone().isoformat(timespec="milliseconds"),
            rid=uuid.uuid4().hex[:12],
            model="",
            kind="pass",
            stream=False,
            path=self.path,
        )

    # ---- lifecycle

    async def run(self) -> None:
        if self.path == HEALTH_PATH:
            json_type = (b"content-type", b"application/json")
            if self.method not in ("GET", "HEAD"):
                payload = _error_body("method not allowed")
                await self._respond(405, [json_type, (b"allow", b"GET, HEAD")], payload)
            else:
                payload = json.dumps(self.proxy.health(), ensure_ascii=False).encode("utf-8")
                await self._respond(200, [json_type], payload, head=self.method == "HEAD")
            await self._end()
            return
        started = time.monotonic()
        body = await self._read_body()
        if body is None:
            return
        watcher = asyncio.create_task(self._watch())
        work = asyncio.create_task(self._dispatch(body))
        aborted: _UpstreamAborted | None = None
        try:
            await asyncio.wait({watcher, work}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
                self._mark_gone()
            elif work.cancelled():
                self._mark_gone()
            else:
                exc = work.exception()
                if isinstance(exc, _ClientGone):
                    self._mark_gone()
                elif isinstance(exc, _UpstreamAborted):
                    aborted = exc
                elif exc is not None:
                    logger.error("proxy request failed", exc_info=exc)
                    self.proxy.log.warn("프록시 내부 오류(%s)" % type(exc).__name__)
                    self.rec.error = "proxy:%s" % type(exc).__name__
                    with contextlib.suppress(_ClientGone):
                        if not self.started:
                            await self._respond(502, [(b"content-type", b"application/json")], _error_body(str(exc)))
                        await self._end()
                else:
                    with contextlib.suppress(_ClientGone):
                        await self._end()
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            self.rec.ms_total = int((time.monotonic() - started) * 1000)
            await asyncio.to_thread(self.proxy.log.write, self.rec)
        if aborted is not None:
            # Raising after the response started makes the ASGI server drop the connection, so the client
            # sees a truncated body instead of a clean end it would mistake for a complete response.
            raise PassthroughAborted("upstream body failed midway: %s" % aborted) from aborted

    def _mark_gone(self) -> None:
        self.rec.error = "client-disconnected"
        if self.translating:
            self.rec.input = "failed:cancelled"
        if self.remedying:
            self.rec.remedy = "failed:cancelled"

    async def _read_body(self) -> bytes | None:
        parts: list[bytes] = []
        while True:
            message = await self.receive()
            if message["type"] == "http.disconnect":
                return None
            parts.append(message.get("body", b""))
            if not message.get("more_body"):
                return b"".join(parts)

    async def _watch(self) -> None:
        while True:
            message = await self.receive()
            if message["type"] == "http.disconnect":
                self.gone.set()
                return

    # ---- sending

    async def _send_message(self, message: dict[str, Any]) -> None:
        if self.gone.is_set():
            raise _ClientGone()
        try:
            await self._send(message)
        except OSError as exc:
            raise _ClientGone() from exc

    async def _start(self, status: int, headers: list[tuple[bytes, bytes]]) -> None:
        await self._send_message({"type": "http.response.start", "status": status, "headers": headers})
        self.started = True

    async def _body(self, data: bytes) -> None:
        if data:
            await self._send_message({"type": "http.response.body", "body": data, "more_body": True})
            self.last_sent = time.monotonic()

    async def _end(self) -> None:
        if self.started and not self.ended:
            self.ended = True
            await self._send_message({"type": "http.response.body", "body": b"", "more_body": False})

    async def _respond(
        self, status: int, headers: list[tuple[bytes, bytes]], body: bytes, *, head: bool = False
    ) -> None:
        headers = [*headers, (b"content-length", str(len(body)).encode("ascii"))]
        await self._start(status, headers)
        if not head:
            await self._body(body)

    async def _emit(self, events: list[SseEvent]) -> None:
        for event in events:
            await self._body(event.raw)

    # ---- upstream

    def _upstream_url(self) -> str:
        base = self.proxy.strong.base_url.rstrip("/")
        raw_path = self.scope.get("raw_path")
        if isinstance(raw_path, bytes) and raw_path:
            path = raw_path.split(b"?", 1)[0].decode("latin-1")  # keeps %2F and other escapes as sent
        else:
            path = urllib.parse.quote(self.path)
        if path == "/v1" or path.startswith("/v1/"):
            url = base + path[3:]
        else:
            parts = urllib.parse.urlsplit(base)
            url = "%s://%s%s" % (parts.scheme, parts.netloc, path)
        query = self.scope.get("query_string", b"")
        if query:
            url += "?" + query.decode("latin-1")
        return url

    def _request_headers(self) -> list[tuple[str, str]]:
        raw = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in self.scope.get("headers", [])]
        listed = set()
        for name, value in raw:
            if name.lower() == "connection":
                listed.update(token.strip().lower() for token in value.split(","))
        drop = _HOP_BY_HOP | listed | {"host", "content-length", "accept-encoding"}
        headers = [(name, value) for name, value in raw if name.lower() not in drop]
        headers.append(("accept-encoding", "identity"))
        if not any(name.lower() == "authorization" for name, _ in headers):
            key = self.proxy.strong.api_key()
            if key:
                headers.append(("authorization", "Bearer %s" % key))
        return headers

    @staticmethod
    def _own_headers(spec: ModelSpec) -> dict[str, str]:
        """Headers for a request the proxy makes itself: the model's own key, no client headers."""
        headers = {"content-type": "application/json", "accept": "*/*", "accept-encoding": "identity"}
        key = spec.api_key()
        if key:
            headers["authorization"] = "Bearer %s" % key
        return headers

    @staticmethod
    def _response_headers(response: httpx.Response) -> list[tuple[bytes, bytes]]:
        listed = {token.strip().lower() for token in response.headers.get("connection", "").split(",")}
        drop = _HOP_BY_HOP | listed | {"content-length", "content-encoding"}
        return [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in response.headers.multi_items()
            if name.lower() not in drop
        ]

    async def _open(self, method: str, content: bytes, *, path_url: str | None = None) -> httpx.Response | None:
        """Send upstream and return the streaming response; on failure answer 502 and return None."""
        client = self.proxy.client()
        request = client.build_request(
            method,
            path_url or self._upstream_url(),
            content=content,
            headers=self._request_headers(),
            timeout=self.proxy.timeout,
        )
        try:
            response = await client.send(request, stream=True)
        except httpx.HTTPError as exc:
            reason = _reason_of(exc)
            self.proxy.upstream_ok = False
            self.rec.error = "upstream-%s" % reason
            self.proxy.log.warn("상위 오류(%s) — 502 응답" % reason)
            await self._respond(
                502, [(b"content-type", b"application/json")], _error_body("upstream request failed: %s" % reason)
            )
            return None
        self.rec.upstream_status = response.status_code
        self.proxy.upstream_ok = response.status_code < 500
        if response.status_code >= 500:
            self.proxy.log.warn("상위 오류(http-%d)" % response.status_code)
        return response

    async def _relay_raw(self, response: httpx.Response) -> None:
        await self._start(response.status_code, self._response_headers(response))
        try:
            async for chunk in response.aiter_bytes():
                await self._body(chunk)
        except httpx.HTTPError as exc:
            self.rec.error = "upstream-midstream:%s" % _reason_of(exc)
            self.proxy.upstream_ok = False
            self.proxy.log.warn("상위 스트림 중간 실패(%s) — 연결 끊음" % _reason_of(exc))
            raise _UpstreamAborted(_reason_of(exc)) from exc

    # ---- dispatch

    async def _dispatch(self, body: bytes) -> None:
        if self.path == "/v1/models" and self.method == "GET":
            await self._models()
            return
        parsed: Any = None
        if self.path == "/v1/chat/completions" and self.method == "POST":
            with contextlib.suppress(ValueError):
                parsed = json.loads(body)
        if isinstance(parsed, dict):
            model = parsed.get("model")
            self.rec.model = model if isinstance(model, str) else ""
            self.rec.stream = parsed.get("stream") is True
            if model == self.proxy.cfg["alias"]:
                self.rec.kind = "alias"
            elif model == self.proxy.cfg["internal_alias"]:
                self.rec.kind = "internal"
        if self.rec.kind == "pass" or not isinstance(parsed, dict):
            response = await self._open(self.method, body)
            if response is not None:
                try:
                    await self._relay_raw(response)
                finally:
                    await response.aclose()
            return
        await self._chat(parsed)

    async def _models(self) -> None:
        response = await self._open("GET", b"")
        if response is None:
            return
        try:
            if response.status_code != 200:
                await self._relay_raw(response)
                return
            raw = await response.aread()
        finally:
            await response.aclose()
        try:
            data = json.loads(raw)
            entries = data["data"]
            assert isinstance(entries, list)
        except ValueError, KeyError, TypeError, AssertionError:
            await self._respond(200, self._response_headers(response), raw)
            return
        cfg = self.proxy.cfg
        base = next(
            (e for e in entries if isinstance(e, dict) and e.get("id") == self.proxy.strong.model_id),
            {"object": "model"},
        )
        for name in (cfg["alias"], cfg["internal_alias"]):
            entries.append(dict(base, id=name))
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        await self._respond(200, self._response_headers(response), payload)

    # ---- chat completions (alias / internal alias)

    async def _chat(self, parsed: dict[str, Any]) -> None:
        proxy = self.proxy
        answer_cfg: dict[str, Any] = proxy.cfg["answer"]
        body, opt_out = strip_opt_out(parsed)
        plan = plan_segments(body, float(proxy.cfg["input"]["min_hangul_share"]))
        self.rec.korean_turn = plan.korean_turn
        self.rec.opt_out = opt_out
        translations, input_failed = await self._input(body, plan)
        body = apply_translations(body, plan, translations)

        judging = False
        inject = False
        if self.rec.kind == "alias" and answer_cfg.get("enforce"):
            if opt_out:
                self.rec.answer = "not-judged:opt-out"
            elif not plan.korean_turn:
                self.rec.answer = "not-judged:not-korean-turn"
            else:
                inject = True
                n = body.get("n")
                if isinstance(n, int) and not isinstance(n, bool) and n > 1:
                    self.rec.answer = "not-judged:n>1"
                elif is_structured_request(body):
                    self.rec.answer = "not-judged:structured"
                else:
                    judging = True
        if inject:
            body = inject_instruction(body, str(answer_cfg["instruction"]))
        body = dict(body)
        body["model"] = proxy.strong.model_id
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        notice = judging and bool(answer_cfg.get("failure_notice")) and input_failed

        response = await self._open("POST", payload)
        if response is None:
            return
        try:
            content_type = response.headers.get("content-type", "")
            if not 200 <= response.status_code < 300:
                await self._relay_raw(response)
            elif "text/event-stream" in content_type:
                await self._relay_sse(response, body, judging=judging, notice=notice)
            elif judging and not self.rec.stream:
                await self._nonstream(response, body, notice=notice)
            else:
                await self._relay_raw(response)
        finally:
            await response.aclose()

    async def _input(self, body: dict[str, Any], plan: SegmentPlan) -> tuple[dict[str, str], bool]:
        rec = self.rec
        proxy = self.proxy
        rec.input_parts_skipped_payload = plan.parts_skipped_payload
        if not plan.segments:
            if any(is_hangul(ch) for ch in _last_user_text(body)):
                rec.input = "skipped-low-hangul"
            return {}, False
        model_id = proxy.tspec.model_id
        keys = {seg.text: cache_key("ko-en", model_id, seg.text) for seg in plan.segments}
        found = await proxy.cache_get(list(dict.fromkeys(keys.values())))
        translations = {text: found[key] for text, key in keys.items() if key in found}
        history = [seg for seg in plan.segments if not seg.latest]
        rec.history_replaced = sum(1 for seg in history if seg.text in translations)
        rec.history_uncached = len(history) - rec.history_replaced
        latest = list(dict.fromkeys(seg.text for seg in plan.segments if seg.latest))
        if not latest:
            if any(is_hangul(ch) for ch in _last_user_text(body)):
                rec.input = "skipped-low-hangul"
            return translations, False
        rec.input_chars = sum(len(text) for text in latest)
        rec.input_share = round(hangul_share("\n\n".join(latest))[0], 3)
        todo = [text for text in latest if text not in translations]
        failure = ""
        if todo:
            self.translating = True
            started = time.monotonic()
            results = await proxy.translate_input(todo)
            self.translating = False
            rec.translate_ms = int((time.monotonic() - started) * 1000)
            for text in todo:
                result = results[text]
                if result.ok:
                    translations[text] = result.text
                elif not failure:
                    failure = result.reason or "unknown"
        rec.input_parts_translated = sum(1 for seg in plan.segments if seg.latest and seg.text in translations)
        rec.input = "failed:%s" % failure if failure else ("translated" if todo else "cached")
        rec.input_text = "\n\n".join(latest)
        rec.input_en = "\n\n".join(translations.get(text, text) for text in latest)
        return translations, bool(failure)

    # ---- streaming relay

    async def _read_events(self, response: httpx.Response, queue: asyncio.Queue[Any]) -> None:
        try:
            async for event in parse_sse(response.aiter_bytes()):
                await queue.put(event)
        except httpx.HTTPError as exc:
            await queue.put(_ReadFailed(_reason_of(exc)))
            return
        await queue.put(_EOF)

    async def _keepalive_if_idle(self) -> None:
        if time.monotonic() - self.last_sent >= self.proxy.keepalive_s:
            await self._emit([KEEPALIVE])
            self.rec.keepalives += 1

    async def _relay_sse(self, response: httpx.Response, body: dict[str, Any], *, judging: bool, notice: bool) -> None:
        proxy = self.proxy
        await self._start(response.status_code, self._response_headers(response))
        judge = AnswerJudge(proxy.cfg["answer"], notice=notice, now=time.monotonic()) if judging else None
        queue: asyncio.Queue[Any] = asyncio.Queue()
        reader = asyncio.create_task(self._read_events(response, queue))
        meta: dict[str, Any] = {}
        saw_done = False
        try:
            while True:
                holding = judge is not None and judge.is_holding()
                try:
                    item = await asyncio.wait_for(queue.get(), proxy.tick_s if holding else None)
                except TimeoutError:
                    assert judge is not None
                    out = judge.tick(time.monotonic())
                    if out:
                        await self._emit(out)
                    else:
                        await self._keepalive_if_idle()
                    continue
                synthesized = item is _EOF
                if synthesized:
                    if judge is None or saw_done or not judge.is_holding():
                        break
                    item = DONE  # the stream ended without [DONE]: end it for the judge so a remedy still runs
                if isinstance(item, _ReadFailed):
                    self.rec.error = "upstream-midstream:%s" % item.reason
                    proxy.upstream_ok = False
                    proxy.log.warn("상위 스트림 중간 실패(%s)" % item.reason)
                    error = sse_event(
                        {"error": {"message": "upstream stream failed: %s" % item.reason, "type": "llmm_proxy"}}
                    )
                    await self._emit(judge.feed(error, time.monotonic()) if judge is not None else [error])
                    break
                event: SseEvent = item
                _remember_meta(meta, event.data)
                await self._emit(judge.feed(event, time.monotonic()) if judge is not None else [event])
                if judge is not None and judge.is_holding():
                    await self._keepalive_if_idle()  # a steady token flow never hits the timeout branch
                if event.done and not saw_done:
                    saw_done = True
                    if judge is not None and judge.wants_remedy and not self.gone.is_set():
                        await self._remedy_stream(judge, body, meta, notice)
                if synthesized:
                    break
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            if judge is not None:
                self._record_judge(judge)

    def _record_judge(self, judge: AnswerJudge) -> None:
        label = judge.label
        if judge.english_preface_tool_turn:
            label = "english-preface-tool-turn"
        if label is not None:
            self.rec.answer = label
        self.rec.answer_share = None if judge.share is None else round(judge.share, 3)
        self.rec.hold_ms = judge.hold_ms
        self.rec.mid_switch = judge.mid_switch

    async def _await_with_keepalive[T](self, task: asyncio.Task[T]) -> T:
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=self.proxy.tick_s)
                if not task.done():
                    await self._keepalive_if_idle()
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _remedy_stream(
        self, judge: AnswerJudge, body: dict[str, Any], meta: dict[str, Any], notice: bool
    ) -> None:
        text = judge.remedy_text()
        self.rec.answer_text = text
        self.remedying = True
        if self.proxy.cfg["answer"].get("remedy") == "rewrite":
            await self._rewrite_stream(judge, body, meta, notice, text)
            self.remedying = False
            return
        result = await self._await_with_keepalive(asyncio.create_task(self.proxy.translate_answer(text)))
        self.remedying = False
        if result.ok:
            self.rec.remedy = "translated"
            self.rec.answer_ko = result.text
            await self._emit(judge.finish_remedy(result.text))
        else:
            self.rec.remedy = "failed:%s" % (result.reason or "unknown")
            await self._emit(judge.finish_remedy(None))

    def _rewrite_body(self, body: dict[str, Any], text: str) -> dict[str, Any]:
        rewrite = dict(body)
        messages = rewrite.get("messages")
        rewrite["messages"] = [
            *(messages if isinstance(messages, list) else []),
            {"role": "assistant", "content": text},
            {"role": "user", "content": REWRITE_INSTRUCTION},
        ]
        if "tools" in rewrite:
            rewrite["tool_choice"] = "none"
        kwargs = rewrite.get("chat_template_kwargs")
        rewrite["chat_template_kwargs"] = dict(kwargs if isinstance(kwargs, dict) else {}, enable_thinking=False)
        rewrite["stream"] = True
        return rewrite

    async def _rewrite_stream(
        self, judge: AnswerJudge, body: dict[str, Any], meta: dict[str, Any], notice: bool, text: str
    ) -> None:
        """Remedy ``rewrite``: ask the upstream again, hold and judge the rewrite's head, stream it if Korean."""
        proxy = self.proxy
        payload = json.dumps(self._rewrite_body(body, text), ensure_ascii=False).encode("utf-8")
        streaming = False
        korean: list[str] = []
        rewrite_judge = AnswerJudge(dict(proxy.cfg["answer"], remedy="translate"), notice=False, now=time.monotonic())

        async def forward(events: list[SseEvent]) -> str:
            """Emit rewrite content once judged Korean; return a failure reason or ""."""
            nonlocal streaming
            if not streaming:
                label = rewrite_judge.label
                if label is None:
                    return ""  # still holding, or only role/reasoning chunks so far (dropped)
                if label != "korean":
                    return "rewrite-%s" % (label or "empty")
                streaming = True
                if notice:
                    await self._emit([_content_chunk(meta, NOTICE_TEXT)])
            for event in events:
                content = _delta_content(event.data)
                if content:
                    korean.append(content)
                    await self._emit([_content_chunk(meta, content)])
            return ""

        async def run() -> str:
            client = proxy.client()
            request = client.build_request(
                "POST",
                self._upstream_url(),
                content=payload,
                headers=self._own_headers(proxy.strong),
                timeout=proxy.timeout,
            )
            try:
                response = await client.send(request, stream=True)
            except httpx.HTTPError as exc:
                return "rewrite-%s" % _reason_of(exc)
            try:
                if response.status_code != 200 or "text/event-stream" not in response.headers.get("content-type", ""):
                    return "rewrite-http-%d" % response.status_code
                queue: asyncio.Queue[Any] = asyncio.Queue()
                reader = asyncio.create_task(self._read_events(response, queue))
                saw_done = False
                try:
                    while True:
                        try:
                            item = await asyncio.wait_for(queue.get(), proxy.tick_s)
                        except TimeoutError:
                            reason = await forward(rewrite_judge.tick(time.monotonic()))
                            if reason:
                                return reason
                            if not streaming:
                                await self._keepalive_if_idle()
                            continue
                        if isinstance(item, _ReadFailed):
                            return "rewrite-midstream" if streaming else "rewrite-%s" % item.reason
                        if item is _EOF:
                            if saw_done:
                                return ""
                            item = DONE
                        event: SseEvent = item
                        saw_done = saw_done or event.done
                        reason = await forward(rewrite_judge.feed(event, time.monotonic()))
                        if reason:
                            return reason
                        if not streaming:
                            await self._keepalive_if_idle()
                        if saw_done:
                            if not streaming:
                                return "rewrite-%s" % (rewrite_judge.label or "empty")
                            return ""
                finally:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
            finally:
                await response.aclose()

        try:
            async with asyncio.timeout(float(proxy.cfg["answer"]["timeout_s"])):
                reason = await run()
        except TimeoutError:
            reason = "rewrite-midstream" if streaming else "rewrite-timeout"

        if reason == "rewrite-midstream":
            self.rec.remedy = "failed:rewrite-midstream"
            proxy.log.warn("답변 재작성 중간 실패 — 스트림 종료")
            error = sse_event({"error": {"message": "rewrite stream failed", "type": "llmm_proxy"}})
            await self._emit([error])
            return
        if reason:
            self.rec.remedy = "failed:%s" % reason
            proxy.log.warn("답변 교정 실패(%s) — 영어 원본 전달" % reason)
            await self._emit(judge.finish_remedy(None))
            return
        self.rec.remedy = "rewritten"
        self.rec.answer_ko = "".join(korean)
        tail = judge.finish_remedy("")
        while tail and _is_synth_content(tail[0]) and _delta_content(tail[0].data) in ("", NOTICE_TEXT):
            tail.pop(0)
        await self._emit(tail)

    # ---- non-streaming judge

    async def _nonstream(self, response: httpx.Response, body: dict[str, Any], *, notice: bool) -> None:
        proxy = self.proxy
        answer_cfg: dict[str, Any] = proxy.cfg["answer"]
        raw = await response.aread()
        headers = self._response_headers(response)
        try:
            data = json.loads(raw)
            message = data["choices"][0]["message"]
            content = message.get("content")
        except ValueError, KeyError, IndexError, TypeError, AttributeError:
            await self._respond(response.status_code, headers, raw)
            return
        if message.get("tool_calls"):
            self.rec.answer = "tool"
            await self._respond(response.status_code, headers, raw)
            return
        if not isinstance(content, str):
            await self._respond(response.status_code, headers, raw)
            return
        label, share, _letters = judge_text(content, answer_cfg)
        self.rec.answer = label
        self.rec.answer_share = round(share, 3)
        new_content: str | None = None
        if label == "korean":
            self.rec.mid_switch = mid_switch(content, answer_cfg)
        elif label == "english" and answer_cfg.get("remedy") != "none":
            self.rec.answer_text = content
            self.remedying = True
            if answer_cfg.get("remedy") == "rewrite":
                corrected, reason = await self._rewrite_once(body, content)
            else:
                result = await proxy.translate_answer(content)
                corrected, reason = (result.text, "") if result.ok else (None, result.reason or "unknown")
            self.remedying = False
            if corrected is not None:
                new_content = corrected
                self.rec.answer_ko = corrected
                self.rec.remedy = "rewritten" if answer_cfg.get("remedy") == "rewrite" else "translated"
            else:
                self.rec.remedy = "failed:%s" % reason
        if notice and label in ("korean", "english", "none-few-letters"):
            new_content = NOTICE_TEXT + (new_content if new_content is not None else content)
        if new_content is not None:
            message["content"] = new_content
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        await self._respond(response.status_code, headers, raw)

    async def _rewrite_once(self, body: dict[str, Any], text: str) -> tuple[str | None, str]:
        proxy = self.proxy
        rewrite = self._rewrite_body(body, text)
        rewrite["stream"] = False
        client = proxy.client()
        try:
            async with asyncio.timeout(float(proxy.cfg["answer"]["timeout_s"])):
                response = await client.post(
                    self._upstream_url(),
                    content=json.dumps(rewrite, ensure_ascii=False).encode("utf-8"),
                    headers=self._own_headers(proxy.strong),
                    timeout=proxy.timeout,
                )
        except TimeoutError:
            reason = "rewrite-timeout"
        except httpx.HTTPError as exc:
            reason = "rewrite-%s" % _reason_of(exc)
        else:
            if response.status_code != 200:
                reason = "rewrite-http-%d" % response.status_code
            else:
                try:
                    content = response.json()["choices"][0]["message"]["content"]
                except ValueError, KeyError, IndexError, TypeError:
                    content = None
                if isinstance(content, str) and judge_text(content, proxy.cfg["answer"])[0] == "korean":
                    return content, ""
                reason = "rewrite-not-korean"
        proxy.log.warn("답변 교정 실패(%s) — 영어 원본 전달" % reason)
        return None, reason


# ---------------------------------------------------------------- factory


def create_app(
    site: Site,
    *,
    cache: TranslationCache,
    log: ProxyLog,
    translator: Translator | None = None,
    client: httpx.AsyncClient | None = None,
    user: str | None = None,
) -> Starlette:
    """The proxy ASGI app. Clients the app creates itself are closed on lifespan shutdown."""
    proxy = _Proxy(site, cache, log, translator, client, user)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            await proxy.aclose()

    return Starlette(routes=[Mount("", app=proxy)], lifespan=lifespan)
