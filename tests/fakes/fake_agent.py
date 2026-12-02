"""Standalone fake CLI agent for testing ``llmmanager.engine`` and end-to-end flows.

Invocation::

    python fake_agent.py run --agent A --model M --format json --auto PROMPT

Configuration:
    Set the environment variable ``FAKE_AGENT_SCENARIO`` to the path of a JSON
    file containing a non-empty list of step objects. A counter file
    ``<scenario>.counter`` next to the scenario tracks the 0-based invocation
    index; once all steps are consumed, the last step repeats.

Step object keys (all optional):
    - ``expect_agent`` (str): fail with exit code 1 if ``--agent`` differs.
    - ``sleep`` (float): sleep for this many seconds before acting.
    - ``write`` (dict[str, str]): write ``{relpath: content}`` relative to cwd.
    - ``append`` (dict[str, str]): append ``{relpath: content}`` relative to cwd.
    - ``copy_brief_to`` (str): write the extracted brief text to ``relpath``.
    - ``say`` (str): assistant message to print to stdout.
    - ``format`` ("json" | "text"): output format (defaults to ``--format``).
      In ``"json"`` mode, prints ``{"type": "text", "text": say}`` as one JSON
      line; in ``"text"`` mode, prints raw text.
    - ``exit`` (int): process exit code (default 0).

Call log:
    Every invocation appends one JSON line to ``<scenario>.calls.jsonl`` with
    keys ``step_index``, ``argv``, ``cwd``, ``agent``, ``model``, ``prompt``,
    ``brief_path``, and ``brief`` (extracted from a ``file_reference_prompt``
    sentence when present, otherwise the inline prompt).

Helper:
    Import ``command(python=sys.executable)`` to get an engine command template
    containing ``{agent}``, ``{model}``, and ``{prompt}`` placeholders.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCENARIO_ENV = "FAKE_AGENT_SCENARIO"
_FILE_REFERENCE_RE = re.compile(r"Read the file\s+(.+?)\s+completely\b")


def command(python: str = sys.executable) -> list[str]:
    """Return an engine command template invoking this fake agent script."""
    script_path = str(Path(__file__).resolve())
    return [
        str(python),
        script_path,
        "run",
        "--agent",
        "{agent}",
        "--model",
        "{model}",
        "--format",
        "json",
        "--auto",
        "{prompt}",
    ]


def _write_utf8(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", errors="replace", newline="\n") as handle:
        handle.write(text)


def _append_utf8(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", errors="replace", newline="\n") as handle:
        handle.write(text)


@contextmanager
def _file_lock(lock_path: Path, timeout_s: float = 10.0) -> Generator[None]:
    deadline = time.monotonic() + timeout_s
    acquired = False
    while True:
        try:
            file_descriptor = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(file_descriptor)
            acquired = True
            break
        except FileExistsError, PermissionError:
            # On Windows, unlinking a lock file leaves a brief delete-pending
            # window where another process's O_CREAT|O_EXCL raises PermissionError.
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for lock file: %s" % lock_path) from None
            time.sleep(0.01)
    try:
        yield
    finally:
        if acquired:
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass


def _parse_cli_args(raw_args: list[str]) -> dict[str, Any]:
    args = list(raw_args)
    index = 0
    if index < len(args) and args[index] == "run":
        index += 1

    agent = ""
    model = ""
    output_format = "json"
    auto = False
    positionals: list[str] = []

    while index < len(args):
        token = args[index]
        if token == "--agent" and index + 1 < len(args):
            agent = args[index + 1]
            index += 2
        elif token.startswith("--agent="):
            agent = token.split("=", 1)[1]
            index += 1
        elif token == "--model" and index + 1 < len(args):
            model = args[index + 1]
            index += 2
        elif token.startswith("--model="):
            model = token.split("=", 1)[1]
            index += 1
        elif token == "--format" and index + 1 < len(args):
            output_format = args[index + 1]
            index += 2
        elif token.startswith("--format="):
            output_format = token.split("=", 1)[1]
            index += 1
        elif token == "--auto":
            auto = True
            index += 1
        elif token == "--":
            positionals.extend(args[index + 1 :])
            break
        else:
            positionals.append(token)
            index += 1

    prompt = positionals[-1] if positionals else ""
    return {
        "agent": agent,
        "model": model,
        "format": output_format,
        "auto": auto,
        "prompt": prompt,
    }


def _extract_brief(prompt: str) -> tuple[str | None, str]:
    match = _FILE_REFERENCE_RE.search(prompt)
    if match:
        candidate = Path(match.group(1).strip())
        try:
            if candidate.is_file():
                return str(candidate), candidate.read_text(encoding="utf-8")
        except OSError:
            pass
        return str(candidate), ""

    if prompt and "\n" not in prompt and "\r" not in prompt:
        candidate = Path(prompt)
        try:
            if candidate.is_file():
                return str(candidate), candidate.read_text(encoding="utf-8")
        except OSError:
            pass

    return None, prompt


def _next_step_index(scenario_path: Path, lock_path: Path) -> int:
    counter_path = Path(str(scenario_path) + ".counter")
    with _file_lock(lock_path):
        current = 0
        if counter_path.is_file():
            raw_counter = counter_path.read_text(encoding="utf-8").strip()
            if raw_counter:
                current = int(raw_counter)
        _write_utf8(counter_path, "%d\n" % (current + 1))
        return current


def _record_call(scenario_path: Path, lock_path: Path, record: dict[str, Any]) -> None:
    calls_path = Path(str(scenario_path) + ".calls.jsonl")
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with _file_lock(lock_path):
        _append_utf8(calls_path, line)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    """Run one scripted step of the fake agent and return its exit code."""
    _configure_stdio()
    raw_argv = sys.argv if argv is None else argv
    parsed = _parse_cli_args(raw_argv[1:])

    scenario_value = os.environ.get(SCENARIO_ENV, "").strip()
    if not scenario_value:
        sys.stderr.write("fake_agent: %s is not set\n" % SCENARIO_ENV)
        return 2

    scenario_path = Path(scenario_value)
    try:
        steps = json.loads(scenario_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sys.stderr.write("fake_agent: cannot load scenario %s: %s\n" % (scenario_path, exc))
        return 2

    if not isinstance(steps, list) or not steps:
        sys.stderr.write("fake_agent: scenario must be a non-empty JSON list\n")
        return 2

    lock_path = Path(str(scenario_path) + ".lock")
    step_index = _next_step_index(scenario_path, lock_path)
    step = steps[min(step_index, len(steps) - 1)]
    if not isinstance(step, dict):
        sys.stderr.write("fake_agent: scenario step %d must be a JSON object\n" % step_index)
        return 2

    brief_path, brief_text = _extract_brief(parsed["prompt"])
    call_record = {
        "step_index": step_index,
        "argv": list(raw_argv),
        "cwd": str(Path.cwd()),
        "agent": parsed["agent"],
        "model": parsed["model"],
        "prompt": parsed["prompt"],
        "brief_path": brief_path,
        "brief": brief_text,
    }
    _record_call(scenario_path, lock_path, call_record)

    expected_agent = step.get("expect_agent")
    if expected_agent is not None and parsed["agent"] != expected_agent:
        sys.stderr.write("fake_agent: expected agent %r, got %r\n" % (expected_agent, parsed["agent"]))
        return 1

    sleep_seconds = step.get("sleep")
    if sleep_seconds is not None and float(sleep_seconds) > 0:
        time.sleep(float(sleep_seconds))

    working_directory = Path.cwd()
    writes = step.get("write")
    if isinstance(writes, dict):
        for relpath, content in writes.items():
            _write_utf8(working_directory / relpath, str(content))

    appends = step.get("append")
    if isinstance(appends, dict):
        for relpath, content in appends.items():
            _append_utf8(working_directory / relpath, str(content))

    copy_brief_to = step.get("copy_brief_to")
    if copy_brief_to:
        _write_utf8(working_directory / str(copy_brief_to), brief_text)

    say_text = step.get("say")
    output_format = str(step.get("format") or parsed["format"] or "json")
    if say_text:
        if output_format == "json":
            sys.stdout.write(json.dumps({"type": "text", "text": str(say_text)}, ensure_ascii=False) + "\n")
        else:
            rendered = str(say_text)
            if not rendered.endswith("\n"):
                rendered += "\n"
            sys.stdout.write(rendered)
        sys.stdout.flush()

    return int(step.get("exit", 0))


if __name__ == "__main__":
    raise SystemExit(main())
