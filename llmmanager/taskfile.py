"""Task files: one Markdown file describes one task (design 5.6).

The format is forgiving on purpose, because weak models write these files:
headings match in any case and in Korean, checks may sit in a code fence, and
a file with mistakes is rejected with every problem listed at once.

In Goal and Context a line outside a code fence may start with a backslash to
keep a ``## `` heading or a fence marker as plain text: ``render_task`` writes
that backslash and ``parse_task`` removes it.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any

from llmmanager.contracts import STRATEGIES, STRATEGY_SINGLE, Task
from llmmanager.errors import TaskFileError
from llmmanager.site import expand_path

OPTION_KEYS = ("candidates", "rounds", "samples", "pick", "lenses", "review_only")
FRONTMATTER_KEYS = ("id", "workdir", "depends", "strategy") + OPTION_KEYS
COUNT_OPTIONS = ("candidates", "rounds", "samples")
PICKS = ("model", "human")
MAX_CANDIDATES = 26  # compete names its candidate folders cand-A to cand-Z

# Heading text (lower case, spaces removed) -> Task field.
_SECTIONS = {
    "goal": "goal",
    "목표": "goal",
    "context": "context",
    "맥락": "context",
    "deliverables": "deliverables",
    "산출물": "deliverables",
    "checks": "checks",
    "검사": "checks",
    "criteria": "criteria",
    "완료기준": "criteria",
}

# The English headings of a task file ("## Goal", ...): the Korean-answer rule keeps them in English.
ENGLISH_SECTION_HEADINGS = tuple(name.capitalize() for name in _SECTIONS if name.isascii())

# Task fields a task file carries; render_task checks that each one reads back unchanged.
_WRITTEN_FIELDS = (
    "id",
    "title",
    "goal",
    "context",
    "deliverables",
    "checks",
    "criteria",
    "depends",
    "workdir",
    "strategy",
    "options",
)

_ID_RE = re.compile(r"[A-Za-z0-9._-]+")
_HEADING_RE = re.compile(r"^(#{1,2})[ \t]+(.*\S)")
_BULLET_RE = re.compile(r"^(?:[-*]|\d+[.)])(?:\s+(.*))?$")
# A fence marker at the start of a line, and what follows it on that line.
_FENCE_RE = re.compile(r"\s*(`{3,}|~{3,})(.*)")
_TEXT, _FENCE, _CODE = "text", "fence", "code"
# A free-text line that render_task puts a backslash before, or that already starts with one.
_ESCAPE_RE = re.compile(r"\\*(?:##[ \t]|\s*(?:```|~~~))")


def _is_id(value: str) -> bool:
    return bool(_ID_RE.fullmatch(value)) and bool(value.strip("."))


def _newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _unquote(value: str) -> str:
    """Drop one pair of quotes around the whole value; ``"a", "b"`` is two values and is left alone."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'" and value[0] not in value[1:-1]:
        return value[1:-1].strip()
    return value


def _uncode(text: str) -> str:
    """Drop the backticks around a path or command written as inline code."""
    ticks = len(text) - len(text.lstrip("`"))
    if ticks and len(text) > 2 * ticks and text.endswith("`" * ticks) and "`" not in text[ticks:-ticks]:
        return text[ticks:-ticks].strip()
    return text


def _line_kinds(lines: list[str]) -> list[str]:
    """For each line: ``_FENCE`` when it opens or closes a code fence, ``_CODE`` inside one, else ``_TEXT``.

    A fence opens on three or more backticks or tildes followed by a label without that character, so
    code written on one line (```` ```pytest -q``` ````) opens nothing. It closes on a line that holds
    only the same character, at least as many times.
    """
    kinds: list[str] = []
    opened = ""  # the marker of the fence the line is in; "" outside a fence
    for line in lines:
        found = _FENCE_RE.match(line)
        marker, rest = found.groups() if found else ("", "")
        if not opened and marker and marker[0] not in rest:
            opened = marker
            kinds.append(_FENCE)
        elif opened and marker.startswith(opened) and not rest.strip():
            opened = ""
            kinds.append(_FENCE)
        else:
            kinds.append(_CODE if opened else _TEXT)
    return kinds


def _closed_kinds(lines: list[str]) -> tuple[list[str], int | None]:
    """``_line_kinds`` with the marker of each fence that never closes read as text.

    Also the index of the first such marker, or None when every fence closes. Left alone, a fence
    that never closes takes the rest of the file, headings included.
    """
    plain = list(lines)  # the lines, with each marker that is to be read as text blanked
    unclosed: int | None = None
    while True:
        kinds = _line_kinds(plain)
        fences = [index for index, kind in enumerate(kinds) if kind == _FENCE]
        if len(fences) % 2 == 0:
            return kinds, unclosed
        if unclosed is None:
            unclosed = fences[-1]
        plain[fences[-1]] = ""


