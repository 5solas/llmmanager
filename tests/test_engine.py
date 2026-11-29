from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union
from unittest import mock

from llmmanager.brief import file_reference_prompt
from llmmanager.contracts import AGENT_REVIEWER, AGENT_WORKER, ProcResult
from llmmanager.engine import Engine, build_command, extract_text
from llmmanager.errors import EngineError
from tests.fakes import fake_agent
from tests.support import make_site


def _minimal_subprocess_run(
    cmd: Union[Sequence[str], str],
    *,
    cwd: Optional[Path] = None,
    timeout: Optional[float] = None,
    env: Optional[Dict[str, str]] = None,
    shell: bool = False,
    input_text: Optional[str] = None,
) -> ProcResult:
    started = time.monotonic()
    merged_env = None
    if env is not None:
        merged_env = dict(os.environ)
        merged_env.update(env)
    argv_value: Union[List[str], str] = cmd if isinstance(cmd, str) else list(cmd)
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            timeout=timeout,
            env=merged_env,
            shell=shell,
            input=input_text,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        stdout_value = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr_value = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return ProcResult(
            argv=argv_value,
            returncode=None,
            stdout=stdout_value,
            stderr=stderr_value,
            duration_s=time.monotonic() - started,
            timed_out=True,
        )
    except OSError as exc:
        return ProcResult(
            argv=argv_value,
            returncode=None,
            stdout="",
            stderr="",
            duration_s=time.monotonic() - started,
            error=str(exc),
        )
    return ProcResult(
        argv=argv_value,
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        duration_s=time.monotonic() - started,
    )


# What llmmanager.proc.run reports for an argument a .cmd/.bat file cannot receive.
_LINE_BREAK_ERROR = "cannot start opencode: argument %d has a line break, which a .cmd/.bat file cannot receive"

SHIM_NAME = "llmm-fake-agent"


def _install_fake_agent_shim(folder: Path) -> None:
    """Install the fake agent in ``folder`` the way npm installs a tool on Windows: a .cmd shim."""
    folder.mkdir(parents=True, exist_ok=True)
    shim = '@echo off\r\n"%LLMM_TEST_PYTHON%" "%LLMM_TEST_FAKE_AGENT%" %*\r\n'
    (folder / (SHIM_NAME + ".cmd")).write_bytes(shim.encode("ascii"))


def _get_real_runner():
    try:
        from llmmanager.proc import run as proc_run

        return proc_run
    except ImportError:
        return _minimal_subprocess_run


class BuildCommandTest(unittest.TestCase):
    def test_substitutes_placeholders_without_variant(self):
        site = make_site(
            {
                "engines": {
                    "opencode": {
                        "command": [
                            "opencode",
                            "run",
                            "--agent",
                            "{agent}",
                            "--model",
                            "{model}",
                            "--brief",
                            "{brief}",
                            "{prompt}",
                        ]
                    }
                }
            }
        )
        brief_path = Path("/tmp/run1/brief.md")
        argv = build_command(
            site,
            agent=AGENT_WORKER,
            model_alias="strong",
            variant="",
            prompt_text="Do the task.",
            brief_path=brief_path,
        )
        self.assertEqual(
            argv,
            [
                "opencode",
                "run",
                "--agent",
                AGENT_WORKER,
                "--model",
                "corp/strong",
                "--brief",
                str(brief_path),
                "Do the task.",
            ],
        )

    def test_substitutes_model_with_variant(self):
        site = make_site()
        argv = build_command(
            site,
            agent=AGENT_WORKER,
            model_alias="strong",
            variant="think",
            prompt_text="Work now",
            brief_path=Path("/abs/brief.md"),
        )
        model_index = argv.index("--model")
        self.assertEqual(argv[model_index + 1], "corp/strong#think")

    def test_replacement_value_containing_placeholder_is_not_reexpanded(self):
        site = make_site()
        argv = build_command(
            site,
            agent=AGENT_WORKER,
            model_alias="fast",
            variant="",
            prompt_text="Keep {brief} and {model} literal",
            brief_path=Path("/abs/brief.md"),
        )
        self.assertEqual(argv[-1], "Keep {brief} and {model} literal")

    def test_unknown_engine_name_raises_engine_error(self):
        site = make_site()
        with self.assertRaises(EngineError):
            build_command(
                site,
                agent=AGENT_WORKER,
                model_alias="strong",
                variant="",
                prompt_text="hi",
                brief_path=Path("/abs/brief.md"),
                engine_name="missing",
            )


