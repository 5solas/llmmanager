"""Tests for llmmanager.proc: running external commands safely."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from llmmanager import proc
from llmmanager.contracts import ProcResult

PY = sys.executable

# Parent of a 60 s sleeper: starts it, then sleeps itself. argv[1] is the pid file.
SPAWNER = """\
import subprocess, sys, time
code = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)"
subprocess.Popen([sys.executable, "-c", code, sys.argv[1]])
time.sleep(60)
"""

# Like SPAWNER, but the sleeper is started by a launcher that exits at once, so the
# sleeper's parent is already gone when the timeout comes. argv[1] is the pid file.
DETACHER = """\
import subprocess, sys, time
sleeper = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(40)"
launcher = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])"
subprocess.Popen([sys.executable, "-c", launcher, sleeper, sys.argv[1]])
time.sleep(60)
"""

# Prints every variable whose name is LLMM_MIXED_VAR in any spelling, as the child received it.
# os.environ upper-cases names on Windows; nt.environ keeps them as they were passed.
ENV_NAMES = """\
import os
raw = __import__("nt").environ if os.name == "nt" else os.environ
print(sorted("%s=%s" % (k, v) for k, v in raw.items() if k.upper() == "LLMM_MIXED_VAR"))
"""


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def wait_gone(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)


class RunBasicsTest(TempDirCase):
    def test_success_captures_stdout_and_stderr(self) -> None:
        cmd = [PY, "-c", "import sys; print('out'); print('err', file=sys.stderr)"]
        result = proc.run(cmd)
        self.assertIsInstance(result, ProcResult)
        self.assertEqual(result.stdout, "out\n")
        self.assertEqual(result.stderr, "err\n")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.ok)
        self.assertFalse(result.timed_out)
        self.assertEqual(result.error, "")
        self.assertEqual(result.argv, cmd)
        self.assertGreater(result.duration_s, 0)

    def test_nonzero_exit_is_not_ok_and_keeps_the_code(self) -> None:
        result = proc.run([PY, "-c", "import sys; print('partial'); sys.exit(3)"])
        self.assertEqual(result.returncode, 3)
        self.assertFalse(result.ok)
        self.assertFalse(result.timed_out)
        self.assertEqual(result.stdout, "partial\n")

    def test_missing_executable_returns_error_without_raising(self) -> None:
        result = proc.run(["llmm-no-such-program-xyz", "--version"])
        self.assertIsNone(result.returncode)
        self.assertIn("llmm-no-such-program-xyz", result.error)
        self.assertFalse(result.ok)
        self.assertFalse(result.timed_out)

    def test_bad_cwd_returns_error_without_raising(self) -> None:
        missing = self.tmp / "no-such-folder"
        result = proc.run([PY, "-c", "print('hi')"], cwd=missing)
        self.assertIsNone(result.returncode)
        self.assertIn("no-such-folder", result.error)
        self.assertFalse(result.ok)

    def test_empty_command_returns_error_without_raising(self) -> None:
        result = proc.run([])
        self.assertIsNone(result.returncode)
        self.assertTrue(result.error)

    def test_cwd_is_honoured(self) -> None:
        result = proc.run([PY, "-c", "open('marker.txt', 'w').write('x')"], cwd=self.tmp)
        self.assertTrue(result.ok, result)
        self.assertTrue((self.tmp / "marker.txt").is_file())

    def test_env_is_added_on_top_of_the_current_environment(self) -> None:
        code = "import os; print(os.environ['LLMM_PARENT_VAR'] + '|' + os.environ['LLMM_EXTRA_VAR'])"
        with mock.patch.dict(os.environ, {"LLMM_PARENT_VAR": "parent", "LLMM_EXTRA_VAR": "old"}):
            result = proc.run([PY, "-c", code], env={"LLMM_EXTRA_VAR": "new"})
            self.assertEqual(os.environ["LLMM_EXTRA_VAR"], "old")
        self.assertEqual(result.stdout, "parent|new\n")

    def test_env_name_reaches_the_child_spelled_as_given(self) -> None:
        with mock.patch.dict(os.environ, {"LLMM_MIXED_VAR": "old"}):
            result = proc.run([PY, "-c", ENV_NAMES], env={"llmm_Mixed_Var": "new"})
        self.assertTrue(result.ok, result)
        if os.name == "nt":  # one variable: the caller's spelling replaces the inherited entry
            expected = ["llmm_Mixed_Var=new"]
        else:  # names are case-sensitive: two different variables
            expected = ["LLMM_MIXED_VAR=old", "llmm_Mixed_Var=new"]
        self.assertEqual(result.stdout, "%r\n" % expected)

    def test_env_names_differing_only_in_case_are_sent_once_on_windows(self) -> None:
        with mock.patch.dict(os.environ, {"LLMM_MIXED_VAR": "old"}):
            result = proc.run([PY, "-c", ENV_NAMES], env={"llmm_mixed_var": "first", "Llmm_Mixed_Var": "last"})
        self.assertTrue(result.ok, result)
        if os.name == "nt":
            expected = ["Llmm_Mixed_Var=last"]
        else:
            expected = ["LLMM_MIXED_VAR=old", "Llmm_Mixed_Var=last", "llmm_mixed_var=first"]
        self.assertEqual(result.stdout, "%r\n" % expected)

    def test_non_utf8_output_does_not_raise(self) -> None:
        code = "import sys; sys.stdout.buffer.write(b'\\xff\\xfeok'); sys.stderr.buffer.write(b'\\xff')"
        result = proc.run([PY, "-c", code])
        self.assertTrue(result.ok, result)
        self.assertEqual(result.stdout, "��ok")
        self.assertEqual(result.stderr, "�")

    def test_utf8_output_is_decoded(self) -> None:
        code = "import sys; sys.stdout.buffer.write('\\ud55c\\uae00'.encode('utf-8'))"
        result = proc.run([PY, "-c", code])
        self.assertEqual(result.stdout, "한글")


class StdinTest(TempDirCase):
    def test_child_reading_stdin_returns_promptly(self) -> None:
        code = "import sys; data = sys.stdin.read(); print('read %d' % len(data))"
        started = time.monotonic()
        result = proc.run([PY, "-c", code], timeout=30)
        self.assertLess(time.monotonic() - started, 15)
        self.assertFalse(result.timed_out)
        self.assertTrue(result.ok, result)
        self.assertEqual(result.stdout, "read 0\n")

    def test_input_text_is_delivered(self) -> None:
        code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
        text = "first line\n한글 second"
        result = proc.run([PY, "-c", code], input_text=text, timeout=30)
        self.assertTrue(result.ok, result)
        self.assertEqual(result.stdout, text)

    def test_input_text_with_a_lone_surrogate_does_not_raise(self) -> None:
        code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
        result = proc.run([PY, "-c", code], input_text="a\udc80b", timeout=30)
        self.assertIsInstance(result, ProcResult)
        self.assertTrue(result.ok, result)
        self.assertEqual(result.stdout, "a?b")


class ShellTest(TempDirCase):
    def test_shell_true_runs_a_command_string(self) -> None:
        result = proc.run("echo llmm-shell-ok", shell=True)
        self.assertTrue(result.ok, result)
        self.assertEqual(result.stdout.strip(), "llmm-shell-ok")
        self.assertEqual(result.argv, "echo llmm-shell-ok")

    def test_shell_true_reports_the_exit_code(self) -> None:
        result = proc.run("exit 4", shell=True)
        self.assertEqual(result.returncode, 4)
        self.assertFalse(result.ok)


class TimeoutTest(TempDirCase):
    def read_pid(self, pid_file: Path) -> int:
        self.assertTrue(pid_file.is_file(), "the grandchild never started")
        return int(pid_file.read_text(encoding="utf-8"))

    def test_timeout_keeps_the_output_captured_so_far(self) -> None:
        code = (
            "import sys, time; print('before', flush=True); "
            "print('warn', file=sys.stderr, flush=True); time.sleep(60)"
        )
        started = time.monotonic()
        result = proc.run([PY, "-c", code], timeout=3)
        self.assertLess(time.monotonic() - started, 20)
        self.assertTrue(result.timed_out)
        self.assertIsNone(result.returncode)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "")
        self.assertEqual(result.stdout, "before\n")
        self.assertEqual(result.stderr, "warn\n")
        self.assertGreaterEqual(result.duration_s, 3)

    def test_timeout_kills_the_grandchild_too(self) -> None:
        pid_file = self.tmp / "grandchild.pid"
        started = time.monotonic()
        result = proc.run([PY, "-c", SPAWNER, str(pid_file)], timeout=5)
        self.assertLess(time.monotonic() - started, 25)
        self.assertTrue(result.timed_out)
        self.assertIsNone(result.returncode)
        pid = self.read_pid(pid_file)
        self.assertTrue(wait_gone(pid), "grandchild %d survived the timeout" % pid)

    def test_timeout_kills_the_tree_of_a_shell_command(self) -> None:
        script = self.tmp / "spawner.py"
        script.write_text(SPAWNER, encoding="utf-8")
        pid_file = self.tmp / "grandchild.pid"
        started = time.monotonic()
        result = proc.run('"%s" "%s" "%s"' % (PY, script, pid_file), shell=True, timeout=5)
        self.assertLess(time.monotonic() - started, 25)
        self.assertTrue(result.timed_out)
        pid = self.read_pid(pid_file)
        self.assertTrue(wait_gone(pid), "grandchild %d survived the timeout" % pid)

    def test_timeout_kills_a_descendant_whose_parent_already_exited(self) -> None:
        pid_file = self.tmp / "detached.pid"
        started = time.monotonic()
        result = proc.run([PY, "-c", DETACHER, str(pid_file)], timeout=5)
        self.assertLess(time.monotonic() - started, 25)
        self.assertTrue(result.timed_out)
        self.assertIsNone(result.returncode)
        pid = self.read_pid(pid_file)
        self.assertTrue(wait_gone(pid), "detached process %d survived the timeout" % pid)

    def test_background_process_holding_the_output_does_not_block(self) -> None:
        # The command itself exits at once; a process it left behind keeps stdout open.
        code = (
            "import subprocess, sys; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)']); print('started')"
        )
        started = time.monotonic()
        result = proc.run([PY, "-c", code], timeout=60)
        self.assertLess(time.monotonic() - started, 15)
        self.assertTrue(result.ok, result)
        self.assertEqual(result.stdout, "started\n")


class TailTest(unittest.TestCase):
    def test_short_text_is_returned_unchanged(self) -> None:
        self.assertEqual(proc.tail("abc", 10), "abc")
        self.assertEqual(proc.tail("abc", 3), "abc")
        self.assertEqual(proc.tail(""), "")

    def test_long_text_is_cut_and_marked(self) -> None:
        self.assertEqual(proc.tail("x" * 10 + "END", 3), "...(truncated)...\nEND")

    def test_default_limit_is_4000_characters(self) -> None:
        text = "a" * 5000
        self.assertEqual(proc.tail(text), "...(truncated)...\n" + "a" * 4000)
        self.assertEqual(proc.tail("a" * 4000), "a" * 4000)


if __name__ == "__main__":
    unittest.main()
