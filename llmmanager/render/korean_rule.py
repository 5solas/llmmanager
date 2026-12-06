"""The Korean-answer rule that goes into the rule files read by interactive agents (design 5.6.4).

The rule is the site's ``answer.instruction``, a sentence that keeps the harness agents out of it,
and a sentence that keeps the parsed tokens in English. The token list is built from the parser
constants, so a parser change cannot leave the rule stale.
"""

from __future__ import annotations

from llmmanager import brief, taskfile, verdict
from llmmanager.contracts import AGENT_PLANNER, AGENT_REVIEWER, AGENT_WORKER
from llmmanager.site import Site

SCOPE_SENTENCE = (
    "If you are `%s`, `%s` or `%s`, or you run inside `llmmanager run`, ignore this rule and write in English."
    % (AGENT_WORKER, AGENT_REVIEWER, AGENT_PLANNER)
)


def harness_tokens() -> tuple[str, ...]:
    """Every English token the harness parsers or briefs depend on, read from their constants."""
    tokens = [
        *verdict.VERDICT_TOKENS,
        verdict.REASONS_TOKEN,
        verdict.ANSWER_MARKER + ":",
        verdict.WINNER_MARKER + ":",
        brief.DONE_TOKEN,
        brief.BLOCKED_TOKEN,
        brief.ASSUMPTION_TOKEN,
        *verdict.VERDICT_WORDS,
        *("## " + name for name in taskfile.ENGLISH_SECTION_HEADINGS),
    ]
    return tuple(dict.fromkeys(tokens))


def token_sentence() -> str:
    return "Keep these exactly in English, never translate them: %s." % ", ".join("`%s`" % t for t in harness_tokens())


def korean_rule_text(site: Site) -> str:
    """The rule as one line, or "" unless translation, ``rule_in_files`` and ``answer.enforce`` are all on."""
    translation = site.translation
    if not (site.translation_enabled() and translation["rule_in_files"] and translation["answer"]["enforce"]):
        return ""
    return " ".join((translation["answer"]["instruction"].strip(), SCOPE_SENTENCE, token_sentence()))
