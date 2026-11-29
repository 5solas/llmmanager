---
name: llmm-vote
description: Use when a question with a short answer, such as a root cause, a classification or a yes or no judgment, needs more confidence than one answer gives.
---
<!-- {{fingerprint_line}} -->
# Vote: ask the same question several times and compare the answers

Use this for a question with a short answer: a root cause, a classification, a yes or no judgment.
Do not use it for work that produces files.
Agreement raises confidence. It does not prove the answer.

## 1. Use the tool

1. Write a small task file, for example `vote-task.md`:

```markdown
# Find the module that causes the timeout

## Goal
Which module causes the timeout in tests/test_sync.py? Answer with one module name.

## Criteria
- The answer is one module name
```

2. Put one question in `## Goal`. Say what form the answer has: one word, one name, one number, or yes or no.
3. Run this command in the project folder. The parts in `[ ]` are optional:
   `python -m llmmanager vote TASK.md [--site F] [--workdir DIR] [--samples N]`
   Example: `python -m llmmanager vote vote-task.md --samples 3`
4. Wait until the command ends. Do not start it a second time.
5. The command prints the path of `answer.md`. Read that file. It has the decision, the count for each answer, and the reasoning of each sample.
6. The folders `sample-1`, `sample-2` ... next to `answer.md` hold the log of each sample.
7. If more than half of the samples agree, use that answer. Tell the user the count, for example "2 of 3".
8. If there is no agreement, do not choose an answer yourself. Show the user every answer with its reasoning.

To use it from the task queue instead, add the lines `strategy: vote` and `samples: 3` to the frontmatter of the task file.

## 2. Without the tool

1. Write the question so that it has a short answer.
2. Ask it 3 times. Use a new session or a new sub-agent each time. No sample may see another sample's answer.
3. Use both models if you can.
4. Tell each sample: investigate, give short reasoning, then end with one line `ANSWER: <short answer>`.
5. Compare the answers. Ignore upper and lower case, spaces and punctuation at the ends.
6. If the same answer appears in more than half of the samples, use it. Tell the user the count.
7. Otherwise do not choose. Show the user every answer with its reasoning and say that there is no agreement.
8. A sample without an `ANSWER:` line does not count for any answer.