class ExtractTextTest(unittest.TestCase):
    def test_text_mode_strips_stdout(self):
        self.assertEqual(extract_text("  hello world \n\n", "text"), "hello world")

    def test_json_lines_collects_text_and_content_recursively_in_order(self):
        events = [
            json.dumps({"type": "step_start", "step": 1}),
            json.dumps({"type": "delta", "part": {"type": "text", "text": "first line"}}),
            json.dumps(
                {
                    "type": "message",
                    "payload": {
                        "content": [
                            {"type": "text", "text": "second line"},
                            {"type": "tool", "name": "edit", "text": ""},
                            {"type": "text", "text": "third line"},
                        ]
                    },
                }
            ),
            json.dumps({"role": "assistant", "content": "VERDICT: PASS"}),
        ]
        stdout = "\n".join(events) + "\n"
        self.assertEqual(
            extract_text(stdout, "json-lines"),
            "first line\nsecond line\nthird line\nVERDICT: PASS",
        )

    def test_json_lines_preserves_non_json_lines(self):
        stdout = (
            "plain banner line\n"
            + json.dumps({"type": "text", "text": "from json"})
            + "\n"
            + "trailing plain line\n"
        )
        self.assertEqual(
            extract_text(stdout, "json-lines"),
            "plain banner line\nfrom json\ntrailing plain line",
        )

    def test_json_lines_falls_back_to_stripped_stdout_when_nothing_collected(self):
        stdout = json.dumps({"type": "status", "ok": True}) + "\n"
        self.assertEqual(extract_text(stdout, "json-lines"), stdout.strip())

    def test_empty_stdout_returns_empty_string(self):
        self.assertEqual(extract_text("   \n", "json-lines"), "")
        self.assertEqual(extract_text("", "text"), "")

    def test_invalid_output_mode_raises_engine_error(self):
        with self.assertRaises(EngineError):
            extract_text("hello", "xml")

    def test_json_lines_sanitizes_lone_surrogates_and_preserves_valid_emoji(self):
        stdout = '{"type":"text","text":"REASONS:\\n- emoji cut \\ud83d and ok \\ud83d\\ude00\\nVERDICT: FAIL"}\n'
        extracted = extract_text(stdout, "json-lines")
        extracted.encode("utf-8")
        self.assertIn("VERDICT: FAIL", extracted)
        self.assertIn("\U0001f600", extracted)

    def test_json_lines_does_not_split_on_unicode_line_separators(self):
        stdout = (
            '{"type": "text", "text": "REASONS:\\n- fine\u2028more\u2029end\u0085ok\\nVERDICT: PASS"}\r\n'
            '{"type": "text", "text": "second line"}\r\n'
        )
        self.assertEqual(
            extract_text(stdout, "json-lines"),
            "REASONS:\n- fine\u2028more\u2029end\u0085ok\nVERDICT: PASS\nsecond line",
        )


