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
