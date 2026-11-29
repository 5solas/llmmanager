"""Agent execution engine wrapper around an external CLI command."""

from __future__ import annotations

import json
import logging
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from llmmanager.brief import file_reference_prompt
from llmmanager.contracts import EngineResult, ProcResult, RunCommand
from llmmanager.errors import EngineError
from llmmanager.site import Site

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"\{(agent|model|prompt|brief)\}")
_VALID_PROMPT_MODES = ("file-reference", "inline")
_VALID_OUTPUT_MODES = ("json-lines", "text")


def _sanitize_utf8(text: str) -> str:
    # Broken JSON escapes such as lone surrogates (\ud83d) cannot be encoded
    # as strict UTF-8; replace them so downstream logs and briefs never crash.
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _write_utf8(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", errors="replace", newline="\n") as handle:
        handle.write(text)


def _engine_config(site: Site, engine_name: str) -> Dict[str, Any]:
    config = site.engines.get(engine_name)
    if not isinstance(config, dict):
        raise EngineError("unknown engine in site configuration: %r" % (engine_name,))
    return config


def _collect_text_fields(node: Any, collected: List[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("text", "content") and isinstance(value, str):
                if value:
                    collected.append(value)
            else:
                _collect_text_fields(value, collected)
    elif isinstance(node, list):
        for item in node:
            _collect_text_fields(item, collected)


def build_command(
    site: Site,
    *,
    agent: str,
    model_alias: str,
    variant: str = "",
    prompt_text: str,
    brief_path: Path,
    engine_name: str = "opencode",
) -> List[str]:
    """Build the engine argv list by substituting command template placeholders."""
    engine_config = _engine_config(site, engine_name)
    command_template = engine_config.get("command")
    if (
        not isinstance(command_template, list)
        or not command_template
        or not all(isinstance(token, str) for token in command_template)
    ):
        raise EngineError("engine %r command must be a non-empty list of strings" % (engine_name,))

    model_ref = site.opencode_model_ref(model_alias, variant)
    replacements = {
        "agent": agent,
        "model": model_ref,
        "prompt": prompt_text,
        "brief": str(brief_path),
    }
    return [
        _PLACEHOLDER_RE.sub(lambda match: replacements[match.group(1)], token)
        for token in command_template
    ]


def extract_text(stdout: str, output_mode: str) -> str:
    """Extract best-effort assistant text from raw engine stdout."""
    raw_stdout = stdout or ""
    if output_mode == "text":
        return _sanitize_utf8(raw_stdout.strip())
    if output_mode == "json-lines":
        collected: List[str] = []
        # Split on LF/CRLF only; str.splitlines() also breaks on U+2028/U+2029/U+0085,
        # which are valid unescaped characters inside JSON strings.
        for raw_line in raw_stdout.split("\n"):
            line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                collected.append(line)
            else:
                _collect_text_fields(parsed, collected)
        if collected:
            return _sanitize_utf8("\n".join(collected))
        return _sanitize_utf8(raw_stdout.strip())
    raise EngineError("unsupported engine output mode: %r" % (output_mode,))


class Engine:
    """Runs configured CLI agent sessions and captures their outputs and logs."""

    def __init__(
        self,
        site: Site,
        run: Optional[RunCommand] = None,
        engine_name: str = "opencode",
    ) -> None:
        """Create an engine bound to a site configuration and command runner."""
        _engine_config(site, engine_name)
        self.site = site
        self._run = run
        self.engine_name = engine_name

    def _resolve_runner(self) -> RunCommand:
        if self._run is not None:
            return self._run
        from llmmanager.proc import run as proc_run

        return proc_run

    def _execute_with_brief(
        self,
        *,
        agent: str,
        model_alias: str,
        prompt: str,
        workdir_path: Path,
        timeout_s: int,
        log_dir_path: Optional[Path],
        brief_path: Path,
        variant: str,
        prompt_mode: str,
        output_mode: str,
    ) -> EngineResult:
        prompt_text = file_reference_prompt(brief_path) if prompt_mode == "file-reference" else prompt
        argv = build_command(
            self.site,
            agent=agent,
            model_alias=model_alias,
            variant=variant,
            prompt_text=prompt_text,
            brief_path=brief_path,
            engine_name=self.engine_name,
        )

        if log_dir_path is not None:
            command_payload = {
                "argv": argv,
                "cwd": str(workdir_path),
                "timeout": timeout_s,
            }
            _write_utf8(
                log_dir_path / "command.json",
                json.dumps(command_payload, ensure_ascii=False, indent=2) + "\n",
            )

        runner = self._resolve_runner()
        logger.debug("Running engine %s in %s with timeout=%s", self.engine_name, workdir_path, timeout_s)
        try:
            proc_result = runner(argv, cwd=workdir_path, timeout=timeout_s)
        except OSError as exc:
            logger.debug("Engine %s could not be started: %s", self.engine_name, exc)
            proc_result = ProcResult(
                argv=list(argv),
                returncode=None,
                stdout="",
                stderr="",
                duration_s=0.0,
                error=str(exc),
            )

        if log_dir_path is not None:
            _write_utf8(log_dir_path / "stdout.log", proc_result.stdout)
            _write_utf8(log_dir_path / "stderr.log", proc_result.stderr)

        extracted_text = extract_text(proc_result.stdout, output_mode)
        succeeded = proc_result.returncode == 0 and not proc_result.timed_out and not proc_result.error
        return EngineResult(
            ok=succeeded,
            text=extracted_text,
            raw_stdout=proc_result.stdout,
            raw_stderr=proc_result.stderr,
            returncode=proc_result.returncode,
            timed_out=proc_result.timed_out,
            duration_s=proc_result.duration_s,
            argv=list(argv),
            error=proc_result.error,
        )

    def run_agent(
        self,
        *,
        agent: str,
        model_alias: str,
        prompt: str,
        workdir: Path,
        timeout_s: int,
        log_dir: Optional[Path] = None,
        variant: str = "",
    ) -> EngineResult:
        """Execute one agent session and return its parsed and raw outcome."""
        engine_config = _engine_config(self.site, self.engine_name)
        prompt_mode = str(engine_config.get("prompt_mode", "file-reference"))
        if prompt_mode not in _VALID_PROMPT_MODES:
            raise EngineError("unsupported engine prompt_mode: %r" % (prompt_mode,))
        output_mode = str(engine_config.get("output", "json-lines"))
        if output_mode not in _VALID_OUTPUT_MODES:
            raise EngineError("unsupported engine output mode: %r" % (output_mode,))

        workdir_path = Path(workdir)
        if log_dir is not None:
            log_dir_path = Path(log_dir)
            log_dir_path.mkdir(parents=True, exist_ok=True)
            brief_path = (log_dir_path / "brief.md").resolve()
            _write_utf8(brief_path, prompt)
            return self._execute_with_brief(
                agent=agent,
                model_alias=model_alias,
                prompt=prompt,
                workdir_path=workdir_path,
                timeout_s=timeout_s,
                log_dir_path=log_dir_path,
                brief_path=brief_path,
                variant=variant,
                prompt_mode=prompt_mode,
                output_mode=output_mode,
            )

        with tempfile.TemporaryDirectory(prefix="llmm-engine-") as temp_dir:
            brief_path = (Path(temp_dir) / "brief.md").resolve()
            _write_utf8(brief_path, prompt)
            return self._execute_with_brief(
                agent=agent,
                model_alias=model_alias,
                prompt=prompt,
                workdir_path=workdir_path,
                timeout_s=timeout_s,
                log_dir_path=None,
                brief_path=brief_path,
                variant=variant,
                prompt_mode=prompt_mode,
                output_mode=output_mode,
            )
