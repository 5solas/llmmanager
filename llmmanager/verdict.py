"""Parsing the fixed-format endings that agents are asked to produce.

A reviewer ends with::

    REASONS:
    - first reason
    - second reason
    VERDICT: PASS

Agent output may reach us as plain text or still embedded in JSON lines
(where newlines appear as the two characters ``\\n``). Parsing therefore
works on either form: it only looks for the markers.

The output can also contain an echo of the instructions, which show the
format with placeholders such as ``<one reason per line>`` or
``ANSWER: <short answer>``. A marker whose value or reasons are placeholders
is the echoed example, never the agent's answer, and is skipped.
"""

from __future__ import annotations

import re
from typing import List, Optional

from llmmanager.contracts import Verdict

_VERDICT_RE = re.compile(r"VERDICT\s*:\s*[*_`\"']*\s*(PASS|FAIL)\b", re.IGNORECASE)
_REASONS_RE = re.compile(r"REASONS\s*:", re.IGNORECASE)
_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*\S)\s*$")
_PLACEHOLDER_RE = re.compile(r"^[*_`\"'\s]*<[^<>\n]*>[*_`\"'\s.]*$")


def normalize(text: str) -> str:
    """Turn JSON-escaped newlines and quotes into real ones so markers sit on their own lines."""
    if not text:
        return ""
    return text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')


def is_placeholder(value: str) -> bool:
    """True for a format placeholder such as ``<one reason per line>``."""
    return bool(_PLACEHOLDER_RE.match(value or ""))


def _reasons_before(body: str, end: int, start: int) -> List[str]:
    """Bullet lines of the last REASONS block inside ``body[start:end]``."""
    section = body[start:end]
    marks = list(_REASONS_RE.finditer(section))
    if not marks:
        return []
    reasons: List[str] = []
    for line in section[marks[-1].end() :].splitlines():
        found = _BULLET_RE.match(line)
        if found:
            reasons.append(found.group(1).strip())
    return reasons


def parse_verdict(text: str) -> Verdict:
    """Find the agent's last ``VERDICT: PASS|FAIL``.

    A verdict whose reasons are format placeholders is the echoed example and
    is skipped. Without any real verdict the result is a malformed FAIL.
    """
    raw = text or ""
    body = normalize(raw)
    matches = list(_VERDICT_RE.finditer(body))
    for index in range(len(matches) - 1, -1, -1):
        match = matches[index]
        previous_end = matches[index - 1].end() if index > 0 else 0
        reasons = _reasons_before(body, match.start(), previous_end)
        if any(is_placeholder(reason) for reason in reasons):
            continue
        return Verdict(passed=match.group(1).upper() == "PASS", reasons=reasons, raw=raw, well_formed=True)
    return Verdict(passed=False, reasons=[], raw=raw, well_formed=False)


def parse_marker(text: str, marker: str) -> Optional[str]:
    """Value of the last ``MARKER: value`` line (case-insensitive), or None.

    Used for single-line answers such as ``ANSWER: 42`` or ``WINNER: B``.
    Placeholder values (``<short answer>``) are skipped.
    """
    body = normalize(text or "")
    pattern = re.compile(r"^\s*[*_`]*%s[*_`]*\s*:\s*(.*?)\s*$" % re.escape(marker), re.IGNORECASE | re.MULTILINE)
    for found in reversed(pattern.findall(body)):
        if is_placeholder(found):
            continue
        value = found.strip().strip("*_`\"' ")
        # Output embedded in JSON may leave a trailing quote/brace fragment on the line.
        value = re.sub(r"[\"'}\]]+,?$", "", value).strip()
        if value and not is_placeholder(value):
            return value
    return None
