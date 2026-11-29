"""Running external commands: captured output, a hard timeout, no hanging on input."""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, Optional, Sequence, Union

from llmmanager.contracts import ProcResult

_KILL_WAIT_S = 10  # how long to wait for a killed process to go away


def tail(text: str, max_chars: int = 4000) -> str:
    """The last ``max_chars`` characters of ``text``, marked when something was cut."""
    if len(text) <= max_chars:
        return text
    return "...(truncated)...\n" + text[len(text) - max_chars :]


class _Job:
    """Windows Job Object holding a command and all it starts; does nothing on other systems.

    ``taskkill /T`` walks live parent links only, so it misses a process whose
    parent has exited. Job membership is inherited and survives that.
    """

    def __init__(self, child: subprocess.Popen) -> None:
        self._api = None
        self._handle = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            api = ctypes.WinDLL("kernel32")
            api.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            api.CreateJobObjectW.restype = wintypes.HANDLE
            api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            api.OpenProcess.restype = wintypes.HANDLE
            api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            api.AssignProcessToJobObject.restype = wintypes.BOOL
            api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            api.TerminateJobObject.restype = wintypes.BOOL
            api.CloseHandle.argtypes = [wintypes.HANDLE]
            api.CloseHandle.restype = wintypes.BOOL
        except (ImportError, OSError, AttributeError):
            return  # no Job Objects here: the timeout falls back to taskkill alone
        job = api.CreateJobObjectW(None, None)
        if not job:
            return
        process = api.OpenProcess(0x0101, False, child.pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        joined = bool(process) and bool(api.AssignProcessToJobObject(job, process))
        if process:
            api.CloseHandle(process)
        if not joined:
            api.CloseHandle(job)
            return
        self._api = api
        self._handle = job

    def terminate(self) -> None:
        """Kill every process in the job."""
        if self._handle:
            self._api.TerminateJobObject(self._handle, 1)

    def close(self) -> None:
        """Release the job; processes still in it keep running."""
        if self._handle:
            self._api.CloseHandle(self._handle)
            self._handle = None


def _kill_tree(child: subprocess.Popen, job: _Job) -> None:
    """Kill ``child`` and every process it started."""
    if os.name == "nt":
        # taskkill first, while the parent links are alive: it also reaches a process
        # started in the instant before the child joined the job. The job gets the rest.
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(child.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_KILL_WAIT_S,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        job.terminate()
    else:
        try:
            os.killpg(child.pid, signal.SIGKILL)  # the child leads its own session and group
        except OSError:
            pass
    try:
        child.kill()  # in case the tree kill did not reach the child itself
    except OSError:
        pass
    try:
        child.wait(timeout=_KILL_WAIT_S)
    except subprocess.TimeoutExpired:
        pass


def _read(stream) -> str:
    stream.seek(0)
    return stream.read().decode("utf-8", errors="replace").replace("\r\n", "\n")


def run(
    cmd: Union[Sequence[str], str],
    *,
    cwd: Optional[Path] = None,
    timeout: Optional[float] = None,
    env: Optional[Dict[str, str]] = None,
    shell: bool = False,
    input_text: Optional[str] = None,
) -> ProcResult:
    """Run a command until it ends or the timeout kills it; a command that cannot start is reported, not raised."""
    argv = cmd if isinstance(cmd, str) else [str(part) for part in cmd]
    name = argv if isinstance(argv, str) else (argv or [""])[0]
    started = time.monotonic()

    def failed(message: str) -> ProcResult:
        return ProcResult(argv, None, "", "", time.monotonic() - started, error=message)

    if not argv:
        return failed("empty command")
    if cwd is not None and not Path(cwd).is_dir():
        return failed("working directory does not exist: %s" % cwd)

    merged = dict(os.environ)
    for key, value in (env or {}).items():
        if os.name == "nt":
            # Windows names are case-insensitive: replace the entry under any spelling, but
            # keep the caller's spelling, which case-sensitive children (Git Bash) look up.
            for old in [k for k in merged if k.upper() == key.upper()]:
                del merged[old]
        merged[key] = value

    # Output goes to files, not pipes: a process the command left running would
    # keep a pipe open and block the read long after the command itself ended.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as feed:
        stdin = subprocess.DEVNULL
        if input_text is not None:
            # A lone surrogate (broken \ud83d-style escape in model output) becomes "?".
            feed.write(input_text.encode("utf-8", errors="replace"))
            feed.seek(0)
            stdin = feed
        try:
            child = subprocess.Popen(
                argv,
                cwd=None if cwd is None else str(cwd),
                env=merged,
                shell=shell,
                stdin=stdin,
                stdout=out,
                stderr=err,
                start_new_session=os.name != "nt",
            )
        except FileNotFoundError:
            return failed("command not found: %s" % name)
        except (OSError, ValueError) as exc:
            return failed("cannot start %s: %s" % (name, exc))

        job = _Job(child)
        timed_out = False
        try:
            child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(child, job)
        except BaseException:  # Ctrl+C: do not leave the command running behind us
            _kill_tree(child, job)
            raise
        finally:
            job.close()
        return ProcResult(
            argv=argv,
            returncode=None if timed_out else child.returncode,
            stdout=_read(out),
            stderr=_read(err),
            duration_s=time.monotonic() - started,
            timed_out=timed_out,
        )
