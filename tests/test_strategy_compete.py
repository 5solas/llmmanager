"""Tests for the compete strategy (fakes for engine, checker, reviewer and git)."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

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
        self.calls: List[Dict[str, Any]] = []
        self.lock = threading.Lock()
        self.worker_raises: Dict[str, Exception] = {}
        self.worker_not_ok: List[str] = []
        self.judge_raises: Optional[Exception] = None
        self.judge_result: Optional[EngineResult] = None
        self.on_worker: Optional[Callable[[Path], None]] = None
        self.barrier: Optional[threading.Barrier] = None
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

    def workers(self) -> List[Dict[str, Any]]:
        found = [c for c in self.calls if c["agent"] == AGENT_WORKER]
        return sorted(found, key=lambda c: str(c["workdir"]))

    def judges(self) -> List[Dict[str, Any]]:
        return [c for c in self.calls if c["agent"] == AGENT_REVIEWER]


class FakeGitState:
    """Shared record of every git call made through any FakeGit."""

    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.apply_error: Optional[BaseException] = None
        self.remove_error: Optional[Exception] = None
        self.add_error_for: Optional[str] = None
        self.patch_text: Dict[str, str] = {}
        # Files of the last commit (posix path from the repository root -> text): every worktree starts with them.
        self.tracked: Dict[str, str] = {}

    def named(self, name: str) -> List[tuple]:
        return [c for c in self.calls if c[0] == name]


class FakeGit:
    def __init__(self, path: Path, state: FakeGitState) -> None:
        self.path = Path(path)
        self.state = state

    def add_worktree(self, path: Path, branch: str) -> Path:
        self.state.calls.append(("add_worktree", self.path, Path(path), branch))
        if self.state.add_error_for and branch.endswith(self.state.add_error_for):
            raise GitError("cannot add worktree %s" % path)
        Path(path).mkdir(parents=True)
        for name, text in self.state.tracked.items():
            target = Path(path) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return Path(path)

    def _changed(self, path: Path) -> bool:
        name = path.relative_to(self.path).as_posix()
        return self.state.tracked.get(name) != path.read_text(encoding="utf-8")

    def save_patch(self, dest: Path) -> bool:
        self.state.calls.append(("save_patch", self.path, Path(dest)))
        files = sorted(p for p in self.path.rglob("*") if p.is_file() and self._changed(p))
        if not files:
            return False
        letter = letter_of(self.path)
        text = self.state.patch_text.get(letter) or "PATCH-OF-%s\n+%s\n" % (
            letter,
            files[0].read_text(encoding="utf-8"),
        )
        Path(dest).write_text(text, encoding="utf-8")
        return True

    def apply_patch(self, patch: Path) -> None:
        self.state.calls.append(("apply_patch", self.path, Path(patch)))
        if self.state.apply_error is not None:
            raise self.state.apply_error

    def remove_worktree(self, path: Path, delete_branch: bool = True) -> None:
        self.state.calls.append(("remove_worktree", self.path, Path(path), delete_branch))
        if self.state.remove_error is not None:
            raise self.state.remove_error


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
        self.checker_raises: Dict[str, Exception] = {}
        self.checker_calls: List[Path] = []
        self.review_verdict = Verdict(passed=True)
        self.review_calls: List[tuple] = []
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

    def git_for(self, path: Path) -> Optional[FakeGit]:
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
        values: Dict[str, Any] = dict(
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

    def removed(self) -> List[Path]:
        return sorted(c[2] for c in self.git_state.named("remove_worktree"))

    def comparison(self) -> str:
        return (self.task_dir / "comparison.md").read_text(encoding="utf-8")


class GitModeTests(CompeteTestCase):
    def setUp(self) -> None:
        super().setUp()
        (self.workdir / ".git").mkdir()  # the work folder is the root of its repository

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
        # Every candidate patch is saved from its own worktree, into the task folder.
        self.assertEqual(
            sorted(c[1:] for c in self.git_state.named("save_patch")),
            [(wt_a, self.task_dir / "cand-A.patch"), (wt_b, self.task_dir / "cand-B.patch")],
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
        self.assertEqual(result.extra["comparison"], str(self.task_dir / "comparison.md"))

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
        self.assertEqual(result.reason, "no candidate passed the checks")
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
        result = self.run_task(options={"candidates": "3"})

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "B")
        self.assertEqual(result.extra["judge"], "unparseable")
        prompt = self.engine.judges()[0]["prompt"]
        self.assertNotIn("Candidate A", prompt)
        self.assertIn("Candidate C", prompt)

    def test_judge_engine_exception_falls_back(self) -> None:
        self.engine.judge_raises = RuntimeError("judge crashed")
        result = self.run_task()

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertEqual(result.extra["winner"], "A")
        self.assertEqual(result.extra["judge"], "unparseable")
        self.assertIn("judge crashed", self.comparison())

    def test_judge_without_an_answer_is_reported_as_such_in_the_comparison(self) -> None:
        cases = [
            (EngineResult(ok=False, text="", timed_out=True), "제한 시간"),
            (EngineResult(ok=False, text="", error="cannot start opencode"), "cannot start opencode"),
            (EngineResult(ok=False, text="", returncode=3), "종료 코드 3"),
            (EngineResult(ok=True, text="  \n", returncode=0), "빈 답"),
        ]
        for judge_result, expected in cases:
            shutil.rmtree(self.task_dir)
            self.task_dir.mkdir()
            self.engine.judge_result = judge_result
            result = self.run_task()

            self.assertEqual(result.status, STATUS_PASSED)
            self.assertEqual(result.extra["winner"], "A")
            self.assertEqual(result.extra["judge"], "unparseable")
            text = self.comparison()
            section = text.split("## 판정 모델의 비교")[1].split("## 선택")[0]
            self.assertIn("답을 받지 못했습니다", section)
            self.assertIn(expected, section)
            # The judge did run: the document must not claim that nothing was compared.
            self.assertNotIn("비교하지 않았습니다", text)

    def test_comparison_says_nothing_was_compared_only_when_the_judge_did_not_run(self) -> None:
        self.passing = {"A"}
        self.run_task()

        text = self.comparison()
        self.assertIn("비교하지 않았습니다", text)
        self.assertNotIn("답을 받지 못했습니다", text)

    def test_unchanged_candidate_is_summarized_as_no_changes_not_as_the_checkout(self) -> None:
        self.git_state.tracked = {"README.md": "readme\n", "src/app.py": "print(1)\n"}

        def only_b_writes(workspace: Path) -> None:
            if letter_of(workspace) == "B":
                (workspace / "new.txt").write_text("new\n", encoding="utf-8")

        self.engine.on_worker = only_b_writes
        result = self.run_task(deliverables=[])

        self.assertEqual(result.status, STATUS_PASSED)
        self.assertFalse((self.task_dir / "cand-A.patch").exists())
        prompt = self.engine.judges()[0]["prompt"]
        section_a = prompt.split("## Candidate A")[1].split("## Candidate B")[0]
        self.assertIn("(no changes)", section_a)
        # The files every candidate started with are not something candidate A produced.
        self.assertNotIn("README.md", prompt)
        self.assertNotIn("src/app.py", prompt)
        self.assertIn("PATCH-OF-B", prompt)
        self.assertIn("변경 없음", self.comparison())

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
            [(wt_a, self.task_dir / "cand-A.patch"), (wt_b, self.task_dir / "cand-B.patch")],
        )
        self.assertEqual(
            self.git_state.named("apply_patch"),
            [("apply_patch", repo, self.task_dir / "cand-B.patch")],
        )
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
        logged: List[str] = []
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
        self.assertEqual(self.removed(), [self.task_dir / "cand-A" / "wt"])
        self.assertEqual(self.engine.calls, [])

    def test_worktrees_removed_on_keyboard_interrupt(self) -> None:
        self.git_state.apply_error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_task()
        self.assertEqual(len(self.removed()), 2)

    def test_criteria_review_runs_on_the_opposite_model_after_applying(self) -> None:
        result = self.run_task(criteria=["Retries are configurable"])

        self.assertEqual(result.status, STATUS_PASSED)
        # Winner B was made by "fast", so "strong" reviews the applied result in the work folder.
        self.assertEqual(self.review_calls, [("strong", self.workdir, self.task_dir / "review")])
        self.assertIs(result.attempts[1].review_ok, True)
        self.assertIsNone(result.attempts[0].review_ok)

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

    def test_bad_candidates_option_is_an_error_result(self) -> None:
        for value in ("many", "0", "27"):
            result = self.run_task(options={"candidates": value})
            self.assertEqual(result.status, STATUS_ERROR)
            self.assertIn("candidates", result.reason)
        self.assertEqual(self.git_state.calls, [])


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
        self.assertEqual(list(self.workdir.iterdir()), [])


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

    def test_unchanged_candidate_is_not_described_by_the_whole_checkout(self) -> None:
        def only_b_writes(workspace: Path) -> None:
            if letter_of(workspace) == "B":
                (workspace / "new.txt").write_text("new\n", encoding="utf-8")

        self.engine.on_worker = only_b_writes
        result = self.run_task(deliverables=[])

        self.assertEqual(result.status, STATUS_PASSED)
        prompt = self.engine.judges()[0]["prompt"]
        section_a = prompt.split("## Candidate A")[1].split("## Candidate B")[0]
        self.assertIn("(no changes)", section_a)
        self.assertNotIn("README.md", section_a)
        self.assertNotIn(".git", section_a)
        self.assertIn("new.txt", prompt.split("## Candidate B")[1])
        self.assertIn("변경 없음", self.comparison())


if __name__ == "__main__":
    unittest.main()