def _split_frontmatter(lines: list[str], problems: list[str]) -> tuple[dict[str, str], list[str]]:
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start == len(lines) or lines[start].strip() != "---":
        return {}, lines
    first = start + 1
    for end in range(first, len(lines)):
        if lines[end].strip() == "---":
            break
    else:
        problems.append("the frontmatter opened with --- is not closed by a second --- line")
        return {}, lines[first:]
    meta: dict[str, str] = {}
    for line in lines[first:end]:
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        key, colon, value = entry.partition(":")
        key = key.strip().lower()
        if not colon:
            problems.append("frontmatter line is not 'key: value': %r" % entry)
        elif key not in FRONTMATTER_KEYS:
            problems.append("unknown frontmatter key %r (allowed: %s)" % (key, ", ".join(FRONTMATTER_KEYS)))
        else:
            meta[key] = _unquote(value)
    return meta, lines[end + 1 :]


def _split_body(lines: list[str], kinds: list[str]) -> tuple[str, dict[str, list[str]]]:
    """The title and the lines of each known section. Headings inside a code fence are text."""
    title = ""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None  # None: before the first section, or in an unknown one
    in_section = False
    for line, kind in zip(lines, kinds, strict=True):
        if kind == _TEXT:
            heading = _HEADING_RE.match(line)
            if heading and heading.group(1) == "##":
                name = "".join(heading.group(2).split()).rstrip(":").casefold()
                field = _SECTIONS.get(name)
                current = sections.setdefault(field, []) if field else None
                in_section = True
                continue
            if heading and not in_section and not title:
                title = heading.group(2)
                continue
        if current is not None:
            current.append(line)
    return title, sections


def _escape(text: str) -> str:
    """Free text as section lines: a backslash goes before each line that would end or swallow a section."""
    lines = text.split("\n")
    kinds, _ = _closed_kinds(lines)
    for index, line in enumerate(lines):
        if kinds[index] == _TEXT and _ESCAPE_RE.match(line):
            lines[index] = "\\" + line
    return "\n".join(lines)


def _unescape(lines: list[str]) -> str:
    """Section lines as free text; the reverse of ``_escape``."""
    text: list[str] = []
    for line, kind in zip(lines, _line_kinds(lines), strict=True):
        if kind == _TEXT and line.startswith("\\") and _ESCAPE_RE.match(line):
            line = line[1:]
        text.append(line)
    return "\n".join(text).strip()


def _items(lines: list[str]) -> list[str]:
    """Bullet items. An indented line without a bullet continues the item above it."""
    items: list[str] = []
    for line, kind in zip(lines, _line_kinds(lines), strict=True):
        text = line.strip()
        if not text or kind == _FENCE:
            continue
        bullet = _BULLET_RE.match(text)
        if bullet:
            items.append(bullet.group(1) or "")
        elif items and line[0] in " \t":
            items[-1] = (items[-1] + " " + text).strip()
        else:
            items.append(text)
    return [item for item in items if item]  # a bullet with nothing after it is not an item


def _commands(lines: list[str]) -> list[str]:
    commands: list[str] = []
    for line, kind in zip(lines, _line_kinds(lines), strict=True):
        text = line.strip()
        if kind == _FENCE:
            continue
        if text == "-" or text.startswith("- "):
            text = text[1:].lstrip()
        text = _uncode(text)
        if text == "$" or text.startswith("$ "):
            text = text[1:].lstrip()
        if text and not text.startswith("#"):
            commands.append(text)
    return commands


def _depends(value: str) -> list[str]:
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return [item for item in (_unquote(part) for part in value.split(",")) if item]


def validate_task(task: Task) -> list[str]:
    """Problems that make a task unusable; empty when the task is valid."""
    problems: list[str] = []
    if not _is_id(task.id):
        problems.append(
            "id %r must use only letters, digits, '.', '_' and '-' (set 'id:' in the frontmatter)" % task.id
        )
    for entry in task.depends:
        if not _is_id(entry):
            problems.append("depends entry %r is not a task id (write the ids separated by commas)" % entry)
    if not task.goal.strip():
        problems.append("the Goal section is missing or empty")
    if not (task.deliverables or task.checks or task.criteria):
        problems.append("needs at least one of Deliverables, Checks, Criteria")
    elif not task.checks and not task.criteria:
        problems.append("there are no Checks, so Criteria is required")
    if task.strategy not in STRATEGIES:
        problems.append("strategy %r is not one of %s" % (task.strategy, ", ".join(STRATEGIES)))
    options: dict[str, Any] = task.options
    for key in COUNT_OPTIONS:
        if key not in options:
            continue
        if not re.fullmatch(r"0*[1-9][0-9]*", str(options[key])):
            problems.append("%s must be a positive integer, got %r" % (key, options[key]))
        elif key == "candidates" and int(str(options[key])) > MAX_CANDIDATES:
            problems.append("candidates must be a number from 1 to %d, got %r" % (MAX_CANDIDATES, options[key]))
    if "pick" in options and options["pick"] not in PICKS:
        problems.append("pick must be one of %s, got %r" % (", ".join(PICKS), options["pick"]))
    if "lenses" in options:
        lenses = options["lenses"]
        if not isinstance(lenses, str) or not lenses.replace(",", " ").strip():
            problems.append("lenses must be lens names separated by commas, got %r" % (lenses,))
    if "review_only" in options and str(options["review_only"]) not in ("0", "1"):
        problems.append("review_only must be 0 or 1, got %r" % (options["review_only"],))
    return problems


