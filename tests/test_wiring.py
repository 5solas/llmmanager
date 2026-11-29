"""Tests for llmmanager.wiring."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import List
from unittest import mock

from llmmanager import gitsafe, wiring
from llmmanager.contracts import CheckReport, Task
from llmmanager.engine import Engine
from llmmanager.site import HOME_ENV
from tests.support import make_site

GIT_AVAILABLE = shutil.which("git") is not None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git"] + list(args),
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=True,
    )


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    _write(path / "readme.txt", "hello\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "initial")


class WiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()

    def test_resolve_dirs_relative_absolute_and_home(self) -> None:
        cwd = self.root / "project"
        cwd.mkdir()
        site = make_site({"queue_dir": "my_queue", "runs_dir": "my_runs"})
        queue_dir, runs_dir = wiring.resolve_dirs(site, cwd)
        self.assertEqual(queue_dir, cwd / "my_queue")
        self.assertEqual(runs_dir, cwd / "my_runs")

        abs_queue = self.root / "abs_q"
        with mock.patch.dict(os.environ, {HOME_ENV: str(self.home)}):
            site2 = make_site({"queue_dir": str(abs_queue), "runs_dir": "~/runs_here"})
            q2, r2 = wiring.resolve_dirs(site2, cwd)
        self.assertEqual(q2, abs_queue)
        self.assertEqual(r2, self.home / "runs_here")

    def test_build_context_wires_real_collaborators(self) -> None:
        site = make_site({"limits": {"check_timeout_s": 42}})
        logs: List[str] = []
        run_dir = self.root / "runs" / "20261130-010000"
        ctx = wiring.build_context(site, run_dir, "20261130-010000", log=logs.append)

        self.assertIs(ctx.site, site)
        self.assertIsInstance(ctx.engine, Engine)
        self.assertEqual(ctx.run_id, "20261130-010000")
        self.assertEqual(ctx.run_dir, run_dir)
        self.assertIs(ctx.git_for, gitsafe.git_for)
        ctx.log("hello")
        self.assertEqual(logs, ["hello"])

        # Checker runs real llmmanager.checks.run_checks against a workdir.
        work = self.root / "work"
        _write(work / "out.txt", "ok\n")
        task = Task(id="t1", title="T", goal="G", deliverables=["out.txt"])
        report = ctx.checker(task, work)
        self.assertIsInstance(report, CheckReport)
        self.assertTrue(report.ok)

    @unittest.skipUnless(GIT_AVAILABLE, "git is not installed")
    def test_prepare_repositories_excludes_once_per_repo_and_logs_unusable(self) -> None:
        repo = self.root / "repo"
        _init_repo(repo)
        sub_a = repo / "sub_a"
        sub_b = repo / "sub_b"
        sub_a.mkdir()
        sub_b.mkdir()
        queue_dir = repo / "queue"
        runs_dir = repo / "runs"
        queue_dir.mkdir()
        runs_dir.mkdir()

        unborn = self.root / "unborn_repo"
        unborn.mkdir()
        _git(unborn, "init", "-q")

        broken = self.root / "broken_repo"
        broken.mkdir()
        _write(broken / ".git", "gitdir: /nonexistent/path/gitdir\n")

        plain = self.root / "plain_dir"
        plain.mkdir()

        logs: List[str] = []
        wiring.prepare_repositories(
            [sub_a, sub_b, unborn, unborn, broken, plain],
            queue_dir,
            runs_dir,
            log=logs.append,
        )

        # Queue and runs folders inside the repo are excluded and do not dirty the tree.
        _write(queue_dir / "ready" / "t1.md", "task\n")
        _write(runs_dir / "r1" / "state.json", "{}\n")
        ws = gitsafe.git_for(repo)
        self.assertIsNotNone(ws)
        assert ws is not None
        self.assertTrue(ws.is_clean())

        exclude_text = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertEqual(exclude_text.splitlines().count("/queue/"), 1)
        self.assertEqual(exclude_text.splitlines().count("/runs/"), 1)

        # Unborn repo and broken repo each logged once; plain dir logged nothing.
        self.assertEqual(len(logs), 2)
        joined = "\n".join(logs).lower()
        self.assertIn("no commits", joined)
        self.assertIn("refused", joined)
        self.assertNotIn("plain_dir", joined)


if __name__ == "__main__":
    unittest.main()
