---
name: llmm-panel-review
description: Use when finished work needs a review from several viewpoints, such as correctness, edge cases and simplicity, before you say it is done.
---
<!-- {{fingerprint_line}} -->
# Panel review: several reviewers, each with one viewpoint

Use this before you say that important work is done.
The panel only reviews. It does not change files.

## 1. Use the tool

1. Write a small task file that describes the finished work, for example `panel-task.md`:

```markdown
# Review the retry change

## Goal
Requests in src/http/client.py are retried up to 3 times with a growing wait.

## Checks
python -m pytest tests/http -q

## Criteria
- The number of retries can be changed by configuration
- The signatures of the existing public functions did not change
```

2. Write one command per line under `## Checks`. Do not use pipes or `&&`.
3. Run this command in the project folder. The parts in `[ ]` are optional:
   `python -m llmmanager panel TASK.md [--site F] [--workdir DIR]`
   Example: `python -m llmmanager panel panel-task.md`
4. Wait until the command ends. Do not start it a second time.
5. The command prints the path of `panel.md`. Read that file. It has the verdict and the reasons of each viewpoint.
6. The folder `attempt-1` of the same run holds the log of each reviewer.
7. The work passes only when the checks pass and every viewpoint says PASS.
8. Fix every reason given with a FAIL verdict. Then run the command again.
9. Tell the user the verdict of each viewpoint. Do not hide a FAIL.

## 2. Without the tool

1. Run the check commands first. If one fails, fix it before any review.
2. Start three separate reviews. Use a new sub-agent or a new session for each. In OpenCode call the `llmm-reviewer` subagent three times.
3. Review 1, correctness: does the work do what the goal and each criterion say?
4. Review 2, edge cases: empty input, very large input, wrong input, errors, limits.
5. Review 3, simplicity: is anything unnecessary, duplicated, or harder to read than it must be?
6. Tell each reviewer to read the files, change nothing, and end with this format:
   `REASONS:` then one `- reason` per line, then `VERDICT: PASS` or `VERDICT: FAIL`.
7. A review without a `VERDICT:` line counts as FAIL.
8. Collect the reasons of every FAIL into one list. Fix them.
9. Repeat the reviews that failed. Stop when all three say PASS, or after two rounds of fixes.
10. Tell the user the verdict of each viewpoint and what is still open.