def _read(text: str, path: Path | None) -> tuple[Task, list[str]]:
    """The task written in the text, and every problem with it."""
    problems: list[str] = []
    lines = _newlines(text.lstrip("﻿")).split("\n")
    meta, body = _split_frontmatter(lines, problems)
    # A fence that never closes is reported once and read as text, so the sections after it are
    # still found and the other problems listed are real ones.
    kinds, unclosed = _closed_kinds(body)
    if unclosed is not None:
        opening = _FENCE_RE.match(body[unclosed])
        assert opening is not None  # _closed_kinds reports only lines that open a fence
        marker = opening.group(1)
        problems.append(
            "the code fence opened with %s on line %d is never closed (end it with a line that holds only %s)"
            % (marker, len(lines) - len(body) + unclosed + 1, marker)
        )
    title, sections = _split_body(body, kinds)
    task = Task(
        id=meta.get("id") or (path.stem if path is not None else "task"),
        title=title,
        goal=_unescape(sections.get("goal", [])),
        context=_unescape(sections.get("context", [])),
        deliverables=[_uncode(item) for item in _items(sections.get("deliverables", []))],
        checks=_commands(sections.get("checks", [])),
        criteria=_items(sections.get("criteria", [])),
        depends=_depends(meta.get("depends", "")),
        workdir=expand_path(meta["workdir"]) if meta.get("workdir") else None,
        strategy=meta.get("strategy") or STRATEGY_SINGLE,
        options={key: meta[key] for key in OPTION_KEYS if meta.get(key)},
        path=path,
        raw=text,
    )
    return task, problems + validate_task(task)


def parse_task(text: str, path: Path | None = None) -> Task:
    """Parse task file text. Raises TaskFileError naming the file and every problem."""
    path = Path(path) if path is not None else None
    task, problems = _read(text, path)
    if problems:
        raise TaskFileError("%s: %s" % (path if path is not None else "task file", "; ".join(problems)))
    return task


def load_task(path: Any) -> Task:
    """Read and parse one task file. Raises TaskFileError."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise TaskFileError("%s: cannot read the task file: %s" % (file, exc.strerror or exc)) from exc
    except UnicodeDecodeError:
        raise TaskFileError("%s: the task file is not UTF-8 text" % file) from None
    return parse_task(text, file)


def render_task(task: Task) -> str:
    """The canonical task file text; ``parse_task`` reads it back to an equal task.

    Goal and Context are written without surrounding blank space and with plain newlines, and option
    values are written as strings. Raises TaskFileError for a task the format cannot carry, such as an
    invalid task or a list item that spans lines.
    """
    task = dataclasses.replace(
        task,
        goal=_newlines(task.goal).strip(),
        context=_newlines(task.context).strip(),
        options={key: str(value) for key, value in task.options.items()},
    )
    lines = ["---", "id: %s" % task.id]
    if task.workdir is not None:
        lines.append("workdir: %s" % task.workdir)
    if task.depends:
        lines.append("depends: %s" % ", ".join(task.depends))
    if task.strategy != STRATEGY_SINGLE:
        lines.append("strategy: %s" % task.strategy)
    lines += ["%s: %s" % (key, task.options[key]) for key in sorted(task.options)]
    lines.append("---")
    if task.title:
        lines.append("# %s" % task.title)
    sections = (
        ("Goal", _escape(task.goal)),
        ("Context", _escape(task.context)),
        ("Deliverables", "\n".join("- %s" % item for item in task.deliverables)),
        ("Checks", "\n".join(task.checks)),
        ("Criteria", "\n".join("- %s" % item for item in task.criteria)),
    )
    for heading, body in sections:
        if body:
            lines += ["", "## %s" % heading, body]
    text = "\n".join(lines) + "\n"
    again, problems = _read(text, None)
    for name in _WRITTEN_FIELDS:
        if getattr(again, name) != getattr(task, name):
            problems.append("%s would be read back as %r" % (name, getattr(again, name)))
    if problems:
        raise TaskFileError("task %r cannot be written as a task file: %s" % (task.id, "; ".join(problems)))
    return text
