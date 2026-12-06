"""Checks of the translation setup, shared by ``probe`` and ``proxy --check/--health`` (design 5.3, 5.9).

Standard library only (through ``llmmanager.httpapi``), so ``probe`` works without httpx
when translation is switched off.
"""

from __future__ import annotations

import getpass
import os
import time
from dataclasses import dataclass
from typing import Any

from llmmanager import httpapi
from llmmanager.site import Site
from llmmanager.translate.common import build_request_body
from llmmanager.translate.hangul import hangul_share

HEALTH_PATH = "/llmm/health"  # the value app.HEALTH_PATH has (Shared Contracts)
HERMES_MIN_CONTEXT = 65536

OK = "ok"
FAIL = "fail"
WARN = "warn"
SKIP = "skip"

_PROBE_SENTENCE = "이 파일만 수정하고 다른 파일은 건드리지 마세요."
_CHAT_SENTENCE = "안녕하세요. 한 문장으로 간단히 인사해 주세요."
_CHAT_MIN_TIMEOUT_S = 30.0


@dataclass(frozen=True)
class Finding:
    """One result line: ``status`` is one of ok / fail / warn / skip."""

    name: str
    status: str
    detail: str
    suggestion: str = ""

    def line(self) -> str:
        text = "[%s] %s: %s" % (self.status, self.name, self.detail)
        return text + (" -> %s" % self.suggestion if self.suggestion else "")


def current_user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USERNAME") or os.environ.get("USER") or ""


def proxy_root_url(site: Site) -> str:
    """``http://127.0.0.1:8790`` (the proxy base URL without ``/v1``)."""
    return site.proxy_base_url().removesuffix("/v1")


def _is_off(error: httpapi.HttpError) -> bool:
    # Only a refused connection means nothing listens; a read timeout means something holds the port.
    return error.status is None and error.message.startswith("connection failed")


def fetch_health(site: Site, timeout: float) -> tuple[str, Any]:
    """("off", None) | ("error", reason) | ("ok", health dict)."""
    try:
        data = httpapi.get_json(proxy_root_url(site) + HEALTH_PATH, timeout=timeout)
    except httpapi.HttpError as exc:
        if _is_off(exc):
            return "off", None
        if exc.status is None:
            return "silent", str(exc)
        return "error", str(exc)
    if not isinstance(data, dict) or "fingerprint" not in data:
        return "error", "응답이 번역 프록시의 /llmm/health 형식이 아닙니다"
    return "ok", data


def describe_foreign(health: dict[str, Any]) -> str:
    return "사용자 %s, 사이트 지문 %s" % (health.get("user", "?"), health.get("fingerprint", "?"))


def translator_findings(site: Site, timeout: float = 30.0) -> list[Finding]:
    """Make the translator model translate a short Korean sentence once."""
    spec = site.model(str(site.translation["translator"]))
    # The very request the proxy's Translator sends (same prompt, sampling, temperature and output limit).
    body = build_request_body(spec, dict(site.translation["input"]), _PROBE_SENTENCE, "ko-en")
    started = time.monotonic()
    try:
        response = httpapi.post_json(
            spec.base_url.rstrip("/") + "/chat/completions", body, api_key=spec.api_key(), timeout=timeout
        )
    except httpapi.HttpError as exc:
        return [Finding("translator", FAIL, "번역기 %s 호출 실패: %s" % (spec.model_id, exc))]
    ms = int((time.monotonic() - started) * 1000)
    response = response if isinstance(response, dict) else {}
    choice = (response.get("choices") or [{}])[0]
    choice = choice if isinstance(choice, dict) else {}
    message = choice.get("message")
    message = message if isinstance(message, dict) else {}
    content = message.get("content")
    content = content if isinstance(content, str) else ""
    finish = choice.get("finish_reason")
    thought = "없음"
    if message.get("reasoning") or message.get("reasoning_content"):
        thought = "reasoning 필드에 내용 있음"
    stripped = content.strip()
    if stripped.startswith("<|channel>thought"):
        end = stripped.find("<channel|>")
        body = stripped[len("<|channel>thought") : end] if end >= 0 else stripped
        thought = "빈 블록 있음" if end >= 0 and not body.strip() else "내용 있는 블록 있음"
        stripped = stripped[end + len("<channel|>") :].strip() if end >= 0 else ""
    info = "%d ms, 사고 블록: %s, finish_reason: %s" % (ms, thought, finish)
    if not stripped:
        return [Finding("translator", FAIL, "번역 결과가 비어 있습니다 (%s)" % info)]
    if finish == "length":
        return [
            Finding("translator", FAIL, "출력이 잘렸습니다 (%s)" % info, "translator 모델의 output 한도를 확인하세요")
        ]
    if hangul_share(stripped)[0] >= 0.5:
        return [Finding("translator", WARN, "결과가 영어로 바뀌지 않았습니다 (%s)" % info)]
    return [Finding("translator", OK, "번역 성공: %r (%s)" % (stripped[:80], info))]


