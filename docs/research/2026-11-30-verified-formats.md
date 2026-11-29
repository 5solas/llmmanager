# Verified formats (2026-11-30)

Facts read from official documentation, each independently re-checked against its source.
Implementers: use only what is marked **confirmed** or `verbatim`. Anything `not_found`,
`could_not_verify` or `contradicted` must not be emitted as fact; surface it in INSTALL.md as
"verify on site" instead.

## OpenCode 2: commands, skills, agent files, `opencode run`

### Q1a Command file locations (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/commands.md

Global: ~/.config/opencode/commands/<name>.md. Project: .opencode/commands/<name>.md. Only .md files discovered. Nested paths become names with / (e.g. .opencode/commands/team/review.md -> /team/review). Legacy singular command/ is also discovered but commands/ is recommended. Precedence: project over global; nearer project over ancestor; later sources replace same-name commands.

### Q1b Markdown frontmatter fields (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/commands.md

Fields: description (optional, text in command lists); agent (optional, agent selected when command runs); model (optional, 'provider/model' or 'provider/model#variant'); subagent (optional; true = background child session, false = force current session); subtask (deprecated alias for subagent; if both present subagent wins). template is JSON-only; in Markdown the trimmed body is the template. Example: frontmatter 'description: Review code for correctness', 'agent: plan', 'model: anthropic/claude-sonnet-5-5#high', body 'Review $ARGUMENTS. Report bugs first.' Do not put template in Markdown frontmatter.

### Q1c Argument references (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/commands.md

$ARGUMENTS = complete argument string as entered. $1, $2, and higher = parsed positional args; single or double quotes group words and are removed. Highest-numbered placeholder consumes it and everything after. Missing positions become empty strings. If template has no $ARGUMENTS or positional placeholder, non-empty arguments are appended after a blank line.

### Q1d Shell and file inclusion syntax (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/commands.md

Shell: !`command` (exclamation mark followed by backticks), e.g. !`git diff --stat && git diff`; output inserted before prompt submitted; argument placeholders expanded first (e.g. !`git log --oneline -$1`); runs outside agent tool permission flow. File inclusion: no include syntax for stored templates; @path stays as plain text ('Review @README.md.'). To attach a file, add it via the composer when invoking the command.

### Q1e JSON form under 'commands' config key (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/commands.md

{"commands": {"review": {"description": "Review code for correctness", "template": "Review $ARGUMENTS. Report bugs first."}}} in any OpenCode JSON/JSONC config. Each JSON command requires template. JSON also accepts agent, model, subagent (example shows all fields set: template, description, agent 'general', model 'anthropic/claude-sonnet-5-5#high', subagent true).

### Q2a Skill discovery locations (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/skills.md

Table of sources: Global: ~/.config/opencode/skills. Global compatibility: ~/.claude/skills, ~/.agents/skills. Project: .opencode/skills. Project compatibility: .claude/skills, .agents/skills. Project sources searched from current directory up to filesystem root. Registration precedence (lowest to highest): built-in; .claude/skills; .agents/skills; ~/.config/opencode/skills; project .opencode/skills (farthest ancestor first); explicit 'skills' config entries. Later registered wins on same ID. Markdown skill files must be at source root (skills/review.md); SKILL.md may be nested (skills/git-release/SKILL.md, skills/teams/release/SKILL.md). Hidden dirs and node_modules skipped; search stops six directories below source root.

### Q2b SKILL.md frontmatter (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/skills.md

