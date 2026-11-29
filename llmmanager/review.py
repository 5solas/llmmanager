"""Cross-model review: ask the read-only reviewer agent for a PASS/FAIL verdict (design 5.7 step 3)."""

from __future__ import annotations

import re
from pathlib import Path

from llmmanager import assets
from llmmanager.brief import REVIEW_FORMAT, task_block
from llmmanager.contracts import AGENT_REVIEWER, EngineProtocol, EngineResult, Task, Verdict
from llmmanager.verdict import normalize, parse_verdict

PROMPT_ASSET = "prompts/review.md"
DELIVERABLES_PASSED = "The harness checked every deliverable file. Each one exists and is not empty."
COMMANDS_PASSED = "The harness ran every check command. Each one exited with code 0.\nDo not run the check commands again."
NO_COMMANDS = "This task has no check commands."
NO_VERDICT = "review output had no VERDICT line"
FORMAT_REMINDER = "Your previous reply did not end with the required format. Review again.\n" + REVIEW_FORMAT
_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
# A placeholder bullet of the format example behind a line prefix without letters, as a read tool
# or a quote shows the brief: "00033| - <one reason per line>", "> - <...>", "12. - <...>".
_PREFIXED_EXAMPLE_RE = re.compile(
    r"^(?:(?![^\W\d_])[^\n])*?([-*•][ \t]+<[^<>\n]*>[*_`\"' \t\r.]*)$", re.MULTILINE
)


def _checks_passed(task: Task) -> str:
    """What the harness checked before the review; it asks for a review only after all of it passed."""
    lines = [DELIVERABLES_PASSED] if task.deliverables else []
    lines.append(COMMANDS_PASSED if task.checks else NO_COMMANDS)
    return "\n".join(lines)


def build_review_prompt(task: Task, *, check_summary: str = "") -> str:
    """The full instructions for the reviewer of ``task``; without ``check_summary`` the checks count as passed."""
    values = {
        "task": task_block(task),
        "checks": check_summary.strip() or _checks_passed(task),
        "format": REVIEW_FORMAT,
    }
    # One pass over the template: placeholder-like text inside a value is left as written.
    return _PLACEHOLDER_RE.sub(
        lambda found: values.get(found.group(1), found.group(0)), assets.read_text(PROMPT_ASSET)
    )


def _parse(output: str) -> Verdict:
    """``parse_verdict`` on ``output``, with the brief's example lines freed of their line prefix.

    ``parse_verdict`` skips the echoed format example only when its placeholder line is a plain
    bullet. The reviewer normally reads the brief through a tool, so the echo carries line numbers
    or quote marks; without them the example is recognised and is never taken as the verdict.
    """
    verdict = parse_verdict(_PREFIXED_EXAMPLE_RE.sub(r"\1", normalize(output or "")))
    verdict.raw = output or ""
    return verdict


def _engine_failure(result: EngineResult, timeout_s: int) -> str:
    if result.error:
        return "reviewer could not run: %s" % result.error
    if result.timed_out:
        return "reviewer timed out after %ds" % timeout_s
    return "reviewer ended with exit code %s" % result.returncode


def ask_verdict(
    engine: EngineProtocol, *, model_alias: str, prompt: str, workdir: Path, log_dir: Path, timeout_s: int
) -> Verdict:
    """Run the reviewer agent and parse its verdict, asking once more when the format is broken."""
    for attempt_prompt, attempt_log_dir in ((prompt, log_dir), (prompt + "\n\n" + FORMAT_REMINDER, log_dir / "retry")):
        result = engine.run_agent(
            agent=AGENT_REVIEWER,
            model_alias=model_alias,
            prompt=attempt_prompt,
            workdir=workdir,
            timeout_s=timeout_s,
            log_dir=attempt_log_dir,
        )
        # What the agent said: its text, or the raw stream when no text was extracted.
        raw = result.text if result.text.strip() else result.raw_stdout
        if not result.ok:
            return Verdict(passed=False, reasons=[_engine_failure(result, timeout_s)], raw=raw, well_formed=False)
        for output in (result.text, result.raw_stdout):
            verdict = _parse(output)
            if verdict.well_formed:
                return verdict
    return Verdict(passed=False, reasons=[NO_VERDICT], raw=raw, well_formed=False)


def review_task(
    engine: EngineProtocol, site, task: Task, model_alias: str, workdir: Path, log_dir: Path, *, check_summary: str = ""
) -> Verdict:
    """Review ``task`` in ``workdir`` with ``model_alias`` under the site's review time limit."""
    return ask_verdict(
        engine,
        model_alias=model_alias,
        prompt=build_review_prompt(task, check_summary=check_summary),
        workdir=workdir,
        log_dir=log_dir,
        timeout_s=site.limit("review_timeout_s"),
    )
