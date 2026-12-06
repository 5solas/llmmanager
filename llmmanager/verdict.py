"""Parsing the fixed-format endings that agents are asked to produce.

A reviewer ends with::

    REASONS:
    - first reason
    - second reason
    VERDICT: PASS

Agent output may reach us as plain text or still embedded in JSON lines
(where newlines appear as the two characters ``\\n``). Parsing therefore
works on either form: a line that is a JSON value is replaced by the texts
it carries, and escapes that are left are turned into real line breaks.

A verdict counts only when it stands alone on its line and nothing but
blank lines follows the last verdict line: the reply must END with it. A
verdict named inside a sentence, or followed by more text, is a broken
format.

The output can also contain an echo of the instructions, which show the
format with placeholders such as ``<one reason per line>`` or
``ANSWER: <short answer>``. A marker whose value is a placeholder, or a
verdict whose reasons are nothing but placeholders, is the echoed example,
never the agent's answer, and is skipped.
"""

from __future__ import annotations

import json
import re
from typing import Any

from llmmanager.contracts import Verdict

_NO_LETTER = r"(?:(?![^\W\d_]).)*?"  # a line prefix: line numbers, quote marks, emphasis
_NO_WORD = r"(?:(?![^\W_]).)*"  # a line ending: emphasis, punctuation, the tail of a JSON string
_VERDICT_RE = re.compile(r"VERDICT\s*:\s*[*_`\"']*\s*(PASS|FAIL)(?![^\W_])", re.IGNORECASE)
_VERDICT_LINE_RE = re.compile(r"^%s%s%s$" % (_NO_LETTER, _VERDICT_RE.pattern, _NO_WORD), re.IGNORECASE)
_REASONS_RE = re.compile(r"REASONS\s*:", re.IGNORECASE)

# The English tokens the harness parsers look for. The Korean-answer rule lists them as "keep in English".
VERDICT_TOKENS = ("VERDICT: PASS", "VERDICT: FAIL")
REASONS_TOKEN = "REASONS:"
VERDICT_WORDS = ("PASS", "FAIL")
ANSWER_MARKER = "ANSWER"
WINNER_MARKER = "WINNER"
_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*\S)\s*$")
_PLACEHOLDER_RE = re.compile(r"^[*_`\"'\s]*<[^<>\n]*>[*_`\"'\s.,\\]*$")
# A bullet that holds only a placeholder, behind any prefix an echoed brief may carry.
_ECHO_BULLET_RE = re.compile(r"^%s(?:[-*•]|\d+[.)])\s+[*_`\"']*<[^<>]*>%s$" % (_NO_LETTER, _NO_WORD))
_HAS_WORD_RE = re.compile(r"[^\W_]")
_MARKER_START_RE = re.compile(r"[*_`]*[A-Za-z]{2,}[*_`]*\s*:(?!//)")


def normalize(text: str) -> str:
    """Turn JSON-escaped newlines and quotes into real ones so markers sit on their own lines."""
    if not text:
        return ""
    return text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')


def is_placeholder(value: str) -> bool:
    """True for a format placeholder such as ``<one reason per line>``."""
    return bool(_PLACEHOLDER_RE.match(value or ""))


def _collect_strings(node: Any, found: list[str]) -> None:
    if isinstance(node, str):
        found.append(node)
    elif isinstance(node, dict):
        for value in node.values():
            _collect_strings(value, found)
    elif isinstance(node, list):
        for value in node:
            _collect_strings(value, found)


def _is_said_text(value: str) -> bool:
    """True for a JSON string that holds text; ids, type names and time stamps are single tokens."""
    stripped = value.strip()
    return bool(re.search(r"\s", stripped) or _MARKER_START_RE.match(stripped))


