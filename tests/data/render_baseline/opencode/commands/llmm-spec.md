---
# llmmanager-fingerprint: <FP>
description: Turn a request into a short spec and wait for the user to confirm it
---
Turn the request below into a short spec. Do not change any file yet.

Request:
$ARGUMENTS

Steps:
1. Read the files the request names. If the request leaves out something whose answer changes what gets built, ask the user first, one question at a time, as the `llmm-draft` skill describes.
2. Write the spec with exactly these five sections:
   - Goal: what must exist or change. Two to four sentences.
   - Non-goals: what is out of scope.
   - Deliverables: the files that must exist at the end.
   - Check commands: one single command per line. Each one exits with code 0 when the work is right.
   - Acceptance criteria: statements a reviewer can check by reading the files.
3. Start every guess with `ASSUMPTION:`.
4. Show the spec. Then stop and ask the user to confirm or correct it.
5. Do not start the work before the user confirms.
6. After the user confirms, save the spec to the Markdown file the user names.
7. Tell the user the next step: `/llmm-split <spec file>`.
