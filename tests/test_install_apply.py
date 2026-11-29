"""Tests for install planning, applying, idempotency, upgrades, and CLI commands."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from llmmanager import jsonc
from llmmanager.commands import install as install_cmd
from llmmanager.commands import restore as restore_cmd
from llmmanager.contracts import (
    AGENT_DOCS,
    AGENT_HERMES,
    AGENT_OMO,
    AGENT_OPENCODE,
    AGENT_SKILLS,
    Artifact,
    HermesSetting,
    KIND_DOC,
    KIND_HERMES_SET,
    KIND_JSON_MERGE,
    KIND_OWNED,
    ProcResult,
)
from llmmanager.errors import InstallError
from llmmanager.install import apply_install, plan_install
from llmmanager.install.backup import list_backups, restore_backup
from llmmanager.site import HOME_ENV, Site
from tests.support import make_site


def _make_artifacts(site: Site, *, include_extra_owned: bool = False, extra_managed_key: bool = False) -> List[Artifact]:
    fp = site.fingerprint_line()
    oc_managed: Dict[str, Any] = {
        "model": "corp/strong",
        "compaction": {"auto": True, "buffer": "20%"},
        "instructions": ["~/.config/opencode/llmm-protocol.md"],
        "permissions": [
            {"action": "shell", "resource": "git push *", "effect": "deny"},
        ],
    }
    if extra_managed_key:
        oc_managed["legacy_flag"] = "v1"

    omo_managed: Dict[str, Any] = {
        "model_profile": "corp/nemotron-3.5-super-vl",
        "task": {"default_concurrency": 2},
    }

    artifacts = [
        Artifact(
            agent=AGENT_OPENCODE,
            relpath="opencode/opencode.jsonc",
            content=jsonc.dumps(oc_managed, header_lines=[fp, "managed by llmmanager"]),
            kind=KIND_JSON_MERGE,
            dest=site.paths["opencode_config"],
            managed=oc_managed,
        ),
        Artifact(
            agent=AGENT_OPENCODE,
            relpath="opencode/llmm-protocol.md",
            content="<!-- %s -->\nFollow steps.\n" % fp,
            kind=KIND_OWNED,
            dest=site.paths["opencode_dir"] + "/llmm-protocol.md",
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/config.yaml",
            content="# %s\nmodel:\n  default: nemotron\n" % fp,
            kind=KIND_HERMES_SET,
            dest=site.paths["hermes_dir"] + "/config.yaml",
            managed=[
                HermesSetting("model.default", "nemotron"),
                HermesSetting("compression.enabled", True),
            ],
        ),
        Artifact(
            agent=AGENT_HERMES,
            relpath="hermes/skills/llmmanager-run/SKILL.md",
            content="---\nname: llmmanager-run\n---\nRun queue.\n",
            kind=KIND_OWNED,
            dest=site.paths["hermes_dir"] + "/skills/llmmanager/llmmanager-run/SKILL.md",
        ),
        Artifact(
            agent=AGENT_OMO,
            relpath="omo/omo.jsonc",
            content=jsonc.dumps(omo_managed, header_lines=[fp]),
            kind=KIND_JSON_MERGE,
            dest=site.paths["omo_dir"] + "/omo.jsonc",
            managed=omo_managed,
        ),
        Artifact(
            agent=AGENT_SKILLS,
            relpath="skills/llmm-stepwise/SKILL.md",
            content="---\nname: llmm-stepwise\n---\nOne step at a time.\n",
            kind=KIND_OWNED,
            dest=site.paths["skills_dir"] + "/llmm-stepwise/SKILL.md",
        ),
        Artifact(
            agent=AGENT_DOCS,
            relpath="INSTALL.md",
            content="# Install\n",
            kind=KIND_DOC,
            dest="",
        ),
    ]
    if include_extra_owned:
        artifacts.append(
            Artifact(
                agent=AGENT_OPENCODE,
                relpath="opencode/commands/llmm-old.md",
                content="old command\n",
                kind=KIND_OWNED,
                dest=site.paths["opencode_dir"] + "/commands/llmm-old.md",
            )
        )
    return artifacts


def _snapshot_tree(root: Path) -> Dict[str, bytes]:
    snap: Dict[str, bytes] = {}
    if not root.exists():
        return snap
    for path in sorted(root.rglob("*")):
        if path.is_file():
            snap[path.relative_to(root).as_posix()] = path.read_bytes()
    return snap


class _FakeRunner:
    def __init__(
        self,
        *,
        has_hermes: bool = True,
        has_omo: bool = True,
        refuse_keys: Sequence[str] = (),
        hermes_check_stdout: str = "hermes config OK",
        omo_check_stdout: str = "omo models OK",
    ) -> None:
        self.has_hermes = has_hermes
        self.has_omo = has_omo
        self.refuse_keys = set(refuse_keys)
        self.hermes_check_stdout = hermes_check_stdout
        self.omo_check_stdout = omo_check_stdout
        self.calls: List[List[str]] = []
        self.call_envs: List[Optional[Dict[str, str]]] = []

    def __call__(
        self,
        cmd: Union[Sequence[str], str],
        *,
        cwd: Optional[Path] = None,
        timeout: Optional[float] = None,
        env: Optional[Any] = None,
        shell: bool = False,
        input_text: Optional[str] = None,
    ) -> ProcResult:
        argv = list(cmd) if not isinstance(cmd, str) else [cmd]
        self.calls.append(argv)
        self.call_envs.append(dict(env) if env is not None else None)
        exe = argv[0]
        if exe == "hermes":
            if not self.has_hermes:
                return ProcResult(argv, None, "", "", 0.0, error="hermes not found")
            if argv[1:] == ["--version"]:
                return ProcResult(argv, 0, "hermes 1.2.0", "", 0.01)
            if argv[1:3] == ["config", "set"]:
                key = argv[3]
                if key in self.refuse_keys:
                    return ProcResult(argv, 1, "", "refused key: %s" % key, 0.01)
                return ProcResult(argv, 0, "set %s" % key, "", 0.01)
            if argv[1:3] == ["config", "check"]:
                return ProcResult(argv, 0, self.hermes_check_stdout, "", 0.01)
        if exe == "omo":
            if not self.has_omo:
                return ProcResult(argv, None, "", "", 0.0, error="omo not found")
            if argv[1:3] == ["doctor", "--models"]:
                return ProcResult(argv, 0, self.omo_check_stdout, "", 0.01)
        return ProcResult(argv, 1, "", "unexpected command", 0.01)


class TestInstallApply(unittest.TestCase):
    def _create_tool_dirs(self, home: Path) -> None:
        (home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        (home / ".hermes").mkdir(parents=True, exist_ok=True)
        (home / ".omo").mkdir(parents=True, exist_ok=True)

    def test_first_install_into_empty_home_skips_absent_tools_installs_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)
            runner = _FakeRunner()

            plan = plan_install(site, artifacts, env=env)
            self.assertTrue(plan.has_changes)
            result = apply_install(plan, run=runner)

            skill_path = home / ".agents" / "skills" / "llmm-stepwise" / "SKILL.md"
            self.assertTrue(skill_path.is_file())
            self.assertFalse((home / ".config" / "opencode" / "opencode.jsonc").exists())
            self.assertFalse((home / ".omo" / "omo.jsonc").exists())
            skipped_reasons = " ".join(reason for _, reason in result.skipped)
            self.assertIn("not found", skipped_reasons.lower())

    def test_first_install_all_tools_and_second_install_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)
            runner = _FakeRunner()

            plan1 = plan_install(site, artifacts, env=env)
            self.assertTrue(plan1.has_changes)
            res1 = apply_install(plan1, run=runner)

            self.assertIsNotNone(res1.backup_dir)
            self.assertIn("hermes config check", res1.checks)
            self.assertIn("omo doctor --models", res1.checks)

            oc_cfg = home / ".config" / "opencode" / "opencode.jsonc"
            oc_text = oc_cfg.read_text(encoding="utf-8")
            self.assertTrue(oc_text.startswith("// " + site.fingerprint_line()))
            self.assertNotIn(b"\r\n", oc_cfg.read_bytes())

            snap_after_first = _snapshot_tree(home)
            calls_after_first = len(runner.calls)

            # Second install must be a complete no-op and leave files byte-identical.
            plan2 = plan_install(site, artifacts, env=env)
            self.assertFalse(plan2.has_changes)
            self.assertIn("No changes", plan2.describe())
            res2 = apply_install(plan2, run=runner)
            self.assertEqual(res2.applied, [])
            self.assertIsNone(res2.backup_dir)
            self.assertEqual(len(runner.calls), calls_after_first)
            self.assertEqual(_snapshot_tree(home), snap_after_first)

    def test_preexisting_user_config_keeps_user_keys_and_list_items_and_restore_is_byte_exact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()

            oc_cfg = home / ".config" / "opencode" / "opencode.jsonc"
            pre_bytes = (
                b"// my original comment\r\n"
                b"{\r\n"
                b'  "theme": "nord",\r\n'
                b'  "model": "old/model",\r\n'
                b'  "instructions": ["~/my-rules.md",],\r\n'
                b'  "permissions": [{"action": "shell", "resource": "dd *", "effect": "deny"}],\r\n'
                b"}\r\n"
            )
            oc_cfg.write_bytes(pre_bytes)
            user_extra = home / ".config" / "opencode" / "my-notes.md"
            user_extra.write_bytes(b"do not touch\n")

            pre_snapshot = _snapshot_tree(home)

            artifacts = _make_artifacts(site)
            runner = _FakeRunner()
            plan = plan_install(site, artifacts, env=env)
            res = apply_install(plan, run=runner)

            merged = jsonc.loads(oc_cfg.read_text(encoding="utf-8"))
            self.assertEqual(merged["theme"], "nord")
            self.assertEqual(merged["model"], "corp/strong")
            self.assertEqual(
                merged["instructions"],
                ["~/my-rules.md", "~/.config/opencode/llmm-protocol.md"],
            )
            self.assertEqual(len(merged["permissions"]), 2)
            self.assertEqual(merged["permissions"][0]["resource"], "dd *")
            self.assertEqual(merged["permissions"][1]["resource"], "git push *")
            self.assertTrue(oc_cfg.read_text(encoding="utf-8").startswith("// " + site.fingerprint_line()))
            self.assertEqual(user_extra.read_bytes(), b"do not touch\n")

            # Restore returns the home directory to its exact pre-install state (excluding backup storage).
            assert res.backup_dir is not None
            restore_backup(res.backup_dir)
            post_snapshot = {
                k: v for k, v in _snapshot_tree(home).items() if not k.startswith(".llmmanager/backups/")
            }
            self.assertEqual(post_snapshot, pre_snapshot)

    def test_upgrade_drops_managed_key_and_owned_file_and_keeps_unmanifested_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            runner = _FakeRunner()

            # v1 install has extra owned file and extra managed key.
            v1_artifacts = _make_artifacts(site, include_extra_owned=True, extra_managed_key=True)
            apply_install(plan_install(site, v1_artifacts, env=env), run=runner)

            old_cmd = home / ".config" / "opencode" / "commands" / "llmm-old.md"
            self.assertTrue(old_cmd.is_file())
            untracked = home / ".config" / "opencode" / "commands" / "user-cmd.md"
            untracked.write_text("mine\n", encoding="utf-8")

            oc_cfg = home / ".config" / "opencode" / "opencode.jsonc"
            self.assertEqual(jsonc.loads(oc_cfg.read_text(encoding="utf-8"))["legacy_flag"], "v1")

            # v2 drops both.
            v2_artifacts = _make_artifacts(site, include_extra_owned=False, extra_managed_key=False)
            plan2 = plan_install(site, v2_artifacts, env=env)
            apply_install(plan2, run=runner)

            self.assertFalse(old_cmd.exists())
            self.assertTrue(untracked.is_file())
            self.assertNotIn("legacy_flag", jsonc.loads(oc_cfg.read_text(encoding="utf-8")))

    def test_user_modified_owned_file_backed_up_replaced_and_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)
            runner = _FakeRunner()

            apply_install(plan_install(site, artifacts, env=env), run=runner)

            proto = home / ".config" / "opencode" / "llmm-protocol.md"
            proto.write_text("user customized this!\n", encoding="utf-8")

            plan2 = plan_install(site, artifacts, env=env)
            self.assertTrue(plan2.has_changes)
            self.assertIn("replace-modified-by-user", plan2.describe())
            res2 = apply_install(plan2, run=runner)

            self.assertIn(proto.resolve(), [p.resolve() for p in res2.user_modified_replaced])
            self.assertIn("Follow steps.", proto.read_text(encoding="utf-8"))
            assert res2.backup_dir is not None
            restore_backup(res2.backup_dir)
            self.assertEqual(proto.read_text(encoding="utf-8"), "user customized this!\n")

    def test_unparseable_json_skipped_not_overwritten_and_rest_continues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()

            oc_cfg = home / ".config" / "opencode" / "opencode.jsonc"
            broken = b"{broken jsonc /*"
            oc_cfg.write_bytes(broken)

            artifacts = _make_artifacts(site)
            runner = _FakeRunner()
            plan = plan_install(site, artifacts, env=env)
            res = apply_install(plan, run=runner)

            # Broken config must not be overwritten.
            self.assertEqual(oc_cfg.read_bytes(), broken)
            self.assertTrue(
                any("opencode.jsonc" in target and "parse" in reason.lower() for target, reason in res.skipped)
            )
            # Other artifacts still installed.
            self.assertTrue((home / ".config" / "opencode" / "llmm-protocol.md").is_file())
            self.assertTrue((home / ".omo" / "omo.jsonc").is_file())

    def test_only_filter_and_missing_hermes_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)
            runner = _FakeRunner(has_hermes=False)

            plan = plan_install(site, artifacts, only=["hermes"], env=env)
            res = apply_install(plan, run=runner)

            self.assertFalse((home / ".config" / "opencode" / "opencode.jsonc").exists())
            self.assertFalse((home / ".omo" / "omo.jsonc").exists())
            self.assertTrue((home / ".hermes" / "skills" / "llmmanager" / "llmmanager-run" / "SKILL.md").is_file())
            self.assertTrue(
                any("out/hermes/config.yaml" in reason for _, reason in res.skipped)
            )

    def test_dry_run_writes_nothing_at_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)
            pre = _snapshot_tree(home)

            buf = io.StringIO()
            code = install_cmd.execute_install(
                site,
                dry_run=True,
                renderer=lambda s: artifacts,
                run=_FakeRunner(),
                env=env,
                out=buf,
            )
            self.assertEqual(code, 0)
            self.assertEqual(_snapshot_tree(home), pre)
            self.assertFalse((home / ".llmmanager").exists())
            self.assertIn("opencode.jsonc", buf.getvalue())

    def test_install_and_restore_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)
            runner = _FakeRunner()

            pre = _snapshot_tree(home)

            out_install = io.StringIO()
            code = install_cmd.execute_install(
                site,
                dry_run=False,
                only=["opencode", "skills"],
                renderer=lambda s: artifacts,
                run=runner,
                env=env,
                out=out_install,
            )
            self.assertEqual(code, 0)
            self.assertTrue((home / ".config" / "opencode" / "opencode.jsonc").is_file())
            self.assertFalse((home / ".omo" / "omo.jsonc").exists())

            out_list = io.StringIO()
            self.assertEqual(restore_cmd.execute_restore(site, list_only=True, env=env, out=out_list), 0)
            listed = [line.strip() for line in out_list.getvalue().splitlines() if line.strip()]
            self.assertEqual(len(listed), 1)

            out_restore = io.StringIO()
            self.assertEqual(restore_cmd.execute_restore(site, env=env, out=out_restore), 0)
            post = {
                k: v for k, v in _snapshot_tree(home).items() if not k.startswith(".llmmanager/backups/")
            }
            self.assertEqual(post, pre)

    def test_invalid_only_and_missing_backup_raise_install_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            env = {HOME_ENV: str(home)}
            site = make_site()

            with self.assertRaises(InstallError):
                plan_install(site, [], only=["unknown-agent"], env=env)

            with self.assertRaises(InstallError):
                restore_cmd.execute_restore(site, env=env, out=io.StringIO())

            with self.assertRaises(InstallError):
                restore_cmd.execute_restore(site, backup_name="../escape", env=env, out=io.StringIO())

    def test_upgrade_keeps_user_edited_dropped_key_and_only_preserves_other_agents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            runner = _FakeRunner()

            v1 = _make_artifacts(site, include_extra_owned=True, extra_managed_key=True)
            apply_install(plan_install(site, v1, env=env), run=runner)

            # User edits the managed legacy_flag before v2 drops it.
            oc_cfg = home / ".config" / "opencode" / "opencode.jsonc"
            data = jsonc.loads(oc_cfg.read_text(encoding="utf-8"))
            data["legacy_flag"] = "user-custom"
            oc_cfg.write_bytes(jsonc.dumps(data, header_lines=[site.fingerprint_line()]).encode("utf-8"))

            # Upgrade with --only opencode: drops opencode's old command, keeps skills intact,
            # and preserves user-edited legacy_flag.
            v2 = _make_artifacts(site, include_extra_owned=False, extra_managed_key=False)
            apply_install(plan_install(site, v2, only=["opencode"], env=env), run=runner)

            self.assertFalse((home / ".config" / "opencode" / "commands" / "llmm-old.md").exists())
            self.assertTrue((home / ".agents" / "skills" / "llmm-stepwise" / "SKILL.md").is_file())
            self.assertEqual(jsonc.loads(oc_cfg.read_text(encoding="utf-8"))["legacy_flag"], "user-custom")

    def test_hermes_refused_key_recorded_and_does_not_stop_rest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)
            runner = _FakeRunner(has_hermes=True, refuse_keys=["compression.enabled"])

            plan = plan_install(site, artifacts, only=["hermes"], env=env)
            res = apply_install(plan, run=runner)

            self.assertEqual(len(res.hermes_results), 2)
            self.assertEqual([r.ok for r in res.hermes_results], [True, False])
            self.assertTrue(
                any("compression.enabled" in target and "out/hermes/config.yaml" in reason for target, reason in res.skipped)
            )
            self.assertIn("hermes config check", res.checks)

    def test_cli_register_install_and_restore_parsers(self) -> None:
        import argparse

        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="command")
        install_cmd.register(subparsers)
        restore_cmd.register(subparsers)

        args_install = parser.parse_args(["install", "--site", "my.json", "--dry-run", "--only", "opencode,skills"])
        self.assertEqual(args_install.site, "my.json")
        self.assertTrue(args_install.dry_run)
        self.assertEqual(args_install.only, "opencode,skills")
        self.assertTrue(callable(args_install.func))

        args_restore = parser.parse_args(["restore", "--site", "my.json", "--list", "--backup", "20261130-000000-install"])
        self.assertEqual(args_restore.site, "my.json")
        self.assertTrue(args_restore.list)
        self.assertEqual(args_restore.backup, "20261130-000000-install")
        self.assertTrue(callable(args_restore.func))

    def test_restore_named_backup_among_multiple(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            runner = _FakeRunner()

            # Install 1 (v1)
            v1 = _make_artifacts(site, include_extra_owned=True)
            install_cmd.execute_install(site, renderer=lambda s: v1, run=runner, env=env, out=io.StringIO())
            self.assertTrue((home / ".config" / "opencode" / "commands" / "llmm-old.md").is_file())

            # Install 2 (v2 drops llmm-old.md)
            v2 = _make_artifacts(site, include_extra_owned=False)
            install_cmd.execute_install(site, renderer=lambda s: v2, run=runner, env=env, out=io.StringIO())
            self.assertFalse((home / ".config" / "opencode" / "commands" / "llmm-old.md").exists())

            backups = list_backups(home / ".llmmanager" / "backups")
            self.assertEqual(len(backups), 2)

            # Restore backup[1] (second install's backup) brings back llmm-old.md!
            restore_cmd.execute_restore(site, backup_name=backups[1], env=env, out=io.StringIO())
            self.assertTrue((home / ".config" / "opencode" / "commands" / "llmm-old.md").is_file())

            # Restore backup[0] (first install's backup) removes everything created by first install!
            restore_cmd.execute_restore(site, backup_name=backups[0], env=env, out=io.StringIO())
            self.assertFalse((home / ".config" / "opencode" / "commands" / "llmm-old.md").exists())
            self.assertFalse((home / ".config" / "opencode" / "opencode.jsonc").exists())

    def test_hermes_commands_receive_hermes_home_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)
            runner = _FakeRunner()

            plan = plan_install(site, artifacts, only=["hermes"], env=env)
            apply_install(plan, run=runner)

            expected_hermes_home = str((home / ".hermes").resolve())
            hermes_indices = [i for i, argv in enumerate(runner.calls) if argv[0] == "hermes"]
            self.assertTrue(hermes_indices)
            for idx in hermes_indices:
                call_env = runner.call_envs[idx]
                self.assertIsNotNone(call_env)
                assert call_env is not None
                self.assertEqual(call_env.get("HERMES_HOME"), expected_hermes_home)

    def test_second_install_idempotent_when_user_list_already_had_managed_item_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            oc_cfg = home / ".config" / "opencode" / "opencode.jsonc"
            oc_cfg.write_bytes(
                json.dumps(
                    {
                        "instructions": ["~/.config/opencode/llmm-protocol.md", "~/my-rules.md"],
                        "permissions": [
                            {"action": "shell", "resource": "git push *", "effect": "deny"},
                            {"action": "shell", "resource": "terraform apply *", "effect": "ask"},
                        ],
                    }
                ).encode("utf-8")
            )

            artifacts = _make_artifacts(site)
            runner = _FakeRunner()
            res1 = apply_install(plan_install(site, artifacts, only=["opencode"], env=env), run=runner)
            self.assertIsNotNone(res1.backup_dir)
            snap1 = _snapshot_tree(home)

            plan2 = plan_install(site, artifacts, only=["opencode"], env=env)
            self.assertFalse(plan2.has_changes)
            res2 = apply_install(plan2, run=runner)
            self.assertIsNone(res2.backup_dir)
            self.assertEqual(_snapshot_tree(home), snap1)

    def test_mid_apply_os_error_raises_install_error_and_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            # Block parent path of the second owned file with a regular file so mkdir fails with OSError.
            blocker = home / ".config" / "opencode" / "commands"
            blocker.write_bytes(b"not a directory\n")

            artifacts = _make_artifacts(site, include_extra_owned=True)
            plan = plan_install(site, artifacts, only=["opencode"], env=env)
            with self.assertRaises(InstallError):
                apply_install(plan, run=_FakeRunner())

            # Earlier files written before the failure must be rolled back (no orphaned files or manifest).
            self.assertFalse((home / ".config" / "opencode" / "opencode.jsonc").exists())
            self.assertFalse((home / ".config" / "opencode" / "llmm-protocol.md").exists())
            self.assertFalse((home / ".llmmanager" / "manifest.json").exists())

    def test_check_output_is_bounded_and_ascii(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self._create_tool_dirs(home)
            env = {HOME_ENV: str(home)}
            site = make_site()
            long_output = "\n".join("✓ line %d ━━━ 한글" % i for i in range(200))
            runner = _FakeRunner(hermes_check_stdout=long_output, omo_check_stdout=long_output)

            plan = plan_install(site, _make_artifacts(site), env=env)
            res = apply_install(plan, run=runner)

            for key in ("hermes config check", "omo doctor --models"):
                text = res.checks[key]
                self.assertLessEqual(len(text), 1200)
                self.assertLessEqual(len(text.splitlines()), 25)
                self.assertIn("truncated", text)
                self.assertTrue(all(ord(ch) < 128 for ch in text), "non-ASCII in check output: %r" % (text,))

    def test_all_skipped_reports_not_installed_and_exits_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()  # No .config/opencode directory -> opencode skipped
            env = {HOME_ENV: str(home)}
            site = make_site()
            artifacts = _make_artifacts(site)

            dry_out = io.StringIO()
            dry_code = install_cmd.execute_install(
                site, dry_run=True, only=["opencode"], renderer=lambda s: artifacts, env=env, out=dry_out
            )
            self.assertEqual(dry_code, 1)
            self.assertIn("NOT installed", dry_out.getvalue())
            self.assertNotIn("already up to date", dry_out.getvalue())

            real_out = io.StringIO()
            real_code = install_cmd.execute_install(
                site, dry_run=False, only=["opencode"], renderer=lambda s: artifacts, run=_FakeRunner(), env=env, out=real_out
            )
            self.assertEqual(real_code, 1)
            self.assertIn("NOT installed", real_out.getvalue())
            self.assertNotIn("already up to date", real_out.getvalue())

            # Unparseable JSON as the only target also exits 1 and says NOT installed.
            (home / ".config" / "opencode").mkdir(parents=True)
            (home / ".config" / "opencode" / "opencode.jsonc").write_bytes(b"{broken")
            only_json = [a for a in artifacts if a.relpath == "opencode/opencode.jsonc"]
            bad_out = io.StringIO()
            bad_code = install_cmd.execute_install(
                site, dry_run=False, only=["opencode"], renderer=lambda s: only_json, run=_FakeRunner(), env=env, out=bad_out
            )
            self.assertEqual(bad_code, 1)
            self.assertIn("NOT installed", bad_out.getvalue())
            self.assertNotIn("already up to date", bad_out.getvalue())


if __name__ == "__main__":
    unittest.main()
