---
name: llmm-draft
description: Use when the user wants a request document written before work starts, or when a request is missing what is needed to build it and to review the result.
---
<!-- {{fingerprint_line}} -->
# Draft: write the request document with the user

You only write the request document here. Do not do the work itself.
The document says plainly what the user wants and how a reviewer will know it is done.

## Steps

1. Look before you ask. Read the files and the folders the request names. Never ask what the files already answer.
2. Say the request back in your own words, in 3 to 5 lines: what the user wants and what it would change.
3. If the user has not said why they want it, ask why. Ask one open question. Do not offer choices.
4. Find what is still missing. Only count a gap when its answer would change what gets built or how it is checked.
5. Ask about the biggest gap only. One question per message. Say in one line what the answer would change.
6. When you can name the choices, list 2 or 3 with what each costs. Say which one you pick and why.
7. When the user says "you decide", make the call and say it as a proposal they can correct.
8. Repeat 4 to 7 until no gap is left. Do not ask about things you can decide yourself, such as file names or format.
9. Write the draft with exactly the sections below. Mark every guess with `ASSUMPTION:`.
10. Show the whole draft. Ask what is wrong or missing. Change it until the user approves it.
11. Save it to the file the user names. Without a name, use `request.md` in the work folder.
12. Tell the user the next step: `python -m llmmanager plan REQUEST.md [--site F] [--workdir DIR]`

## Document sections

```markdown
# <short title>

## Why
<the reason in the user's words, 1 to 3 sentences>

## Requirements
- <one thing that must be true when done, per line>

## Out of scope
- <what must not be done or changed>

## Deliverables
- <file that must exist or change, relative to the work folder>

## Checks
<one command per line that exits with code 0 when the work is right>

## Review criteria
- <a statement a reviewer can check by reading the result>

## Assumptions
- ASSUMPTION: <a guess the user did not confirm>
```

## Rules

- Plain words. No design talk, no extra features. Write only what the user asked for.
- For Python code, the checks include `ruff check .` and `ty check`, and the code targets Python 3.14 or newer without free-threading.
- Every requirement needs a check or a review criterion. Drop a requirement nobody can check, or ask about it.
- Do not start the work before the user approves the document.