class EngineRunAgentTest(unittest.TestCase):
    def test_file_reference_mode_writes_logs_and_passes_reference_prompt(self):
        recorded: Dict[str, Any] = {}

        def fake_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            recorded["cmd"] = list(cmd)
            recorded["cwd"] = cwd
            recorded["timeout"] = timeout
            return ProcResult(
                argv=list(cmd),
                returncode=0,
                stdout=json.dumps({"type": "text", "text": "DONE"}) + "\n",
                stderr="debug info\n",
                duration_s=0.25,
            )

        site = make_site()
        engine = Engine(site, run=fake_run)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workdir = root / "work"
            workdir.mkdir()
            log_dir = root / "logs" / "attempt-1"

            result = engine.run_agent(
                agent=AGENT_WORKER,
                model_alias="strong",
                prompt="Build the feature.\nDONE\n",
                workdir=workdir,
                timeout_s=120,
                log_dir=log_dir,
                variant="think",
            )

            self.assertTrue(result.ok)
            self.assertEqual(result.text, "DONE")
            self.assertEqual(result.returncode, 0)
            self.assertFalse(result.timed_out)
            self.assertEqual(result.duration_s, 0.25)
            self.assertEqual(recorded["cwd"], workdir)
            self.assertEqual(recorded["timeout"], 120)

            brief_path = (log_dir / "brief.md").resolve()
            self.assertTrue(brief_path.is_file())
            self.assertEqual(brief_path.read_text(encoding="utf-8"), "Build the feature.\nDONE\n")
            self.assertEqual(recorded["cmd"][-1], file_reference_prompt(brief_path))
            self.assertIn("corp/strong#think", recorded["cmd"])

            command_log = json.loads((log_dir / "command.json").read_text(encoding="utf-8"))
            self.assertEqual(command_log["argv"], recorded["cmd"])
            self.assertEqual(command_log["cwd"], str(workdir))
            self.assertEqual(command_log["timeout"], 120)
            self.assertEqual(
                (log_dir / "stdout.log").read_text(encoding="utf-8"),
                json.dumps({"type": "text", "text": "DONE"}) + "\n",
            )
            self.assertEqual((log_dir / "stderr.log").read_text(encoding="utf-8"), "debug info\n")

    def test_file_reference_mode_without_log_dir_uses_temp_file_during_run(self):
        seen_brief_content: List[str] = []
        seen_brief_paths: List[Path] = []

        def fake_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            prompt_arg = cmd[-1]
            self.assertIn("Read the file ", prompt_arg)
            path_str = prompt_arg.split("Read the file ", 1)[1].split(" completely", 1)[0]
            brief_file = Path(path_str)
            self.assertTrue(brief_file.is_absolute())
            self.assertTrue(brief_file.is_file())
            seen_brief_paths.append(brief_file)
            seen_brief_content.append(brief_file.read_text(encoding="utf-8"))
            return ProcResult(argv=list(cmd), returncode=0, stdout="ok\n", stderr="", duration_s=0.1)

        site = make_site({"engines": {"opencode": {"output": "text"}}})
        engine = Engine(site, run=fake_run)
        with tempfile.TemporaryDirectory() as tmp:
            result = engine.run_agent(
                agent=AGENT_REVIEWER,
                model_alias="fast",
                prompt="Check the code.",
                workdir=Path(tmp),
                timeout_s=60,
                log_dir=None,
            )
            self.assertTrue(result.ok)
            self.assertEqual(result.text, "ok")
            self.assertEqual(seen_brief_content, ["Check the code."])
            self.assertFalse(seen_brief_paths[0].exists())

    def test_inline_mode_passes_brief_directly_and_sets_absolute_brief_placeholder(self):
        recorded: Dict[str, Any] = {}

        def fake_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            recorded["cmd"] = list(cmd)
            return ProcResult(argv=list(cmd), returncode=0, stdout="inline ok\n", stderr="", duration_s=0.1)

        site = make_site(
            {
                "engines": {
                    "opencode": {
                        "command": ["agent", "--brief", "{brief}", "--prompt", "{prompt}"],
                        "prompt_mode": "inline",
                        "output": "text",
                    }
                }
            }
        )
        engine = Engine(site, run=fake_run)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "logs"
            result = engine.run_agent(
                agent=AGENT_WORKER,
                model_alias="strong",
                prompt="Inline brief text",
                workdir=root,
                timeout_s=30,
                log_dir=log_dir,
            )
            self.assertTrue(result.ok)
            self.assertEqual(recorded["cmd"][2], str((log_dir / "brief.md").resolve()))
            self.assertEqual(recorded["cmd"][4], "Inline brief text")

    def _inline_site(self):
        return make_site({"engines": {"opencode": {"prompt_mode": "inline", "output": "text"}}})

    def test_inline_brief_a_batch_file_cannot_receive_is_sent_as_file_reference(self):
        calls: List[List[str]] = []

        def shim_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            calls.append(list(cmd))
            for number, arg in enumerate(list(cmd)[1:], 1):
                if "\n" in arg or "\r" in arg:
                    return ProcResult(
                        argv=list(cmd),
                        returncode=None,
                        stdout="",
                        stderr="",
                        duration_s=0.0,
                        error=_LINE_BREAK_ERROR % number,
                    )
            return ProcResult(argv=list(cmd), returncode=0, stdout="DONE\n", stderr="", duration_s=0.1)

        engine = Engine(self._inline_site(), run=shim_run)
        brief = "Step one.\nStep two.\nDONE\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "logs"
            with self.assertLogs("llmmanager.engine", level="WARNING") as captured:
                result = engine.run_agent(
                    agent=AGENT_WORKER,
                    model_alias="strong",
                    prompt=brief,
                    workdir=root,
                    timeout_s=30,
                    log_dir=log_dir,
                )
                second = engine.run_agent(
                    agent=AGENT_WORKER,
                    model_alias="strong",
                    prompt=brief,
                    workdir=root,
                    timeout_s=30,
                    log_dir=root / "logs-2",
                )

            brief_path = (log_dir / "brief.md").resolve()
            self.assertTrue(result.ok, result)
            self.assertEqual(result.error, "")
            self.assertEqual(result.text, "DONE")
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[0][-1], brief)
            self.assertEqual(calls[1][-1], file_reference_prompt(brief_path))
            self.assertEqual(result.argv, calls[1])
            self.assertEqual(brief_path.read_text(encoding="utf-8"), brief)

            command_log = json.loads((log_dir / "command.json").read_text(encoding="utf-8"))
            self.assertEqual(command_log["argv"], calls[1])
            self.assertIn("file reference", command_log["note"])

            self.assertTrue(second.ok, second)
            # Said once per engine, not once per call.
            self.assertEqual(len(captured.records), 1)
            message = captured.records[0].getMessage()
            self.assertIn("file reference", message)
            self.assertIn("prompt_mode", message)
            message.encode("ascii")

    def test_inline_fallback_without_log_dir_reads_the_brief_during_the_run(self):
        seen: List[str] = []

        def shim_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            prompt_arg = list(cmd)[-1]
            if "\n" in prompt_arg:
                return ProcResult(
                    argv=list(cmd),
                    returncode=None,
                    stdout="",
                    stderr="",
                    duration_s=0.0,
                    error=_LINE_BREAK_ERROR % (len(cmd) - 1),
                )
            path_str = prompt_arg.split("Read the file ", 1)[1].split(" completely", 1)[0]
            seen.append(Path(path_str).read_text(encoding="utf-8"))
            return ProcResult(argv=list(cmd), returncode=0, stdout="ok\n", stderr="", duration_s=0.1)

        engine = Engine(self._inline_site(), run=shim_run)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertLogs("llmmanager.engine", level="WARNING"):
                result = engine.run_agent(
                    agent=AGENT_REVIEWER,
                    model_alias="fast",
                    prompt="Line one.\nLine two.",
                    workdir=Path(tmp),
                    timeout_s=30,
                )
        self.assertTrue(result.ok, result)
        self.assertEqual(seen, ["Line one.\nLine two."])

    def test_inline_start_failure_for_another_reason_is_not_run_again(self):
        calls: List[List[str]] = []

        def missing_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            calls.append(list(cmd))
            return ProcResult(
                argv=list(cmd),
                returncode=None,
                stdout="",
                stderr="",
                duration_s=0.0,
                error="command not found: opencode",
            )

        engine = Engine(self._inline_site(), run=missing_run)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = engine.run_agent(
                agent=AGENT_WORKER,
                model_alias="strong",
                prompt="Step one.\nStep two.\n",
                workdir=root,
                timeout_s=30,
                log_dir=root / "logs",
            )
            command_log = json.loads((root / "logs" / "command.json").read_text(encoding="utf-8"))
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "command not found: opencode")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-1], "Step one.\nStep two.\n")
        self.assertNotIn("note", command_log)

    def test_file_reference_start_failure_is_not_run_again(self):
        calls: List[List[str]] = []

        def refusing_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            calls.append(list(cmd))
            return ProcResult(
                argv=list(cmd),
                returncode=None,
                stdout="",
                stderr="",
                duration_s=0.0,
                error=_LINE_BREAK_ERROR % 2,
            )

        engine = Engine(make_site(), run=refusing_run)
        with tempfile.TemporaryDirectory() as tmp:
            result = engine.run_agent(
                agent=AGENT_WORKER,
                model_alias="strong",
                prompt="Step one.\nStep two.\n",
                workdir=Path(tmp),
                timeout_s=30,
            )
        self.assertFalse(result.ok)
        self.assertEqual(result.error, _LINE_BREAK_ERROR % 2)
        self.assertEqual(len(calls), 1)

    def test_nonzero_exit_and_unparseable_output_fails_cleanly_with_raw_logs_saved(self):
        def fake_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            return ProcResult(
                argv=list(cmd),
                returncode=2,
                stdout="{broken json output\n",
                stderr="fatal crash\n",
                duration_s=0.3,
            )

        site = make_site()
        engine = Engine(site, run=fake_run)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "logs"
            result = engine.run_agent(
                agent=AGENT_WORKER,
                model_alias="strong",
                prompt="Do work",
                workdir=root,
                timeout_s=30,
                log_dir=log_dir,
            )
            self.assertFalse(result.ok)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.raw_stdout, "{broken json output\n")
            self.assertEqual(result.raw_stderr, "fatal crash\n")
            self.assertEqual((log_dir / "stdout.log").read_text(encoding="utf-8"), "{broken json output\n")
            self.assertEqual((log_dir / "stderr.log").read_text(encoding="utf-8"), "fatal crash\n")

    def test_timeout_returns_not_ok_and_timed_out_true(self):
        def fake_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            return ProcResult(
                argv=list(cmd),
                returncode=None,
                stdout="partial output",
                stderr="still running",
                duration_s=5.0,
                timed_out=True,
            )

        site = make_site()
        engine = Engine(site, run=fake_run)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "logs"
            result = engine.run_agent(
                agent=AGENT_WORKER,
                model_alias="strong",
                prompt="Slow work",
                workdir=root,
                timeout_s=5,
                log_dir=log_dir,
            )
            self.assertFalse(result.ok)
            self.assertTrue(result.timed_out)
            self.assertIsNone(result.returncode)
            self.assertEqual((log_dir / "stdout.log").read_text(encoding="utf-8"), "partial output")
            self.assertEqual((log_dir / "stderr.log").read_text(encoding="utf-8"), "still running")

    def test_start_failure_returns_not_ok_with_error_without_raising(self):
        recorded: Dict[str, Any] = {}

        def fake_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            recorded["cmd"] = list(cmd)
            return ProcResult(
                argv=list(cmd),
                returncode=None,
                stdout="",
                stderr="",
                duration_s=0.01,
                error="command not found: opencode",
            )

        site = make_site()
        engine = Engine(site, run=fake_run)
        with tempfile.TemporaryDirectory() as tmp:
            result = engine.run_agent(
                agent=AGENT_WORKER,
                model_alias="strong",
                prompt="Do work",
                workdir=Path(tmp),
                timeout_s=30,
            )
            self.assertFalse(result.ok)
            self.assertEqual(recorded["cmd"][0], "opencode")
            self.assertEqual(result.error, "command not found: opencode")
            self.assertIsNone(result.returncode)

    def test_run_agent_handles_lone_surrogate_in_prompt_and_feedback_in_both_modes(self):
        surrogate_event = '{"type":"text","text":"REASONS:\\n- emoji cut \\ud83d\\nVERDICT: FAIL"}\n'

        def fake_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            return ProcResult(
                argv=list(cmd),
                returncode=0,
                stdout=surrogate_event,
                stderr="err \ud83d\n",
                duration_s=0.1,
            )

        for prompt_mode in ("file-reference", "inline"):
            with self.subTest(prompt_mode=prompt_mode):
                site = make_site({"engines": {"opencode": {"prompt_mode": prompt_mode}}})
                engine = Engine(site, run=fake_run)
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    first_log = root / "attempt-1"
                    first = engine.run_agent(
                        agent=AGENT_REVIEWER,
                        model_alias="fast",
                        prompt="Review \ud83d prompt",
                        workdir=root,
                        timeout_s=30,
                        log_dir=first_log,
                    )
                    self.assertTrue(first.ok)
                    first.text.encode("utf-8")

                    second_log = root / "attempt-2"
                    second = engine.run_agent(
                        agent=AGENT_WORKER,
                        model_alias="strong",
                        prompt="Previous feedback:\n" + first.text,
                        workdir=root,
                        timeout_s=30,
                        log_dir=second_log,
                    )
                    self.assertTrue(second.ok)
                    self.assertIn("VERDICT: FAIL", (second_log / "brief.md").read_text(encoding="utf-8"))
                    command_payload = json.loads((second_log / "command.json").read_text(encoding="utf-8"))
                    self.assertIsInstance(command_payload["argv"], list)

    def test_start_oserror_from_runner_returns_not_ok_and_writes_logs(self):
        def fake_run(cmd, *, cwd=None, timeout=None, env=None, shell=False, input_text=None):
            raise FileNotFoundError("opencode binary missing")

        site = make_site()
        engine = Engine(site, run=fake_run)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "logs"
            result = engine.run_agent(
                agent=AGENT_WORKER,
                model_alias="strong",
                prompt="Do work",
                workdir=root,
                timeout_s=30,
                log_dir=log_dir,
            )
            self.assertFalse(result.ok)
            self.assertIn("opencode binary missing", result.error)
            self.assertTrue((log_dir / "command.json").is_file())
            self.assertTrue((log_dir / "stdout.log").is_file())
            self.assertTrue((log_dir / "stderr.log").is_file())


