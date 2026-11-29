"""Parsing the fixed-format endings that agents are asked to produce.

A reviewer ends with::

    REASONS:
    - first reason
    - second reason
    VERDICT: PASS

Agent output may reach us as plain text or still embedded in JSON lines
(where newlines appear as the two characters ``\\n``). Parsing therefore
works on either form: it only looks for the markers.
"""

from __future__ import annotations

import re
from typing import List, Optional

from llmmanager.contracts import Verdict

_VERDICT_RE = re.compile(r"VERDICT\s*:\s*[*_`\"']*\s*(PASS|FAIL)\b", re.IGNORECASE)
_REASONS_RE = re.compile(r"REASONS\s*:", re.IGNORECASE)
_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*\S)\s*$")


def normalize(text: str) -> str:
    """Turn JSON-escaped newlines and quotes into real ones so markers sit on their own lines."""
    if not text:
        return ""
    return text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')


def parse_verdict(text: str) -> Verdict:
    """Find the last ``VERDICT: PASS|FAIL``. Without one the verdict is a malformed FAIL."""
    raw = text or ""
    body = normalize(raw)
    matches = list(_VERDICT_RE.finditer(body))
    if not matches:
        return Verdict(passed=False, reasons=[], raw=raw, well_formed=False)
    last = matches[-1]
    passed = last.group(1).upper() == "PASS"

    reasons: List[str] = []
    before = body[: last.start()]
    reason_marks = list(_REASONS_RE.finditer(before))
    if reason_marks:
        for line in before[reason_marks[-1].end() :].splitlines():
            found = _BULLET_RE.match(line)
            if found:
                reasons.append(found.group(1).strip())
    return Verdict(passed=passed, reasons=reasons, raw=raw, well_formed=True)


def parse_marker(text: str, marker: str) -> Optional[str]:
    """Value of the last ``MARKER: value`` line (case-insensitive), or None.

    Used for single-line answers such as ``ANSWER: 42`` or ``WINNER: B``.
    """
    body = normalize(text or "")
    pattern = re.compile(r"^\s*[*_`]*%s[*_`]*\s*:\s*(.*?)\s*$" % re.escape(marker), re.IGNORECASE | re.MULTILINE)
    matches = pattern.findall(body)
    if not matches:
        return None
    value = matches[-1].strip().strip("*_`\"' ")
    # Output embedded in JSON may leave a trailing quote/brace fragment on the line.
    value = re.sub(r"[\"'}\]]+,?$", "", value).strip()
    return value or None
