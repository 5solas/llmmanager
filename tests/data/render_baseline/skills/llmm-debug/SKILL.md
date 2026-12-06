---
name: llmm-debug
description: Use when a command, a test or a program fails or behaves in an unexpected way, before you change any code to fix it.
---
<!-- llmmanager-fingerprint: <FP> -->
# Debug: reproduce, read, one hypothesis, smallest change

Do not change code before you know the cause.

## Steps

1. Reproduce the failure. Run the exact command that fails. Write down the command.
2. Read the full error output, from the first line to the last. Do not stop at the first line you understand.
3. Find the first error in the output. Later errors are often caused by the first one.
4. Open the file and the line that the error names. Read the code around it. Do not guess what it contains.
5. Write one hypothesis in one sentence: "It fails because ...".
6. Test the hypothesis before you fix anything. Print a value, read a file, or run a smaller command.
7. If the hypothesis is wrong, write that down and go back to step 5 with a new one. Test one hypothesis at a time.
8. Make the smallest change that removes the cause. Change one thing only.
9. Run the exact command from step 1 again. Read the full output again.
10. If it passes, run the other check commands too. Your change may have broken something else.
11. If it still fails, undo the change and count one failed fix. Go back to step 5.
12. After two failed fixes, stop. Do not try a third fix.
13. Report to the user: the command, the first error, each hypothesis you tested, each fix you tried, and what you would check next.

## Rules

- Never change a test or a check command only to make it pass.
- Never make two changes at once. You will not know which one worked.
- Never say "fixed" without the output of the command from step 1.
- If you cannot reproduce the failure, say so. Do not fix what you cannot see.
