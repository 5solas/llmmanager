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
4. Read the whole output of the command.
5. If the output says `no ready tasks`, nothing ran. Tell the user in Korean that no task was ready, and stop. Do not run the report command.
6. Find the last line that starts with `run:`. The text after `run:` is the run id of this run.
7. If there is no line that starts with `run:`, the run did not start or did not finish. Tell the user the exact error text the command printed, and stop. Do not run the report command.
8. Run exactly this command: `python -m llmmanager report`
9. Read the whole report. Its first list line holds a run id.
10. If that run id is not the run id from step 6, the report is about an older run. Tell the user that this run has no report, and stop.
11. Tell the user the report summary in Korean.
12. In the summary give the four counts of the report: passed, failed, skipped and error tasks.
13. In the summary give the reason for each failed task and each error task, copied from the report.

## Rules

- Do not add, remove or change options of the two commands.
- Do not rewrite, add or delete task files.
- Do not retry a failed task by hand.
- Do not do the tasks yourself. Do not edit code.
- Do not invent results. Say only what the two commands printed in this run.
- Never report the result of an older run as the result of this run.
- If a command fails to start, report the exact error text and stop.
