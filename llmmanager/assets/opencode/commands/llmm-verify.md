---
# {{fingerprint_line}}
description: Run the checks of a task file, explain each failing check and fix it
---
This is the output of the checks of the task file $ARGUMENTS:

!`python -m llmmanager verify $ARGUMENTS`

Steps:
1. Read the output above completely.
2. If every line says PASS, say that all checks pass. Then stop.
3. For each FAIL line, explain in one sentence why it fails.
4. Fix one failing check at a time.
5. After each fix, run `python -m llmmanager verify $ARGUMENTS` again and read the output.
6. If the same check still fails after two fixes, stop. Report what you tried and the exact error.
7. Do not edit the task file or a test just to make a check pass.