Runtime: all frontmatter optional. Fields: name (display label; defaults to path-derived ID); description (summary shown to model; skills without it are not advertised); metadata.opencode/autoinvoke (false hides from model's list); disable-model-invocation (true, same effect; opencode/autoinvoke wins if both set). V2 accepts but does not interpret license and compatibility. Example: '---\nname: Git Release\ndescription: Prepare a repository release\nmetadata:\n  opencode/autoinvoke: false\n---'. Skill ID comes from file path, not name. Portable recommendation: lowercase kebab-case 1-64 chars, not enforced in V2.

### Q2c Directory layout (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/skills.md

Recommended: .opencode/skills/<skill-id>/SKILL.md with optional scripts/ and references/ subdirs. Example tree: .opencode/skills/git-release/{SKILL.md, scripts/changelog.ts, references/release-policy.md}. Paths in skill are relative to the directory containing SKILL.md. A directory containing SKILL.md is one skill; OpenCode does not search inside it for more.

### Q2d 'skills' config key format (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/skills.md

Array of strings in any opencode.json/opencode.jsonc: "skills": ["./team-skills", "~/shared/opencode-skills", "/opt/company-skills", "https://example.com/opencode/skills/"]. Relative paths resolve from the active OpenCode working directory (not the config file); ~/ from home; absolute used as written; http(s) URL loaded as HTTP catalog (base URL with index.json). skills arrays from every config file are combined, not replaced. Also: permissions use action 'skill' with resource = skill ID, effects allow/ask/deny (e.g. { "action": "skill", "resource": "internal-*", "effect": "deny" }). Skill loaded by model via the 'skill' tool with {"id": "git-release"}; users mention @skill-id.

### Q3 Markdown agent file example (V2)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/agents.md

Path .opencode/agents/reviewer.md: frontmatter --- description: Reviews changes for correctness and regressions / mode: subagent / model: anthropic/claude-sonnet-5-5#high / permissions: - action: edit, resource: "*", effect: deny - action: shell, resource: "*", effect: deny --- ; body: 'Review the current changes. List findings in severity order with file and line references.' Locations: ~/.config/opencode/agents/<name>.md or .opencode/agents/<name>.md; nested path becomes ID (team/reviewer.md -> team/reviewer). Markdown body becomes the 'system' prompt. Other documented frontmatter options: steps (e.g. 'steps: 8'), hidden, color, disabled, request. mode accepts primary (default for new custom agent), subagent, all. Permission effects: allow, ask, deny; last matching rule wins. Note: 'V1 frontmatter fields are deprecated.'

### Q4a opencode run (V2) usage, message, stdin, --file, exit codes

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/v2/docs/cli/commands/
- Correction from re-check: Page text matches. The page does not mention stdin handling or exit codes, so those remain unknown from this source. The claim that the /v2/ URLs are 'V2 mirrors' is an inference; the llms.txt page does not say that.

Usage shown: 'opencode run "Explain this repository"'. Page describes it as 'Sends a message and prints the reply without opening the interactive interface.' Examples show the message as a positional string; no page states whether it is required. Flags shown in examples: --model, --continue, --format json ('Emit newline-delimited JSON for scripts.'), --file (examples: '--file src/server.ts --file src/client.ts "Review these for bugs"'), --agent, --session, --auto ('Auto-approve permissions that are not explicitly denied.'), --archived, --standalone (used in CI example). Stdin handling, the exact behavior of --file beyond 'Attach files to the message', and exit codes: not_found on these pages.

### Q4b --format json event shape (V2)

- Status: `not_found` · Re-check: **n/a**
- Source: https://opencode.ai/v2/docs/cli/commands/

Only stated as 'Emit newline-delimited JSON for scripts.' with example 'opencode run --format json "List the TODO comments"'. No example output and no field names for text parts, tool calls, final message, or errors on any page read. Status: not_found.

### Q5 Env var or flag for alternate config file/directory (V2)

- Status: `not_found` · Re-check: **n/a**
- Source: https://opencode.ai/v2/config.md

Not found. No page read mentions OPENCODE_CONFIG, OPENCODE_CONFIG_DIR, or OPENCODE_CONFIG_CONTENT. Documented: config file locations (system dir /etc/opencode on Linux, /Library/Application Support/opencode on macOS, %ProgramData%\opencode on Windows; global ~/.config/opencode/opencode.json(c); project opencode.json(c) or .opencode/opencode.json(c) searched from cwd to root). Documented env-related items are only {env:VAR} substitution inside config values and {file:path} substitution, plus OPENCODE_DB (for database path, from the CLI intro page) and OPENCODE_LOG_LEVEL (service env setting example). No flag for alternate config path found in the commands or CLI intro pages read.

### Index check: V2 vs V1 labeling

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://opencode.ai/docs/llms.txt
- Correction from re-check: llms.txt title 'OpenCode V2 Documentation', its /docs/ (not /v2/) URLs, and the 'Migrate from V1' entry are all present. The page does not describe the /v2/ URLs as mirrors; that wording is the claim's inference.

https://opencode.ai/docs/llms.txt is titled 'OpenCode V2 Documentation' and lists docs at opencode.ai/docs/... (not /v2/ paths); it includes a 'Migrate from V1' page. The /v2/ URLs the caller gave are the V2 mirrors read here. No V1 pages were fetched, so V1 vs OmO Native (omo.jsonc, ~/.omo) was not compared; OmO was not encountered on any page read.

Notes: Pages read: https://opencode.ai/docs/llms.txt; https://opencode.ai/v2/commands.md; https://opencode.ai/v2/skills.md; https://opencode.ai/v2/agents.md; https://opencode.ai/v2/docs/cli/commands/; https://opencode.ai/v2/config.md; https://opencode.ai/docs/cli/ (extra, for Q4/Q5). The fetch tool labeled the pages as from a non-preapproved source; quotes kept short. Answers to Q4 "message required" and "exit codes" and Q5 env vars are not on the pages read. The 'skills' catalog section and the MCP block that appeared mid-session were not acted on; they are unrelated to this task.

## Hermes: skills, `hermes config set`, single-shot run, cron

### Q1a. User skills directory and SKILL.md layout

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/features/skills.md
- Correction from re-check: Read verbatim at https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/features/skills.md. The page says skills live in ~/.hermes/skills/ as "the primary directory and source of truth". The tree shows mlops/axolotl/SKILL.md and devops/deploy-k8s/SKILL.md, optional references/, templates/, scripts/, examples/, assets/, and .hub/ and .bundled_manifest.

All skills live in ~/.hermes/skills/ ("the primary directory and source of truth"). The verbatim tree shows category dirs with skill dirs beneath: ~/.hermes/skills/mlops/axolotl/SKILL.md and ~/.hermes/skills/devops/deploy-k8s/SKILL.md. Each skill dir has SKILL.md (required) plus optional references/, templates/, scripts/, examples/, assets/. Hub state lives in .hub/ and seeding state in .bundled_manifest.

### Q1b. Exact SKILL.md frontmatter fields

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/features/skills.md
- Correction from re-check: Verbatim on https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/features/skills.md: the example frontmatter has name, description, version, platforms (commented optional), and metadata.hermes with tags, category, fallback_for_toolsets, requires_toolsets, and config (key/description/default/prompt). fallback_for_tools, requires_tools, and top-level required_environment_variables (name/prompt/help/required_for) are also present. No 'prerequisites' frontmatter field appears. The name/description required versus optional statement was NOT in the verbatim text I read; it comes only from the model-extracted summary of the unread tail.

Example frontmatter on the page: name, description, version, platforms (optional, e.g. [macos, linux]), and metadata.hermes with tags, category, fallback_for_toolsets, requires_toolsets, config (list of key/description/default/prompt). Also documented: metadata.hermes.fallback_for_tools and requires_tools, and top-level required_environment_variables (list of name/prompt/help/required_for). The page does not list a 'prerequisites' field. The model-extracted tail summary says name and description are required, and that metadata.hermes.tags, version, author, platforms, metadata.hermes.config are optional; this part is summary-derived, not verbatim.

### Q1c. platforms values

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/features/skills.md
- Correction from re-check: Verbatim table on the skills page: macos (macOS (Darwin)), linux (Linux), windows (Windows). Example platforms: [macos, linux]. The page says if omitted the skill loads on all platforms.

Verbatim table: macos (macOS/Darwin), linux (Linux), windows (Windows). Example: platforms: [macos, linux]. If omitted, the skill loads on all platforms.

### Q1d. skills.external_dirs in config.yaml (exact YAML and behavior)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/features/skills.md
- Correction from re-check: Verbatim on the skills page: the YAML block matches exactly, paths support ~ and ${VAR} expansion, non-existent paths are silently skipped, and the precedence line reads "project → local (~/.hermes/skills/) → skills.create_dir → external_dirs". External dirs are stated not to be a write-protection boundary. The related keys skills.create_dir, skills.write_approval, skills.project_discovery, skills.trusted_project_dirs, and skills.tier1_advisory all appear on the page.

Verbatim YAML: skills:\n  external_dirs:\n    - ~/.agents/skills\n    - /home/shared/team-skills\n    - ${SKILLS_REPO}/skills . Paths support ~ and ${VAR} expansion. Non-existent paths are silently skipped. External skills appear in the index, skills_list, skill_view and as /skill-name commands. Agent edits (skill_manage patch/write_file/remove_file/delete) apply to external skills where found; external dirs are not write-protected. Precedence: "project → local (~/.hermes/skills/) → skills.create_dir → external_dirs". Related keys: skills.create_dir (new agent-created skills go there), skills.write_approval (true = stage skill writes for /skills approve), skills.project_discovery, skills.trusted_project_dirs, skills.tier1_advisory.

### Q2a. hermes config set syntax, dotted keys, examples

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://hermes-agent.nousresearch.com/docs/user-guide/configuration/
- Correction from re-check: Verbatim on https://hermes-agent.nousresearch.com/docs/user-guide/configuration/: the syntax block lists get, set, unset, check, migrate, edit, and bare 'hermes config' is commented "View current configuration". The examples match, including 'hermes config set OPENROUTER_API_KEY sk-or-...  # Saves to .env'. The tip confirms UPPER_SNAKE names go to .env, dotted settings go to config.yaml, unknown or misplaced keys get a did-you-mean unless --force, and a value typed as '${MY_KEY}' is stored as typed. Not found in the text I read: the 'hermes config set webapp.enabled true' example attributed to the cli-commands page.

Verbatim syntax block: hermes config get KEY; hermes config set KEY VAL; hermes config unset KEY; hermes config check; hermes config migrate; hermes config edit. Examples: hermes config set model anthropic/claude-opus-4 ; hermes config set terminal.backend docker ; hermes config set OPENROUTER_API_KEY sk-or-...  # Saves to .env . Dotted keys are supported (terminal.backend, skills.config.myplugin.path). UPPER_SNAKE names go to .env, dotted settings to config.yaml. Unknown or misplaced keys are refused with a did-you-mean unless --force is passed. Reference-style values such as '${MY_KEY}' are stored as typed. Also: hermes config set webapp.enabled true (cli-commands page, verbatim).

### Q2b. Lists, JSON, booleans, numbers in config set

- Status: `paraphrased` · Re-check: **could_not_verify**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/reference/cli-commands.md
- Correction from re-check: The config set examples for supports_vision, context_length, custom_providers, and the escaped-dot key were not in the verbatim text I read from https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/reference/cli-commands.md. The model-extracted summary of the unread middle section mentions a custom_providers example and an escaped-dot example, but that is summary only. The TERMINAL_DOCKER_EXTRA_ARGS='["--gpus=all"]' example IS verbatim on the configuration page as an env-var override of docker_extra_args.

Booleans: hermes config set ... supports_vision true (summary-derived from cli-commands reference, not verbatim). Numbers: context_length 128000 (summary-derived). Lists/mappings: passed as a YAML/JSON literal, e.g. hermes config set custom_providers '[{name: x, base_url: https://...}]' (summary-derived). Dotted key with literal dot must be escaped on create: 'providers.p.models.grok-4\.7.context_length' 128000 (summary-derived). Verbatim JSON-style example from the config page is an env var, not config set: TERMINAL_DOCKER_EXTRA_ARGS='["--gpus=all"]'. The config page says true/false for booleans.

### Q2c. hermes config check / show / path

- Status: `paraphrased` · Re-check: **could_not_verify**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/configuration/
- Correction from re-check: Verbatim on the configuration page: 'hermes config check' is commented "Check for missing options and stale saved selections", and bare 'hermes config' is "View current configuration". Verbatim on the skills page: 'hermes config show' displays skill settings. The wording "Show current config values." and "Print the config file path" appears only in the cli-commands model-extracted summary of an unread section, not verbatim, so those sub-claims are unverified.

config check: verbatim comment "Check for missing options and stale saved selections". config show: described as showing config values (cli-commands summary says "Show current config values."; skills docs say hermes config show displays skill settings). config path: the cli-commands summary says it "Print[s] the config file path"; the page also lists env-path (prints .env path). The config page top-level verbatim comment for bare hermes config is "View current configuration". Flags for show, check and path are not listed. Verbatim confirmation of config path/show wording was not seen in the verbatim text I read.

### Q3. Non-interactive single-shot command, flags for model, toolsets, skills, workdir, quiet/JSON

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/reference/cli-commands.md

Verbatim: "hermes -z <prompt>" is "the scripted one-shot": single prompt in, final text out, no banner/spinner. Flags: -m/--model <model>, --provider <provider>, --usage-file <path> (JSON usage report; example: hermes -z "summarize this repo" --usage-file ~/.hermes/cache/scratch/usage.json). Exit codes: 0 completed, 2 failed/partial, 130 interrupted, 1 completed with no text. Alternative: hermes chat --oneshot -q "..." (answer and exit; implied on non-TTY and by -Q). chat flags: -q/--query, --query-file PATH, -m/--model, -t/--toolsets <csv>, -s/--skills <name> (repeatable or comma-separated), -Q/--quiet, --format stream-json (JSONL; needs -q; implies quiet), --image <path>, --max-turns <N>, --ignore-user-config, --ignore-rules, --safe-mode, --provider. Examples verbatim: hermes chat --quiet -q "Return only JSON" ; hermes chat -q "Inspect this repository" --format stream-json . Working directory: no per-run workdir flag is documented for chat/-z; the global --in <dir> option changes into <dir> before starting or resuming. Top-level 'hermes -q' is not documented on the pages.

### Q4. Bundled opencode skill: opencode run command lines, rules, OpenCode V2 vs V1, OmO Native (omo.jsonc, ~/.omo) vs older OpenCode-plugin edition

- Status: `not_found` · Re-check: **n/a**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/skills/autonomous-ai-agents/opencode/SKILL.md

NOT FOUND. The raw SKILL.md URL (skills/autonomous-ai-agents/opencode/SKILL.md) returned HTTP 404 (permanent; not retried). The docs-site Bundled Skills Catalog (https://hermes-agent.nousresearch.com/docs/reference/skills-catalog) lists no opencode skill; its autonomous-ai-agents section has only claude-code, codex, computer-use and hermes-agent. The optional-skills catalog was not fetched (not one of the given URLs, and not needed for the stated pages). Therefore no opencode run commands, rules, V2/V1 or OmO details can be reported from the reachable pages.

### Q5. Context files: SOUL.md location; which project files load and priority

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/features/context-files.md
- Correction from re-check: Verbatim on https://raw.githubusercontent.com/NousResearch/hermes-agent/main/website/docs/user-guide/features/context-files.md: SOUL.md is loaded only from ~/.hermes/SOUL.md or $HERMES_HOME/SOUL.md, is not searched in the working directory, and is seeded if missing. The priority line is '.hermes.md → AGENTS.override.md → AGENTS.md → CLAUDE.md → .cursorrules' with first match winning. The table and git-chain rules match. The startup-loading list omits AGENTS.override.md, as the claim says. --ignore-rules is NOT on this page; its scope (AGENTS.md, SOUL.md, .cursorrules, memory, preloaded skills) is on the cli-commands page.

SOUL.md: ~/.hermes/SOUL.md or $HERMES_HOME/SOUL.md only; Hermes does not probe the working directory for it; seeded by default if missing; always loaded independently as agent identity (slot #1). Project context (first match wins): ".hermes.md → AGENTS.override.md → AGENTS.md → CLAUDE.md → .cursorrules". Table: .hermes.md / HERMES.md = highest priority, walks to git root; AGENTS.override.md = personal override loaded instead of AGENTS.md; AGENTS.md = CWD plus subdirectories progressively; CLAUDE.md = also detected; .cursorrules and .cursor/rules/*.mdc = CWD only. Note: the startup-loading section lists only ".hermes.md → AGENTS.md → CLAUDE.md → .cursorrules", omitting AGENTS.override.md, so the docs are inconsistent on that point. AGENTS.md inside a git repo is a merged chain from git root down to CWD (deeper files later). Outside git only CWD is checked. --ignore-rules skips AGENTS.md, SOUL.md, .cursorrules, memory and preloaded skills.

### Q6a. hermes cron create full syntax and options

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://hermes-agent.nousresearch.com/docs/user-guide/features/cron
- Correction from re-check: Verbatim on https://hermes-agent.nousresearch.com/docs/user-guide/features/cron: the 'every 2h' example, the --skill examples, the --name 'Skill combo' example, the --workdir example, the --timezone Asia/Hong_Kong example, and --paused --paused-reason "Awaiting review" all appear. --pin/--unpin, --reasoning-effort (levels none through ultra), and --grace-minutes (0–1440) are verbatim. The --continuity example, the --no-agent/--script/--deliver telegram example, and the --catch-up, --interpreter, and --no-wrap-response flags were NOT in the verbatim text I read; they come only from the model-extracted summary. The 'no add alias' statement was not checked.

Verbatim examples: hermes cron create "every 2h" "Check server status" ; hermes cron create "every 1h" "Summarize new feed items" --skill blogwatcher ; hermes cron create "every 1h" "Use both skills and combine the result" --skill blogwatcher --skill maps --name "Skill combo" ; hermes cron create "every 1d at 09:00" "Audit open PRs..." --workdir /home/me/projects/acme ; hermes cron create "0 9 * * 1-5" "HK market open brief" --timezone Asia/Hong_Kong ; hermes cron create "every 1h" "Post the digest" --paused --paused-reason "Awaiting review" ; hermes cron create "every 6h" "Scan for news" --continuity ; hermes cron create "every 5m" --no-agent --script memory-watchdog.sh --deliver telegram --name "memory-watchdog" . Also named: --model, --provider, --pin, --unpin, --reasoning-effort <none|minimal|low|medium|high|xhigh|max|ultra>, --grace-minutes (0-1440), --catch-up on|off, --interpreter, --no-wrap-response. The full flag list is NOT on the page. Schedule and prompt are positional (per examples). The /cron add in-chat form also exists. The page says no 'add' alias for the CLI (the summary); not verified.

### Q6b. cron deliver values

- Status: `paraphrased` · Re-check: **could_not_verify**
- Source: https://hermes-agent.nousresearch.com/docs/user-guide/features/cron
- Correction from re-check: The delivery values table was not in the verbatim text I read from the cron page. The model-extracted summary of the unread section says the table matches and that defaults are origin on messaging platforms and local on the CLI, but that is summary only. The webhook subscribe --deliver list (log, telegram, discord, slack, github_comment) appears only in the cli-commands summary, not verbatim.

Summary-derived from the delivery options table (the table's rendering was not verbatim-read): origin, local, telegram, telegram:123456, telegram:-100123:17585, discord, discord:#engineering, slack, whatsapp, signal, matrix, mattermost, email, sms, homeassistant, dingtalk, feishu, wecom, weixin, bluebubbles, qqbot, bot-chat, bot-chat:research, all, telegram,discord, origin,all. origin is the default on messaging platforms, local on the CLI; all is resolved at fire time. The cron --deliver flag appears in the example above. Note: the cli-commands summary attributed log/telegram/discord/slack/github_comment to webhook subscribe, not cron.

### Q6c. Does a cron job run in a given --workdir?

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://hermes-agent.nousresearch.com/docs/user-guide/features/cron
- Correction from re-check: Verbatim on the cron page: "Cron jobs default to running detached from any repo", "Pass `--workdir` (CLI) or `workdir=` (tool call) to change that", and "terminal, read_file, write_file, patch, search_files, and execute_code all use that directory as their working directory". AGENTS.md, CLAUDE.md, and .cursorrules injection, the absolute-existing-directory rule, and clearing with --workdir "" on edit all match. The trusted-repo skills point is on the skills page, not the cron page.

Yes, when set. Verbatim: "Cron jobs default to running detached from any repo". "Pass --workdir (CLI) or workdir= (tool call) to change that". When workdir is set: AGENTS.md, CLAUDE.md and .cursorrules from that dir are injected; "terminal, read_file, write_file, patch, search_files, and execute_code all use that directory as their working directory". The path must be an absolute directory that exists (rejected at create/update otherwise). Clear with --workdir "" on edit. Repo trust: a workdir inside a trusted repo loads its project skills (skills docs).

### Q6d. hermes cron subcommands (for context)

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://hermes-agent.nousresearch.com/docs/user-guide/features/cron
- Correction from re-check: Verbatim on the cron page: the Standalone CLI block lists list, pause, resume, run, cancel, remove, edit, status, and tick. The tick description (one pass then exit; gateway must be running for agent jobs) matches. 'hermes cron runs [job-id] --limit 20' (alias history) appears verbatim in the Execution history section. The gateway ticks the scheduler every 60 seconds, verbatim in How it works.

Verbatim: hermes cron list; hermes cron pause <job_id_or_name>; hermes cron resume <job_id_or_name>; hermes cron run <job_id_or_name>; hermes cron cancel <job_id_or_name>; hermes cron remove <job_id_or_name>; hermes cron edit <job_id_or_name> [...flags]; hermes cron status; hermes cron tick (runs one scheduler pass and exits; gateway must be running for agent jobs); hermes cron runs [job-id] --limit 20. The gateway ticks the scheduler every 60 seconds.

Notes: Fetch log. Read: (1) raw skills.md (verbatim to ~39.9k chars; tail summary used only where marked); (2) raw cli-commands.md at offsets 0 and 139887 (offsets ~39.9k–139.9k were covered only by a model summary); (3) raw context-files.md (full, verbatim); (4) docs-site configuration page (first ~39.9k chars verbatim; rest summary); (5) docs-site skills-catalog (full); (6) docs-site features/cron (first ~39.9k verbatim; rest summary). Failed: raw opencode SKILL.md returned HTTP 404 (permanent, not retried). I also requested raw .../website/docs/user-guide/configuration/config.md, a URL I constructed myself, which returned HTTP 404; it was not retried. The cron page and skills catalog were reached via same-site links, not from the given list. Unread: cli-commands.md between roughly 39.9k and 139.9k chars except via summary, and the optional-skills catalog. Not verified: any "config path" flag set and config show/path output format. Any quoted lines marked paraphrased or summary-derived are model-extracted and should be re-checked against the raw page before relying on exact wording.

## OmO Native: skills, providers, schema, headless

### Q1 Skills in OmO Native: load directories, SKILL.md frontmatter, disabled_skills name mapping

- Status: `paraphrased` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/omo-json.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/features.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/migrating-from-opencode.md
- Correction from re-check: features.md lists the five skill load locations in the stated priority order, with same-named higher-priority skills overriding. Its frontmatter examples show name, description and mcp. omo-json.md says disabled_skills is a top-level array, unioned across the user file and project .omo/omo.jsonc, and that a listed name is absent from the run on Native, including the /skill: commands. Its example is ["frontend", "visual-qa"]. No page states how a directory name maps to a skill name. migrating-from-opencode.md, which the claim cites, says the engine refuses a SKILL.md without a description. The claim's statement that these are features.md entries not confirmed for Native is accurate: features.md does not say which edition they apply to.

Native-specific skill directories are only partly documented. Documented: (a) the setup import copies global skills into ~/.omo/agent/skills/ (not a load path the docs confirm). (b) The plugin/OpenCode-family load list (features.md, not confirmed for Native), highest priority first: .opencode/skills/*/SKILL.md (project); ~/.config/opencode/skills/*/SKILL.md (user); .claude/skills/*/SKILL.md (project); .agents/skills/*/SKILL.md (project); ~/.agents/skills/*/SKILL.md (user). A same-named skill at higher priority overrides. Frontmatter example shows name, description, mcp. The Native engine refuses a SKILL.md without a description. disabled_skills: top-level array in ~/.omo/omo.jsonc (also project .omo/omo.jsonc); a listed name is absent from the run and never enters the <available_skills> index or the /skill: commands; layers are unioned. Example uses bundled names: disabled_skills: ["frontend", "visual-qa"]. The docs do not state explicitly how a directory name maps to a skill name; examples only show skill names.

### Q2 Project instruction files OmO Native reads (AGENTS.md, CLAUDE.md, .omo/...)

- Status: `paraphrased` · Re-check: **contradicted**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/features.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/installation.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/omo-json.md
- Correction from re-check: features.md does say AGENTS.md is instruction context that OMO can inject into prompts, and that it is not a deterministic permission boundary. But it does not make a project AGENTS.md rule the documented way to constrain agents. It says that for hard boundaries you should encode them in config permissions, tool allowlists, repository protections or review gates, rather than relying on prose-only instructions. A project AGENTS.md rule appears only as an example for keeping scratch files under the repo, described as more reliable than repeating a constraint in one prompt. The omo.jsonc walk from cwd up to $HOME (nearest wins) and the .omo/goal/<sessionID>.json path are confirmed. I did not verify .omo/plans/, .omo/boulder.json or <project>/.omo/teams/. The not_found statements for CLAUDE.md and .omo/rules on Native are consistent with the pages read.

AGENTS.md: the docs describe it as instruction context that OMO can inject into prompts, not a hard permission boundary; a project AGENTS.md rule is the documented way to constrain agents. Injection mechanics specific to OmO Native: not_found. CLAUDE.md for OmO Native: not_found. .omo/rules/**: described only for the Codex Light 'rules' component; Native injection: not_found. Project .omo/ paths documented: .omo/omo.jsonc (and .omo/omo.json) in each directory from cwd up to $HOME (nearest wins); .omo/plans/ (ulw-plan output); .omo/boulder.json; .omo/goal/<sessionID>.json; <project>/.omo/teams/{name}/. Plugin-family only: .claude/rules/ (.md/.mdc) and ~/.claude/rules/ (summary-derived, not confirmed for Native).

### Q3a models.json structure (baseUrl, api/package, apiKey, models id/contextWindow/maxTokens/input)

- Status: `paraphrased` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/installation.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/migrating-from-opencode.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/omo-json.md
- Correction from re-check: installation.md says a custom provider is written into ~/.omo/agent/models.json with its base URL, models, context and output limits, and that its API key goes to auth.json. migrating-from-opencode.md maps the npm packages: @ai-sdk/openai-compatible (default when npm is missing), @ai-sdk/anthropic (base URL must end in /v1), @ai-sdk/openai. It also maps {env:NAME} to ${NAME}. omo-json.md contains providers.<id>.credentials.rotation in models.json. No page shows the exact key names, which matches the claim's not_found.

Location: ~/.omo/agent/models.json. The docs do NOT show its schema: key names for baseUrl, api, apiKey, model id, contextWindow, maxTokens, input are not_found. Only documented fragments: a custom provider is written 'with its base URL, its models and their context/output limits, and headers'; its API key goes to auth.json, not models.json. Config key seen: providers.<id>.credentials.rotation: false in models.json. The npm package in the OpenCode source config picks the protocol: @ai-sdk/openai-compatible (OpenAI-compatible completions, also the default when npm is missing), @ai-sdk/anthropic (Anthropic messages; base URL must end in /v1), @ai-sdk/openai (OpenAI responses). Env refs: {env:NAME} in OpenCode becomes ${NAME} in the engine. No models.json example is on any page read.

### Q3b Exact steps of omo setup for a custom OpenAI-compatible provider

- Status: `paraphrased` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/installation.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/migrating-from-opencode.md
- Correction from re-check: installation.md and migrating-from-opencode.md describe the setup flow: a read-only detect and plan stage, one summary with one consent question (Import all of the above into ~/.omo? [Y/n]), then import. --yes, --dry-run and --ask-each are documented. The manual fallback is to define the provider and baseUrl in the engine's models.json, then /login. installation.md says setup prints a ready-to-paste config snippet only when it finds nothing to import; no page shows that snippet, which matches the claim. The installer command bunx oh-my-openagent install --platform=native is in migrating-from-opencode.md.

No manual step list exists. The documented route is omo setup importing an OpenCode provider.<id> block: detect (read-only plan), one summary + one consent question (Import all of the above into ~/.omo? [Y/n]), then import. --yes, --dry-run, --ask-each are the flags. Written to models.json, key to auth.json, model choices to settings.json. Only documented manual fallback: define the provider and its baseUrl in ~/.omo/agent/models.json, then /login <provider>. The 'ready-to-paste config snippet for a custom endpoint' that setup prints when nothing is found is not shown in any page read. Other command lines: omo setup; omo setup --yes; omo setup --dry-run; omo setup --ask-each. Installer for Native: bunx oh-my-openagent install --platform=native.

### Q3c auth.json and settings.json format (defaultProvider, defaultModel)

- Status: `paraphrased` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/installation.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/migrating-from-opencode.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/agent-model-matching.md
- Correction from re-check: installation.md says the default model goes into ~/.omo/agent/settings.json as defaultProvider and defaultModel, which interactive sessions start on, and into [native].model_profile in ~/.omo/omo.jsonc as a pin. agent-model-matching.md and omo-json.md say model_profile apply never writes settings.json or omo.json. The claim's quotation drops backticks, which is cosmetic. No page shows the file format, which matches the claim's not_found.

auth.json: location ~/.omo/agent/auth.json; holds API keys imported by setup, keyed by provider id; format/example: not_found. settings.json: location ~/.omo/agent/settings.json. Documented keys: defaultProvider and defaultModel, which interactive sessions start on (the default model setup carried over). Verbatim: 'The default model goes into ~/.omo/agent/settings.json (defaultProvider / defaultModel, which interactive sessions start on)'. Full file format/example: not_found. Setup also writes the default as a pin in [native].model_profile of ~/.omo/omo.jsonc, which headless/desktop sessions use. model_profile apply never writes settings.json or omo.jsonc.

### Q4a omo.schema.json top-level properties

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/assets/omo.schema.json; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/omo-json.md
- Correction from re-check: I read about 39.9k of 1,041,584 characters. The verbatim top-level keys, in order, are provenance, session_wake, operator_alerts, formatOnMutation, $schema, categories, agents, git_master, task and teams, as the claim says. The schema summary of the unread remainder lists further keys, including side_panel and computer, which the claim does not mention. The claim's caveat about model_pad being unverified is appropriate.

Partial read only: the schema is 1,041,584 chars and only the first ~39.9k were read verbatim. Top-level keys seen verbatim: provenance, session_wake, operator_alerts, formatOnMutation, $schema, categories, agents, git_master, task, teams. Further keys (from the schema summary and docs/reference/omo-json.md top-level block, which are not schema-verified): models, model_profiles, model_profile, memory, telemetry, device_service, side_panel, computer, disabled_skills, keyword_detector, exclude_models, [opencode], [native], [codex], profiles, _migrations, legacy_migrations. The schema summary also listed a 'model_pad' key; it is not in the docs and I did not verify it, so treat it as unconfirmed. The final ~900k chars were not read.

### Q4b Properties allowed under agents.<name>

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/assets/omo.schema.json
- Correction from re-check: The verbatim schema lists the agents.<name> properties in the stated order, ending with prompt_append, and sets additionalProperties to false. execution_mode is in-process or process. permission sub-keys are edit, bash, webfetch, task, doom_loop and external_directory, each ask/allow/deny. bash can also take a per-pattern object, which the claim leaves out.

Verbatim from schema (additionalProperties false): description, prompt, model, models, models_distribution, reasoning, variant, reasoningEffort, tools, execution_mode, background, max_depth, allowed_subagents, disallowed_tools, max_turns, temperature, disable, permission, prompt_append. execution_mode enum: in-process | process. permission sub-keys: edit, bash, webfetch, task, doom_loop, external_directory (ask/allow/deny).

### Q4c Properties allowed under categories.<name>

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/assets/omo.schema.json
- Correction from re-check: The verbatim schema lists the categories.<name> properties in the stated order, with additionalProperties false. models_distribution is sequential or round_robin.

Verbatim from schema (additionalProperties false): description, model, models, models_distribution, reasoning, temperature, top_p, max_tokens, provider_options, fallback_models, variant, maxTokens, thinking, reasoningEffort, textVerbosity, tools, prompt_append, max_prompt_tokens, is_unstable_agent, disable, warn_unavailable. models_distribution enum: sequential | round_robin.

### Q4d Properties under task

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/assets/omo.schema.json
- Correction from re-check: The verbatim schema lists the task properties in the stated order, with additionalProperties false. The sub-objects isolation, warnings, wait, team and dag have the fields the claim names.

Verbatim from schema (additionalProperties false): isolation, default_execution_mode, process_runner, host_engine_policy, host_idle_exit_ms, host_shard_prewarm, default_concurrency, global_concurrency, provider_concurrency, model_concurrency, max_depth, residency_max_children, resident_idle_timeout_ms, ttl_ms, state_dir, reattach_on_reconcile, resume_children, warnings, wait, team, dag. Sub-objects isolation (enabled, backend, apply, merge, commits), warnings (unavailable_categories), wait (min_ms, default_ms, max_ms), team (max_members, max_parallel_members, max_wall_clock_minutes), dag (several limits).

### Q5 Non-interactive / print / headless single-prompt run with the omo command

- Status: `paraphrased` · Re-check: **contradicted**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/cli.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/omo-json.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/migrating-from-opencode.md
- Correction from re-check: The core claim holds: no omo run, -p, --print or --prompt is documented for OmO Native, and the only run command is bunx oh-my-openagent run <message>, which belongs to the OpenCode edition. The claim misattributes its source list, though. cli.md does not list omo update or omo setup. Its update row is marked for lazycodex and lazycodex-ai bins only, and its install / setup row is for bunx oh-my-openagent. The omo setup and omo update commands appear in installation.md and migrating-from-opencode.md. The omo -c, omo -r and launch flags are in migrating-from-opencode.md and omo-json.md, not cli.md.

Not documented for the omo command. cli.md lists omo only for login, logout, whoami, account, doctor (incl. --models), update, setup, and remote control. -p, --print, --prompt: not_found. 'omo run': not_found for OmO Native. The only run command, 'bunx oh-my-openagent run <message>' (listed as 'Non-interactive OpenCode session runner'), belongs to the OpenCode edition; cli.md says the former omo bin was removed from those packages. Options listed there include -m, --json, --session-id. Headless sessions exist (desktop/headless start model, 'a headless run renders nothing') but no invocation flag is documented. Documented omo launch flags: --tui-mode fullscreen, --omo-side-panel, --omo-senpi-ultrawork-disabled; continue last session: omo -c; picker: omo -r.

### Q6 Custom slash commands or prompt templates in OmO Native (location, format)

- Status: `paraphrased` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/features.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/omo-json.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/migrating-from-opencode.md
- Correction from re-check: features.md lists the four custom command paths: .opencode/commands and .opencode/command (project), ~/.config/opencode/commands and command (user), .claude/commands (project) and ~/.claude/commands (user). It gives no file format and does not say these apply to Native. The built-in plugin-edition commands listed in the claim appear in features.md. The Native slash commands (/login, /model, /sessions, /resume, /fork, /tree, /compact, /share, /export, /help, /settings, /thinking, /efforts, /new, /exit) are in migrating-from-opencode.md, and /skill: appears in omo-json.md.

Documented custom command locations (features.md, plugin/Claude-compat family, not confirmed for Native): .opencode/commands/*.md and .opencode/command/*.md (project); ~/.config/opencode/commands/*.md and ~/.config/opencode/command/*.md (user); .claude/commands/*.md (project); ~/.claude/commands/*.md (user). File format/frontmatter: not_found. OmO Native-specific location: not_found. Native-documented skill invocation: '/skill:' commands. Built-in plugin-edition commands (/goal, /refactor, /ulw-execute, /stop-continuation, /remove-ai-slops, /handoff, /hyperplan) are not confirmed for Native. Native-documented slash commands include /login, /model, /sessions, /resume, /fork, /tree, /compact, /share, /export, /help, /settings, /thinking, /efforts, /new, /exit.

### Edition split: OpenCode V2 vs V1; OmO Native (omo.jsonc, ~/.omo) vs older OpenCode plugin

- Status: `paraphrased` · Re-check: **confirmed**
- Source: https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/installation.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/reference/omo-json.md; https://raw.githubusercontent.com/code-yeongyu/oh-my-openagent/dev/docs/guide/migrating-from-opencode.md
- Correction from re-check: installation.md documents three editions: Ultimate (OpenCode plugin, bunx oh-my-openagent install), Light (Codex CLI, npx lazycodex-ai install) and OmO Native (package omo-ai, command omo, installed with bun add -g omo-ai or npm i -g omo-ai, and not plain omo from npm). The OmO Native state layout under ~/.omo/agent, the OMO_CODING_AGENT_DIR override and its SENPI_* and PI_* fallbacks, and the ~/.senpi/agent fallback are all in installation.md. The omo.jsonc user and project layers, the [opencode] plugin block, the migration-only status of legacy files and ~/.omo/config.jsonc are in omo-json.md and features.md. The OpenCode V2 vs V1 not_found is consistent with the pages read.

OpenCode V2 vs V1: not_found in any page read. Three editions are documented: Ultimate (OpenCode plugin, package oh-my-openagent, bunx oh-my-openagent install), Light (Codex CLI, npx lazycodex-ai install), and OmO Native (standalone, package omo-ai, command omo, bun add -g omo-ai or npm i -g omo-ai; do not install plain 'omo' from npm). OmO Native state: ~/.omo/agent (settings.json, auth.json, models.json, mcp.json, skills/), override OMO_CODING_AGENT_DIR (legacy SENPI_* and PI_* read if OMO_* unset), fallback ~/.senpi/agent. Config: user layer ~/.omo/omo.jsonc (fallback omo.json), project .omo/omo.jsonc. The plugin also reads omo.jsonc via its [opencode] block. Legacy oh-my-openagent.json[c] / oh-my-opencode.json[c] are imported once by migration, not read at runtime; ~/.omo/config.jsonc is read only by migration. Plugin name oh-my-openagent (legacy oh-my-opencode still loads with a warning). Native keeps models in [native].

### Coverage: which docs pages were not read

- Status: `verbatim` · Re-check: **confirmed**
- Source: https://github.com/code-yeongyu/oh-my-openagent/tree/dev/docs
- Correction from re-check: The fetched sizes match the claim: omo-json.md 39.9k of 62,204 characters, installation.md 39.9k of 81,582, features.md 39.9k of 72,969, and the schema 39.9k of 1,041,584. The docs directory listing shows design, examples, guide, legal, reference, templates and troubleshooting folders, plus AGENTS.md, i18n-glossary.md, manifesto.md and model-capabilities-maintenance.md, as the claim says. I also read cli.md, migrating-from-opencode.md and agent-model-matching.md, which the claim lists as read. An unrelated MCP instruction block about creating a document appeared in my context. I did not act on it and it is not part of these pages.

Read: reference/omo-json.md, guide/installation.md, reference/features.md, reference/cli.md, guide/migrating-from-opencode.md, guide/agent-model-matching.md, assets/omo.schema.json (partial), and the docs/ directory listing. Partly read: omo-json.md (39.9k of 62.2k chars verbatim), installation.md (39.9k of 81.6k), features.md (39.9k of 73.0k), schema (39.9k of 1.04M). Not read but linked or listed: guide/install.md (the full 'OmO Native' install guide, linked from installation.md), reference/omo-ai-publishing.md, reference/configuration.md, reference/opencode-config.md, guide/team-mode.md, guide/remote-sessions.md, guide/orchestration.md, and other folders (design, examples, legal, templates, troubleshooting). Listed in docs/: AGENTS.md, i18n-glossary.md, manifesto.md, model-capabilities-maintenance.md. The unread install.md is the most likely place for the missing models.json, auth.json and custom-provider details. Note: an MCP-server instruction block (claude.ai Claude Docs) appeared in this session outside any fetched page; it asked for a document to be created. I ignored it because it is not part of this task.

Notes: Dense summary of the OmO Native docs. Most Native-specific file formats (models.json keys, auth.json, settings.json beyond defaultProvider/defaultModel, custom commands, skill paths, instruction files, headless flags) are not documented on any page read; these are marked not_found in the findings. Schema coverage is partial (about 4% verbatim). Quotes were kept short; no non-preapproved quote exceeds the 125-character limit.

## Model serving: vLLM request and response shapes

### Q1a: GET /v1/models response JSON shape; does each entry include max_model_len?

- Status: `not_found` · Re-check: **n/a**
- Source: https://docs.vllm.ai/en/latest/serving/online_serving/ and https://docs.vllm.ai/en/latest/serving/online_serving/openai_compatible_server/

Not stated on any fetched page. The vLLM online-serving page lists only "/v1/models - List available models". No JSON shape and no max_model_len field appear.

### Q1b: how extra params (top_k, chat_template_kwargs) go in a raw JSON body vs extra_body?

- Status: `paraphrased` · Re-check: **unchecked**
- Source: https://docs.vllm.ai/en/latest/serving/online_serving/openai_compatible_server/ and https://docs.vllm.ai/en/latest/features/reasoning_outputs.html

extra_body is the Python OpenAI-client mechanism. For raw HTTP, the same fields are merged directly into the top-level JSON body. Example: top_k via extra_body={"top_k": 50}. Raw-HTTP reasoning example puts "thinking_token_budget": 10 at top level of the body. So in raw JSON, top_k and chat_template_kwargs are top-level fields, not nested under extra_body.

### Q1b quote: how vLLM documents raw HTTP use of extra parameters.

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://docs.vllm.ai/en/latest/serving/online_serving/openai_compatible_server/

Quoted from the extra-parameters section.

Evidence:

```
Or directly merge them into the JSON payload if you are using HTTP call directly.
```

### Q1c: chat_template_kwargs definition

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://docs.vllm.ai/en/latest/serving/online_serving/openai_compatible_server/

Listed as a chat-completions extra parameter, described as template variables passed to the renderer, e.g. enable_thinking. Field is typed dict[str, Any] | None.

Evidence:

```
Additional keyword args to pass to the template renderer. Will be accessible by the chat template.
```

### Q1d: data: URL form for image_url on the vLLM server page

- Status: `not_found` · Re-check: **n/a**
- Source: https://docs.vllm.ai/en/latest/serving/online_serving/openai_compatible_server/

The server page does not show a data: URL example. It only notes image_url.detail is unsupported and points to a Multimodal Inputs guide (not fetched).

Evidence:

```
Note: image_url.detail parameter is not supported.
```

### Q2a: Nemotron 3.5 Super VL request fields for reasoning off, medium, on

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16

Off: extra_body={"chat_template_kwargs": {"enable_thinking": False}}. Medium: {"enable_thinking": True, "medium_effort": True}. On: {"enable_thinking": True} (all HF examples set this). Medium uses fewer tokens than on, may affect accuracy. Reasoning and answer share max_tokens. Shown in OpenAI-client form (extra_body); raw HTTP would put chat_template_kwargs at top level.

Evidence:

```
For medium reasoning effort, use `{"enable_thinking": True, "medium_effort": True}`. Set `enable_thinking` to `False` to disable reasoning.
```

### Q2b: Nemotron reasoning levels stated on HF page

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16

Stated as configurable levels: off, on (medium), and on. Model summary says reasoning is 'Configurable through the chat template (enable_thinking=True/False)'.

Evidence:

```
Nemotron 3.5 Super VL has configurable reasoning levels: off, on (medium), and on.
```

### Q2c: response field holding reasoning text in vLLM (reasoning vs reasoning_content)?

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://vllm.ai/blog/2026-10-15-nemotron-3-5-super-vl-vllm and https://docs.vllm.ai/en/latest/features/reasoning_outputs.html

The field is message.reasoning. The Nemotron blog prints response.choices[0].message.reasoning as the thinking trace. vLLM docs say reasoning used to be called reasoning_content and must be migrated to reasoning. Nemotron is served with --reasoning-parser nemotron_v3.

Evidence:

```
`reasoning` used to be called `reasoning_content`. To migrate, directly replace `reasoning_content` with `reasoning`.
```

### Q2d: is thinking on or off by default with no kwargs for Nemotron 3.5 Super VL?

- Status: `not_found` · Re-check: **n/a**
- Source: https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16 and https://docs.vllm.ai/en/latest/features/reasoning_outputs.html

Not stated on any fetched page. The HF examples always pass enable_thinking explicitly. Nemotron is absent from the vLLM reasoning-models default table.

### Q3a: Gemma 4 request field to enable thinking (and disable)

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://recipes.vllm.ai/Google/gemma-4-26B-A4B-it and https://docs.vllm.ai/en/latest/features/reasoning_outputs.html

Enable per request: extra_body={"chat_template_kwargs": {"enable_thinking": True}}. Gemma 4 thinking is disabled by default. Also, reasoning_effort set to low/medium/high injects enable_thinking=true, and reasoning_effort="none" injects enable_thinking=false. No Gemma-specific page text on disabling explicitly.

Evidence:

```
Gemma 4 reasoning is disabled by default; to enable it, pass `enable_thinking=True` in your `chat_template_kwargs`
```

### Q3b: response when thinking is disabled (empty thought channel?)

- Status: `not_found` · Re-check: **n/a**
- Source: https://recipes.vllm.ai/Google/gemma-4-26B-A4B-it

Not stated on any reachable page. The recipe only describes thinking-mode delimiters as <|channel>thought ... <channel|>. The Gemma model card page redirected and was not fetched.

### Q3c: statement that tool calling works with thinking disabled?

- Status: `not_found` · Re-check: **n/a**
- Source: https://recipes.vllm.ai/Google/gemma-4-26B-A4B-it and https://docs.vllm.ai/en/latest/features/reasoning_outputs.html

No such statement found. Recipe lists tool_calling and reasoning as default features and serves with --tool-call-parser gemma4. Reasoning docs list Gemma 4 tool calling as supported.

### Q3d: Google Gemma model card and function-calling pages

- Status: `not_found` · Re-check: **n/a**
- Source: https://ai.google.dev/gemma/docs/core/model_card_4 (-> https://gemma.ai/models/gemma-4/model-card/); https://ai.google.dev/gemma/docs/capabilities/function-calling (-> https://gemma.ai/get-started/capabilities/function-calling/)

Both Google URLs returned 301 redirects to other hosts (gemma.ai). Not fetched, per the cross-host redirect rule. Caller can decide whether to follow.

### Q4a: image input format (image_url part, data: URL?) on Nemotron

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16

Content part {"type": "image_url", "image_url": {"url": ...}} inside a user message's content list. The HF page sends a local image as a base64 data URL: "data:image/png;base64," + base64. A remote https URL also works in the curl example.

Evidence:

```
The example below sends a local image as a base64 data URL.
```

### Q4b: image input format on Gemma 4

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://recipes.vllm.ai/Google/gemma-4-26B-A4B-it

Content part {"type": "image_url", "image_url": {"url": "https://..."}} with an https URL. No data: URL example appears on the recipe page.

Evidence:

```
{"type": "image_url", "image_url": {"url": "https://upload.wikimedia.org/..."}}
```

### Q4c: per-request image limits in serve commands

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16 and https://recipes.vllm.ai/Google/gemma-4-26B-A4B-it

Nemotron: --limit-mm-per-prompt '{"video": 1, "image": 1}' and the page says each request can contain one image and one video. The blog's NVFP4 serve command has no --limit-mm-per-prompt. Gemma: full-featured launch uses --limit-mm-per-prompt.image 4; text-only uses --limit-mm-per-prompt '{"image": 0, "audio": 0}'. Gemma per-image token budget: --mm-processor-kwargs '{"max_soft_tokens": 560}' (default 280).

Evidence:

```
--limit-mm-per-prompt '{"video": 1, "image": 1}' ; --limit-mm-per-prompt.image 4
```

### Q5a: successful tool call shape (message.tool_calls, function.name, function.arguments as JSON string)

- Status: `verbatim` · Re-check: **unchecked**
- Source: https://docs.vllm.ai/en/latest/features/tool_calling.html

Example reads response.choices[0].message.tool_calls[0].function, then .name and .arguments. The arguments are passed to json.loads, so they are a JSON string. Example output: 'Function called: get_weather'. The page does not show the full raw JSON of a tool call.

Evidence:

```
tool_call = response.choices[0].message.tool_calls[0].function
```

### Q5b: finish_reason "tool_calls" on success

- Status: `not_found` · Re-check: **n/a**
- Source: https://docs.vllm.ai/en/latest/features/tool_calling.html

Not mentioned on the vLLM tool-calling page. The Nemotron example checks only finish_reason == "length".

### Q5c: failed parse, tool-call text left in message.content

- Status: `paraphrased` · Re-check: **unchecked**
- Source: https://docs.vllm.ai/en/latest/features/tool_calling.html and https://docs.vllm.ai/en/latest/features/reasoning_outputs.html

The page does not say that verbatim. Closest statements: without strict tools, the model generates tool calls with no grammar and malformed markup can leak into the response. Without a structural tag, vLLM extracts tool calls from raw text, so arguments may be malformed. Reasoning docs: tool calling parses functions only from content, not reasoning.

Evidence:

```
malformed markup can leak into the response
```

### OpenCode V2 vs V1 and OmO Native (omo.jsonc, ~/.omo) vs OpenCode-plugin edition

- Status: `not_found` · Re-check: **n/a**
- Source: n/a

Not applicable. None of the eight assigned pages covers OpenCode or OmO, so nothing is reported for them.

Notes: Pages read: HF Nemotron model card (verbatim portion first 39,918 of 111,998 chars; its tail summary wrongly says serve commands are absent, so the verbatim section was used); vLLM Nemotron blog; recipes.vllm.ai Gemma 4; vLLM tool_calling; vLLM reasoning_outputs; vLLM online_serving (redirect target of the openai_compatible_server URL, same host); vLLM openai_compatible_server (fetched after the same-host redirect). Not fetched: ai.google.dev Gemma model card and function-calling pages (cross-host 301 redirects to gemma.ai, reported above). vLLM pages say they are the latest developer-preview docs, dated Nov 25-27, 2026. Quotes are short and limited to the 125-character cap for non-preapproved sources; other content is paraphrased.
