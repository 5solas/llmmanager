"""Tests for install core modules: manifest, backup, jsonmerge, hermesset."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple, Union

from llmmanager.contracts import HermesSetting, ProcResult
from llmmanager.errors import InstallError
from llmmanager.install import backup, hermesset, jsonmerge, manifest


class TestManifest(unittest.TestCase):
    def test_load_missing_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state" / "manifest.json"
            loaded = manifest.Manifest.load(path)
            self.assertEqual(loaded.path, path)
            self.assertEqual(loaded.owned_files, {})
            self.assertEqual(loaded.managed_json, {})
            self.assertEqual(loaded.hermes_keys, {})

    def test_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state" / "manifest.json"
            item = manifest.Manifest(
                path=path,
                tool_version="0.1.0",
                site_fingerprint="abcd1234abcd1234",
                updated_at="2026-11-30T00:00:00Z",
                owned_files={"/a/b.md": "hash1"},
                owned_agents={"/a/b.md": "opencode"},
                managed_json={"/a/opencode.jsonc": {"model": "corp/strong"}},
                hermes_keys={"model.default": "nemotron", "compression.enabled": True},
            )
            item.save()
            self.assertTrue(path.is_file())
            self.assertNotIn(b"\r\n", path.read_bytes())

            reloaded = manifest.load(path)
            self.assertEqual(reloaded.tool_version, "0.1.0")
            self.assertEqual(reloaded.site_fingerprint, "abcd1234abcd1234")
            self.assertEqual(reloaded.updated_at, "2026-11-30T00:00:00Z")
            self.assertEqual(reloaded.owned_files, {"/a/b.md": "hash1"})
            self.assertEqual(reloaded.owned_agents, {"/a/b.md": "opencode"})
            self.assertEqual(reloaded.managed_json, {"/a/opencode.jsonc": {"model": "corp/strong"}})
            self.assertEqual(
                reloaded.hermes_keys,
                {"model.default": "nemotron", "compression.enabled": True},
            )

    def test_corrupt_manifest_raises_install_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            path.write_text("{not valid", encoding="utf-8")
            with self.assertRaises(InstallError):
                manifest.load(path)


class TestBackup(unittest.TestCase):
    def test_create_list_and_restore_including_new_and_deleted_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backups_root = root / "backups"
            existing = root / "home" / "cfg" / "config.jsonc"
            existing.parent.mkdir(parents=True)
            original_bytes = b"// user comment\r\n{\"keep\": true}\r\n"
            existing.write_bytes(original_bytes)

            will_be_deleted = root / "home" / "cfg" / "old.md"
            will_be_deleted.write_bytes(b"old owned file\n")

            created_later = root / "home" / "cfg" / "new.md"
            self.assertFalse(created_later.exists())

            self.assertEqual(backup.list_backups(backups_root), [])

            bdir1 = backup.create_backup(
                [existing, will_be_deleted, created_later],
                backups_root,
                label="install",
            )
            self.assertTrue(bdir1.is_dir())
            bdir2 = backup.create_backup([existing], backups_root, label="install")
            self.assertNotEqual(bdir1, bdir2)

            names = backup.list_backups(backups_root)
            self.assertEqual(names, [bdir1.name, bdir2.name])

            # Mutate the filesystem as an install would.
            existing.write_bytes(b'{"keep": false}\n')
            will_be_deleted.unlink()
            created_later.write_bytes(b"installed by tool\n")

            restored = backup.restore_backup(bdir1)
            self.assertEqual(len(restored), 3)
            self.assertEqual(existing.read_bytes(), original_bytes)
            self.assertEqual(will_be_deleted.read_bytes(), b"old owned file\n")
            self.assertFalse(created_later.exists())

    def test_restore_missing_backup_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(InstallError):
                backup.restore_backup(Path(tmp) / "nope")


class TestJsonMerge(unittest.TestCase):
    def test_recursive_dict_merge_preserves_user_keys(self) -> None:
        existing = {
            "theme": "dark",
            "agents": {
                "my_custom": {"model": "user/model"},
                "build": {"model": "old/model", "temperature": 0.2},
            },
        }
        managed = {
            "model": "corp/strong",
            "agents": {
                "build": {"model": "corp/strong#think"},
            },
        }
        merged, changes = jsonmerge.merge_managed(existing, managed, None)
        self.assertEqual(merged["theme"], "dark")
        self.assertEqual(merged["agents"]["my_custom"], {"model": "user/model"})
        self.assertEqual(merged["agents"]["build"], {"model": "corp/strong#think", "temperature": 0.2})
        self.assertEqual(merged["model"], "corp/strong")
        self.assertTrue(any("agents.build.model" in c for c in changes))
        self.assertTrue(any("model" in c for c in changes))

    def test_scalar_replaced_only_reported_when_different(self) -> None:
        existing = {"model": "corp/strong", "extra": 1}
        managed = {"model": "corp/strong"}
        merged, changes = jsonmerge.merge_managed(existing, managed, {"model": "corp/strong"})
        self.assertEqual(merged, {"model": "corp/strong", "extra": 1})
        self.assertEqual(changes, [])

    def test_list_merge_keeps_user_items_and_updates_managed_items(self) -> None:
        user_rule = {"action": "shell", "resource": "rm *", "effect": "ask"}
        old_rule = {"action": "shell", "resource": "sudo *", "effect": "deny"}
        kept_rule = {"action": "shell", "resource": "git push *", "effect": "deny"}
        new_rule = {"action": "shell", "resource": "git clean *", "effect": "deny"}

        existing = {"permissions": [user_rule, kept_rule, old_rule]}
        previous = {"permissions": [kept_rule, old_rule]}
        managed = {"permissions": [kept_rule, new_rule]}

        merged, changes = jsonmerge.merge_managed(existing, managed, previous)
        self.assertEqual(merged["permissions"], [user_rule, kept_rule, new_rule])
        self.assertEqual(len(changes), 1)

        # Idempotent second merge
        merged2, changes2 = jsonmerge.merge_managed(merged, managed, managed)
        self.assertEqual(merged2, merged)
        self.assertEqual(changes2, [])

    def test_list_merge_avoids_duplicating_already_present_item(self) -> None:
        existing = {"instructions": ["~/my.md", "~/.config/opencode/llmm-protocol.md"]}
        managed = {"instructions": ["~/.config/opencode/llmm-protocol.md"]}
        merged, changes = jsonmerge.merge_managed(existing, managed, None)
        self.assertEqual(merged["instructions"], ["~/my.md", "~/.config/opencode/llmm-protocol.md"])
        self.assertEqual(changes, [])

    def test_dropped_key_removed_only_if_unchanged_by_user(self) -> None:
        existing = {"kept_by_user": "user-edited", "stale_key": "old-managed", "user_key": 42}
        previous = {"kept_by_user": "orig-managed", "stale_key": "old-managed"}
        managed = {"new_key": "v2"}

        merged, changes = jsonmerge.merge_managed(existing, managed, previous)
        self.assertEqual(merged["kept_by_user"], "user-edited")
        self.assertNotIn("stale_key", merged)
        self.assertEqual(merged["user_key"], 42)
        self.assertEqual(merged["new_key"], "v2")
        self.assertTrue(any("stale_key" in c for c in changes))

    def test_bool_and_int_distinguished(self) -> None:
        existing = {"flag": 1}
        managed = {"flag": True}
        merged, changes = jsonmerge.merge_managed(existing, managed, None)
        self.assertIs(merged["flag"], True)
        self.assertTrue(changes)

    def test_nested_dropped_dict_preserves_user_sibling_keys(self) -> None:
        existing = {
            "agents": {
                "old_unchanged": {"model": "x"},
                "old_with_user": {"model": "x", "custom": True},
                "keep": {"model": "y"},
            }
        }
        previous = {
            "agents": {
                "old_unchanged": {"model": "x"},
                "old_with_user": {"model": "x"},
                "keep": {"model": "y"},
            }
        }
        managed = {"agents": {"keep": {"model": "y"}}}
        merged, changes = jsonmerge.merge_managed(existing, managed, previous)
        self.assertNotIn("old_unchanged", merged["agents"])
        self.assertEqual(merged["agents"]["old_with_user"], {"custom": True})
        self.assertEqual(merged["agents"]["keep"], {"model": "y"})
        self.assertTrue(changes)


class TestHermesSet(unittest.TestCase):
    def test_format_and_apply_with_refused_key(self) -> None:
        calls: List[List[str]] = []

        def fake_run(
            cmd: Union[Sequence[str], str],
            *,
            cwd: Optional[Path] = None,
            timeout: Optional[float] = None,
            env: Optional[Any] = None,
            shell: bool = False,
            input_text: Optional[str] = None,
        ) -> ProcResult:
            argv = list(cmd) if not isinstance(cmd, str) else [cmd]
            calls.append(argv)
            if argv == ["hermes", "--version"]:
                return ProcResult(argv, 0, "hermes 1.0", "", 0.01)
            if len(argv) >= 4 and argv[3] == "bad.key":
                return ProcResult(argv, 1, "", "unknown config key: bad.key", 0.01)
            return ProcResult(argv, 0, "ok", "", 0.01)

        self.assertTrue(hermesset.is_available(fake_run))
        settings = [
            HermesSetting("model.default", "nemotron"),
            HermesSetting("compression.enabled", True),
            HermesSetting("agent.disabled", False),
            HermesSetting("compression.threshold", 0.75),
            HermesSetting("bad.key", "x", verified=False),
            HermesSetting("skills.external_dirs", ["~/.agents/skills"]),
        ]
        results = hermesset.apply_settings(settings, fake_run)
        self.assertEqual(len(results), 6)
        self.assertEqual([r.ok for r in results], [True, True, True, True, False, True])
        self.assertIn("unknown config key", results[4].message)

        set_calls = [c for c in calls if len(c) > 1 and c[1] == "config"]
        self.assertEqual(
            set_calls,
            [
                ["hermes", "config", "set", "model.default", "nemotron"],
                ["hermes", "config", "set", "compression.enabled", "true"],
                ["hermes", "config", "set", "agent.disabled", "false"],
                ["hermes", "config", "set", "compression.threshold", "0.75"],
                ["hermes", "config", "set", "bad.key", "x"],
                ["hermes", "config", "set", "skills.external_dirs", '["~/.agents/skills"]'],
            ],
        )

    def test_missing_hermes_not_available(self) -> None:
        def missing_run(cmd, **kwargs) -> ProcResult:
            return ProcResult(list(cmd), None, "", "", 0.0, error="No such file or directory: hermes")

        self.assertFalse(hermesset.is_available(missing_run))


if __name__ == "__main__":
    unittest.main()
