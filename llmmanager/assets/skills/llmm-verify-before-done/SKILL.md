---
name: llmm-verify-before-done
description: Use when you are about to say that work is done, fixed or passing, to prove it with check output and a review first.
---
<!-- {{fingerprint_line}} -->
# Verify before done: checks, output, reviewer, then "done"

Never say done, fixed or passing before you finish these steps.

## Steps

1. List what "done" means for this work: the files that must exist, the check commands, the acceptance criteria.
2. Run every check command now. An earlier run does not count, because you changed files after it.
3. If the work has a task file, let the tool run the checks. The parts in `[ ]` are optional:
   `python -m llmmanager verify TASK.md [--site F] [--workdir DIR]`
4. If there is no task file, run the test command, the build command and the lint command of the project yourself.
5. Read the whole output of each command, and its exit code.
6. Show the output to the user. Copy the lines that prove the result. Do not describe output that you did not see.
7. If a check fails, do not say done. Fix it with the `llmm-debug` skill and start again at step 2.
8. Open every deliverable file. It must exist and must not be empty.
9. Call the reviewer. In OpenCode call the `llmm-reviewer` subagent. In other agents use a sub-agent or a new session.
10. Give the reviewer the goal, the acceptance criteria and the list of changed files. Ask for one verdict per criterion.
11. If the reviewer says FAIL, fix every reason and start again at step 2.
12. Only now say done. Report the commands you ran, their results, and the reviewer's verdict.

## Rules

- No check output means not done.
- "It should work" is not a result. Run it.
- If a check cannot be run, say which one and why. Do not count it as passed.
- If something is still open, say "not done" and list what is open.
