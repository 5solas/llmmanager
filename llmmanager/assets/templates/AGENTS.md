<!-- {{fingerprint_line}} -->
<!-- 사용법: 이 파일을 저장소 맨 위에 AGENTS.md로 복사하고 "<fill in ...>" 부분을 채운 뒤 이 주석을 지웁니다.
     에이전트가 읽는 본문은 영어로 짧게 유지합니다. -->
# Project rules for agents

Read this whole file before you change anything in this repository.

{{korean_rule}}

## Build command

Run this after you change source files. It must exit with code 0.

    <fill in: the exact build command, or "none">

## Test command

Run this after every change. It must exit with code 0.

    <fill in: the exact command that runs all tests>
    <fill in: the exact command that runs one test file>

## Lint command

Run this before you say done. It must exit with code 0.

    <fill in: the exact lint or format check command, or "none">

## Python projects

Use these defaults when the code is Python, unless a rule in this file says otherwise.

- Use Python 3.14 or newer, the standard build with the GIL. Do not use the free-threaded build (`python3.14t`); it works less smoothly on Windows (win32).
- Check the interpreter once: `python -c "import sys; print(sys.version_info >= (3, 14), sys._is_gil_enabled())"` must print `True True`. With uv, ask for `3.14`, not `3.14t`.
- Lint and format with ruff: `ruff check .` and `ruff format --check .`
- Check types with ty: `ty check`
- Run all three before you say done. Each must exit with code 0.
- If ruff or ty is not installed, say so. Do not skip the check silently.

## Sub-agents

- When you split implementation work across sub-agents, run about 8 of them at the same time.
- Sub-agents that run at the same time must change different files. Work on the same file runs one after another.
- Give each sub-agent its task, the files it may change and the check command. Check each result yourself before you combine them.

## Forbidden actions

- Do not run `git push`, `git reset --hard` or `git clean`.
- Do not commit, and do not create or switch branches, unless the user asks for it.
- Do not edit or delete files outside this repository.
- Do not change a test or a check command only to make it pass.
- Do not add a new dependency without asking the user.
- <fill in: files and folders that must never be edited>
- <fill in: commands that must never be run>

## Folder map

- <fill in: folder> : <fill in: what is in it>
- <fill in: folder> : <fill in: what is in it>
- <fill in: where the tests are>
- <fill in: generated files that must not be edited by hand>

## Tool arguments

- Use the exact argument names that the tool description shows. Do not invent an argument.
- Read a file before you edit it. When an edit tool asks for the old text, copy it exactly from the file, with its spaces and line breaks.
- Give one command per shell call. Never start a command that waits for input or never ends.
- <fill in: tool name> : <fill in: the exact argument names and one correct example call>
- <fill in: commands that need special flags here, for example a flag that turns off prompts>

## Work rules

1. First write a plan of 3 to 5 short lines. Then do the work.
2. Do one step at a time. Finish and check a step before you start the next one.
3. After each change, run the check command that covers it. Read the whole output.
4. Change only the files that the task needs.
5. Do not guess what a file contains. Read it.
6. Never say done without showing the output of the test command.
7. After two failed fixes for the same problem, stop. Report what you tried and what the error is.
8. If something blocks you, say what blocks you. Do not claim success.
9. Before you say done, compare your result with the original request, line by line.
