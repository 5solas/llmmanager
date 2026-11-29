"""Minimal OpenAI-compatible HTTP client built on ``urllib`` only."""

from __future__ import annotations

import http.client
import json
import socket
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from llmmanager.errors import LlmManagerError
from llmmanager.site import ModelSpec


class HttpError(LlmManagerError):
    """Raised when an HTTP request fails, times out, or returns non-JSON."""

    def __init__(self, status: Optional[int], message: str) -> None:
        self.status = status
        self.message = message
        text = "HTTP %d: %s" % (status, message) if status is not None else message
        super().__init__(text)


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
    headers: Dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer %s" % api_key
    body_bytes: Optional[bytes] = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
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
        raise HttpError(exc.code, detail)
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise HttpError(None, "request timed out after %ss" % timeout)
        raise HttpError(None, "connection failed: %s" % exc.reason)
    except (TimeoutError, socket.timeout):
        raise HttpError(None, "request timed out after %ss" % timeout)
    except (OSError, http.client.HTTPException) as exc:
        raise HttpError(None, "request failed: %s" % exc)

    decoded = raw_bytes.decode("utf-8", errors="replace")
    try:
        return json.loads(decoded)
    except ValueError as exc:
        snippet = decoded.replace("\r", " ").replace("\n", " ").strip()[:200]
        raise HttpError(status, "non-JSON response (%s): %s" % (exc, snippet))


def get_json(url: str, *, api_key: str = "", timeout: float = 30) -> Any:
    """Send a GET request and return the decoded JSON body."""
    return _request_json("GET", url, api_key=api_key, timeout=timeout)


def post_json(url: str, payload: Any, *, api_key: str = "", timeout: float = 60) -> Any:
    """Send a JSON POST request and return the decoded JSON body."""
    return _request_json("POST", url, payload=payload, api_key=api_key, timeout=timeout)


def list_models(spec: ModelSpec, *, timeout: float = 30) -> List[Dict[str, Any]]:
    """Return the ``data`` model list from ``GET {base_url}/models``."""
    url = "%s/models" % spec.base_url.rstrip("/")
    body = get_json(url, api_key=spec.api_key(), timeout=timeout)
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise HttpError(None, "unexpected /models response: expected object with 'data' list")
    return [entry for entry in body["data"] if isinstance(entry, dict)]


def chat(
    spec: ModelSpec,
    messages: List[Dict[str, Any]],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    extra: Optional[Dict[str, Any]] = None,
    max_tokens: int = 256,
    timeout: float = 120,
) -> Dict[str, Any]:
    """Send a chat completion request to ``POST {base_url}/chat/completions``."""
    payload: Dict[str, Any] = {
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