def proxy_findings(site: Site, timeout: float = 5.0) -> tuple[bool | None, list[Finding]]:
    """Check the proxy at the listen address. The first value is None when it is not running."""
    state, health = fetch_health(site, timeout)
    address = site.proxy_base_url()
    if state == "off":
        return None, [Finding("proxy", SKIP, "프록시 꺼짐 (%s)" % address)]
    if state == "silent":
        return False, [
            Finding("proxy", WARN, "%s 에서 응답 없음: 포트는 열려 있으나 답하지 않습니다 (%s)" % (address, health))
        ]
    if state == "error":
        return False, [Finding("proxy", WARN, "%s 에 응답하는 것이 이 프록시가 아닙니다: %s" % (address, health))]
    findings: list[Finding] = []
    same = health.get("fingerprint") == site.fingerprint and health.get("user") == current_user()
    if health.get("fingerprint") != site.fingerprint:
        findings.append(
            Finding(
                "proxy",
                WARN,
                "다른 사이트나 낡은 설정의 프록시입니다 (%s)" % describe_foreign(health),
                "render, install 뒤에 프록시를 다시 시작하세요",
            )
        )
    elif health.get("user") != current_user():
        findings.append(Finding("proxy", WARN, "다른 사용자의 프록시입니다 (%s)" % describe_foreign(health)))
    else:
        findings.append(Finding("proxy", OK, "프록시 응답, 지문과 사용자 일치 (%s)" % address))
    findings += _proxy_models(site, timeout)
    findings.append(_proxy_chat(site, max(timeout, _CHAT_MIN_TIMEOUT_S)))
    return same, findings


def _proxy_models(site: Site, timeout: float) -> list[Finding]:
    try:
        data = httpapi.get_json(site.proxy_base_url() + "/models", timeout=timeout)
    except httpapi.HttpError as exc:
        return [Finding("proxy-models", WARN, "/v1/models 실패: %s" % exc)]
    entries = data.get("data") if isinstance(data, dict) else None
    entries = [entry for entry in entries or [] if isinstance(entry, dict)]
    by_id = {entry.get("id"): entry for entry in entries}
    wanted = [str(site.translation["alias"]), str(site.translation["internal_alias"])]
    missing = [name for name in wanted if name not in by_id]
    if missing:
        return [Finding("proxy-models", WARN, "/v1/models에 별칭이 없습니다: %s" % ", ".join(missing))]
    small = []
    for name in wanted:
        length = by_id[name].get("max_model_len")
        if isinstance(length, int) and not isinstance(length, bool) and length < HERMES_MIN_CONTEXT:
            small.append("%s=%d" % (name, length))
    if small:
        return [
            Finding(
                "proxy-models",
                WARN,
                "max_model_len이 64K 미만입니다 (%s): Hermes는 64K 이상을 요구합니다" % ", ".join(small),
            )
        ]
    return [Finding("proxy-models", OK, "별칭 %s 확인" % ", ".join(wanted))]


def _proxy_chat(site: Site, timeout: float) -> Finding:
    payload = {
        "model": site.translation["alias"],
        "messages": [{"role": "user", "content": _CHAT_SENTENCE}],
        "max_tokens": 256,
    }
    try:
        data = httpapi.post_json(site.proxy_base_url() + "/chat/completions", payload, timeout=timeout)
    except httpapi.HttpError as exc:
        return Finding("proxy-chat", WARN, "한국어 요청 실패: %s" % exc)
    try:
        text = data["choices"][0]["message"]["content"] or ""
    except LookupError, TypeError:
        text = ""
    share = hangul_share(text)[0] if text else 0.0
    if share >= float(site.translation["answer"]["min_hangul_share"]):
        return Finding("proxy-chat", OK, "한국어 답이 왔습니다 (한글 비율 %.2f)" % share)
    return Finding("proxy-chat", WARN, "답이 한국어가 아닙니다 (한글 비율 %.2f)" % share)


def translation_findings(site: Site, timeout: float = 30.0) -> list[Finding]:
    """Everything ``probe`` shows for the translation section."""
    _, proxy = proxy_findings(site)
    return translator_findings(site, timeout) + proxy


def check_translator(site: Site, timeout: float = 30.0) -> list[str]:
    return [finding.line() for finding in translator_findings(site, timeout)]


def check_running_proxy(site: Site, timeout: float = 5.0) -> tuple[bool | None, list[str]]:
    """(None when off, else whether fingerprint and user match), with the lines to show."""
    same, findings = proxy_findings(site, timeout)
    return same, [finding.line() for finding in findings]


def health(site: Site, timeout: float = 5.0) -> tuple[bool, str]:
    """``proxy --health``: the running proxy answers and its fingerprint is this site's."""
    state, data = fetch_health(site, timeout)
    address = site.proxy_base_url()
    if state == "off":
        return False, "프록시가 떠 있지 않습니다 (%s)" % address
    if state == "silent":
        return False, "%s 에서 응답 없음: 포트는 열려 있으나 답하지 않습니다 (%s)" % (address, data)
    if state == "error":
        return False, "%s 의 응답이 프록시가 아닙니다: %s" % (address, data)
    if data.get("fingerprint") != site.fingerprint:
        return False, "다른 사이트 또는 낡은 설정의 프록시입니다 (%s)" % describe_foreign(data)
    return True, "프록시 정상 (%s, 사용자 %s, 지문 %s)" % (address, data.get("user", "?"), site.fingerprint[:12])
