"""No generated file and no package source may tell anyone to run llmmanager the old way."""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

from llmmanager.invocation import invocation_text
from llmmanager.render import render_all
from tests.support import make_site

LEGACY = ("python -m llmmanager", "pip install -e", "PYTHONPATH")
PACKAGE = Path(__file__).resolve().parent.parent / "llmmanager"
# Ruling R1: the one named constant that may hold a run-outside-the-venv rollback command.
EXEMPT_CONSTANT = "ROLLBACK_NO_VENV_COMMAND"


def _without_rollback_section(text: str) -> str:
    return re.sub(r"^## 되돌리기\n.*?(?=^## |\Z)", "", text, flags=re.S | re.M)


def _legacy_in(text: str) -> list[str]:
    return [item for item in LEGACY if item in text]


def _exempt_values(source: str) -> list[str]:
    values = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == EXEMPT_CONSTANT for target in node.targets
        ):
            values.extend(
                sub.value
                for sub in ast.walk(node.value)
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
            )
    return values


class LegacyInvocationTests(unittest.TestCase):
    def test_rendered_output_has_no_legacy_strings(self) -> None:
        site = make_site()
        for artifact in render_all(site):
            text = artifact.content
            if artifact.relpath.endswith("INSTALL.md"):
                text = _without_rollback_section(text)
            self.assertEqual(_legacy_in(text), [], artifact.relpath)

    def test_package_source_has_no_legacy_strings(self) -> None:
        for path in sorted(PACKAGE.rglob("*")):
            if path.suffix not in (".py", ".md") or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".py":
                for value in _exempt_values(text):
                    text = text.replace(value, "")
            self.assertEqual(_legacy_in(text), [], str(path.relative_to(PACKAGE)))

    def test_rendered_output_contains_invocation(self) -> None:
        site = make_site()
        wanted = {
            "hermes/skills/llmmanager-run/SKILL.md",
            "opencode/commands/llmm-verify.md",
            "omo/SETUP.md",
        }
        found = {a.relpath: a.content for a in render_all(site) if a.relpath in wanted}
        self.assertEqual(set(found), wanted)
        for relpath, content in found.items():
            self.assertIn(invocation_text(site), content, relpath)


if __name__ == "__main__":
    unittest.main()
