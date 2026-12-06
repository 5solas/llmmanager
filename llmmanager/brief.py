"""The written instructions handed to an agent for one piece of work.

Briefs are for weak models: short imperative sentences, one instruction per
line, an explicit definition of done, and a fixed last line.
"""

from __future__ import annotations

from pathlib import Path

from llmmanager.contracts import MODE_FIX, MODE_FRESH, Task

# Tokens the harness reads from agent replies (the worker's last line, the draft's guess marker).
DONE_TOKEN = "DONE"
BLOCKED_TOKEN = "BLOCKED:"
ASSUMPTION_TOKEN = "ASSUMPTION:"

WORKER_RULES = """\
Rules:
1. Read this whole brief before you do anything.
2. Nobody will answer questions. Do not ask. Decide and continue.
3. First write a plan of 3 to 5 short lines. Then do the work.
4. Work in small steps. After each change, run the check command that covers it.
5. Change only the files this task needs.
6. Do not use git to commit, branch, push, stash, reset or clean. Leave version control alone.
7. Do not edit a check command or a test just to make it pass, unless the task tells you to.
8. Before you finish, run every check command listed below yourself and read the output.
9. Done means: every deliverable file exists and is not empty, and every check command exits with code 0.
10. If something blocks you, do not claim success. Say what blocks you.
11. End your reply with exactly one of these lines:
    DONE
    BLOCKED: <one sentence reason>"""

REVIEW_FORMAT = """\
End your reply with exactly this format:
REASONS:
- <one reason per line>
VERDICT: PASS
or
REASONS:
- <one reason per line>
VERDICT: FAIL"""


def _bullets(items: list[str]) -> str:
    return "\n".join("- %s" % item for item in items)


def task_block(task: Task) -> str:
    """The task as plain text sections. Empty sections are left out."""
    parts: list[str] = ["# Task: %s" % (task.title or task.id), "", "## Goal", task.goal.strip()]
    if task.context.strip():
        parts += ["", "## Context", task.context.strip()]
    if task.deliverables:
        parts += ["", "## Deliverables (files that must exist when you finish)", _bullets(task.deliverables)]
    if task.checks:
        parts += ["", "## Check commands (each must exit with code 0)", "\n".join(task.checks)]
    if task.criteria:
        parts += ["", "## Acceptance criteria (a reviewer will check each one)", _bullets(task.criteria)]
    return "\n".join(parts)


def worker_brief(task: Task, *, mode: str = MODE_FRESH, feedback: str = "", attempt: int = 1, hint: str = "") -> str:
    """Instructions for the agent that does the work.

    ``mode`` MODE_FRESH: start the task from the current state of the folder.
    ``mode`` MODE_FIX: an earlier attempt is still in the folder; repair it.
    ``feedback`` is the failure output of the previous attempt.
    ``hint`` is an optional approach instruction (used by competing candidates).
    """
    lines: list[str] = []
    if mode == MODE_FIX:
        lines.append(
            "This is attempt %d. An earlier attempt at this task is already in the working folder "
            "and it FAILED. Do not start over. Find the cause of the failure below and fix it." % attempt
        )
    elif attempt > 1:
        lines.append(
            "This is attempt %d. An earlier attempt FAILED and was removed. Start from the beginning "
            "and avoid the failure described below." % attempt
        )
    else:
        lines.append("You are given one task. Complete it in the current working folder.")
    lines += ["", WORKER_RULES]
    if hint.strip():
        lines += ["", "Approach to take: %s" % hint.strip()]
    lines += ["", task_block(task)]
    if feedback.strip():
        lines += ["", "## Failure output from the previous attempt", feedback.strip()]
    return "\n".join(lines) + "\n"


def file_reference_prompt(brief_path: Path) -> str:
    """The short prompt used when the brief is passed as a file."""
    return (
        "Read the file %s completely and follow its instructions exactly. "
        "Do not stop until everything it asks for is done." % brief_path
    )
