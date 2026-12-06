"""Types shared by the translation proxy modules (standard library only)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Literal

Direction = Literal["ko-en", "en-ko"]
PROMPT_VERSION = "1"
OPT_OUT_MARKER = "!en "
NOTICE_TEXT = "[번역 실패: 원문 전달]\n\n"

# Hangul syllables, Jamo, compatibility Jamo, Jamo Extended-A and -B.
HANGUL_RANGES: tuple[tuple[int, int], ...] = (
    (0xAC00, 0xD7A3),
    (0x1100, 0x11FF),
    (0x3130, 0x318F),
    (0xA960, 0xA97F),
    (0xD7B0, 0xD7FF),
)

_TEXT_FIELDS = ("input_text", "input_en", "answer_text", "answer_ko")


@dataclass(frozen=True)
class TranslateResult:
    ok: bool
    text: str  # the translation on success, the original on failure
    reason: str = ""  # "timeout" | "http-<code>" | "connect" | "empty" | "placeholder" | "language" | ...
    ms: int = 0


@dataclass
class RequestRecord:
    """One proxy request, one log line."""

    ts: str
    rid: str
    model: str
    kind: str
    stream: bool
    path: str
    upstream_status: int | None = None
    ms_total: int = 0
    korean_turn: bool = False
    opt_out: bool = False
    input: str = "none"
    input_share: float | None = None
    input_chars: int = 0
    translate_ms: int = 0
    input_parts_translated: int = 0
    input_parts_skipped_payload: int = 0
    history_replaced: int = 0
    history_uncached: int = 0
    answer: str | None = None
    answer_share: float | None = None
    hold_ms: int | None = None
    remedy: str = "off"
    mid_switch: bool = False
    keepalives: int = 0
    error: str | None = None
    input_text: str | None = None
    input_en: str | None = None
    answer_text: str | None = None
    answer_ko: str | None = None

    def to_json(self, log_text: bool) -> str:
        """One JSON line. Without ``log_text`` the texts become ``<name>_len`` and ``<name>_sha``."""
        data = asdict(self)
        for name in _TEXT_FIELDS:
            value = data.pop(name)
            if value is None:
                continue
            if log_text:
                data[name] = value
            else:
                data[name + "_len"] = len(value)
                data[name + "_sha"] = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
        return json.dumps(data, ensure_ascii=False)


@dataclass(frozen=True)
class SseEvent:
    raw: bytes  # the bytes to send to the client, blank line included
    data: dict | None  # parsed JSON; None for [DONE] and comments
    done: bool = False  # data: [DONE]
    comment: bool = False  # a ":" comment line


def sse_event(data: dict) -> SseEvent:
    """A synthesized event."""
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return SseEvent(raw=b"data: " + body + b"\n\n", data=data)


KEEPALIVE = SseEvent(raw=b": keep-alive\n\n", data=None, comment=True)
DONE = SseEvent(raw=b"data: [DONE]\n\n", data=None, done=True)