class FakeAgentRoundTripTest(unittest.TestCase):
    def test_real_subprocess_round_trip_with_fake_agent(self):
        runner = _get_real_runner()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workdir = root / "repo"
            workdir.mkdir()
            scenario_path = root / "scenario.json"
            steps = [
                {
                    "expect_agent": AGENT_WORKER,
                    "write": {"out/result.txt": "hello\n"},
                    "copy_brief_to": "copied_brief.md",
                    "say": "First step DONE",
                    "format": "json",
                    "exit": 0,
                },
                {
                    "append": {"out/result.txt": "second\n"},
                    "say": "plain error output",
                    "format": "text",
                    "exit": 3,
                },
            ]
            scenario_path.write_text(json.dumps(steps), encoding="utf-8")

            site = make_site({"engines": {"opencode": {"command": fake_agent.command()}}})
            engine = Engine(site, run=runner)

            previous_env = os.environ.get("FAKE_AGENT_SCENARIO")
            os.environ["FAKE_AGENT_SCENARIO"] = str(scenario_path)
            try:
                log_dir_1 = root / "logs" / "step-1"
                result_1 = engine.run_agent(
                    agent=AGENT_WORKER,
                    model_alias="strong",
                    prompt="Task brief line 1\nTask brief line 2\n",
                    workdir=workdir,
                    timeout_s=30,
                    log_dir=log_dir_1,
                    variant="think",
                )

                self.assertTrue(result_1.ok, result_1)
                self.assertEqual(result_1.text, "First step DONE")
                self.assertEqual((workdir / "out" / "result.txt").read_text(encoding="utf-8"), "hello\n")
                self.assertEqual(
                    (workdir / "copied_brief.md").read_text(encoding="utf-8"),
                    "Task brief line 1\nTask brief line 2\n",
                )

                log_dir_2 = root / "logs" / "step-2"
                result_2 = engine.run_agent(
                    agent=AGENT_REVIEWER,
                    model_alias="fast",
                    prompt="Review brief",
                    workdir=workdir,
                    timeout_s=30,
                    log_dir=log_dir_2,
                )
                self.assertFalse(result_2.ok)
                self.assertEqual(result_2.returncode, 3)
                self.assertEqual(result_2.text, "plain error output")
                self.assertEqual((workdir / "out" / "result.txt").read_text(encoding="utf-8"), "hello\nsecond\n")

                # Third call repeats the last step.
                result_3 = engine.run_agent(
                    agent=AGENT_REVIEWER,
                    model_alias="fast",
                    prompt="Third brief",
                    workdir=workdir,
                    timeout_s=30,
                )
                self.assertFalse(result_3.ok)
                self.assertEqual(result_3.returncode, 3)
                self.assertEqual(
                    (workdir / "out" / "result.txt").read_text(encoding="utf-8"),
                    "hello\nsecond\nsecond\n",
                )
            finally:
                if previous_env is None:
                    os.environ.pop("FAKE_AGENT_SCENARIO", None)
                else:
                    os.environ["FAKE_AGENT_SCENARIO"] = previous_env

            calls_file = Path(str(scenario_path) + ".calls.jsonl")
            self.assertTrue(calls_file.is_file())
            calls = [json.loads(line) for line in calls_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(calls), 3)
            self.assertEqual(Path(calls[0]["cwd"]).resolve(), workdir.resolve())
            self.assertEqual(calls[0]["brief"], "Task brief line 1\nTask brief line 2\n")
            self.assertIn("corp/strong#think", calls[0]["argv"])
            self.assertEqual(calls[1]["brief"], "Review brief")

    def test_fake_agent_expect_agent_mismatch_fails(self):
        runner = _get_real_runner()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scenario_path = root / "scenario.json"
            scenario_path.write_text(json.dumps([{"expect_agent": AGENT_REVIEWER, "say": "ok"}]), encoding="utf-8")

            site = make_site({"engines": {"opencode": {"command": fake_agent.command()}}})
            engine = Engine(site, run=runner)

            previous_env = os.environ.get("FAKE_AGENT_SCENARIO")
            os.environ["FAKE_AGENT_SCENARIO"] = str(scenario_path)
            try:
                result = engine.run_agent(
                    agent=AGENT_WORKER,
                    model_alias="strong",
                    prompt="wrong agent test",
                    workdir=root,
                    timeout_s=30,
                )
                self.assertFalse(result.ok)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(AGENT_REVIEWER, result.raw_stderr)
            finally:
                if previous_env is None:
                    os.environ.pop("FAKE_AGENT_SCENARIO", None)
                else:
                    os.environ["FAKE_AGENT_SCENARIO"] = previous_env

    def test_fake_agent_sleep_triggers_timeout(self):
        runner = _get_real_runner()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scenario_path = root / "scenario.json"
            scenario_path.write_text(json.dumps([{"sleep": 10.0, "say": "too late"}]), encoding="utf-8")

            site = make_site({"engines": {"opencode": {"command": fake_agent.command()}}})
            engine = Engine(site, run=runner)

            previous_env = os.environ.get("FAKE_AGENT_SCENARIO")
            os.environ["FAKE_AGENT_SCENARIO"] = str(scenario_path)
            try:
                result = engine.run_agent(
                    agent=AGENT_WORKER,
                    model_alias="strong",
                    prompt="timeout test",
                    workdir=root,
                    timeout_s=1,
                )
                self.assertFalse(result.ok)
                self.assertTrue(result.timed_out)
            finally:
                if previous_env is None:
                    os.environ.pop("FAKE_AGENT_SCENARIO", None)
                else:
                    os.environ["FAKE_AGENT_SCENARIO"] = previous_env

    def test_fake_agent_inline_utf8_and_special_chars(self):
        runner = _get_real_runner()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scenario_path = root / "scenario.json"
            scenario_path.write_text(
                json.dumps([{"say": "한국어 응답: DONE", "write": {"note.txt": "완료\n"}}], ensure_ascii=False),
                encoding="utf-8",
            )
            site = make_site(
                {
                    "engines": {
                        "opencode": {
                            "command": fake_agent.command(),
                            "prompt_mode": "inline",
                        }
                    }
                }
            )
            engine = Engine(site, run=runner)

            previous_env = os.environ.get("FAKE_AGENT_SCENARIO")
            os.environ["FAKE_AGENT_SCENARIO"] = str(scenario_path)
            try:
                inline_prompt = "검사: <foo> | bar? 한글"
                result = engine.run_agent(
                    agent=AGENT_WORKER,
                    model_alias="strong",
                    prompt=inline_prompt,
                    workdir=root,
                    timeout_s=30,
                )
                self.assertTrue(result.ok, result)
                self.assertEqual(result.text, "한국어 응답: DONE")
                self.assertEqual((root / "note.txt").read_text(encoding="utf-8"), "완료\n")
            finally:
                if previous_env is None:
                    os.environ.pop("FAKE_AGENT_SCENARIO", None)
                else:
                    os.environ["FAKE_AGENT_SCENARIO"] = previous_env

            calls = [
                json.loads(line)
                for line in Path(str(scenario_path) + ".calls.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["brief"], "검사: <foo> | bar? 한글")

    @unittest.skipUnless(os.name == "nt", "only a .cmd/.bat shim cannot receive a line break")
    def test_multi_line_brief_reaches_an_agent_installed_as_cmd_shim_in_both_prompt_modes(self):
        from llmmanager.proc import run as proc_run

        brief = "검사 task: 100% of <a&b> | \"quoted\"\nSecond line.\nDONE\n"
        for prompt_mode in ("inline", "file-reference"):
            with self.subTest(prompt_mode=prompt_mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workdir = root / "work"
                workdir.mkdir()
                _install_fake_agent_shim(root / "bin")
                scenario_path = root / "scenario.json"
                scenario_path.write_text(
                    json.dumps([{"copy_brief_to": "copied_brief.md", "say": "shim DONE"}]),
                    encoding="utf-8",
                )
                command = [SHIM_NAME] + fake_agent.command()[2:]
                site = make_site(
                    {"engines": {"opencode": {"command": command, "prompt_mode": prompt_mode}}}
                )
                engine = Engine(site, run=proc_run)
                env = {
                    "PATH": str(root / "bin") + os.pathsep + os.environ.get("PATH", ""),
                    "LLMM_TEST_PYTHON": sys.executable,
                    "LLMM_TEST_FAKE_AGENT": str(Path(fake_agent.__file__).resolve()),
                    "FAKE_AGENT_SCENARIO": str(scenario_path),
                }
                log_dir = root / "logs"
                with mock.patch.dict(os.environ, env):
                    if prompt_mode == "inline":
                        with self.assertLogs("llmmanager.engine", level="WARNING"):
                            result = engine.run_agent(
                                agent=AGENT_WORKER,
                                model_alias="strong",
                                prompt=brief,
                                workdir=workdir,
                                timeout_s=60,
                                log_dir=log_dir,
                            )
                    else:
                        result = engine.run_agent(
                            agent=AGENT_WORKER,
                            model_alias="strong",
                            prompt=brief,
                            workdir=workdir,
                            timeout_s=60,
                            log_dir=log_dir,
                        )

                self.assertEqual(result.error, "")
                self.assertTrue(result.ok, result)
                self.assertEqual(result.text, "shim DONE")
                self.assertEqual((workdir / "copied_brief.md").read_text(encoding="utf-8"), brief)
                calls = [
                    json.loads(line)
                    for line in Path(str(scenario_path) + ".calls.jsonl")
                    .read_text(encoding="utf-8")
                    .splitlines()
                    if line.strip()
                ]
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["agent"], AGENT_WORKER)
                self.assertEqual(calls[0]["brief"], brief)
                self.assertEqual(
                    calls[0]["prompt"], file_reference_prompt((log_dir / "brief.md").resolve())
                )

    def test_fake_agent_concurrent_invocations_do_not_collide(self):
        runner = _get_real_runner()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scenario_path = root / "scenario.json"
            scenario_path.write_text(
                json.dumps([{"say": "ANSWER: one"}, {"say": "ANSWER: two"}]),
                encoding="utf-8",
            )
            site = make_site({"engines": {"opencode": {"command": fake_agent.command()}}})
            engine = Engine(site, run=runner)

            previous_env = os.environ.get("FAKE_AGENT_SCENARIO")
            os.environ["FAKE_AGENT_SCENARIO"] = str(scenario_path)
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [
                        pool.submit(
                            engine.run_agent,
                            agent=AGENT_REVIEWER,
                            model_alias="strong",
                            prompt="prompt 1",
                            workdir=root,
                            timeout_s=30,
                        ),
                        pool.submit(
                            engine.run_agent,
                            agent=AGENT_REVIEWER,
                            model_alias="fast",
                            prompt="prompt 2",
                            workdir=root,
                            timeout_s=30,
                        ),
                    ]
                    results = [future.result() for future in futures]

                self.assertTrue(all(item.ok for item in results))
                self.assertEqual(sorted(item.text for item in results), ["ANSWER: one", "ANSWER: two"])
            finally:
                if previous_env is None:
                    os.environ.pop("FAKE_AGENT_SCENARIO", None)
                else:
                    os.environ["FAKE_AGENT_SCENARIO"] = previous_env

            calls = [
                json.loads(line)
                for line in Path(str(scenario_path) + ".calls.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(calls), 2)
            self.assertEqual(sorted(call["step_index"] for call in calls), [0, 1])

    def test_file_lock_retries_permission_error_on_delete_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "scenario.json.lock"
            real_open = os.open
            attempts = {"count": 0}

            def flaky_open(path, flags, *args, **kwargs):
                attempts["count"] += 1
                if attempts["count"] <= 2:
                    raise PermissionError(13, "Access is denied")
                return real_open(path, flags, *args, **kwargs)

            with mock.patch("tests.fakes.fake_agent.os.open", side_effect=flaky_open):
                with fake_agent._file_lock(lock_path, timeout_s=2.0):
                    self.assertTrue(lock_path.exists())
            self.assertEqual(attempts["count"], 3)
            self.assertFalse(lock_path.exists())

    def test_fake_agent_high_concurrency_does_not_fail(self):
        runner = _get_real_runner()
        worker_count = 12
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scenario_path = root / "scenario.json"
            steps = [{"say": "STEP %d" % index} for index in range(worker_count)]
            scenario_path.write_text(json.dumps(steps), encoding="utf-8")
            site = make_site({"engines": {"opencode": {"command": fake_agent.command()}}})
            engine = Engine(site, run=runner)

            previous_env = os.environ.get("FAKE_AGENT_SCENARIO")
            os.environ["FAKE_AGENT_SCENARIO"] = str(scenario_path)
            try:
                with ThreadPoolExecutor(max_workers=worker_count) as pool:
                    futures = [
                        pool.submit(
                            engine.run_agent,
                            agent=AGENT_REVIEWER,
                            model_alias="strong",
                            prompt="prompt %d" % index,
                            workdir=root,
                            timeout_s=30,
                        )
                        for index in range(worker_count)
                    ]
                    results = [future.result() for future in futures]

                self.assertTrue(all(item.ok for item in results), [r.raw_stderr for r in results if not r.ok])
                self.assertEqual(
                    sorted(item.text for item in results),
                    sorted("STEP %d" % index for index in range(worker_count)),
                )
            finally:
                if previous_env is None:
                    os.environ.pop("FAKE_AGENT_SCENARIO", None)
                else:
                    os.environ["FAKE_AGENT_SCENARIO"] = previous_env

            calls = [
                json.loads(line)
                for line in Path(str(scenario_path) + ".calls.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(calls), worker_count)
            self.assertEqual(sorted(call["step_index"] for call in calls), list(range(worker_count)))


if __name__ == "__main__":
    unittest.main()
