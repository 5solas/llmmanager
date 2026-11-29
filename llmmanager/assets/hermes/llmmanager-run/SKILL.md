---
name: llmmanager-run
description: Run the llmmanager task queue with one command and relay its report. Use when asked to run the queue or the nightly job.
version: {{version}}
---

# llmmanager-run

Use this skill when you are asked to run the queue or the nightly job.
The command does all the work. You only start it and relay its report.

## Steps

1. Go to the folder you were given. If no folder was given, stay in the current working folder.
2. Run exactly this command: `python -m llmmanager run`
3. Wait until the command ends. It can run for hours. Do not interrupt it.
4. Run exactly this command: `python -m llmmanager report`
5. Read the whole report.
6. Tell the user the report summary in Korean.
7. In the summary give the number of passed, failed and skipped tasks.
8. In the summary give the reason for each failed task, copied from the report.

## Rules

- Do not add, remove or change options of the two commands.
- Do not rewrite, add or delete task files.
- Do not retry a failed task by hand.
- Do not do the tasks yourself. Do not edit code.
- Do not invent results. Report only what the report says.
- If a command fails to start, report the exact error text and stop.
