"""Cross-model review: ask the read-only reviewer agent for a PASS/FAIL verdict (design 5.7 step 3)."""

from __future__ import annotations

import re
from pathlib import Path

from llmmanager import assets
from llmmanager.brief import REVIEW_FORMAT, task_block
from llmmanager.contracts import AGENT_REVIEWER, EngineProtocol, EngineResult, Task, Verdict
from llmmanager.verdict import normalize, parse_verdict

PROMPT_ASSET = "prompts/review.md"
NO_CHECKS = "No check results were given."
NO_VERDICT = "review output had no VERDICT line"
FORMAT_REMINDER = "Your previous reply did not end with the required format. Review again.\n" + REVIEW_FORMAT
_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
# A copy of both alternatives of our own format text: the agent reading the brief
# back (tool output, quoting), not a verdict. Each format line may carry a short
# prefix or suffix (line numbers, quote marks, indentation, escape leftovers).
_ECHO_GAP = r"[^\n]{0,40}?(?:\n[^\n]{0,40}?){0,2}?"
_FORMAT_ECHO_RE = re.compile(
    _ECHO_GAP.join(
        r"[^\w\n]+".join(re.escape(word) for word in re.findall(r"\w+", line))
        for line in REVIEW_FORMAT[REVIEW_FORMAT.index("REASONS:") :].splitlines()
    ),
    re.IGNORECASE,
)


def build_review_prompt(task: Task, *, check_summary: str = "") -> str:
    """The full instructions for the reviewer of ``task``."""
    values = {"task": task_block(task), "checks": check_summary.strip() or NO_CHECKS, "format": REVIEW_FORMAT}
    # One pass over the template: placeholder-like text inside a value is left as written.
    return _PLACEHOLDER_RE.sub(
        lambda found: values.get(found.group(1), found.group(0)), assets.read_text(PROMPT_ASSET)
    )


def _own_verdict(output: str) -> Verdict:
    """The verdict the reviewer wrote itself; copies of our format text do not count."""
    verdict = parse_verdict(_FORMAT_ECHO_RE.sub("\n", normalize(output)))
    verdict.raw = output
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
    verdict = Verdict(passed=False)
    for attempt_prompt, attempt_log_dir in ((prompt, log_dir), (prompt + "\n\n" + FORMAT_REMINDER, log_dir / "retry")):
        result = engine.run_agent(
            agent=AGENT_REVIEWER,
            model_alias=model_alias,
            prompt=attempt_prompt,
            workdir=workdir,
            timeout_s=timeout_s,
            log_dir=attempt_log_dir,
        )
        if not result.ok:
            return Verdict(
                passed=False,
                reasons=[_engine_failure(result, timeout_s)],
                raw=result.text or result.raw_stdout,
                well_formed=False,
            )
        for output in (result.text, result.raw_stdout):
            verdict = _own_verdict(output)
            if verdict.well_formed:
                return verdict
    return Verdict(passed=False, reasons=[NO_VERDICT], raw=verdict.raw, well_formed=False)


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
