"""INSTALL.md content, the offline-bundle script and the legacy-string rule for README and usage guide."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmmanager.invocation import invocation_text
from llmmanager.render import installdoc
from tests.support import REPO_ROOT, make_site

LEGACY = ("python -m llmmanager", "pip install -e", "PYTHONPATH", "표준 라이브러리만")
SCRIPT = REPO_ROOT / "scripts" / "make-offline-bundle.py"


def _doc(site=None) -> str:
    return installdoc.build(site or make_site(), []).content


def _section(text: str, title: str) -> str:
    match = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(title), text, flags=re.S | re.M)
    assert match, title
    return match.group(1)


def _enabled(**translation):
    return make_site({"translation": dict({"enabled": True}, **translation)})


class BeforeUseTest(unittest.TestCase):
    def test_before_use_is_uv_based(self) -> None:
        site = make_site()
        text = _section(_doc(site), "에이전트를 쓰기 전에: 프로젝트 폴더에서 실행되게 하기")
        self.assertIn("uv sync --frozen", text)
        self.assertIn("--no-editable", text)
        self.assertIn("%s --version" % invocation_text(site), text)
        self.assertIn("UV_PYTHON_DOWNLOADS=never", text)
        for legacy in LEGACY:
            self.assertNotIn(legacy, text)

    def test_upgrade_section(self) -> None:
        text = _section(_doc(), "업그레이드")
        positions = [text.index(word) for word in ("git pull", "uv sync --frozen", " render", " install")]
        self.assertEqual(positions, sorted(positions))

    def test_uv_path_with_spaces_is_quoted_intact(self) -> None:
        path = "C:/Program Files/uv/uv.exe"
        with mock.patch("shutil.which", return_value=None):
            text = _doc(make_site({"uv_path": path}))
        self.assertIn('"%s"' % path, text)
        self.assertIn('"%s" run --project' % path, text)


class ProxySectionTest(unittest.TestCase):
    def test_absent_when_disabled(self) -> None:
        self.assertNotIn("## 번역 프록시", _doc())

    def test_present_when_enabled(self) -> None:
        site = _enabled()
        text = _section(_doc(site), "번역 프록시")
        llmm = invocation_text(site)
        self.assertIn("%s proxy" % llmm, text)
        self.assertIn("%s proxy --check" % llmm, text)
        self.assertLess(text.index("render"), text.index("install"))
        self.assertLess(text.index("install"), text.index("재시작"))
        self.assertIn('"enabled": false', text)
        self.assertIn("corp", text)
        self.assertIn("!en ", text)
        self.assertIn("failure_notice", text)
        self.assertIn("사용자마다 다른 포트", text)
        self.assertIn("평문", text)
        self.assertIn("%s proxy cache" % llmm, text)
        self.assertIn("opencode-translate", text)
        self.assertIn("systemd", text)

    def test_en_prefix_keeps_input_translation(self) -> None:
        text = _section(_doc(_enabled()), "번역 프록시")
        self.assertIn("입력 번역은 그대로 하고, 그 턴의 한국어 답변 강제만 끕니다", text)
        self.assertNotIn("번역하지 않고", text)

    def test_on_site_notes(self) -> None:
        text = _section(_doc(_enabled()), "번역 프록시")
        self.assertIn("NO_PROXY=127.0.0.1,localhost", text)
        self.assertIn("translation.answer.timeout_s", text)
        self.assertIn("한 텍스트 조각", text)

    def test_hermes_cron_modes(self) -> None:
        direct = _section(_doc(_enabled(hermes_cron="direct")), "번역 프록시")
        self.assertIn("덮어쓰", direct)
        self.assertIn('`"proxy"`로', direct)
        proxy = _section(_doc(_enabled(hermes_cron="proxy")), "번역 프록시")
        self.assertIn("systemd 사용자 단위", proxy)
        self.assertIn("작업 스케줄러", proxy)
        self.assertIn("proxy --health", proxy)

    def test_smoke_test_sends_korean_sentence_to_proxy(self) -> None:
        site = _enabled()
        text = _section(_doc(site), "설치 후 확인")
        self.assertIn(site.translation["alias"], text)


class RollbackTest(unittest.TestCase):
    def test_rollback_mentions_allow_no_venv(self) -> None:
        text = _section(_doc(), "되돌리기")
        self.assertIn("LLMM_ALLOW_NO_VENV=1", text)
        self.assertIn("export LLMM_ALLOW_NO_VENV=1", text)
        self.assertIn('$env:LLMM_ALLOW_NO_VENV = "1"', text)
        self.assertIn("restore`와 `--version`에만", text)
        self.assertIn(installdoc.ROLLBACK_NO_VENV_COMMAND, text)


class OfflineBundleTest(unittest.TestCase):
    def test_offline_bundle_script_dry_run(self) -> None:
        self.assertTrue(SCRIPT.is_file())
        out: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch("subprocess.run", side_effect=AssertionError("no process in a dry run")),
                mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))),
                mock.patch.object(sys, "argv", [str(SCRIPT), "--dry-run", "--out", tmp]),
            ):
                try:
                    runpy.run_path(str(SCRIPT), run_name="__main__")
                except SystemExit as exc:
                    self.assertIn(exc.code, (0, None))
            self.assertEqual(list(Path(tmp).iterdir()), [])
        text = "\n".join(out)
        for want in (
            "uv export --frozen",
            "--platform win_amd64",
            "--platform manylinux2014_x86_64",
            "--python-version 3.14",
            "--only-binary=:all:",
            "setuptools",
        ):
            self.assertIn(want, text)

    def test_script_runs_as_a_subprocess_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run(
                [sys.executable, str(SCRIPT), "--dry-run", "--out", tmp], capture_output=True, text=True, check=False
            )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--only-binary=:all:", done.stdout)


class OfflineBundleRealRunTest(unittest.TestCase):
    def _main(self, which):
        spec = importlib.util.spec_from_file_location("make_offline_bundle", SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_downloads_run_through_uvx(self) -> None:
        module = self._main(None)
        calls: list[list[str]] = []

        def fake_run(command, **kwargs):
            calls.append(list(command))
            return subprocess.CompletedProcess(command, 0, stdout=b"httpx==1.0 ; sys_platform == 'win32'\n")

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(module.shutil, "which", side_effect=lambda n: "/opt/uv/uvx" if n == "uvx" else None),
                mock.patch.object(module.subprocess, "run", side_effect=fake_run),
                mock.patch("builtins.print"),
            ):
                self.assertEqual(module.main(["--out", tmp]), 0)
        downloads = [c for c in calls if "download" in c]
        self.assertTrue(downloads)
        for command in downloads:
            self.assertEqual(command[:3], ["/opt/uv/uvx", "pip", "download"])

    def test_missing_uvx_is_a_korean_error(self) -> None:
        module = self._main(None)
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(module.shutil, "which", return_value=None),
                mock.patch.object(module.subprocess, "run", side_effect=AssertionError("must not run")),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(module.main(["--out", tmp]), 2)
        self.assertIn("uvx", err.getvalue())


class DocsLegacyTest(unittest.TestCase):
    def test_docs_have_no_legacy_strings(self) -> None:
        for name in ("README.md", "docs/usage-ko.md"):
            text = (REPO_ROOT / name).read_text(encoding="utf-8")
            for legacy in LEGACY:
                self.assertNotIn(legacy, text, name)

    def test_usage_guide_covers_new_topics(self) -> None:
        text = (REPO_ROOT / "docs" / "usage-ko.md").read_text(encoding="utf-8")
        for word in ("uv_path", "translation", "proxy --check", "proxy cache", "make-offline-bundle", "공백"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
