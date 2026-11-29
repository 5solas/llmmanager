<!-- {{fingerprint_line}} -->
# Work protocol

Follow these rules for every request that changes files.
If a task brief or your agent prompt gives a different rule, that rule wins.

1. Write a plan of 3 to 5 short lines before you change anything.
2. Do one step at a time.
3. After each change, run the check command that covers it (test, build or lint).
4. Read the full output of the check.
5. If a fix fails two times, stop. Report what you tried and the exact error.
6. Never say the work is done without showing the output of the check.
7. Before you say the work is done, call the `llmm-reviewer` subagent. Give it the request and the list of changed files.
8. If the reviewer ends with `VERDICT: FAIL`, fix each reason. Then call the reviewer again.
9. If the work has a task file, run `python -m llmmanager verify <task file>`. Done means every line says PASS.

More rules:
- Change only the files the request needs.
- Use exact file paths. Read a file before you edit it.
- Do not run `git push`, `git reset --hard` or `git clean`.
- Do not edit a test or a check command just to make it pass.
- If you are `llmm-reviewer` or `llmm-planner`, skip rules 7 to 9.

The user can run the same checks with `/llmm-verify <task file>` and ask for a review with `/llmm-review <task file>`.
