"""Minimal OpenAI-compatible HTTP client built on ``urllib`` only."""

from __future__ import annotations

import errno
import http.client
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from llmmanager.errors import LlmManagerError
from llmmanager.site import ModelSpec

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_ERRNO_MESSAGES: dict[int, str] = {
    errno.ECONNREFUSED: "connection refused",
    errno.ECONNRESET: "connection reset by peer",
    errno.ECONNABORTED: "connection aborted",
    errno.ETIMEDOUT: "connection timed out",
    errno.EHOSTUNREACH: "no route to host",
    errno.ENETUNREACH: "network unreachable",
    errno.EPIPE: "broken pipe",
    10051: "network unreachable",
    10053: "connection aborted",
    10054: "connection reset by peer",
    10060: "connection timed out",
    10061: "connection refused",
    10065: "no route to host",
}


class HttpError(LlmManagerError):
    """Raised when an HTTP request fails, times out, or returns non-JSON."""

    def __init__(self, status: int | None, message: str) -> None:
        self.status = status
        self.message = message
        text = "HTTP %d: %s" % (status, message) if status is not None else message
        super().__init__(text)


def _ascii_one_line(text: str) -> str:
    single = " ".join(text.split())
    return single.encode("ascii", errors="replace").decode("ascii")


def _format_error_reason(reason: Any) -> str:
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timed out"
    if isinstance(reason, ConnectionRefusedError):
        return "connection refused"
    if isinstance(reason, ConnectionResetError):
        return "connection reset by peer"
    if isinstance(reason, ConnectionAbortedError):
        return "connection aborted"
    if isinstance(reason, BrokenPipeError):
        return "broken pipe"
    if isinstance(reason, socket.gaierror):
        return "hostname lookup failed"
    if isinstance(reason, ssl.SSLError):
        ssl_reason = getattr(reason, "reason", None)
        if isinstance(ssl_reason, str) and ssl_reason.isascii():
            return "SSL error: %s" % ssl_reason
        return "SSL error"
    if isinstance(reason, OSError):
        for code in (getattr(reason, "winerror", None), getattr(reason, "errno", None)):
            if isinstance(code, int) and code in _ERRNO_MESSAGES:
                return _ERRNO_MESSAGES[code]
        text = str(reason)
        if text and text.isascii():
            return _ascii_one_line(text)
        code = getattr(reason, "winerror", None) or getattr(reason, "errno", None)
        if isinstance(code, int):
            name = errno.errorcode.get(code)
            return "%s (%d)" % (name, code) if name else "OS error %d" % code
        return type(reason).__name__
    text = str(reason)
    if text and text.isascii():
        return _ascii_one_line(text)
    return type(reason).__name__


def _is_loopback(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.startswith("127.")


def _extract_error_detail(body_text: str, fallback: str) -> str:
    if not body_text:
        return fallback
    try:
        parsed = json.loads(body_text)
    except ValueError:
        snippet = body_text.replace("\r", " ").replace("\n", " ").strip()
        return snippet[:200] if snippet else fallback
    if isinstance(parsed, dict):
        error_obj = parsed.get("error")
        if isinstance(error_obj, dict) and isinstance(error_obj.get("message"), str):
            return error_obj["message"]
        if isinstance(error_obj, str):
            return error_obj
        if isinstance(parsed.get("detail"), str):
            return parsed["detail"]
    return body_text.replace("\r", " ").replace("\n", " ").strip()[:200] or fallback


def _request_json(
    method: str,
    url: str,
    *,
    payload: Any = None,
    api_key: str = "",
    timeout: float = 30,
) -> Any:
    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        if "\r" in api_key or "\n" in api_key:
            raise HttpError(None, "invalid API key: contains newline or carriage return")
        try:
            api_key.encode("latin-1")
        except UnicodeEncodeError:
            raise HttpError(None, "invalid API key: contains non-Latin-1 characters") from None
        headers["Authorization"] = "Bearer %s" % api_key
    body_bytes: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload).encode("utf-8")

    try:
        direct = _is_loopback(url)
        request = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
        open_fn = _DIRECT_OPENER.open if direct else urllib.request.urlopen
        with open_fn(request, timeout=timeout) as response:
            status = getattr(response, "status", None)
            raw_bytes = response.read()
    except urllib.error.HTTPError as exc:
        error_text = ""
        try:
            error_text = exc.read(4096).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        finally:
            try:
                exc.close()
            except Exception:
                pass
        detail = _extract_error_detail(error_text, str(exc.reason or "HTTP error"))
        raise HttpError(exc.code, detail) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise HttpError(None, "request timed out after %ss" % timeout) from exc
        raise HttpError(None, "connection failed: %s" % _format_error_reason(exc.reason)) from exc
    except TimeoutError:
        raise HttpError(None, "request timed out after %ss" % timeout) from None
    except (ValueError, UnicodeError) as exc:
        raise HttpError(None, "invalid request URL or header: %s" % _ascii_one_line(str(exc))) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise HttpError(None, "request failed: %s" % _format_error_reason(exc)) from exc

    decoded = raw_bytes.decode("utf-8", errors="replace")
    try:
        return json.loads(decoded)
    except ValueError as exc:
        snippet = decoded.replace("\r", " ").replace("\n", " ").strip()[:200]
        raise HttpError(status, "non-JSON response (%s): %s" % (exc, snippet)) from exc


def get_json(url: str, *, api_key: str = "", timeout: float = 30) -> Any:
    """Send a GET request and return the decoded JSON body."""
    return _request_json("GET", url, api_key=api_key, timeout=timeout)


def post_json(url: str, payload: Any, *, api_key: str = "", timeout: float = 60) -> Any:
    """Send a JSON POST request and return the decoded JSON body."""
    return _request_json("POST", url, payload=payload, api_key=api_key, timeout=timeout)


def list_models(spec: ModelSpec, *, timeout: float = 30) -> list[dict[str, Any]]:
    """Return the ``data`` model list from ``GET {base_url}/models``."""
    url = "%s/models" % spec.base_url.rstrip("/")
    body = get_json(url, api_key=spec.api_key(), timeout=timeout)
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise HttpError(None, "unexpected /models response: expected object with 'data' list")
    return [entry for entry in body["data"] if isinstance(entry, dict)]


def chat(
    spec: ModelSpec,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
    max_tokens: int = 256,
    timeout: float = 120,
) -> dict[str, Any]:
    """Send a chat completion request to ``POST {base_url}/chat/completions``."""
    payload: dict[str, Any] = {
        "model": spec.model_id,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if tools is not None:
        payload["tools"] = tools
    if extra:
        payload.update(extra)
    url = "%s/chat/completions" % spec.base_url.rstrip("/")
    body = post_json(url, payload, api_key=spec.api_key(), timeout=timeout)
    if not isinstance(body, dict):
        raise HttpError(None, "unexpected /chat/completions response: expected JSON object")
    return body
