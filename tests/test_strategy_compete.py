"""Tests for the compete strategy (fakes for engine, checker, reviewer and git)."""

from __future__ import annotations

import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from llmmanager.contracts import (
    AGENT_REVIEWER,
    AGENT_WORKER,
    MODE_FRESH,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STRATEGY_COMPETE,
    CheckItem,
    CheckReport,
    EngineResult,
    RunContext,
    Task,
    Verdict,
)
from llmmanager.errors import GitError
from llmmanager.strategies import compete
from tests.fakes.unused_git import UnusedGitMethods
from tests.support import make_site

RUN_ID = "20261130-101500"


def letter_of(workspace: Path) -> str:
    """Candidate letter from a path at or below a candidate folder (.../cand-B/wt/sub -> B)."""
    for part in reversed(Path(workspace).parts):
        if re.fullmatch(r"cand-[A-Z]", part):
            return part[-1]
    raise AssertionError("not a candidate path: %s" % workspace)


class FakeEngine:
    """Thread-safe engine: workers write a file, the judge returns a canned reply."""

    def __init__(self, judge_text: str = "Pros and cons.\nWINNER: B") -> None:
        self.judge_text = judge_text
        self.calls: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.worker_raises: dict[str, Exception] = {}
        self.worker_not_ok: list[str] = []
        self.worker_cannot_start: list[str] = []
        self.judge_raises: Exception | None = None
        self.judge_result: EngineResult | None = None
        self.on_worker: Callable[[Path], None] | None = None
        self.barrier: threading.Barrier | None = None
        self.active = 0
        self.max_active = 0

    def run_agent(self, *, agent, model_alias, prompt, workdir, timeout_s, log_dir=None, variant=""):
        call = dict(
            agent=agent,
            model_alias=model_alias,
            prompt=prompt,
            workdir=Path(workdir),
            timeout_s=timeout_s,
            log_dir=log_dir,
            variant=variant,
        )
        with self.lock:
            self.calls.append(call)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if agent != AGENT_WORKER:
                if self.judge_raises is not None:
                    raise self.judge_raises
                if self.judge_result is not None:
                    return self.judge_result
                return EngineResult(ok=True, text=self.judge_text)
            if self.barrier is not None:
                self.barrier.wait(timeout=10)
            letter = letter_of(workdir)
            if letter in self.worker_raises:
                raise self.worker_raises[letter]
            if letter in self.worker_cannot_start:
                return EngineResult(ok=False, text="", error="cannot start opencode: not found")
            if self.on_worker is not None:
                self.on_worker(Path(workdir))
            else:
                (Path(workdir) / "out.txt").write_text("made by %s\n" % letter, encoding="utf-8")
            if letter in self.worker_not_ok:
                return EngineResult(ok=False, text="", returncode=1)
            return EngineResult(ok=True, text="DONE")
        finally:
            with self.lock:
                self.active -= 1

    def workers(self) -> list[dict[str, Any]]:
        found = [c for c in self.calls if c["agent"] == AGENT_WORKER]
        return sorted(found, key=lambda c: str(c["workdir"]))

    def judges(self) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["agent"] == AGENT_REVIEWER]


BASE_COMMIT = "0" * 40


class FakeGitState:
    """Shared record of every git call made through any FakeGit.

    Calls are recorded with the root of the work tree they ran in, as the real
    workspace runs every git command at ``toplevel()``.
    """

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.apply_error: BaseException | None = None
        self.remove_error: Exception | None = None
        self.add_error_for: str | None = None
        self.patch_text: dict[str, str] = {}
        # Roots of the repository and of every worktree added to it.
        self.roots: list[Path] = []
        # Files of the starting commit (posix path from the repository root -> text): every worktree starts with them.
        self.tracked: dict[str, str] = {}
        # Per worktree root: the commit it is on, and the files of that commit when it is not the starting one.
        self.heads: dict[Path, str] = {}
        self.committed: dict[Path, dict[str, str]] = {}
        # What an interrupted earlier pass left: branches that exist, and the worktrees still registered on them.
        self.branches: set[str] = set()
        self.stale_worktrees: dict[Path, str] = {}
        self.branch_of: dict[Path, str] = {}  # the branch of every worktree added in this pass

    def named(self, name: str) -> list[tuple]:
        return [c for c in self.calls if c[0] == name]

    def root_of(self, path: Path) -> Path:
        found = [root for root in self.roots if root == path or root in path.parents]
        return max(found, key=lambda root: len(root.parts)) if found else path

    def files(self, root: Path) -> dict[str, str]:
        return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()}

    def commit(self, inside: Path) -> None:
        """What a candidate does when it runs ``git commit`` against the rules: its work is no longer uncommitted."""
        root = self.root_of(Path(inside))
        self.committed[root] = self.files(root)
        self.heads[root] = "commit-made-in-%s" % letter_of(root)


class FakeGit(UnusedGitMethods):
    def __init__(self, path: Path, state: FakeGitState) -> None:
        self.path = Path(path)
        self.state = state

    def toplevel(self) -> Path:
        return self.state.root_of(self.path)

    def head_commit(self) -> str:
        self.state.calls.append(("head_commit", self.toplevel()))
        return self.state.heads.get(self.toplevel(), BASE_COMMIT)

    def add_worktree(self, path: Path, branch: str) -> Path:
        self.state.calls.append(("add_worktree", self.toplevel(), Path(path), branch))
        if self.state.add_error_for and self.state.add_error_for in branch:
            raise GitError("cannot add worktree %s" % path)
        if branch in self.state.branches:
            raise GitError("fatal: a branch named '%s' already exists" % branch)
        if Path(path).exists():
            raise GitError("fatal: '%s' already exists" % path)
        Path(path).mkdir(parents=True)
        self.state.branches.add(branch)
        self.state.branch_of[Path(path)] = branch
        self.state.roots.append(Path(path))
        for name, text in self.state.tracked.items():
            target = Path(path) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return Path(path)

    def save_patch(self, dest: Path, base: str | None = None) -> bool:
        root = self.toplevel()
        self.state.calls.append(("save_patch", root, Path(dest), base))
        # Without a base, or with the commit the worktree is on now, only uncommitted work is in the patch.
        since_start = base == BASE_COMMIT or root not in self.state.committed
        before = self.state.tracked if since_start else self.state.committed[root]
        changed = sorted(name for name, text in self.state.files(root).items() if before.get(name) != text)
        if not changed:
            return False
        letter = letter_of(root)
        text = self.state.patch_text.get(letter) or "PATCH-OF-%s\n+%s\n" % (
            letter,
            (root / changed[0]).read_text(encoding="utf-8"),
        )
        Path(dest).write_text(text, encoding="utf-8")
        return True

    def apply_patch(self, patch: Path) -> None:
        self.state.calls.append(("apply_patch", self.toplevel(), Path(patch)))
        if self.state.apply_error is not None:
            raise self.state.apply_error

    def remove_worktree(self, path: Path, delete_branch: bool = True) -> None:
        self.state.calls.append(("remove_worktree", self.toplevel(), Path(path), delete_branch))
        if self.state.remove_error is not None:
            raise self.state.remove_error
        if Path(path) in self.state.stale_worktrees:
            # As the real workspace: the folder goes, and with it the branch the worktree was on.
            shutil.rmtree(str(path))
            branch = self.state.stale_worktrees.pop(Path(path))
        elif Path(path) in self.state.branch_of:
            # The folder is kept, so a test can still look at what the candidate wrote.
            branch = self.state.branch_of.pop(Path(path))
        else:
            raise GitError("fatal: '%s' is not a working tree" % path)
        if delete_branch:
            self.state.branches.discard(branch)


class CompeteTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.workdir = root / "project"
        self.workdir.mkdir()
        self.run_dir = root / "runs" / RUN_ID
        self.task_dir = self.run_dir / "tasks" / "t1"
        self.task_dir.mkdir(parents=True)

        self.engine = FakeEngine()
        self.git_state = FakeGitState()
        self.use_git = True
        self.passing = {"A", "B", "C", "D"}
        self.checker_raises: dict[str, Exception] = {}
        self.checker_calls: list[Path] = []
        self.review_verdict = Verdict(passed=True)
        self.review_calls: list[tuple] = []
        self.git_for_calls: list[Path] = []
        self.site = make_site()

    # ---- fakes -------------------------------------------------------------

    def checker(self, task: Task, workspace: Path) -> CheckReport:
        self.checker_calls.append(Path(workspace))
        letter = letter_of(workspace)
        if letter in self.checker_raises:
            raise self.checker_raises[letter]
        ok = letter in self.passing
        detail = "" if ok else "assertion failed in %s" % letter
        return CheckReport([CheckItem("command", "python -m unittest", ok, detail)])

    def reviewer(self, task: Task, model_alias: str, workdir: Path, log_dir: Path) -> Verdict:
        self.review_calls.append((model_alias, Path(workdir), Path(log_dir)))
        return self.review_verdict

    def git_for(self, path: Path) -> FakeGit | None:
        self.git_for_calls.append(Path(path))
        return FakeGit(path, self.git_state) if self.use_git else None

    def ctx(self) -> RunContext:
        return RunContext(
            site=self.site,
            engine=self.engine,
            run_id=RUN_ID,
            run_dir=self.run_dir,
            checker=self.checker,
            reviewer=self.reviewer,
            git_for=self.git_for,
            log=lambda message: None,
        )

    def task(self, **changes: Any) -> Task:
        values: dict[str, Any] = dict(
            id="t1",
            title="Add retry",
            goal="Add a retry helper.",
            deliverables=["out.txt"],
            checks=["python -m unittest"],
            strategy=STRATEGY_COMPETE,
        )
        values.update(changes)
        return Task(**values)

    def run_task(self, **changes: Any):
        return compete.execute(self.task(**changes), self.ctx(), self.workdir, self.task_dir)

    def removed(self) -> list[Path]:
        return sorted(c[2] for c in self.git_state.named("remove_worktree"))

    def comparison(self) -> str:
        return (self.task_dir / "comparison.md").read_text(encoding="utf-8")


