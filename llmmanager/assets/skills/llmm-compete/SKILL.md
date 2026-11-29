---
name: llmm-compete
description: Use when a task has more than one reasonable design, or is important enough to build two or more candidates in parallel and keep the best one.
---
<!-- {{fingerprint_line}} -->
# Compete: build candidates in parallel, compare, keep one

Use this when the task can be solved in clearly different ways, or when a wrong choice is costly.
Do not use it for a small task with one obvious solution.
It works best when the task has check commands.

## 1. Use the tool

1. Write a small task file, for example `compete-task.md`:

```markdown
# Add retry to the HTTP client

## Goal
Requests in src/http/client.py are retried up to 3 times with a growing wait.

## Checks
python -m pytest tests/http -q
```

2. Write one command per line under `## Checks`. Do not use pipes or `&&`.
3. In a git repository every candidate starts from the last commit. If the folder has uncommitted changes, ask the user before you continue.
4. Run this command in the project folder. The parts in `[ ]` are optional:
   `python -m llmmanager compete TASK.md [--site F] [--workdir DIR] [--candidates N] [--pick model|human]`
   Example: `python -m llmmanager compete compete-task.md --candidates 2`
5. Wait until the command ends. It can take a long time. Do not start it a second time.
6. The command prints the path of `comparison.md`. Read that file. It lists the candidates, their check results, pros and cons, and the winner.
7. The folders `cand-A`, `cand-B` ... next to `comparison.md` hold the logs of each candidate.
8. If the output has a line that starts with `branch:`, the winner is committed on that git branch only. The files in the project folder are unchanged. Do not look for the winner's files there. The user merges that branch.
9. If the output says `status: passed` and has no `branch:` line, the folder is not a git repository. The winner's files were then copied into the project folder.
10. Tell the user which candidate won and why, and the name of the branch when there is one. Quote the pros and cons from `comparison.md`.
11. With `--pick human` and two or more passing candidates nothing is applied. The output then says `status: failed` and `reason: awaiting human pick`. This is not an error. Show the comparison to the user and stop.
12. With `--pick human` and only one passing candidate, that candidate is applied as in steps 8 and 9.
13. If no candidate passed the checks, say so. Do not claim success.

To use it from the task queue instead, add the lines `strategy: compete` and `candidates: 2` to the frontmatter of the task file.

## 2. Without the tool

1. Write two different approaches, one line each. Example: the simplest direct change, and the most robust change.
2. Build candidate A in its own copy of the project folder, named `cand-A`. Run the check commands there. Save the output.
3. Build candidate B in another copy, named `cand-B`. Do not look at candidate A. Run the same check commands. Save the output.
4. Drop every candidate whose checks fail. If no candidate is left, stop and report the failures.
5. If one candidate is left, keep it.
6. If two or more are left, write `comparison.md`: the pros and cons of each candidate by letter, then one last line `WINNER: <letter>`.
7. Judge the candidates by the task goal, not by who wrote them.
8. Copy only the winner's changes into the project folder. Run the check commands again there.
9. Tell the user what you compared and why the winner won.

If your agent can start sub-agents or parallel tasks, you may give each candidate to one of them. This is less reliable than the tool.
