"""Turn a request into draft task files with the planner agent (design 5.8).

Drafts are never executed: a human reads them and moves them to ``ready``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from llmmanager import assets
from llmmanager.contracts import AGENT_PLANNER, EngineProtocol, EngineResult, Task
from llmmanager.queue import Queue
from llmmanager.site import THINKING_TOGGLE

PROMPT_ASSET = "prompts/plan.md"


@dataclass
class PlanOutcome:
    """What one planner session wrote into the draft folder."""

    created: List[Path]  # new or rewritten task files that parse
    invalid: List[Tuple[Path, str]]  # new or rewritten files that do not, with the error text
    engine_ok: bool
    message: str


def build_plan_prompt(request_text: str, draft_dir: Path, workdir: Path) -> str:
    """The full instructions for the planner; both folders are given as absolute paths."""
    # The request is filled last so placeholder-like text inside it is left as written.
    return assets.fill(
        assets.read_text(PROMPT_ASSET),
        draft_dir=str(Path(draft_dir).resolve()),
        workdir=str(Path(workdir).resolve()),
        request=request_text.strip(),
    )


def _draft_files(draft: Path) -> List[Path]:
    return sorted((path for path in draft.glob("*.md") if path.is_file()), key=lambda path: path.name)


def _stamp(path: Path) -> Optional[Tuple[int, bytes]]:
    """Modification time and content of a draft; writing the file again changes at least one of them."""
    try:
        return path.stat().st_mtime_ns, path.read_bytes()
    except OSError:
        return None


def _engine_failure(result: EngineResult, timeout_s: int) -> str:
    if result.error:
        return "planner could not run: %s" % result.error
    if result.timed_out:
        return "planner timed out after %ds" % timeout_s
    return "planner ended with exit code %s" % result.returncode


def plan_request(
    engine: EngineProtocol,
    site,
    request_text: str,
    queue_root: Path,
    *,
    workdir: Path,
    log_dir: Path,
    parse: Optional[Callable[[str, Path], Task]] = None,
) -> PlanOutcome:
    """Run the planner on ``request_text`` and check the task files it wrote into ``queue_root/draft``."""
    if parse is None:
        from llmmanager.taskfile import parse_task

        parse = parse_task
    queue = Queue(Path(queue_root))
    queue.ensure_dirs()  # a queue folder that cannot be created is a QueueError before the planner runs
    draft = queue.dir("draft")
    before: Dict[str, Optional[Tuple[int, bytes]]] = {path.name: _stamp(path) for path in _draft_files(draft)}

    alias = site.role_model("plan")
    timeout_s = site.limit("plan_timeout_s")
    result = engine.run_agent(
        agent=AGENT_PLANNER,
        model_alias=alias,
        prompt=build_plan_prompt(request_text, draft, workdir),
        workdir=workdir,
        timeout_s=timeout_s,
        log_dir=log_dir,
        variant="think" if site.model(alias).thinking == THINKING_TOGGLE else "",
    )

    created: List[Path] = []
    invalid: List[Tuple[Path, str]] = []
    rewritten: List[str] = []  # names that were in draft before and that the planner wrote again
    for path in _draft_files(draft):
        if path.name in before:
            if _stamp(path) == before[path.name]:
                continue
            rewritten.append(path.name)
        try:
            parse(path.read_text(encoding="utf-8-sig"), path)
        except Exception as exc:  # one bad draft must not hide the others
            invalid.append((path, str(exc) or type(exc).__name__))
        else:
            created.append(path)

    parts: List[str] = [] if result.ok else [_engine_failure(result, timeout_s)]
    if created or invalid:
        parts.append(
            "%d %s task file(s) in %s: %d valid, %d invalid"
            % (
                len(created) + len(invalid),
                "new or rewritten" if rewritten else "new",
                draft,
                len(created),
                len(invalid),
            )
        )
        if rewritten:
            parts.append("rewritten over an existing draft: %s" % ", ".join(rewritten))
    else:
        parts.append("the planner wrote no new task files in %s" % draft)
    return PlanOutcome(created=created, invalid=invalid, engine_ok=result.ok, message="; ".join(parts))
