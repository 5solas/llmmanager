---
# {{fingerprint_line}}
description: Split a spec file into task files in the queue draft folder
agent: llmm-planner
---
Split the spec into task files. Do not do the work itself.

Spec file: $ARGUMENTS

Steps:
1. Read the spec file completely.
2. Write one task file per unit of work into `{{draft_dir}}/`.
3. Follow every rule of your agent prompt.
4. End with the list of the files you wrote.
5. Tell the user: read the files, then move the good ones to `{{ready_dir}}/`.

Write every task file in exactly this format:

{{task_format}}
