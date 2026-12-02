---
name: llmm-split
description: Use when a request is too large for one session and must be cut into small task files for the llmmanager task queue.
---
<!-- {{fingerprint_line}} -->
# Split: cut a request into task files

You only write task files here. Do not do the work itself.
The tool can write the drafts for you. Save the request as a file and run:
`python -m llmmanager plan REQUEST.md [--site F] [--workdir DIR]`

## Steps

1. Read the whole request. List the files that must exist or change when it is done.
2. Cut the work into 3 to 10 tasks. Each task has one deliverable and fits in one session.
3. Order the tasks. A task may depend only on earlier tasks. Tasks that change different files get no `depends`, so they can run at the same time.
4. Give each task a check command, or acceptance criteria, or both. A task that nobody can check is not allowed.
5. Write one file per task into `{{queue_dir}}/draft/`. Name the files `001-short-name.md`, `002-short-name.md` and so on.
6. Use exactly this format:

```markdown
---
id: 002-add-retry
workdir: /absolute/path/to/the/work/folder
depends: 001-http-client
---
# Add retry to the HTTP client

## Goal
What must be built or changed. Two to five sentences.

## Context
Files to read first. Constraints to keep.

## Deliverables
- src/http/retry.py

## Checks
python -m pytest tests/http -q

## Criteria
- The retry count can be changed in the settings
```

7. Read each file again and compare it with the format rules below.
8. Tell the user which files you wrote. The user reads them and moves the approved files to `{{queue_dir}}/ready/`. Do not move them yourself.

## Format rules

- `id` is the file name without `.md`. Use only letters, digits, `.`, `_` and `-`.
- `workdir` is the absolute path of the folder where the work is done.
- `depends` lists the ids of earlier tasks, separated by commas. Leave the line out when there are none.
- Keep the `##` headings exactly as written, in English. `## Goal` is required.
- `Deliverables`: one file path per bullet. The file must exist and not be empty when the task is done.
- `Checks`: one command per line. Each must exit with code 0. No code fence. No pipes. No `&&`.
- `Criteria`: one statement per bullet. A reviewer must be able to check it by reading the files.
- A task without `Checks` must have `Criteria`.
- Write everything the worker needs into `Goal` and `Context`. The worker cannot see the request or the other tasks.