class GitModeTests(CompeteTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.git_state.roots.append(self.workdir)  # the work folder is the root of its repository

    def test_two_pass_judge_picks_b_and_b_is_applied(self) -> None:
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.task_id, "t1")
        self.assertEqual(result.strategy, STRATEGY_COMPETE)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(result.extra["winner_model"], "fast")
        self.assertEqual(
            result.extra["candidates"],
            {"A": {"model": "strong", "checks_ok": True}, "B": {"model": "fast", "checks_ok": True}},
        )

        wt_a = self.task_dir / "cand-A" / "wt"
        wt_b = self.task_dir / "cand-B" / "wt"
        self.assertEqual(
            self.git_state.named("add_worktree"),
            [
                ("add_worktree", self.workdir, wt_a, "llmmanager/%s-t1-A" % RUN_ID),
                ("add_worktree", self.workdir, wt_b, "llmmanager/%s-t1-B" % RUN_ID),
            ],
        )
        # Every candidate patch is saved from its own worktree, into the task folder,
        # against the commit the worktree started from.
        self.assertEqual(
            sorted(c[1:] for c in self.git_state.named("save_patch")),
            [
                (wt_a, self.task_dir / "cand-A.patch", BASE_COMMIT),
                (wt_b, self.task_dir / "cand-B.patch", BASE_COMMIT),
            ],
        )
        self.assertEqual(
            self.git_state.named("apply_patch"),
            [("apply_patch", self.workdir, self.task_dir / "cand-B.patch")],
        )
        self.assertIn("PATCH-OF-B", (self.task_dir / "cand-B.patch").read_text(encoding="utf-8"))
        self.assertEqual(self.removed(), [wt_a, wt_b])
        self.assertTrue(all(c[3] is True for c in self.git_state.named("remove_worktree")))
        # Patches are saved before the worktrees are removed, and the winner applied before removal.
        names = [c[0] for c in self.git_state.calls]
        self.assertLess(max(i for i, n in enumerate(names) if n == "save_patch"), names.index("apply_patch"))
        self.assertLess(names.index("apply_patch"), names.index("remove_worktree"))

    def test_work_a_candidate_committed_is_still_in_its_patch(self) -> None:
        def write_and_commit(workspace: Path) -> None:
            (workspace / "out.txt").write_text("made by %s\n" % letter_of(workspace), encoding="utf-8")
            if letter_of(workspace) == "B":
                self.git_state.commit(workspace)

        self.engine.on_worker = write_and_commit
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        wt_b = self.task_dir / "cand-B" / "wt"
        # The base is read before the candidate runs, so it is the commit the worktree started from.
        self.assertIn(("save_patch", wt_b, self.task_dir / "cand-B.patch", BASE_COMMIT), self.git_state.calls)
        self.assertIn("made by B", (self.task_dir / "cand-B.patch").read_text(encoding="utf-8"))
        self.assertEqual(
            self.git_state.named("apply_patch"),
            [("apply_patch", self.workdir, self.task_dir / "cand-B.patch")],
        )

    def test_workers_think_only_on_a_model_that_can_toggle_thinking(self) -> None:
        self.run_task()

        first, second = self.engine.workers()
        self.assertEqual(self.site.model("strong").thinking, "toggle")
        self.assertEqual(self.site.model("fast").thinking, "off")
        self.assertEqual([first["variant"], second["variant"]], ["think", ""])
        self.assertEqual(self.engine.judges()[0]["variant"], "")

    def test_workers_get_their_workspace_model_and_hint(self) -> None:
        self.run_task()

        first, second = self.engine.workers()
        self.assertEqual(first["workdir"], self.task_dir / "cand-A" / "wt")
        self.assertEqual(second["workdir"], self.task_dir / "cand-B" / "wt")
        self.assertEqual([first["model_alias"], second["model_alias"]], ["strong", "fast"])
        self.assertEqual(first["timeout_s"], self.site.limit("execute_timeout_s"))
        self.assertIn("Approach to take: Take the simplest direct approach.", first["prompt"])
        self.assertIn("Approach to take: Take the most robust approach: handle edge cases first.", second["prompt"])
        self.assertIn("Add a retry helper.", first["prompt"])
        self.assertEqual(sorted(self.checker_calls), [first["workdir"], second["workdir"]])

    def test_judge_runs_on_strong_model_in_task_dir(self) -> None:
        self.run_task()

        (judge,) = self.engine.judges()
        self.assertEqual(judge["model_alias"], "strong")
        self.assertEqual(judge["workdir"], self.task_dir)
        self.assertEqual(judge["timeout_s"], self.site.limit("review_timeout_s"))
        self.assertIn("Add a retry helper.", judge["prompt"])
        self.assertIn("WINNER: <letter>", judge["prompt"])
        self.assertIn(str(self.task_dir / "cand-A" / "wt"), judge["prompt"])
        self.assertIn("PATCH-OF-A", judge["prompt"])
        self.assertIn("PATCH-OF-B", judge["prompt"])
        self.assertNotIn("{{", judge["prompt"])

    def test_placeholder_text_inside_the_task_is_not_filled_in(self) -> None:
        self.run_task(goal="Document the {{candidates}} and {{letters}} placeholders of {{task}}.")

        prompt = self.engine.judges()[0]["prompt"]
        self.assertIn("Document the {{candidates}} and {{letters}} placeholders of {{task}}.", prompt)
        self.assertEqual(prompt.count("## Candidate A"), 1)
        self.assertEqual(prompt.count("PATCH-OF-B"), 1)

    def test_judge_prompt_has_letters_but_no_model_names(self) -> None:
        self.run_task()

        prompt = self.engine.judges()[0]["prompt"]
        self.assertIn("Candidate A", prompt)
        self.assertIn("Candidate B", prompt)
        for alias in ("strong", "fast"):
            spec = self.site.model(alias)
            self.assertNotIn(spec.model_id, prompt)
            self.assertNotIn(spec.display_name, prompt)
            self.assertIsNone(re.search(r"\b%s\b" % alias, prompt, re.IGNORECASE))
        # The approach hints would tell the candidates apart by author; they stay out as well.
        self.assertNotIn("simplest direct approach", prompt)

    def test_long_patch_is_cut_in_the_judge_prompt(self) -> None:
        self.git_state.patch_text["A"] = "x" * 20000 + "TAIL-MARKER" + "y" * 5000
        self.run_task()

        prompt = self.engine.judges()[0]["prompt"]
        self.assertIn("x" * 20000, prompt)
        self.assertNotIn("TAIL-MARKER", prompt)
        # The saved patch itself is not cut.
        self.assertIn("TAIL-MARKER", (self.task_dir / "cand-A.patch").read_text(encoding="utf-8"))

    def test_comparison_file_reveals_models_and_winner(self) -> None:
        self.engine.judge_text = "Candidate A: Pros: short.\nCandidate B: Pros: safer.\nWINNER: B"
        result = self.run_task()

        text = self.comparison()
        for heading in ("## 후보", "## 검사 결과", "## 판정 모델의 비교", "## 선택"):
            self.assertIn(heading, text)
        self.assertIn(self.site.model("strong").model_id, text)
        self.assertIn(self.site.model("fast").model_id, text)
        self.assertIn("[PASS] command: python -m unittest", text)
        self.assertIn("Candidate B: Pros: safer.", text)
        self.assertIn("채택: 후보 B", text)
        self.assertEqual(result.extra["comparison_file"], str(self.task_dir / "comparison.md"))
        self.assertTrue(Path(result.extra["comparison_file"]).is_absolute())
        self.assertNotIn("comparison", result.extra)

    def test_one_attempt_record_per_candidate(self) -> None:
        self.passing = {"B"}
        result = self.run_task()

        self.assertEqual([a.number for a in result.attempts], [1, 2])
        self.assertEqual([a.model_alias for a in result.attempts], ["strong", "fast"])
        self.assertEqual([a.mode for a in result.attempts], [MODE_FRESH, MODE_FRESH])
        self.assertEqual([a.engine_ok for a in result.attempts], [True, True])
        self.assertEqual([a.checks_ok for a in result.attempts], [False, True])
        self.assertIn("[FAIL] command: python -m unittest", result.attempts[0].failure)
        self.assertEqual(result.attempts[1].failure, "")

    def test_one_passes_wins_without_a_judge(self) -> None:
        self.passing = {"A"}
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual(result.extra["winner_model"], "strong")
        self.assertEqual(result.extra["candidates"]["B"], {"model": "fast", "checks_ok": False})
        self.assertEqual(self.engine.judges(), [])
        self.assertNotIn("judge", result.extra)
        self.assertEqual(
            self.git_state.named("apply_patch"),
            [("apply_patch", self.workdir, self.task_dir / "cand-A.patch")],
        )
        self.assertEqual(len(self.removed()), 2)
        self.assertIn("assertion failed in B", self.comparison())

    def test_none_pass_fails_and_applies_nothing(self) -> None:
        self.passing = set()
        result = self.run_task()

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no candidate produced a passing change")
        self.assertEqual(result.extra["winner"], "")
        self.assertEqual(self.engine.judges(), [])
        self.assertEqual(self.git_state.named("apply_patch"), [])
        self.assertEqual(len(self.removed()), 2)
        self.assertEqual(self.review_calls, [])
        # The failed candidates' work is still kept as patches.
        self.assertTrue((self.task_dir / "cand-A.patch").is_file())

    def test_unparseable_judge_falls_back_to_first_passing(self) -> None:
        self.engine.judge_text = "Both are fine. I cannot decide."
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual(result.extra["judge"], "unparseable")
        self.assertEqual(self.git_state.named("apply_patch")[0][2], self.task_dir / "cand-A.patch")

    def test_judge_naming_a_non_passing_letter_falls_back(self) -> None:
        self.passing = {"B", "C"}
        self.engine.judge_text = "WINNER: A"
        result = self.run_task(options={"candidates": 3})  # a command line flag sets a number, a task file a string

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(result.extra["judge"], "unparseable")
        prompt = self.engine.judges()[0]["prompt"]
        self.assertNotIn("Candidate A", prompt)
        self.assertIn("Candidate C", prompt)

    def test_judge_engine_exception_is_a_failed_judgment(self) -> None:
        self.engine.judge_raises = RuntimeError("judge crashed")
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual(result.extra["judge"], "failed")
        self.assertIn("judge crashed", result.extra["judge_reason"])
        self.assertIn("judge crashed", self.comparison())

    def test_judge_whose_process_failed_does_not_pick_the_winner(self) -> None:
        said = "Candidate B is better.\nWINNER: B"
        cases = [
            (EngineResult(ok=False, text=said, timed_out=True), "timed out", "제한 시간"),
            (EngineResult(ok=False, text=said, error="cannot start opencode"), "cannot start opencode", "cannot start"),
            (EngineResult(ok=False, text=said, returncode=3), "exit code 3", "종료 코드 3"),
            (EngineResult(ok=False, text="", returncode=3), "exit code 3", "종료 코드 3"),
        ]
        for judge_result, reason, shown in cases:
            shutil.rmtree(self.task_dir)
            self.task_dir.mkdir()
            self.git_state.calls.clear()
            self.engine.judge_result = judge_result
            result = self.run_task()

            # The first candidate that passed is kept; what a failed judge wrote decides nothing.
            self.assertEqual(result.status, STATUS_PASSED)
            self.assertEqual(result.extra["winner"], "A")
            self.assertEqual(result.extra["judge"], "failed")
            self.assertIn(reason, result.extra["judge_reason"])
            self.assertEqual(self.git_state.named("apply_patch")[0][2], self.task_dir / "cand-A.patch")
            text = self.comparison()
            section = text.split("## 판정 모델의 비교")[1].split("## 선택")[0]
            self.assertIn("실패", section)
            self.assertIn(shown, section)
            self.assertIn(judge_result.text.strip(), section)
            self.assertIn("판정 모델 실행이 실패해", text.split("## 선택")[1])
            self.assertNotIn("비교하지 않았습니다", text)

    def test_judge_with_an_empty_answer_is_reported_as_such_in_the_comparison(self) -> None:
        self.engine.judge_result = EngineResult(ok=True, text="  \n", returncode=0)
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual(result.extra["judge"], "unparseable")
        self.assertNotIn("judge_reason", result.extra)
        text = self.comparison()
        self.assertIn("빈 답", text.split("## 판정 모델의 비교")[1].split("## 선택")[0])
        # The judge did run: the document must not claim that nothing was compared.
        self.assertNotIn("비교하지 않았습니다", text)

    def test_judge_answer_is_found_next_to_the_echoed_instructions(self) -> None:
        self.run_task()
        echoed = self.engine.judges()[0]["prompt"]
        self.assertIn("WINNER: <letter>", echoed)
        cases = [
            # The extracted text is only the echoed brief; the answer is in the raw stream.
            EngineResult(ok=True, text=echoed, raw_stdout='{"text":"A is longer.\\nWINNER: B"}'),
            # The answer comes before the echoed brief ...
            EngineResult(ok=True, text="A is longer.\nWINNER: B\n" + echoed),
            # ... or after it.
            EngineResult(ok=True, text=echoed + "\nA is longer.\nWINNER: B"),
        ]
        for judge_result in cases:
            shutil.rmtree(self.task_dir)
            self.task_dir.mkdir()
            self.engine.judge_result = judge_result
            result = self.run_task()

            self.assertEqual(result.extra["winner"], "B")
            self.assertNotIn("judge", result.extra)

    def test_echoed_instructions_alone_are_not_an_answer(self) -> None:
        self.run_task()
        echoed = self.engine.judges()[0]["prompt"]
        shutil.rmtree(self.task_dir)
        self.task_dir.mkdir()
        self.engine.judge_result = EngineResult(ok=True, text=echoed, raw_stdout=echoed)
        result = self.run_task()

        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual(result.extra["judge"], "unparseable")

    def test_comparison_says_nothing_was_compared_only_when_the_judge_did_not_run(self) -> None:
        self.passing = {"A"}
        self.run_task()

        text = self.comparison()
        self.assertIn("비교하지 않았습니다", text)
        self.assertNotIn("답을 받지 못했습니다", text)

    def test_candidate_that_changed_nothing_cannot_win(self) -> None:
        self.git_state.tracked = {"README.md": "readme\n", "src/app.py": "print(1)\n"}

        def only_b_writes(workspace: Path) -> None:
            if letter_of(workspace) == "B":
                (workspace / "new.txt").write_text("new\n", encoding="utf-8")

        self.engine.on_worker = only_b_writes
        result = self.run_task(deliverables=[])

        # Both pass the checks, but A has nothing to apply: B wins and there is nothing to compare.
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(self.engine.judges(), [])
        self.assertFalse((self.task_dir / "cand-A.patch").exists())
        self.assertEqual(result.extra["candidates"]["A"], {"model": "strong", "checks_ok": True})
        self.assertEqual(result.attempts[0].failure, "made no changes")
        self.assertEqual(result.attempts[1].failure, "")
        self.assertEqual(
            self.git_state.named("apply_patch"),
            [("apply_patch", self.workdir, self.task_dir / "cand-B.patch")],
        )
        self.assertIn("변경 없음", self.comparison())

    def test_nothing_changed_by_any_candidate_fails_the_task(self) -> None:
        self.engine.on_worker = lambda workspace: None
        result = self.run_task(deliverables=[])

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no candidate produced a passing change")
        self.assertEqual(result.extra["winner"], "")
        self.assertEqual([a.checks_ok for a in result.attempts], [True, True])
        self.assertEqual([a.failure for a in result.attempts], ["made no changes", "made no changes"])
        self.assertEqual(self.engine.judges(), [])
        self.assertEqual(self.git_state.named("apply_patch"), [])
        self.assertEqual(self.review_calls, [])
        self.assertEqual(len(self.removed()), 2)
        self.assertIn("검사를 통과하고 변경을 만든 후보가 없습니다", self.comparison())

    def test_agent_that_could_not_start_fails_its_candidate_whatever_the_checks_say(self) -> None:
        # The checks already pass on the untouched checkout, and no agent can start.
        self.engine.worker_cannot_start = ["A", "B"]
        result = self.run_task(deliverables=[])

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no candidate produced a passing change")
        self.assertEqual(result.extra["winner"], "")
        self.assertEqual(
            result.extra["candidates"],
            {"A": {"model": "strong", "checks_ok": False}, "B": {"model": "fast", "checks_ok": False}},
        )
        self.assertEqual([a.engine_ok for a in result.attempts], [False, False])
        for attempt in result.attempts:
            self.assertIn("cannot start opencode: not found", attempt.failure)
        self.assertEqual(self.engine.judges(), [])
        self.assertEqual(self.git_state.named("apply_patch"), [])
        self.assertEqual(len(self.removed()), 2)
        self.assertIn("cannot start opencode: not found", self.comparison())

    def test_agent_that_could_not_start_loses_even_with_files_in_its_folder(self) -> None:
        # Something is in A's folder (the fake engine writes before it reports), but its agent never started.
        self.engine.worker_cannot_start = ["A"]
        self.engine.on_worker = lambda workspace: (workspace / "out.txt").write_text("x\n", encoding="utf-8")
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(result.extra["candidates"]["A"], {"model": "strong", "checks_ok": False})
        self.assertNotIn(self.task_dir / "cand-A" / "wt", self.checker_calls)
        self.assertEqual(self.engine.judges(), [])

    def test_work_folder_below_the_repository_root_maps_into_each_worktree(self) -> None:
        repo = self.workdir
        self.workdir = repo / "services" / "api"
        self.workdir.mkdir(parents=True)
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        wt_a = self.task_dir / "cand-A" / "wt"
        wt_b = self.task_dir / "cand-B" / "wt"
        # The agent and the checks run in the task's folder inside the worktree, not at its root.
        first, second = self.engine.workers()
        self.assertEqual(first["workdir"], wt_a / "services" / "api")
        self.assertEqual(second["workdir"], wt_b / "services" / "api")
        self.assertEqual(sorted(self.checker_calls), [wt_a / "services" / "api", wt_b / "services" / "api"])
        self.assertTrue((wt_b / "services" / "api" / "out.txt").is_file())
        self.assertFalse((wt_b / "out.txt").exists())
        self.assertIn(str(wt_a / "services" / "api"), self.engine.judges()[0]["prompt"])
        # Patches cover the whole worktree and are applied where their paths start: the repository root.
        self.assertEqual(
            sorted(c[1:] for c in self.git_state.named("save_patch")),
            [
                (wt_a, self.task_dir / "cand-A.patch", BASE_COMMIT),
                (wt_b, self.task_dir / "cand-B.patch", BASE_COMMIT),
            ],
        )
        self.assertEqual(
            self.git_state.named("apply_patch"),
            [("apply_patch", repo, self.task_dir / "cand-B.patch")],
        )
        # The main workspace says where the repository starts; no other workspace is opened for it.
        self.assertEqual(self.git_for_calls, [self.workdir, wt_a, wt_b])
        self.assertEqual(self.removed(), [wt_a, wt_b])
        self.assertIn("cand-A.patch", self.comparison())

    def test_judge_answer_is_read_from_raw_stdout_and_tolerates_wording(self) -> None:
        engine = self.engine

        def run_agent(**kwargs):
            if kwargs["agent"] == AGENT_REVIEWER:
                engine.calls.append(dict(kwargs))
                return EngineResult(ok=True, text="", raw_stdout='{"text":"pros\\nWINNER: candidate b."}')
            return FakeEngine.run_agent(engine, **kwargs)

        engine.run_agent = run_agent  # type: ignore[method-assign]
        result = self.run_task()

        self.assertEqual(result.extra["winner"], "B")
        self.assertNotIn("judge", result.extra)

    def rerun_with_judge(self, judge_result: EngineResult):
        shutil.rmtree(self.task_dir)
        self.task_dir.mkdir()
        self.git_state.calls.clear()
        self.engine.judge_result = judge_result
        return self.run_task()

    def test_judge_may_add_words_after_the_letter(self) -> None:
        lines = [
            "WINNER: B (simpler and correct)",
            "WINNER: B - simpler",
            "WINNER: B, because it is simpler",
            "WINNER: B because it is simpler",
            "WINNER: B is the simpler one",
            "WINNER: Candidate B is the best",
            "WINNER: candidate b, it handles the empty list",
            "**WINNER: B** (simpler)",
            "WINNER: **B** - simpler",
            "WINNER: [B]",
            "WINNER: (B)",
            "WINNER: <B>",
        ]
        for line in lines:
            result = self.rerun_with_judge(EngineResult(ok=True, text="A: Pros: short.\nB: Pros: safer.\n" + line))

            self.assertEqual(result.status, STATUS_PASSED, line)
            self.assertEqual(result.extra["winner"], "B", line)
            self.assertNotIn("judge", result.extra, line)
            self.assertEqual(self.git_state.named("apply_patch")[0][2], self.task_dir / "cand-B.patch", line)
            self.assertIn("채택: 후보 B", self.comparison(), line)

    def test_judge_reason_is_read_from_raw_stdout_too(self) -> None:
        raw = '{"text":"pros\\nWINNER: B (simpler and correct)"}'
        result = self.rerun_with_judge(EngineResult(ok=True, text="", raw_stdout=raw))

        self.assertEqual(result.extra["winner"], "B")
        self.assertNotIn("judge", result.extra)

    def test_winner_line_that_names_no_candidate_is_not_read_as_a_letter(self) -> None:
        # "A" and "I" are words as well as letters. Both candidates passed, so A is only the flagged fallback.
        self.site = make_site({"limits": {"concurrency": 4}})
        lines = [
            "WINNER: a tie",
            "WINNER: A tie between the two",
            "WINNER: A or B, both are fine",
            "WINNER: I cannot decide",
            "WINNER: Both",
            "WINNER: none",
            "WINNER: the better one",
            "WINNER: <letter>",
            "WINNER: <the letter of the best candidate>",
        ]
        for line in lines:
            result = self.rerun_with_judge(EngineResult(ok=True, text="Pros and cons.\n" + line))

            self.assertEqual(result.extra["winner"], "A", line)
            self.assertEqual(result.extra["judge"], "unparseable", line)
        # With nine candidates "I" is a letter the judge can pick, and still not what "I cannot decide" says.
        self.passing = set("ABCDEFGHI")
        self.engine.judge_result = EngineResult(ok=True, text="WINNER: I cannot decide")
        shutil.rmtree(self.task_dir)
        self.task_dir.mkdir()
        result = self.run_task(options={"candidates": 9})
        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual(result.extra["judge"], "unparseable")

    def test_pick_human_writes_comparison_and_applies_nothing(self) -> None:
        result = self.run_task(options={"pick": "human"})

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "awaiting human pick")
        self.assertIs(result.extra["needs_human"], True)
        self.assertEqual(result.extra["winner"], "")
        self.assertEqual(self.git_state.named("apply_patch"), [])
        self.assertTrue((self.task_dir / "cand-A.patch").is_file())
        self.assertTrue((self.task_dir / "cand-B.patch").is_file())
        text = self.comparison()
        self.assertIn("사람의 선택", text)
        self.assertIn("cand-A.patch", text)
        self.assertIn("cand-B.patch", text)
        self.assertEqual(len(self.removed()), 2)
        self.assertEqual(self.review_calls, [])

    def test_pick_human_with_one_passing_candidate_just_applies_it(self) -> None:
        self.passing = {"B"}
        result = self.run_task(options={"pick": "human"})

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertNotIn("needs_human", result.extra)

    def test_candidate_engine_exception_is_isolated(self) -> None:
        self.engine.worker_raises["A"] = RuntimeError("connection refused")
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(result.extra["candidates"]["A"], {"model": "strong", "checks_ok": False})
        self.assertFalse(result.attempts[0].engine_ok)
        self.assertIsNone(result.attempts[0].checks_ok)
        self.assertIn("connection refused", result.attempts[0].failure)
        self.assertEqual(self.checker_calls, [self.task_dir / "cand-B" / "wt"])
        self.assertEqual(self.engine.judges(), [])

    def test_candidate_checker_exception_is_isolated(self) -> None:
        self.checker_raises["B"] = RuntimeError("checker blew up")
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "A")
        self.assertIs(result.attempts[1].checks_ok, False)
        self.assertIn("checker blew up", result.attempts[1].failure)

    def test_engine_not_ok_still_passes_when_checks_pass(self) -> None:
        self.engine.worker_not_ok = ["A"]
        self.passing = {"A"}
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "A")
        self.assertFalse(result.attempts[0].engine_ok)
        self.assertIs(result.attempts[0].checks_ok, True)

    def test_engine_not_ok_and_failing_checks_names_both_in_the_failure(self) -> None:
        self.engine.worker_not_ok = ["A"]
        self.passing = {"B"}
        result = self.run_task()

        self.assertEqual(result.extra["winner"], "B")
        self.assertIn("agent exit code 1", result.attempts[0].failure)
        self.assertIn("[FAIL] command: python -m unittest", result.attempts[0].failure)

    def test_pick_human_with_unparseable_judge_gives_no_recommendation(self) -> None:
        self.engine.judge_text = "No idea."
        result = self.run_task(options={"pick": "human"})

        self.assertEqual(result.reason, "awaiting human pick")
        self.assertEqual(result.extra["judge"], "unparseable")
        self.assertIn("추천을 읽지 못했습니다", self.comparison())
        self.assertNotIn("채택", self.comparison())

    def test_failing_worktree_removal_is_logged_and_does_not_change_the_result(self) -> None:
        self.git_state.remove_error = GitError("worktree is locked")
        logged: list[str] = []
        ctx = self.ctx()
        ctx.log = logged.append
        result = compete.execute(self.task(), ctx, self.workdir, self.task_dir)

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(len(self.removed()), 2)
        self.assertEqual(len(logged), 2)
        self.assertIn("worktree is locked", logged[0])

    def test_worktrees_removed_when_applying_fails(self) -> None:
        self.git_state.apply_error = GitError("patch does not apply")
        result = self.run_task()

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("patch does not apply", result.reason)
        self.assertEqual(self.removed(), [self.task_dir / "cand-A" / "wt", self.task_dir / "cand-B" / "wt"])
        self.assertEqual(len(result.attempts), 2)
        self.assertEqual(self.review_calls, [])

    def test_worktrees_removed_when_a_later_worktree_cannot_be_added(self) -> None:
        self.git_state.add_error_for = "-B"
        result = self.run_task()

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("cannot add worktree", result.reason)
        # B's folder is cleared once, in case an earlier pass left it; the worktree that was added goes at the end.
        self.assertEqual(
            [c[2] for c in self.git_state.named("remove_worktree")],
            [self.task_dir / "cand-B" / "wt", self.task_dir / "cand-A" / "wt"],
        )
        self.assertEqual(self.engine.calls, [])

    def test_worktree_and_branch_left_by_a_killed_pass_are_cleared_and_added_again(self) -> None:
        # A resumed run has the same run id, so the names of the pass that was cut off are taken.
        wt_a = self.task_dir / "cand-A" / "wt"
        wt_b = self.task_dir / "cand-B" / "wt"
        for path, letter in ((wt_a, "A"), (wt_b, "B")):
            path.mkdir(parents=True)
            (path / "half-done.txt").write_text("from the killed pass\n", encoding="utf-8")
            branch = "llmmanager/%s-t1-%s" % (RUN_ID, letter)
            self.git_state.branches.add(branch)
            self.git_state.stale_worktrees[path] = branch
        result = self.run_task()

        self.assertEqual(result.reason, "")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        # Each candidate: the add fails, the leftover is removed with its branch, the same name is added.
        self.assertEqual(
            [c[0] for c in self.git_state.calls if c[0] in ("add_worktree", "remove_worktree")][:6],
            ["add_worktree", "remove_worktree", "add_worktree"] * 2,
        )
        self.assertEqual(
            [c[3] for c in self.git_state.named("add_worktree")],
            ["llmmanager/%s-t1-%s" % (RUN_ID, letter) for letter in "AABB"],
        )
        self.assertFalse((wt_a / "half-done.txt").exists())
        self.assertFalse((wt_b / "half-done.txt").exists())
        self.assertEqual(self.git_state.branches, set())

    def test_branch_left_without_its_worktree_does_not_stop_the_candidate(self) -> None:
        # An interrupted pass could not delete A's folder: git forgot the worktree, the branch stayed.
        wt_a = self.task_dir / "cand-A" / "wt"
        wt_a.mkdir(parents=True)
        (wt_a / "half-done.txt").write_text("from the interrupted pass\n", encoding="utf-8")
        stale = "llmmanager/%s-t1-A" % RUN_ID
        self.git_state.branches.add(stale)
        result = self.run_task()

        self.assertEqual(result.reason, "")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(len(self.engine.workers()), 2)
        self.assertFalse((wt_a / "half-done.txt").exists())
        # A works on a branch with a new name, and that one is deleted with its worktree.
        self.assertEqual(self.git_state.named("add_worktree")[-2][3], stale + "-2")
        self.assertEqual(self.git_state.branches, {stale})

    def test_worktrees_removed_on_keyboard_interrupt(self) -> None:
        self.git_state.apply_error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_task()
        self.assertEqual(len(self.removed()), 2)

    def test_keyboard_interrupt_cancels_candidates_that_have_not_started(self) -> None:
        self.site = make_site({"limits": {"concurrency": 1}})
        release = threading.Event()
        threads: list[threading.Thread] = []

        def worker(workspace: Path) -> None:
            threads.append(threading.current_thread())
            if letter_of(workspace) == "A":
                raise KeyboardInterrupt()
            release.wait(timeout=3)
            raise RuntimeError("stopped")

        self.engine.on_worker = worker
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.run_task(options={"candidates": 4})
            started = [letter_of(call["workdir"]) for call in self.engine.workers()]
        finally:
            release.set()
            for thread in threads:
                thread.join(timeout=10)

        # B may have been picked up before the interrupt was seen; C and D were still queued.
        self.assertNotIn("C", started)
        self.assertNotIn("D", started)
        self.assertEqual(len(self.removed()), 4)

    def test_keyboard_interrupt_does_not_wait_for_running_candidates(self) -> None:
        both_inside = threading.Barrier(2)
        release = threading.Event()
        threads: list[threading.Thread] = []
        finished: list[str] = []

        def worker(workspace: Path) -> None:
            threads.append(threading.current_thread())
            both_inside.wait(timeout=10)
            if letter_of(workspace) == "A":
                raise KeyboardInterrupt()
            release.wait(timeout=3)
            finished.append(letter_of(workspace))
            raise RuntimeError("stopped")

        self.engine.on_worker = worker
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.run_task()
            finished_at_interrupt = list(finished)
        finally:
            release.set()
            for thread in threads:
                thread.join(timeout=10)

        self.assertEqual(finished_at_interrupt, [])
        self.assertEqual(len(self.removed()), 2)

    def test_interrupt_of_the_main_thread_stops_the_pool_while_candidates_run(self) -> None:
        # Ctrl-C arrives in the main thread, not through a candidate's future. A wait without a time
        # limit keeps it from being seen there until a candidate ends (Windows with Python 3.9).
        if threading.current_thread() is not threading.main_thread():
            self.skipTest("an interrupt is only seen by the main thread")
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        if previous is not None:
            self.addCleanup(signal.signal, signal.SIGINT, previous)
        both_inside = threading.Barrier(2)
        release = threading.Event()
        threads: list[threading.Thread] = []
        finished: list[str] = []

        def worker(workspace: Path) -> None:
            threads.append(threading.current_thread())
            letter = letter_of(workspace)
            both_inside.wait(timeout=10)
            if letter == "A":
                # Let the main thread get out of starting B's thread and into its wait for the
                # candidates. An interrupt that lands inside ``Thread.start`` can come out of
                # CPython as RuntimeError("release unlocked lock") instead of KeyboardInterrupt.
                time.sleep(0.1)
                signal.raise_signal(signal.SIGINT)  # as Ctrl-C does: nothing is raised in this thread
            release.wait(timeout=3)
            finished.append(letter)
            raise RuntimeError("stopped")

        self.engine.on_worker = worker
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.run_task(options={"candidates": 4})
            finished_at_interrupt = list(finished)
            started_at_interrupt = [letter_of(call["workdir"]) for call in self.engine.workers()]
        finally:
            release.set()
            for thread in threads:
                thread.join(timeout=10)

        # The interrupt came out while A and B were still running, and C and D never started.
        self.assertEqual(finished_at_interrupt, [])
        self.assertEqual(started_at_interrupt, ["A", "B"])
        self.assertEqual([letter_of(call["workdir"]) for call in self.engine.workers()], ["A", "B"])
        self.assertEqual(len(self.removed()), 4)

    def test_interrupt_kills_the_running_sessions_before_the_worktrees_are_removed(self) -> None:
        # A session that is still running holds its worktree: Windows cannot delete the folder then.
        if threading.current_thread() is not threading.main_thread():
            self.skipTest("an interrupt is only seen by the main thread")
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        if previous is not None:
            self.addCleanup(signal.signal, signal.SIGINT, previous)
        both_inside = threading.Barrier(2)
        release = threading.Event()
        threads: list[threading.Thread] = []
        finished: list[str] = []
        removed_at_kill: list[int] = []

        def worker(workspace: Path) -> None:
            threads.append(threading.current_thread())
            letter = letter_of(workspace)
            both_inside.wait(timeout=10)
            if letter == "A":
                time.sleep(0.1)  # let the main thread reach its wait for the candidates
                signal.raise_signal(signal.SIGINT)
            release.wait(timeout=5)  # both sessions stay blocked: the fake kill below ends nothing
            finished.append(letter)
            raise RuntimeError("stopped")

        self.engine.on_worker = worker
        try:
            with mock.patch("llmmanager.proc.kill_all") as kill_all:
                kill_all.side_effect = lambda: removed_at_kill.append(len(self.removed()))
                with self.assertRaises(KeyboardInterrupt):
                    self.run_task()
            finished_at_interrupt = list(finished)
        finally:
            release.set()
            for thread in threads:
                thread.join(timeout=10)

        self.assertEqual(removed_at_kill, [0])  # killed once, with every worktree still there
        self.assertEqual(len(self.removed()), 2)
        self.assertEqual(finished_at_interrupt, [])  # it came back without waiting for the sessions

    def test_criteria_review_runs_on_the_opposite_model_after_applying(self) -> None:
        result = self.run_task(criteria=["Retries are configurable"])

        self.assertEqual(result.status, STATUS_PASSED)
        # Winner B was made by "fast", so "strong" reviews the applied result in the work folder.
        self.assertEqual(self.review_calls, [("strong", self.workdir, self.task_dir / "review")])
        self.assertIs(result.attempts[1].review_ok, True)
        self.assertIsNone(result.attempts[0].review_ok)

    def test_criteria_review_model_comes_from_the_review_role(self) -> None:
        self.site = make_site({"roles": {"review": "strong"}})
        self.passing = {"A"}
        result = self.run_task(criteria=["Retries are configurable"])

        # A was made by "strong"; the site pins review to "strong", so it is not the opposite model.
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(self.review_calls, [("strong", self.workdir, self.task_dir / "review")])

    def test_criteria_review_failing_fails_the_task(self) -> None:
        self.passing = {"A"}
        self.review_verdict = Verdict(passed=False, reasons=["retry count is hard-coded", "no docstring"])
        result = self.run_task(criteria=["Retries are configurable"])

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertIn("retry count is hard-coded", result.reason)
        self.assertIn("no docstring", result.reason)
        self.assertEqual(self.review_calls[0][0], "fast")
        self.assertIs(result.attempts[0].review_ok, False)
        self.assertIn("retry count is hard-coded", result.attempts[0].failure)
        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual(len(self.git_state.named("apply_patch")), 1)

    def test_no_review_without_criteria(self) -> None:
        self.run_task()
        self.assertEqual(self.review_calls, [])

    def test_candidates_option_sets_letters_models_and_hints(self) -> None:
        self.site = make_site({"limits": {"concurrency": 4}})
        result = self.run_task(options={"candidates": "4"})

        workers = self.engine.workers()
        self.assertEqual([letter_of(w["workdir"]) for w in workers], ["A", "B", "C", "D"])
        self.assertEqual([w["model_alias"] for w in workers], ["strong", "fast", "strong", "fast"])
        self.assertIn("Approach to take: Make the smallest possible change.", workers[2]["prompt"])
        self.assertIn("Approach to take: Take the simplest direct approach.", workers[3]["prompt"])
        self.assertEqual(sorted(result.extra["candidates"]), ["A", "B", "C", "D"])
        self.assertEqual(len(result.attempts), 4)
        self.assertEqual(len(self.removed()), 4)

    def test_candidates_run_concurrently_up_to_the_limit(self) -> None:
        # Two workers must be inside the engine at the same time for the barrier to open.
        self.engine.barrier = threading.Barrier(2)
        result = self.run_task(options={"candidates": "4"})

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(len(self.engine.workers()), 4)
        self.assertEqual(self.engine.max_active, 2)


