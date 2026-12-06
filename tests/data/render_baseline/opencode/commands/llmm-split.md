---
# llmmanager-fingerprint: <FP>
description: Split a spec file into task files in the queue draft folder
agent: llmm-planner
---
Split the spec into task files. Do not do the work itself.

Spec file: $ARGUMENTS

Steps:
1. Read the spec file completely.
2. Write one task file per unit of work into `queue/draft/`.
3. Follow every rule of your agent prompt.
4. End with the list of the files you wrote.
5. Tell the user: read the files, then move the good ones to `queue/ready/`.

Write every task file in exactly this format:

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
pytest tests/http -q
ruff check src/http

## Criteria
- Retry count and wait time can be changed in the settings.
- The signatures of the existing public functions did not change.
```

Format rules:
- The first line of the file is `---`. Do not write the two code fence lines into the file.
- `id` is the file name without `.md`. Use only letters, digits, `.`, `_` and `-`.
- `depends` lists ids of earlier tasks, separated by commas. Leave the line out when there are none.
- Keep the five `##` headings exactly as written, in English.
- `Deliverables`: one file path per bullet.
- `Checks`: one command per line. No code fence. No pipes. No `&&`.
- `Criteria`: one statement per bullet. A reviewer must be able to check it by reading the files.
- A task without `Checks` must have `Criteria`.
