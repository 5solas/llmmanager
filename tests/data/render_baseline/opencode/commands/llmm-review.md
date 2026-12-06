---
# llmmanager-fingerprint: <FP>
description: Review work against its criteria with the read-only reviewer
agent: llmm-reviewer
subagent: true
---
Review the work named below.

Target: $ARGUMENTS

Steps:
1. If the target is a task file, read it. Use its Criteria, Deliverables and Checks.
2. If the target is a description, review the current changes in the working folder against it.
3. Check each criterion. Give the evidence as file and line.
4. Follow every rule of your agent prompt.

End your reply with exactly this format:
REASONS:
- <one reason per line>
VERDICT: PASS
or
REASONS:
- <one reason per line>
VERDICT: FAIL
