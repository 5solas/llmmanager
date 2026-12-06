"""`llmmanager feedback`: build a redacted diagnostic bundle for sharing."""

from __future__ import annotations

import argparse
from pathlib import Path

from llmmanager import feedback, probe, proc, runstate, wiring
from llmmanager.cli import EXIT_OK, add_site_argument, site_from_args
from llmmanager.errors import LlmManagerError

_VERSION_TOOLS = ("opencode", "hermes", "omo")
_VERSION_TIMEOUT_S = 15
_PROBE_TIMEOUT_S = 30
_ERROR_TAIL = 5
_ERROR_LINE_CHARS = 300


def _collect_tool_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for tool in _VERSION_TOOLS:
        result = proc.run([tool, "--version"], timeout=_VERSION_TIMEOUT_S)
        output = (result.stdout or result.stderr).strip()
        if result.ok and output:
            versions[tool] = output.splitlines()[0].strip()
        else:
            versions[tool] = "not found"
    return versions


def _collect_probe_text(site) -> str:
    try:
        results = probe.probe_site(site, timeout=_PROBE_TIMEOUT_S)
        return probe.format_report(results)
    except Exception as exc:
        return "probe failed: %s" % (str(exc) or type(exc).__name__)


def _error_tail(records: list[dict]) -> list[str]:
    errors = [str(record["error"]) for record in records if record.get("error")]
    return ["", "error lines (last %d):" % min(len(errors), _ERROR_TAIL)] + [
        "  %s" % line[:_ERROR_LINE_CHARS] for line in errors[-_ERROR_TAIL:]
    ]


def _collect_proxy_summary(site, *, include_logs: bool) -> str:
    """The proxy log summary of the last 7 days; error lines only with ``include_logs``."""
    from llmmanager.commands.proxy import cache_path, log_folder
    from llmmanager.translate.cache import TranslationCache
    from llmmanager.translate.log import read_records, summarize

    try:
        records = read_records(log_folder(site))
        cache_file = cache_path(site)
        stats = None
        if cache_file.exists():
            with TranslationCache(cache_file) as cache:
                stats = cache.stats()
        if not records and stats is None:
            return "(no proxy records)" if site.translation_enabled() else ""
        text = summarize(records, stats)
        if include_logs and any(record.get("error") for record in records):
            text += "\n".join(_error_tail(records))
        return text
    except Exception as exc:
        return "proxy summary failed: %s" % (str(exc) or type(exc).__name__)


def _default_output_path(runs_dir: Path, run_id: str) -> Path:
    if run_id:
        label = run_id
    else:
        latest = runstate.latest_run(runs_dir)
        label = latest.run_id if latest is not None else "norun"
    return Path("feedback-%s.txt" % label)


def _run(args: argparse.Namespace) -> int:
    site = site_from_args(args)
    _, runs_dir = wiring.resolve_dirs(site, Path.cwd())
    # A run of a strategy command lives one folder down (adhoc); the bundle is built from where the run is.
    runs_root = wiring.find_run(runs_dir, args.run_id).path.parent if args.run_id is not None else runs_dir
    tool_versions = _collect_tool_versions()
    probe_text = "" if args.no_probe else _collect_probe_text(site)

    bundle = feedback.build_feedback(
        site,
        runs_root=runs_root,
        run_id=args.run_id,
        tool_versions=tool_versions,
        probe_text=probe_text,
        proxy_summary=_collect_proxy_summary(site, include_logs=bool(args.include_logs)),
        include_logs=bool(args.include_logs),
    )

    out_path = Path(args.out) if args.out else _default_output_path(runs_dir, args.run_id or "")
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(out_path), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(bundle)
    except OSError as exc:
        raise LlmManagerError("cannot write feedback file %s: %s" % (out_path, exc.strerror or exc)) from exc

    print(str(out_path))
    return EXIT_OK


def register(subparsers) -> None:
    """Register the ``feedback`` subcommand."""
    parser = subparsers.add_parser("feedback", help="collect redacted diagnostics into a text bundle")
    add_site_argument(parser)
    parser.add_argument("--run", dest="run_id", default=None, metavar="ID", help="run id to include")
    parser.add_argument("--out", default=None, metavar="FILE", help="output file path")
    parser.add_argument(
        "--include-logs",
        action="store_true",
        help="include tails of failed task logs (may contain task text or code)",
    )
    parser.add_argument(
        "--no-probe",
        action="store_true",
        help="skip probing configured model endpoints",
    )
    parser.set_defaults(func=_run)
