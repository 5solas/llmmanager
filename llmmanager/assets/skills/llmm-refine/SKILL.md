---
name: llmm-refine
description: Use when a document, an analysis or code without tests must be improved by several rounds of critique from the other model.
---
<!-- {{fingerprint_line}} -->
# Refine: draft, critique by the other model, fix, repeat

Use this when no test can prove the result: documents, analyses, code without tests.
Do not use it when check commands alone can prove the result.

## 1. Use the tool

1. Write a small task file, for example `refine-task.md`:

```markdown
# Write the migration guide

## Goal
Write docs/migration.md. It explains how to move a config file from version 1 to version 2.

## Deliverables
- docs/migration.md

## Criteria
- Every renamed key is listed with its old name and its new name
- Each step can be followed without reading the source code
```

2. Write one statement per bullet under `## Criteria`. A reviewer must be able to check it by reading the files.
3. Run this command in the project folder. The parts in `[ ]` are optional:
   `python -m llmmanager refine TASK.md [--site F] [--workdir DIR] [--rounds N]`
   Example: `python -m llmmanager refine refine-task.md --rounds 3`
4. Wait until the command ends. It can take a long time. Do not start it a second time.
5. The command prints the paths of the critique files `critique-1.md`, `critique-2.md` ... Read them. The highest number is the last round.
6. The folders `attempt-1`, `attempt-2` ... of the same run hold the logs of each round.
7. If the output has a line that starts with `branch:`, the accepted result is committed on that git branch only. The files in the project folder are unchanged. The user merges that branch.
8. Tell the user if the result was accepted, how many rounds it took, which defects were found and fixed, and the name of the branch when there is one.
9. If the rounds ran out, list the blocking defects that are still open. Do not claim success.

To use it from the task queue instead, add the lines `strategy: refine` and `rounds: 3` to the frontmatter of the task file.

## 2. Without the tool

1. Write the goal and the acceptance criteria as a short list.
2. Write the first draft.
3. Get a critique from a fresh reader. In OpenCode call the `llmm-reviewer` subagent. In other agents use a sub-agent or a new session. Use the other model if you can.
4. Ask the reader for exactly this:
   - List the blocking defects against the goal and each criterion. Give the file and the evidence for each.
   - List other remarks separately.
   - End with `VERDICT: PASS` when there is no blocking defect, else `VERDICT: FAIL`.
5. If the verdict is PASS, stop. The work is accepted.
6. If the verdict is FAIL, fix every blocking defect. Do not rewrite parts that have no defect.
7. Repeat steps 3 to 6. Stop after 3 rounds.
8. If blocking defects remain after 3 rounds, report them to the user. Do not claim success.

A critique written by the same session that wrote the draft finds less. Always use a fresh reader.