def _plain(text: str) -> str:
    """Agent output as plain text: each line that is a JSON value becomes the texts inside it."""
    lines: list[str] = []
    for line in (text or "").split("\n"):
        stripped = line.strip()
        if stripped[:1] in ("{", "["):
            try:
                node = json.loads(stripped)
            except ValueError:
                pass
            else:
                found: list[str] = []
                _collect_strings(node, found)
                lines.extend(value for value in found if _is_said_text(value))
                continue
        lines.append(line)
    return normalize("\n".join(lines))


def _reason_block(lines: list[str], start: int, end: int) -> list[str] | None:
    """The lines after the last ``REASONS:`` in ``lines[start:end]``, or None without that marker."""
    for index in range(end - 1, start - 1, -1):
        marks = list(_REASONS_RE.finditer(lines[index]))
        if marks:
            return [lines[index][marks[-1].end() :]] + lines[index + 1 : end]
    return None


def _lines_above(lines: list[str], start: int, end: int) -> list[str]:
    """The unbroken run of non-blank lines directly above ``lines[end]``."""
    index = end
    while index > start and lines[index - 1].strip():
        index -= 1
    return lines[index:end]


def _is_echo(block: list[str]) -> bool:
    """True when the block holds nothing but placeholder bullets: the format example, not an answer."""
    written = [line for line in block if _HAS_WORD_RE.search(line)]
    return bool(written) and all(_ECHO_BULLET_RE.match(line) for line in written)


def parse_verdict(text: str) -> Verdict:
    """Find the ``VERDICT: PASS|FAIL`` the agent ended its output with.

    The verdict must stand alone on its line, and only blank lines may follow
    the last verdict line. A verdict whose reasons are only format placeholders
    is the echoed example and is skipped. Anything else is a malformed FAIL.
    """
    raw = text or ""
    lines = _plain(raw).splitlines()
    found = [(index, _VERDICT_LINE_RE.match(line)) for index, line in enumerate(lines)]
    verdicts = [(index, match) for index, match in found if match]
    if verdicts and not any(_HAS_WORD_RE.search(line) for line in lines[verdicts[-1][0] + 1 :]):
        for position in range(len(verdicts) - 1, -1, -1):
            index, match = verdicts[position]
            start = verdicts[position - 1][0] + 1 if position > 0 else 0
            block = _reason_block(lines, start, index)
            if _is_echo(_lines_above(lines, start, index) if block is None else block):
                continue
            reasons = [bullet.group(1).strip() for bullet in map(_BULLET_RE.match, block or []) if bullet]
            return Verdict(passed=match.group(1).upper() == "PASS", reasons=reasons, raw=raw, well_formed=True)
    return Verdict(passed=False, reasons=[], raw=raw, well_formed=False)


def _without_json_tail(value: str) -> str:
    """Drop closing quotes, braces and brackets at the end of ``value`` that nothing in it opens.

    A line cut out of JSON output can end with such a fragment (``B"}``). An
    answer that closes what it opened (``dict[str, int]``, ``{}``) is kept whole.
    """
    core = value[:-1].rstrip() if value.endswith(",") else value
    cut = core
    while cut:
        last = cut[-1]
        if last in "}]":
            if cut.count("{" if last == "}" else "[") >= cut.count(last):
                break
        elif last in "\"'":
            if cut.count(last) % 2 == 0:
                break
        else:
            break
        cut = cut[:-1].rstrip()
    return cut if cut != core else value


def parse_marker(text: str, marker: str) -> str | None:
    """Value of the last ``MARKER: value`` line (case-insensitive), or None.

    Used for single-line answers such as ``ANSWER: 42`` or ``WINNER: B``.
    Placeholder values (``<short answer>``) are skipped.
    """
    body = _plain(text or "")
    pattern = re.compile(r"^\s*[*_`]*%s[*_`]*\s*:\s*(.*?)\s*$" % re.escape(marker), re.IGNORECASE | re.MULTILINE)
    for found in reversed(pattern.findall(body)):
        if is_placeholder(found):
            continue
        value = _without_json_tail(found.strip()).strip("*_`\"' ")
        if value and not is_placeholder(value):
            return value
    return None
