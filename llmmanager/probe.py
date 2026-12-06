"""Endpoint capability probes for configured models (see design 5.3)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from llmmanager import httpapi
from llmmanager.site import THINKING_NONE, THINKING_OFF, THINKING_TOGGLE, ModelSpec, Site

STATUS_OK = "ok"
STATUS_FAIL = "fail"
STATUS_WARN = "warn"
STATUS_SKIP = "skip"
TRANSLATION_SECTION = "translation"

_TOOL_PARSE_SUGGESTION = "enable server-side tool-call parsing (vLLM: --enable-auto-tool-choice --tool-call-parser ...)"
_PROBE_TOOL_NAME = "add_numbers"
_PROBE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": _PROBE_TOOL_NAME,
            "description": "Add two integers and return their sum.",
            "parameters": {
                "type": "object",
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "integer"},
                },
                "required": ["a", "b"],
            },
        },
    }
]
# Valid 1x1 white RGB PNG used for multimodal image_url probing.
_TINY_PNG_BASE64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"


@dataclass
class ProbeCheck:
    """Result of one endpoint check."""

    name: str
    status: str
    detail: str
    suggestion: str = ""


def _auth_or_connection_suggestion(spec: ModelSpec, error: httpapi.HttpError) -> str:
    if error.status in (401, 403) or error.message.startswith("invalid API key"):
        if spec.api_key_env:
            return (
                "check environment variable %s (must hold a valid API key without trailing newlines)" % spec.api_key_env
            )
        return "configure api_key_env for models.%s" % spec.alias
    if error.status is None:
        return "check models.%s.base_url (%s) and server availability" % (spec.alias, spec.base_url)
    return ""


def _extract_message(response: dict[str, Any]) -> dict[str, Any] | None:
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    return message if isinstance(message, dict) else None


def _extract_content(message: dict[str, Any] | None) -> str:
    if not message:
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return " ".join(parts).strip()
    return ""


def _extract_reasoning(message: dict[str, Any] | None) -> str:
    if not message:
        return ""
    for field_name in ("reasoning", "reasoning_content"):
        value = message.get(field_name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _check_models(spec: ModelSpec, timeout: int) -> ProbeCheck:
    try:
        entries = httpapi.list_models(spec, timeout=timeout)
    except httpapi.HttpError as exc:
        return ProbeCheck(
            name="models",
            status=STATUS_FAIL,
            detail=str(exc),
            suggestion=_auth_or_connection_suggestion(spec, exc),
        )

    available_ids = [entry["id"] for entry in entries if isinstance(entry.get("id"), str)]
    matched: dict[str, Any] | None = None
    for entry in entries:
        if entry.get("id") == spec.model_id:
            matched = entry
            break

    if matched is None:
        listed = ", ".join(available_ids) if available_ids else "(none)"
        suggestion = (
            "set models.%s.model_id to one of: %s" % (spec.alias, listed)
            if available_ids
            else "verify the model served at %s" % spec.base_url
        )
        return ProbeCheck(
            name="models",
            status=STATUS_FAIL,
            detail="configured model_id %r not found; available: %s" % (spec.model_id, listed),
            suggestion=suggestion,
        )

    server_context = matched.get("max_model_len")
    if isinstance(server_context, int) and not isinstance(server_context, bool) and server_context > 0:
        if spec.context > server_context:
            return ProbeCheck(
                name="models",
                status=STATUS_WARN,
                detail="model %s found, but site context %d exceeds server max_model_len %d"
                % (spec.model_id, spec.context, server_context),
                suggestion="set models.%s.context to %d" % (spec.alias, server_context),
            )
        return ProbeCheck(
            name="models",
            status=STATUS_OK,
            detail="model %s found (max_model_len=%d, site context=%d)" % (spec.model_id, server_context, spec.context),
        )

    return ProbeCheck(
        name="models",
        status=STATUS_WARN,
        detail="model %s found; server does not report its context limit" % spec.model_id,
        suggestion="verify models.%s.context (%d) against the server configuration" % (spec.alias, spec.context),
    )


def _check_chat(spec: ModelSpec, timeout: int) -> ProbeCheck:
    try:
        response = httpapi.chat(
            spec,
            [{"role": "user", "content": "Reply with the single word OK."}],
            max_tokens=64,
            timeout=timeout,
        )
    except httpapi.HttpError as exc:
        return ProbeCheck(
            name="chat",
            status=STATUS_FAIL,
            detail=str(exc),
            suggestion=_auth_or_connection_suggestion(spec, exc),
        )

    message = _extract_message(response)
    if message is None:
        return ProbeCheck(name="chat", status=STATUS_FAIL, detail="response missing choices[0].message")
    content = _extract_content(message)
    if content:
        return ProbeCheck(name="chat", status=STATUS_OK, detail="received content (%d chars)" % len(content))
    reasoning = _extract_reasoning(message)
    if reasoning:
        return ProbeCheck(name="chat", status=STATUS_OK, detail="received reasoning (%d chars)" % len(reasoning))
    return ProbeCheck(name="chat", status=STATUS_FAIL, detail="empty content and reasoning in chat response")


def _check_tools(spec: ModelSpec, timeout: int) -> ProbeCheck:
    try:
        response = httpapi.chat(
            spec,
            [{"role": "user", "content": "Call the add_numbers tool with a=2 and b=3. Do not answer directly."}],
            tools=_PROBE_TOOLS,
            max_tokens=256,
            timeout=timeout,
        )
    except httpapi.HttpError as exc:
        suggestion = _auth_or_connection_suggestion(spec, exc) or _TOOL_PARSE_SUGGESTION
        return ProbeCheck(name="tools", status=STATUS_FAIL, detail=str(exc), suggestion=suggestion)

    message = _extract_message(response)
    if message is None:
        return ProbeCheck(
            name="tools",
            status=STATUS_FAIL,
            detail="response missing choices[0].message",
            suggestion=_TOOL_PARSE_SUGGESTION,
        )

    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list) and tool_calls:
        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            function_obj = call.get("function")
            if not isinstance(function_obj, dict):
                continue
            if function_obj.get("name") != _PROBE_TOOL_NAME:
                continue
            raw_arguments = function_obj.get("arguments")
            if isinstance(raw_arguments, str):
                try:
                    json.loads(raw_arguments)
                except ValueError:
                    return ProbeCheck(
                        name="tools",
                        status=STATUS_FAIL,
                        detail="tool call arguments for %s are not valid JSON" % _PROBE_TOOL_NAME,
                        suggestion=_TOOL_PARSE_SUGGESTION,
                    )
                return ProbeCheck(
                    name="tools",
                    status=STATUS_OK,
                    detail="structured tool call returned for %s" % _PROBE_TOOL_NAME,
                )
        return ProbeCheck(
            name="tools",
            status=STATUS_FAIL,
            detail="tool_calls did not contain a valid call to %s" % _PROBE_TOOL_NAME,
            suggestion=_TOOL_PARSE_SUGGESTION,
        )

    content = _extract_content(message)
    if _PROBE_TOOL_NAME in content or "tool_call" in content.lower():
        detail = "tool call appeared as text in message.content instead of message.tool_calls"
    else:
        detail = "no tool call returned in message.tool_calls"
    return ProbeCheck(
        name="tools",
        status=STATUS_FAIL,
        detail=detail,
        suggestion=_TOOL_PARSE_SUGGESTION,
    )


def _check_thinking(spec: ModelSpec, timeout: int) -> ProbeCheck:
    if spec.thinking == THINKING_NONE:
        return ProbeCheck(name="thinking", status=STATUS_SKIP, detail="thinking mode is 'none'")

    prompt_messages = [{"role": "user", "content": "What is 17 * 23? Answer briefly."}]

    if spec.thinking == THINKING_TOGGLE:
        try:
            response_on = httpapi.chat(
                spec,
                prompt_messages,
                extra={"chat_template_kwargs": {"enable_thinking": True}},
                max_tokens=256,
                timeout=timeout,
            )
            response_off = httpapi.chat(
                spec,
                prompt_messages,
                extra={"chat_template_kwargs": {"enable_thinking": False}},
                max_tokens=256,
                timeout=timeout,
            )
        except httpapi.HttpError as exc:
            return ProbeCheck(
                name="thinking",
                status=STATUS_FAIL,
                detail=str(exc),
                suggestion=_auth_or_connection_suggestion(spec, exc),
            )

        has_on = bool(_extract_reasoning(_extract_message(response_on)))
        has_off = bool(_extract_reasoning(_extract_message(response_off)))
        if has_on and not has_off:
            return ProbeCheck(
                name="thinking",
                status=STATUS_OK,
                detail="reasoning present when enable_thinking=true and absent when false",
            )
        if has_on and has_off:
            detail = "reasoning appeared for both enable_thinking=true and enable_thinking=false"
        elif not has_on and not has_off:
            detail = "no reasoning field appeared for enable_thinking=true or enable_thinking=false"
        else:
            detail = "reasoning was absent for enable_thinking=true but present for enable_thinking=false"
        return ProbeCheck(
            name="thinking",
            status=STATUS_WARN,
            detail=detail,
            suggestion="check server reasoning parser / chat_template_kwargs or adjust models.%s.thinking" % spec.alias,
        )

    if spec.thinking == THINKING_OFF:
        try:
            response_off = httpapi.chat(
                spec,
                prompt_messages,
                extra={"chat_template_kwargs": {"enable_thinking": False}},
                max_tokens=128,
                timeout=timeout,
            )
        except httpapi.HttpError as exc:
            return ProbeCheck(
                name="thinking",
                status=STATUS_FAIL,
                detail=str(exc),
                suggestion=_auth_or_connection_suggestion(spec, exc),
            )

        message_off = _extract_message(response_off)
        content_off = _extract_content(message_off)
        reasoning_off = _extract_reasoning(message_off)
        if reasoning_off:
            return ProbeCheck(
                name="thinking",
                status=STATUS_WARN,
                detail="reasoning appeared even with enable_thinking=false",
                suggestion="verify server chat_template_kwargs.enable_thinking handling",
            )
        if not content_off:
            return ProbeCheck(
                name="thinking",
                status=STATUS_WARN,
                detail="enable_thinking=false returned empty content",
            )
        return ProbeCheck(
            name="thinking",
            status=STATUS_OK,
            detail="content returned without reasoning when enable_thinking=false",
        )

    return ProbeCheck(name="thinking", status=STATUS_SKIP, detail="unsupported thinking mode %r" % spec.thinking)


def _check_image(spec: ModelSpec, timeout: int) -> ProbeCheck:
    if not spec.image_input:
        return ProbeCheck(name="image", status=STATUS_SKIP, detail="image_input is false in site file")

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Describe this image in one word."},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _TINY_PNG_BASE64}},
            ],
        }
    ]
    try:
        response = httpapi.chat(spec, messages, max_tokens=64, timeout=timeout)
    except httpapi.HttpError as exc:
        suggestion = _auth_or_connection_suggestion(spec, exc) or (
            "verify server image support or set models.%s.image_input to false" % spec.alias
        )
        return ProbeCheck(name="image", status=STATUS_FAIL, detail=str(exc), suggestion=suggestion)

    content = _extract_content(_extract_message(response))
    if not content:
        return ProbeCheck(
            name="image",
            status=STATUS_FAIL,
            detail="image request returned HTTP 200 with empty content",
            suggestion="verify server multimodal handling or set models.%s.image_input to false" % spec.alias,
        )
    return ProbeCheck(name="image", status=STATUS_OK, detail="image input accepted (%d chars)" % len(content))


def _check_reasoning_replay(spec: ModelSpec, timeout: int) -> ProbeCheck:
    name = "reasoning_replay"
    if spec.thinking == THINKING_NONE:
        return ProbeCheck(name=name, status=STATUS_SKIP, detail="thinking is none in site file")

    variants: list[tuple[str, dict[str, str]]] = [
        ("reasoning_content", {"reasoning_content": "2+2=4."}),
        ("reasoning", {"reasoning": "2+2=4."}),
        ("reasoning+reasoning_content", {"reasoning": "2+2=4.", "reasoning_content": "2+2=4."}),
    ]
    accepted: dict[str, bool] = {}
    errors: dict[str, str] = {}
    for label, fields in variants:
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": "What is 2+2?"},
            {"role": "assistant", "content": "4", **fields},
            {"role": "user", "content": "Reply with the word OK."},
        ]
        try:
            httpapi.chat(spec, messages, max_tokens=64, timeout=timeout)
        except httpapi.HttpError as exc:
            if exc.status is None or exc.status in (401, 403) or exc.message.startswith("invalid API key"):
                return ProbeCheck(
                    name=name,
                    status=STATUS_FAIL,
                    detail=str(exc),
                    suggestion=_auth_or_connection_suggestion(spec, exc),
                )
            accepted[label] = False
            errors[label] = " ".join(str(exc).split())[:200]
        else:
            accepted[label] = True

    single_ok = [label for label in ("reasoning_content", "reasoning") if accepted[label]]
    both_label = "reasoning+reasoning_content"
    if all(accepted.values()):
        return ProbeCheck(
            name=name,
            status=STATUS_OK,
            detail="replayed reasoning accepted as: %s" % ", ".join(accepted),
        )
    if not single_ok:
        error = errors.get("reasoning_content") or errors.get("reasoning", "")
        return ProbeCheck(
            name=name,
            status=STATUS_WARN,
            detail="server rejects replayed assistant reasoning in every form: %s" % error,
            suggestion="the server rejects replayed reasoning on assistant messages; agents must not replay reasoning at all",
        )
    if not accepted[both_label]:
        return ProbeCheck(
            name=name,
            status=STATUS_WARN,
            detail="accepted only %s; both fields rejected: %s" % (", ".join(single_ok), errors[both_label]),
            suggestion=(
                "the server rejects an assistant message with both reasoning and reasoning_content; "
                "agents must replay only %s (Hermes: see docs/usage-ko.md, troubleshooting)" % single_ok[0]
            ),
        )
    return ProbeCheck(
        name=name,
        status=STATUS_WARN,
        detail="accepted: %s; rejected: %s"
        % (
            ", ".join(label for label, ok in accepted.items() if ok),
            "; ".join("%s (%s)" % (label, errors[label]) for label, ok in accepted.items() if not ok),
        ),
        suggestion="agents should avoid replaying reasoning in the rejected form",
    )


def probe_model(
    spec: ModelSpec,
    *,
    timeout: int = 60,
    progress: Callable[[str], None] | None = None,
) -> list[ProbeCheck]:
    """Run all endpoint probe checks in order for one model without stopping on failure."""
    checks: list[ProbeCheck] = []
    for check_fn in (_check_models, _check_chat, _check_tools, _check_thinking, _check_image, _check_reasoning_replay):
        result = check_fn(spec, timeout)
        checks.append(result)
        if progress is not None:
            progress("%s/%s: %s" % (spec.alias, result.name, result.status))
    return checks


def probe_site(
    site: Site,
    *,
    timeout: int = 60,
    progress: Callable[[str], None] | None = None,
) -> dict[str, list[ProbeCheck]]:
    """Run endpoint probe checks for every model configured in ``site``."""
    results: dict[str, list[ProbeCheck]] = {}
    for alias, spec in site.models.items():
        if progress is not None:
            progress("probing %s (%s)..." % (alias, spec.model_id))
        results[alias] = probe_model(spec, timeout=timeout, progress=progress)
    if site.translation_enabled():
        if progress is not None:
            progress("probing translation...")
        results[TRANSLATION_SECTION] = probe_translation(site, timeout=timeout, progress=progress)
    return results


def probe_translation(
    site: Site,
    *,
    timeout: int = 60,
    progress: Callable[[str], None] | None = None,
) -> list[ProbeCheck]:
    """The translator and the running proxy (design 5.9). A proxy that is not running is not a failure."""
    from llmmanager.translate import check

    checks = [
        ProbeCheck(f.name, f.status, f.detail, f.suggestion) for f in check.translation_findings(site, float(timeout))
    ]
    if progress is not None:
        for item in checks:
            progress("%s/%s: %s" % (TRANSLATION_SECTION, item.name, item.status))
    return checks


def has_failures(results: dict[str, list[ProbeCheck]]) -> bool:
    """Return True when any probe check across any model has status ``fail``."""
    for checks in results.values():
        for check in checks:
            if check.status == STATUS_FAIL:
                return True
    return False


def _ascii_cell(text: str) -> str:
    single_line = " ".join(text.splitlines()).strip()
    return single_line.encode("ascii", errors="replace").decode("ascii")


def _plain_cell(text: str) -> str:
    return " ".join(text.splitlines()).strip()


def format_report(results: dict[str, list[ProbeCheck]]) -> str:
    """Render probe results as a plain ASCII table per model."""
    sections: list[str] = []
    headers = ("check", "status", "detail", "suggestion")
    for alias, checks in results.items():
        # The translation section is Korean text; the console streams never crash on a character they cannot encode.
        fmt = _plain_cell if alias == TRANSLATION_SECTION else _ascii_cell
        rows = [(fmt(c.name), fmt(c.status), fmt(c.detail), fmt(c.suggestion)) for c in checks]
        widths = [len(header) for header in headers]
        for row in rows:
            for index, cell in enumerate(row):
                if len(cell) > widths[index]:
                    widths[index] = len(cell)

        lines = ["Model: %s" % fmt(alias)]
        lines.append(" | ".join(headers[i].ljust(widths[i]) for i in range(len(headers))).rstrip())
        lines.append("-+-".join("-" * widths[i] for i in range(len(headers))))
        for row in rows:
            lines.append(" | ".join(row[i].ljust(widths[i]) for i in range(len(headers))).rstrip())
        sections.append("\n".join(lines))
    return "\n\n".join(sections)
