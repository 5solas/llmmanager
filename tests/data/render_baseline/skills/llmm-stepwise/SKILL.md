---
name: llmm-stepwise
description: Use when a task needs more than one step, or when you are not sure what to do next, to work from a written plan one checked step at a time.
---
<!-- llmmanager-fingerprint: <FP> -->
# Stepwise: write the plan, do one step, check it, repeat

Use this for every task that needs more than one step.

## Steps

1. Write down the original request word for word. You need it again at the end.
2. Write a plan of 3 to 7 numbered steps as text. Each step names one change and how you will check it.
3. Do step 1 of the plan only. Do not start the next step yet.
4. Check the step. Run the command that covers it, or read the file you changed. Read the whole output.
5. If the check fails, fix this step before you go on. After two failed fixes, stop and report. See the `llmm-debug` skill.
6. Write one line: what the step changed and what the check showed.
7. Repeat 3 to 6 for each remaining step, in order.
8. If the plan turns out to be wrong, first rewrite the plan as text. Then continue from the new plan.
9. When all steps are done, take a fresh look. Start a new session or a sub-agent that has not seen your work. In OpenCode call the `llmm-reviewer` subagent.
10. Give it the original request and the list of changed files. Ask it to compare them and to list what is missing, wrong or not asked for.
11. If you cannot start a new session, re-read the original request yourself, line by line. Mark each line as done or not done.
12. Fix what is missing. Then follow the `llmm-verify-before-done` skill.

## Rules

- One step at a time. Never do two steps before a check.
- Never change the plan silently.
- A finished plan does not mean done. Done means the original request is met.
- Do not guess what a file contains. Read it.
