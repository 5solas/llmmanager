"""Install planning and application for generated agent configurations."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llmmanager import __version__, jsonc
from llmmanager.contracts import (
    AGENT_HERMES,
    AGENT_OMO,
    AGENT_OPENCODE,
    AGENT_SKILLS,
    INSTALLABLE_AGENTS,
    KIND_DOC,
    KIND_HERMES_SET,
    KIND_JSON_MERGE,
    KIND_OWNED,
    Artifact,
    HermesSetting,
    ProcResult,
    RunCommand,
)
from llmmanager.errors import InstallError
from llmmanager.install import hermesset
from llmmanager.install.backup import create_backup, restore_backup
from llmmanager.install.hermesset import SetResult
from llmmanager.install.jsonmerge import json_equal, merge_managed
from llmmanager.install.manifest import (
    Manifest,
    normalize_newlines,
    sha256_file,
    sha256_text,
    utc_now_iso,
)
from llmmanager.invocation import invocation_text
from llmmanager.site import Site, expand_path

ACTION_WRITE = "write"
ACTION_DELETE = "delete"
ACTION_MERGE = "merge"
ACTION_HERMES_SET = "hermes-set"
ACTION_SKIP = "skip"

MAX_CHECK_LINES = 15
MAX_CHECK_CHARS = 1000

_AGENT_DIR_KEYS: dict[str, str | None] = {
    AGENT_OPENCODE: "opencode_dir",
    AGENT_HERMES: "hermes_dir",
    AGENT_OMO: "omo_dir",
    AGENT_SKILLS: None,
}


@dataclass
class InstallAction:
    """One planned or executed install step."""

    kind: str
    agent: str
    dest: Path | None = None
    relpath: str = ""
    status: str = ""
    content: str = ""
    managed: Any = None
    settings: list[HermesSetting] = field(default_factory=list)
    unset_keys: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    reason: str = ""
    user_modified: bool = False


@dataclass
class InstallPlan:
    """Dry-runnable plan describing every change an install will perform."""

    site: Site
    actions: list[InstallAction]
    unchanged: list[Path]
    manifest: Manifest
    state_dir: Path
    backups_dir: Path
    hermes_dir: Path
    active_agents: set[str] = field(default_factory=set)
    stale_manifest_owned: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None

    @property
    def has_changes(self) -> bool:
        """Return True when at least one mutating action or manifest cleanup is planned."""
        if self.stale_manifest_owned:
            return True
        return any(action.kind != ACTION_SKIP for action in self.actions)

    @property
    def nothing_to_install(self) -> bool:
        """Return True when all targets were skipped and nothing is installed or up to date."""
        has_skips = any(action.kind == ACTION_SKIP for action in self.actions)
        return not self.has_changes and not self.unchanged and has_skips

    def describe(self) -> str:
        """Format a plain-English ASCII summary suitable for ``--dry-run``."""
        lines: list[str] = []
        for action in self.actions:
            target = str(action.dest) if action.dest is not None else action.relpath
            if action.kind == ACTION_WRITE:
                lines.append("[write:%s] %s" % (action.status, target))
            elif action.kind == ACTION_DELETE:
                lines.append("[%s] %s" % (action.status or ACTION_DELETE, target))
            elif action.kind == ACTION_MERGE:
                lines.append("[merge:%s] %s" % (action.status, target))
                for change in action.changes:
                    lines.append("  - %s" % change)
            elif action.kind == ACTION_HERMES_SET:
                key_count = len(action.settings) + len(action.unset_keys)
                lines.append("[hermes-set] %s (%d keys)" % (target, key_count))
                for key in action.unset_keys:
                    lines.append("  - unset %s (no longer generated)" % key)
                for setting in action.settings:
                    lines.append("  - %s" % setting.key)
            elif action.kind == ACTION_SKIP:
                lines.append("[skip] %s: %s" % (target, action.reason))
        if not self.has_changes:
            if self.nothing_to_install:
                lines.append("Nothing to install (NOT installed; all targets were skipped).")
            elif any(action.kind == ACTION_SKIP for action in self.actions):
                lines.append("No new changes (some targets were skipped; existing files are up to date).")
            else:
                lines.append("No changes needed (already up to date).")
        if self.unchanged:
            lines.append("Unchanged: %d file(s)" % len(self.unchanged))
        return "\n".join(lines) + "\n"


@dataclass
class InstallResult:
    """Outcome of applying an :class:`InstallPlan`."""

    applied: list[InstallAction] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    unchanged: list[Path] = field(default_factory=list)
    user_modified_replaced: list[Path] = field(default_factory=list)
    hermes_results: list[SetResult] = field(default_factory=list)
    hermes_unset_results: list[SetResult] = field(default_factory=list)
    checks: dict[str, str] = field(default_factory=dict)
    backup_dir: Path | None = None
    manifest_path: Path | None = None

    @property
    def nothing_installed(self) -> bool:
        """Return True when nothing succeeded or was already installed and items were skipped."""
        any_file_applied = any(action.kind != ACTION_HERMES_SET for action in self.applied)
        any_hermes_ok = any(item.ok for item in self.hermes_results + self.hermes_unset_results)
        return not any_file_applied and not any_hermes_ok and not self.unchanged and bool(self.skipped)

    def format_summary(self) -> str:
        """Format a plain-English ASCII summary of the install outcome."""
        lines: list[str] = []
        if self.nothing_installed:
            lines.append("Nothing installed (NOT installed; all targets were skipped).")
        elif not self.applied and not self.hermes_results:
            if self.skipped:
                lines.append("No changes applied (some targets were skipped; existing files are up to date).")
            else:
                lines.append("Nothing changed (already up to date).")
        else:
            lines.append("Applied %d action(s):" % len(self.applied))
            for action in self.applied:
                target = str(action.dest) if action.dest is not None else action.relpath
                if action.kind == ACTION_MERGE:
                    lines.append("  [merge:%s] %s" % (action.status, target))
                    for change in action.changes:
                        lines.append("    - %s" % change)
                elif action.kind == ACTION_HERMES_SET:
                    outcomes = self.hermes_results + self.hermes_unset_results
                    ok_count = sum(1 for item in outcomes if item.ok)
                    fail_count = sum(1 for item in outcomes if not item.ok)
                    lines.append("  [hermes-set] %s (%d ok, %d failed)" % (target, ok_count, fail_count))
                    for item in self.hermes_unset_results:
                        lines.append("    - %s %s" % ("unset" if item.ok else "could not unset", item.key))
                else:
                    lines.append("  [%s:%s] %s" % (action.kind, action.status or action.kind, target))

        if self.user_modified_replaced:
            lines.append("Replaced user-modified owned file(s) (backed up first):")
            for path in self.user_modified_replaced:
                lines.append("  - %s" % path)

        if self.skipped:
            lines.append("Skipped (%d):" % len(self.skipped))
            for target, reason in self.skipped:
                lines.append("  - %s: %s" % (target, reason))

        if self.checks:
            lines.append("Verification checks:")
            for command_name, output in self.checks.items():
                if "\n" in output:
                    lines.append("  [%s]" % command_name)
                    for out_line in output.splitlines():
                        lines.append("    %s" % out_line)
                else:
                    lines.append("  [%s] %s" % (command_name, output))

        if self.backup_dir is not None:
            lines.append("Backup: %s" % self.backup_dir)
            lines.append("Restore with: %s restore" % invocation_text(None))

        return "\n".join(lines) + "\n"


def _validate_only(only: Sequence[str] | None) -> set[str] | None:
    if only is None:
        return None
    selected: set[str] = set()
    for name in only:
        if name not in INSTALLABLE_AGENTS:
            raise InstallError("unknown agent in --only: %r (valid: %s)" % (name, ", ".join(INSTALLABLE_AGENTS)))
        selected.add(name)
    return selected


def _agent_tool_dir(site: Site, agent: str, env: Mapping[str, str] | None) -> Path | None:
    path_key = _AGENT_DIR_KEYS.get(agent)
    if path_key is None:
        return None
    return site.path(path_key, env)


def _other_extension_sibling(dest: Path) -> Path | None:
    """Return the existing file that differs from ``dest`` only by ``.json`` versus ``.jsonc``."""
    other_suffix = {".json": ".jsonc", ".jsonc": ".json"}.get(dest.suffix.lower())
    if other_suffix is None:
        return None
    sibling = dest.with_suffix(other_suffix)
    return sibling if sibling.is_file() else None


def _to_ascii(text: str) -> str:
    return text.encode("ascii", errors="replace").decode("ascii")


def _truncate_check_text(text: str, max_lines: int = MAX_CHECK_LINES, max_chars: int = MAX_CHECK_CHARS) -> str:
    clean = _to_ascii(text).strip()
    lines = clean.splitlines()
    truncated = False
    if len(lines) > max_lines:
        head_count = max(1, max_lines // 3)
        tail_count = max(1, max_lines - head_count - 1)
        omitted = len(lines) - head_count - tail_count
        lines = lines[:head_count] + ["...(%d lines truncated)..." % omitted] + lines[-tail_count:]
        clean = "\n".join(lines)
        truncated = True
    if len(clean) > max_chars:
        marker = "...(truncated)...\n"
        budget = max(0, max_chars - len(marker))
        clean = marker + clean[-budget:] if budget else marker.strip()
        truncated = True
    if truncated and "truncated" not in clean:
        clean = "...(truncated)...\n" + clean
    return clean


def _format_check_output(result: ProcResult) -> str:
    combined = (result.stdout.strip() + "\n" + result.stderr.strip()).strip()
    if result.ok:
        return _truncate_check_text(combined) if combined else "ok"
    if result.timed_out:
        return "timed out"
    if result.error:
        return _truncate_check_text(result.error)
    status = "exit code %s" % result.returncode
    if not combined:
        return status
    return _truncate_check_text("%s:\n%s" % (status, combined))


def plan_install(
    site: Site,
    artifacts: Sequence[Artifact],
    *,
    only: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> InstallPlan:
    """Inspect existing files and the manifest to build an idempotent install plan."""
    selected_agents = _validate_only(only)
    state_dir = site.path("state_dir", env).resolve()
    hermes_dir = site.path("hermes_dir", env).resolve()
    manifest_path = state_dir / "manifest.json"
    backups_dir = state_dir / "backups"
    current_manifest = Manifest.load(manifest_path)

    actions: list[InstallAction] = []
    unchanged: list[Path] = []
    active_agents: set[str] = set()
    absent_agents: set[str] = set()
    shipped_owned: set[str] = set()
    opencode_config = site.path("opencode_config", env).resolve()
    generated_hermes_keys: set[str] = {
        setting.key
        for artifact in artifacts
        if artifact.kind == KIND_HERMES_SET
        for setting in (artifact.managed or [])
    }
    hermes_drop_planned = False

    for artifact in artifacts:
        if artifact.kind == KIND_DOC:
            continue

        target_preview = expand_path(artifact.dest, env).resolve() if artifact.dest else None

        if selected_agents is not None and artifact.agent not in selected_agents:
            actions.append(
                InstallAction(
                    kind=ACTION_SKIP,
                    agent=artifact.agent,
                    dest=target_preview,
                    relpath=artifact.relpath,
                    reason="agent %r not selected by --only" % artifact.agent,
                )
            )
            continue

        tool_dir = _agent_tool_dir(site, artifact.agent, env)
        if tool_dir is not None and not tool_dir.is_dir():
            absent_agents.add(artifact.agent)
            actions.append(
                InstallAction(
                    kind=ACTION_SKIP,
                    agent=artifact.agent,
                    dest=target_preview,
                    relpath=artifact.relpath,
                    reason="target tool folder not found: %s (agent appears not installed)" % tool_dir,
                )
            )
            continue

        active_agents.add(artifact.agent)

        if target_preview is None:
            actions.append(
                InstallAction(
                    kind=ACTION_SKIP,
                    agent=artifact.agent,
                    dest=None,
                    relpath=artifact.relpath,
                    reason="artifact has no destination path",
                )
            )
            continue

        dest = target_preview
        dest_key = str(dest)

        if artifact.kind == KIND_OWNED:
            shipped_owned.add(dest_key)
            normalized_content = normalize_newlines(artifact.content)
            new_hash = sha256_text(normalized_content)
            previous_hash = current_manifest.owned_files.get(dest_key)

            if dest.exists():
                if not dest.is_file():
                    raise InstallError("destination exists and is not a file: %s" % dest)
                disk_hash = sha256_file(dest)
                if disk_hash == new_hash and previous_hash == new_hash:
                    unchanged.append(dest)
                    continue
                user_modified = previous_hash is not None and disk_hash != previous_hash
                status = "replace-modified-by-user" if user_modified else "replace"
                actions.append(
                    InstallAction(
                        kind=ACTION_WRITE,
                        agent=artifact.agent,
                        dest=dest,
                        relpath=artifact.relpath,
                        status=status,
                        content=normalized_content,
                        user_modified=user_modified,
                    )
                )
            else:
                actions.append(
                    InstallAction(
                        kind=ACTION_WRITE,
                        agent=artifact.agent,
                        dest=dest,
                        relpath=artifact.relpath,
                        status="new",
                        content=normalized_content,
                    )
                )

        elif artifact.kind == KIND_JSON_MERGE:
            if not isinstance(artifact.managed, dict):
                raise InstallError("json-merge artifact %s must provide a dict in managed" % artifact.relpath)
            header_lines = jsonc.extract_header_lines(artifact.content)
            previous_managed = current_manifest.managed_json.get(dest_key)

            if dest.exists():
                if not dest.is_file():
                    raise InstallError("destination exists and is not a file: %s" % dest)
                try:
                    existing_text = dest.read_text(encoding="utf-8")
                    existing_obj = jsonc.loads(existing_text)
                except (OSError, UnicodeDecodeError, ValueError) as exc:
                    actions.append(
                        InstallAction(
                            kind=ACTION_SKIP,
                            agent=artifact.agent,
                            dest=dest,
                            relpath=artifact.relpath,
                            reason="existing JSON/JSONC file could not be parsed: %s" % exc,
                        )
                    )
                    continue
                if not isinstance(existing_obj, dict):
                    actions.append(
                        InstallAction(
                            kind=ACTION_SKIP,
                            agent=artifact.agent,
                            dest=dest,
                            relpath=artifact.relpath,
                            reason="existing JSON/JSONC file could not be parsed: root must be an object",
                        )
                    )
                    continue

                merged_obj, changes = merge_managed(existing_obj, artifact.managed, previous_managed)
                merged_text = jsonc.dumps(merged_obj, header_lines=header_lines)
                headers_match = jsonc.extract_header_lines(existing_text) == header_lines
                previous_matches = previous_managed is not None and json_equal(previous_managed, artifact.managed)

                if not changes and headers_match and previous_matches:
                    unchanged.append(dest)
                    continue

                reported_changes = list(changes)
                if not reported_changes:
                    if not headers_match:
                        reported_changes.append("updated header comment")
                    else:
                        reported_changes.append("updated managed manifest record")

                actions.append(
                    InstallAction(
                        kind=ACTION_MERGE,
                        agent=artifact.agent,
                        dest=dest,
                        relpath=artifact.relpath,
                        status="merge",
                        content=merged_text,
                        managed=copy.deepcopy(artifact.managed),
                        changes=reported_changes,
                    )
                )
            else:
                sibling = _other_extension_sibling(dest)
                if sibling is not None:
                    # Both names are valid for the agent; a second file would shadow or duplicate the user's.
                    advice = "rename it to %s" % dest.name
                    if dest == opencode_config:
                        advice += " or set paths.opencode_config in the site file to it"
                    actions.append(
                        InstallAction(
                            kind=ACTION_SKIP,
                            agent=artifact.agent,
                            dest=dest,
                            relpath=artifact.relpath,
                            reason="existing config uses the other file name: %s (%s, then run install again)"
                            % (sibling, advice),
                        )
                    )
                    continue
                merged_obj, changes = merge_managed({}, artifact.managed, None)
                merged_text = jsonc.dumps(merged_obj, header_lines=header_lines)
                actions.append(
                    InstallAction(
                        kind=ACTION_MERGE,
                        agent=artifact.agent,
                        dest=dest,
                        relpath=artifact.relpath,
                        status="new",
                        content=merged_text,
                        managed=copy.deepcopy(artifact.managed),
                        changes=changes,
                    )
                )

        elif artifact.kind == KIND_HERMES_SET:
            all_settings = list(artifact.managed or [])
            pending_settings = [
                setting
                for setting in all_settings
                if setting.key not in current_manifest.hermes_keys
                or not json_equal(current_manifest.hermes_keys[setting.key], setting.value)
            ]
            # Keys an earlier install set and no artifact generates any more are removed, once.
            dropped_keys = (
                []
                if hermes_drop_planned
                else sorted(key for key in current_manifest.hermes_keys if key not in generated_hermes_keys)
            )
            hermes_drop_planned = True
            if not pending_settings and not dropped_keys:
                unchanged.append(dest)
                continue
            actions.append(
                InstallAction(
                    kind=ACTION_HERMES_SET,
                    agent=artifact.agent,
                    dest=dest,
                    relpath=artifact.relpath,
                    status="set",
                    settings=pending_settings,
                    unset_keys=dropped_keys,
                    changes=["unset %s" % key for key in dropped_keys]
                    + ["set %s" % setting.key for setting in pending_settings],
                )
            )
        else:
            actions.append(
                InstallAction(
                    kind=ACTION_SKIP,
                    agent=artifact.agent,
                    dest=dest,
                    relpath=artifact.relpath,
                    reason="unsupported artifact kind: %s" % artifact.kind,
                )
            )

    stale_manifest_owned: list[str] = []
    for dest_key, previous_hash in sorted(current_manifest.owned_files.items()):
        if dest_key in shipped_owned:
            continue
        owner_agent = current_manifest.owned_agents.get(dest_key, "")
        if selected_agents is not None:
            if not owner_agent or owner_agent not in selected_agents:
                continue
        if owner_agent and owner_agent in absent_agents:
            continue
        dest_path = Path(dest_key)
        if dest_path.exists():
            user_modified = dest_path.is_file() and sha256_file(dest_path) != previous_hash
            actions.append(
                InstallAction(
                    kind=ACTION_DELETE,
                    agent=owner_agent,
                    dest=dest_path,
                    status="delete-modified-by-user" if user_modified else "delete",
                    user_modified=user_modified,
                )
            )
        else:
            stale_manifest_owned.append(dest_key)

    return InstallPlan(
        site=site,
        actions=actions,
        unchanged=unchanged,
        manifest=current_manifest,
        state_dir=state_dir,
        backups_dir=backups_dir,
        hermes_dir=hermes_dir,
        active_agents=active_agents,
        stale_manifest_owned=stale_manifest_owned,
        env=dict(env) if env is not None else None,
    )


def _resolve_runner(run: RunCommand | None) -> RunCommand:
    if run is not None:
        return run
    from llmmanager.proc import run as default_run

    return default_run


def _hermes_env(plan: InstallPlan) -> dict[str, str]:
    merged = dict(plan.env) if plan.env is not None else {}
    merged["HERMES_HOME"] = str(plan.hermes_dir)
    return merged


def apply_install(plan: InstallPlan, *, run: RunCommand | None = None) -> InstallResult:
    """Back up affected files, apply planned install actions, run tool checks, and save the manifest."""
    result = InstallResult(unchanged=list(plan.unchanged))
    runnable: list[InstallAction] = []
    hermes_available: bool | None = None
    runner: RunCommand | None = run
    hermes_env = _hermes_env(plan)

    for action in plan.actions:
        if action.kind == ACTION_SKIP:
            target = str(action.dest) if action.dest is not None else action.relpath
            result.skipped.append((target, action.reason))
            continue
        if action.kind == ACTION_HERMES_SET:
            if runner is None:
                runner = _resolve_runner(None)
            if hermes_available is None:
                hermes_available = hermesset.is_available(runner, env=hermes_env)
            if not hermes_available:
                rel = action.relpath or "hermes/config.yaml"
                target = str(action.dest) if action.dest is not None else rel
                if action.settings:
                    result.skipped.append(
                        (
                            target,
                            "hermes command not found; merge settings manually from out/%s" % rel,
                        )
                    )
                if action.unset_keys:
                    result.skipped.append(
                        (
                            target,
                            "hermes command not found; remove these no-longer-generated keys by hand: %s"
                            % ", ".join(action.unset_keys),
                        )
                    )
                continue
        runnable.append(action)

    if not runnable and not plan.stale_manifest_owned:
        result.manifest_path = plan.manifest.path if plan.manifest.path.exists() else None
        return result

    files_to_backup: list[Path] = []
    for action in runnable:
        if action.dest is not None:
            files_to_backup.append(action.dest)
    files_to_backup.append(plan.manifest.path)

    result.backup_dir = create_backup(files_to_backup, plan.backups_dir, label="install")

    updated_manifest = copy.deepcopy(plan.manifest)
    applied_agents: set[str] = set()
    touched_files: list[Path] = []

    try:
        for action in runnable:
            if action.kind == ACTION_WRITE:
                assert action.dest is not None
                action.dest.parent.mkdir(parents=True, exist_ok=True)
                payload = normalize_newlines(action.content)
                action.dest.write_bytes(payload.encode("utf-8"))
                touched_files.append(action.dest)
                dest_key = str(action.dest.resolve())
                updated_manifest.owned_files[dest_key] = sha256_text(payload)
                updated_manifest.owned_agents[dest_key] = action.agent
                if action.user_modified:
                    result.user_modified_replaced.append(action.dest)
                result.applied.append(action)
                applied_agents.add(action.agent)

            elif action.kind == ACTION_DELETE:
                assert action.dest is not None
                if action.dest.exists():
                    action.dest.unlink()
                    touched_files.append(action.dest)
                dest_key = str(action.dest.resolve())
                updated_manifest.owned_files.pop(dest_key, None)
                updated_manifest.owned_agents.pop(dest_key, None)
                result.applied.append(action)
                if action.agent:
                    applied_agents.add(action.agent)

            elif action.kind == ACTION_MERGE:
                assert action.dest is not None
                action.dest.parent.mkdir(parents=True, exist_ok=True)
                payload = normalize_newlines(action.content)
                action.dest.write_bytes(payload.encode("utf-8"))
                touched_files.append(action.dest)
                dest_key = str(action.dest.resolve())
                updated_manifest.managed_json[dest_key] = copy.deepcopy(action.managed)
                result.applied.append(action)
                applied_agents.add(action.agent)

            elif action.kind == ACTION_HERMES_SET:
                assert runner is not None
                rel = action.relpath or "hermes/config.yaml"
                config_target = str(action.dest) if action.dest is not None else rel
                # Unset first: a dropped key may be the parent or a child of a key that is set next.
                unset_outcomes = hermesset.unset_keys(action.unset_keys, runner, env=hermes_env)
                result.hermes_unset_results.extend(unset_outcomes)
                for outcome in unset_outcomes:
                    if outcome.ok or outcome.answered:
                        # Unset, or refused by hermes (reported once below): the key is no longer tracked.
                        # A call that could not run or timed out keeps the key, so the next install retries.
                        updated_manifest.hermes_keys.pop(outcome.key, None)
                    if not outcome.ok:
                        result.skipped.append(
                            (
                                outcome.key,
                                "hermes did not unset this no-longer-generated key (%s); remove it from %s by hand%s"
                                % (
                                    outcome.message,
                                    config_target,
                                    "" if outcome.answered else " or run install again",
                                ),
                            )
                        )
                settings_by_key = {setting.key: setting for setting in action.settings}
                outcomes = hermesset.apply_settings(action.settings, runner, env=hermes_env)
                if action.dest is not None:
                    touched_files.append(action.dest)
                result.hermes_results.extend(outcomes)
                for outcome in outcomes:
                    if outcome.ok:
                        setting = settings_by_key[outcome.key]
                        updated_manifest.hermes_keys[outcome.key] = copy.deepcopy(setting.value)
                    else:
                        result.skipped.append(
                            (
                                outcome.key,
                                "hermes refused key (%s); merge manually from out/%s" % (outcome.message, rel),
                            )
                        )
                result.applied.append(action)
                applied_agents.add(action.agent)

        for stale_key in plan.stale_manifest_owned:
            updated_manifest.owned_files.pop(stale_key, None)
            updated_manifest.owned_agents.pop(stale_key, None)

        updated_manifest.tool_version = __version__
        updated_manifest.site_fingerprint = plan.site.fingerprint
        updated_manifest.updated_at = utc_now_iso()
        updated_manifest.save()
        result.manifest_path = updated_manifest.path
    except OSError as exc:
        failed_target = action.dest if action.dest is not None else plan.manifest.path
        rollback_note = ""
        if touched_files and result.backup_dir is not None:
            try:
                restore_backup(result.backup_dir, only_paths=touched_files)
                rollback_note = "; rolled back earlier changes"
            except InstallError as rb_exc:
                try:
                    updated_manifest.tool_version = __version__
                    updated_manifest.site_fingerprint = plan.site.fingerprint
                    updated_manifest.updated_at = utc_now_iso()
                    updated_manifest.save()
                except InstallError:
                    pass
                rollback_note = "; rollback failed (%s)" % rb_exc
        raise InstallError(
            "install failed on %s: %s%s (backup: %s)" % (failed_target, exc, rollback_note, result.backup_dir)
        ) from exc

    if AGENT_HERMES in applied_agents:
        if runner is None:
            runner = _resolve_runner(None)
        if hermes_available is None:
            hermes_available = hermesset.is_available(runner, env=hermes_env)
        if hermes_available:
            check_res = hermesset.run_config_check(runner, env=hermes_env)
            if not check_res.error:
                result.checks["hermes config check"] = _format_check_output(check_res)

    if AGENT_OMO in applied_agents:
        if runner is None:
            runner = _resolve_runner(None)
        omo_res = runner(["omo", "doctor", "--models"], timeout=30, env=plan.env)
        if not omo_res.error:
            result.checks["omo doctor --models"] = _format_check_output(omo_res)

    return result