class NoGitModeTests(CompeteTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.use_git = False

        def write_files(workspace: Path) -> None:
            letter = letter_of(workspace)
            (workspace / "src" / "pkg").mkdir(parents=True)
            (workspace / "src" / "pkg" / "retry.py").write_bytes(b"# by %s\n" % letter.encode("ascii"))
            (workspace / "out.txt").write_bytes(b"made by %s\n" % letter.encode("ascii"))

        self.engine.on_worker = write_files

    def test_candidates_work_in_empty_folders(self) -> None:
        stale = self.task_dir / "cand-A" / "work"
        stale.mkdir(parents=True)
        (stale / "leftover.txt").write_text("old", encoding="utf-8")
        self.run_task()

        first, second = self.engine.workers()
        self.assertEqual(first["workdir"], self.task_dir / "cand-A" / "work")
        self.assertEqual(second["workdir"], self.task_dir / "cand-B" / "work")
        self.assertFalse((stale / "leftover.txt").exists())

    def test_winner_files_are_copied_with_relative_paths(self) -> None:
        (self.workdir / "keep.txt").write_text("mine", encoding="utf-8")
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual((self.workdir / "out.txt").read_bytes(), b"made by B\n")
        self.assertEqual((self.workdir / "src" / "pkg" / "retry.py").read_bytes(), b"# by B\n")
        self.assertEqual((self.workdir / "keep.txt").read_text(encoding="utf-8"), "mine")
        self.assertEqual(self.git_state.calls, [])

    def test_judge_prompt_lists_files_with_sizes(self) -> None:
        self.run_task()

        prompt = self.engine.judges()[0]["prompt"]
        self.assertIn(str(self.task_dir / "cand-A" / "work"), prompt)
        self.assertIn("src/pkg/retry.py (7 bytes)", prompt)
        self.assertIn("out.txt (10 bytes)", prompt)

    def test_pick_human_copies_nothing(self) -> None:
        result = self.run_task(options={"pick": "human"})

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "awaiting human pick")
        self.assertEqual(list(self.workdir.iterdir()), [])
        self.assertIn(str(self.task_dir / "cand-A" / "work"), self.comparison())

    def test_none_pass_copies_nothing(self) -> None:
        self.passing = set()
        result = self.run_task()

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no candidate produced a passing change")
        self.assertEqual(list(self.workdir.iterdir()), [])

    def test_candidate_with_an_empty_folder_cannot_win(self) -> None:
        def only_b_writes(workspace: Path) -> None:
            if letter_of(workspace) == "B":
                (workspace / "out.txt").write_bytes(b"made by B\n")

        self.engine.on_worker = only_b_writes
        result = self.run_task(deliverables=[])

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(self.engine.judges(), [])
        self.assertEqual(result.attempts[0].failure, "made no changes")
        self.assertEqual((self.workdir / "out.txt").read_bytes(), b"made by B\n")

    def test_only_empty_folders_fails_the_task(self) -> None:
        self.engine.on_worker = lambda workspace: None
        result = self.run_task(deliverables=[])

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no candidate produced a passing change")
        self.assertEqual(list(self.workdir.iterdir()), [])

    def test_work_folder_that_does_not_exist_is_an_error_and_is_not_created(self) -> None:
        # A missing folder is never a repository, so it would be taken for a folder outside git.
        self.workdir = self.workdir / "srcc"
        result = self.run_task()

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertEqual(result.reason, "work folder does not exist: %s" % self.workdir)
        self.assertEqual(result.extra["winner"], "")
        self.assertEqual(result.attempts, [])
        self.assertEqual(self.engine.calls, [])
        self.assertFalse(self.workdir.exists())
        self.assertFalse((self.task_dir / "cand-A").exists())

    def test_work_folder_that_is_a_file_is_an_error(self) -> None:
        self.workdir = self.workdir / "notes.txt"
        self.workdir.write_text("a file\n", encoding="utf-8")
        result = self.run_task()

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("work folder does not exist", result.reason)
        self.assertEqual(self.engine.calls, [])


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class RealGitTests(CompeteTestCase):
    """The same strategy against real git: the fake cannot show where a patch lands."""

    def setUp(self) -> None:
        super().setUp()
        self.repo = self.workdir
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        for name in ("README.md", "sub/keep.txt", "lib/util.py"):
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text("original %s\n" % name, encoding="utf-8")
        self.git("add", "-A")
        self.git("-c", "user.name=test", "-c", "user.email=test@localhost", "commit", "-q", "-m", "start")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git"] + list(args),
            cwd=str(self.repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def git_for(self, path: Path):
        from llmmanager import gitsafe

        return gitsafe.git_for(path)

    def checker(self, task: Task, workspace: Path) -> CheckReport:
        self.checker_calls.append(Path(workspace))
        return CheckReport(
            [CheckItem("deliverable", name, (Path(workspace) / name).is_file()) for name in task.deliverables]
        )

    def assert_no_candidate_leftovers(self) -> None:
        self.assertFalse((self.task_dir / "cand-A" / "wt").exists())
        self.assertFalse((self.task_dir / "cand-B" / "wt").exists())
        self.assertEqual(self.git("branch", "--list", "llmmanager/*").strip(), "")

    def test_winner_lands_in_a_work_folder_below_the_repository_root(self) -> None:
        self.workdir = self.repo / "sub"

        def write(workspace: Path) -> None:
            letter = letter_of(workspace)
            (workspace / "out.txt").write_text("made by %s\n" % letter, encoding="utf-8")
            # A change outside the task's folder is part of what was checked, so it is applied too.
            (workspace.parent / "lib" / "util.py").write_text("changed by %s\n" % letter, encoding="utf-8")

        self.engine.on_worker = write
        result = self.run_task()

        self.assertEqual(result.reason, "")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual([path.name for path in self.checker_calls], ["sub", "sub"])
        self.assertEqual((self.repo / "sub" / "out.txt").read_text(encoding="utf-8"), "made by B\n")
        self.assertEqual((self.repo / "lib" / "util.py").read_text(encoding="utf-8"), "changed by B\n")
        self.assertFalse((self.repo / "out.txt").exists())
        self.assertEqual(
            sorted(self.git("status", "--porcelain", "--untracked-files=all").split()),
            ["??", "M", "lib/util.py", "sub/out.txt"],
        )
        self.assert_no_candidate_leftovers()

    def test_work_folder_that_is_not_committed_yet_is_created_in_the_worktree(self) -> None:
        self.workdir = self.repo / "fresh" / "area"
        self.workdir.mkdir(parents=True)
        result = self.run_task()

        self.assertEqual(result.reason, "")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual((self.workdir / "out.txt").read_text(encoding="utf-8"), "made by B\n")
        self.assert_no_candidate_leftovers()

    def test_work_folder_at_the_repository_root_still_works(self) -> None:
        result = self.run_task()

        self.assertEqual(result.reason, "")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual((self.repo / "out.txt").read_text(encoding="utf-8"), "made by B\n")
        self.assert_no_candidate_leftovers()

    def test_work_a_candidate_committed_still_lands(self) -> None:
        def write_and_commit(workspace: Path) -> None:
            letter = letter_of(workspace)
            (workspace / "out.txt").write_text("made by %s\n" % letter, encoding="utf-8")
            if letter == "B":
                identity = ["-c", "user.name=test", "-c", "user.email=test@localhost"]
                for args in (["add", "-A"], identity + ["commit", "-q", "-m", "candidate commit"]):
                    done = subprocess.run(["git"] + args, cwd=str(workspace), capture_output=True, text=True)
                    self.assertEqual(done.returncode, 0, done.stderr)
                (workspace / "later.txt").write_text("after the commit\n", encoding="utf-8")

        self.engine.on_worker = write_and_commit
        result = self.run_task()

        self.assertEqual(result.reason, "")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual((self.repo / "out.txt").read_text(encoding="utf-8"), "made by B\n")
        self.assertEqual((self.repo / "later.txt").read_text(encoding="utf-8"), "after the commit\n")
        self.assert_no_candidate_leftovers()

    def test_unchanged_candidate_cannot_win(self) -> None:
        def only_b_writes(workspace: Path) -> None:
            if letter_of(workspace) == "B":
                (workspace / "new.txt").write_text("new\n", encoding="utf-8")

        self.engine.on_worker = only_b_writes
        result = self.run_task(deliverables=[])

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(self.engine.judges(), [])
        self.assertFalse((self.task_dir / "cand-A.patch").exists())
        self.assertEqual((self.repo / "new.txt").read_text(encoding="utf-8"), "new\n")
        self.assertIn("변경 없음", self.comparison())
        self.assert_no_candidate_leftovers()

    def test_nothing_changed_at_all_fails_the_task(self) -> None:
        self.engine.on_worker = lambda workspace: None
        result = self.run_task(deliverables=[])

        self.assertEqual(result.status, STATUS_FAILED)
        self.assertEqual(result.reason, "no candidate produced a passing change")
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all").strip(), "")
        self.assert_no_candidate_leftovers()

    def test_missing_work_folder_inside_a_repository_is_an_error_and_touches_nothing(self) -> None:
        self.workdir = self.repo / "srcc"  # a typing mistake for an existing folder
        result = self.run_task()

        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("work folder does not exist", result.reason)
        self.assertEqual(self.engine.calls, [])
        self.assertFalse(self.workdir.exists())
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all").strip(), "")
        self.assert_no_candidate_leftovers()

    def test_resumed_task_clears_the_worktrees_and_branches_of_a_killed_pass(self) -> None:
        # What a killed run leaves: both worktrees, on branches named after the run id it is resumed with.
        for letter in "AB":
            stale = self.task_dir / ("cand-%s" % letter) / "wt"
            stale.parent.mkdir(parents=True)
            self.git("worktree", "add", "-q", "-b", "llmmanager/%s-t1-%s" % (RUN_ID, letter), str(stale), "HEAD")
            (stale / "half-done.txt").write_text("from the killed pass\n", encoding="utf-8")
        result = self.run_task()

        self.assertEqual(result.reason, "")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(len(self.engine.workers()), 2)
        self.assertEqual((self.repo / "out.txt").read_text(encoding="utf-8"), "made by B\n")
        # The candidates started from a clean checkout, not on top of the killed pass.
        self.assertFalse((self.repo / "half-done.txt").exists())
        self.assertNotIn("half-done.txt", (self.task_dir / "cand-B.patch").read_text(encoding="utf-8"))
        self.assert_no_candidate_leftovers()
        self.assertEqual(len(self.git("worktree", "list", "--porcelain").split("worktree ")) - 1, 1)

    def test_resumed_task_runs_when_only_a_branch_and_a_folder_of_the_earlier_pass_are_left(self) -> None:
        # What an interrupt leaves when a folder could not be deleted: git no longer knows the
        # worktree, so it cannot be removed, but its branch and what was in the folder are still there.
        stale_branch = "llmmanager/%s-t1-A" % RUN_ID
        self.git("branch", stale_branch)
        leftover = self.task_dir / "cand-A" / "wt"
        leftover.mkdir(parents=True)
        (leftover / "half-done.txt").write_text("from the interrupted pass\n", encoding="utf-8")
        self.engine.judge_text = "WINNER: A"
        result = self.run_task()

        self.assertEqual(result.reason, "")
        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual((self.repo / "out.txt").read_text(encoding="utf-8"), "made by A\n")
        self.assertFalse((self.repo / "half-done.txt").exists())
        self.assertFalse((self.task_dir / "cand-A" / "wt").exists())
        self.assertFalse((self.task_dir / "cand-B" / "wt").exists())
        self.assertEqual(len(self.git("worktree", "list", "--porcelain").split("worktree ")) - 1, 1)
        # The branches of this pass are gone. Only the old one may be left: a workspace has no call
        # that deletes a branch without a worktree.
        left = self.git("branch", "--list", "llmmanager/*", "--format=%(refname:short)").split()
        self.assertLessEqual(set(left), {stale_branch})


if __name__ == "__main__":
    unittest.main()
