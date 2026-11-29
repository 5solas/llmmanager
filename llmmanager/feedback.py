"""The feedback bundle: one text the user reads, trims and sends back to improve the tool.

Hosts, keys and the home path are masked. Task titles, reasons and code are
left out; of a run only statuses, timings and the log tails of failed tasks
are included.
"""

from __future__ import annotations

import json
import platform
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from llmmanager import __version__
from llmmanager.contracts import STATUS_ERROR, STATUS_FAILED, STATUS_PASSED, STATUS_SKIPPED
from llmmanager.errors import LlmManagerError
from llmmanager.site import ALIASES, home_dir

NOTE = """\
이 파일은 llmmanager 개선에 쓰는 피드백 묶음입니다. 공유하기 전에 반드시 직접 읽어 보십시오.
작업 내용과 코드는 기본적으로 포함하지 않습니다. 주소의 호스트 이름, 키, 홈 폴더 경로는 가렸습니다.
다만 실패한 작업의 검사 로그와 오류 출력의 끝부분은 들어 있어, 파일 이름이나 출력 일부가 보일 수 있습니다.
내보내면 안 되는 내용이 남아 있으면 지우고, 가져갈 부분만 골라서 전달하십시오."""

_STATUSES = (STATUS_PASSED, STATUS_FAILED, STATUS_SKIPPED, STATUS_ERROR)
_ATTEMPT_KEYS = ("number", "model_alias", "mode", "engine_ok", "checks_ok", "review_ok", "duration_s")
_LOG_NAMES = ("checks.txt", "stderr.log")

# The whole value of an Authorization header, whatever its scheme (Bearer, ApiKey, Digest ...).
# It ends at the quote that closes it: the value's own quote, else the quote around the whole
# header (-H 'Authorization: ...'), else at the end of the line. An unquoted value that is
# already "<key>" ends there, so a second pass keeps the rest of the line (the JSON of a
# result line around a masked failure text).
_AUTH_RE = re.compile(
    r"""
    (?P<head>
        (?P<lead>\\?["'])?                      # opens a header quoted as a whole
        (?<![\w-])[\w-]*?authorization          # also Proxy-Authorization
        (?P<named>\\?["'])?                     # closes a quoted name: "Authorization": ...
        [ \t]*[:=][ \t]*
        (?P<open>\\?["'])?                      # opens a quoted value
    )
    (?(open)(?:(?!(?<!\\)(?P=open))[^\r\n])*
    |(?(named)(?:<key>|[^\r\n]*)
    |(?(lead)(?:(?!(?<!\\)(?P=lead))[^\r\n])*
    |(?:<key>|[^\r\n]*))))
    """,
    re.IGNORECASE | re.VERBOSE,
)
_BEARER_RE = re.compile(r"\b(bearer)[ \t]+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_URL_RE = re.compile(r"(https?://)[^/\s\"'<>]+", re.IGNORECASE)
_ATTEMPT_DIR_RE = re.compile(r"attempt-(\d+)$")
_NAME_CHAR = r"[A-Za-z0-9_.-]"  # the characters of a task id, and "_"


def _model_hosts(site) -> List[str]:
    hosts = set()
    for spec in site.models.values():
        try:
            hosts.add(urlsplit(spec.base_url).hostname or "")
        except ValueError:
            continue
    hosts.discard("")
    return sorted(hosts, key=len, reverse=True)


def _home_forms() -> List[str]:
    """The spellings of the home folder that can appear in logs, longest first."""
    forms = set()
    for home in (home_dir(), Path.home()):
        if home.is_absolute() and home != Path(home.anchor):
            text = str(home)
            forms.update((text, home.as_posix(), text.replace("\\", "\\\\")))
    return sorted(forms, key=len, reverse=True)


def redact(text: str, site) -> str:
    """Mask API keys, authorization tokens, URL hosts, the model hosts and the home folder path."""
    keys = {spec.api_key() for spec in site.models.values()}
    for key in sorted(keys - {""}, key=len, reverse=True):
        text = text.replace(key, "<key>")
    text = _AUTH_RE.sub(r"\g<head><key>", text)
    text = _BEARER_RE.sub(r"\1 <key>", text)
    text = _URL_RE.sub(r"\1<host>", text)
    for host in _model_hosts(site):
        text = re.sub(r"(?<![\w<-])%s(?::\d+)?(?![\w-])" % re.escape(host), "<host>", text, flags=re.IGNORECASE)
    for home in _home_forms():
        text = re.sub(re.escape(home), "~", text, flags=re.IGNORECASE)
    return text


def _site_lines(site) -> List[str]:
    lines = ["site version: %s" % site.version]
    for alias in ALIASES:
        spec = site.model(alias)
        lines.append(
            "model %s: id=%s context=%d output=%d thinking=%s"
            % (alias, spec.model_id, spec.context, spec.output, spec.thinking)
        )
    engine = site.engines.get("opencode", {})
    lines += [
        "roles: %s" % json.dumps(site.roles, sort_keys=True),
        "limits: %s" % json.dumps(site.limits, sort_keys=True),
        "engine command: %s" % json.dumps(engine.get("command")),
        "engine prompt_mode: %s" % engine.get("prompt_mode"),
        "engine output: %s" % engine.get("output"),
    ]
    return lines


def _read_rows(path: Path) -> List[dict]:
    """The JSON objects of ``results.jsonl``; a missing file or a broken line gives no row."""
    try:
        data = path.read_bytes()
    except OSError:
        return []
    rows: List[dict] = []
    # Records end with "\n" only: str.splitlines() would also cut at U+2028, U+0085 and
    # other characters that are written unescaped inside a record.
    for line in data.split(b"\n"):
        try:
            row = json.loads(line.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _state_status(path: Path) -> str:
    try:
        state = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return "unknown"
    return str(state.get("status", "unknown")) if isinstance(state, dict) else "unknown"


def _hide_ids(text: str, names: Dict[str, str], run_id: str) -> str:
    """Replace task ids in free text with their ``task-N`` names.

    An id is replaced only where it stands as a whole name (a word, a path part,
    the task file ``<id>.md``) or inside a candidate branch ``<run_id>-<id>-<L>``.
    Inside a longer name it is left alone: the id ``test`` must not rewrite
    ``pytest tests/test_api.py``.
    """
    ids = sorted((task_id for task_id in names if task_id), key=len, reverse=True)
    if not ids:
        return text
    any_id = "(?:%s)" % "|".join(re.escape(task_id) for task_id in ids)
    pattern = r"(?<!%s)%s(?=\.md\b|\.*(?!%s))|(?<=%s-)%s(?=-[A-Z](?!%s))" % (
        _NAME_CHAR, any_id, _NAME_CHAR, re.escape(run_id), any_id, _NAME_CHAR
    )
    return re.sub(pattern, lambda found: names[found.group(0)], text)


def _mask(text: str, site, names: Dict[str, str], run_id: str) -> str:
    """Redact, then hide task ids; in this order, so an id inside a key cannot keep the key from matching."""
    return _hide_ids(redact(text, site), names, run_id)


def _safe_row(site, row: dict, names: Dict[str, str], run_id: str) -> dict:
    """One result line without the task id, title, reason, branch or strategy extras."""
    attempts = []
    for attempt in row.get("attempts") or []:
        if not isinstance(attempt, dict):
            continue
        item = {key: attempt.get(key) for key in _ATTEMPT_KEYS}
        failure = _mask(str(attempt.get("failure") or ""), site, names, run_id).strip().splitlines()
        item["failure"] = failure[0] if failure else ""
        attempts.append(item)
    return {
        "task": names[str(row.get("task_id", ""))],
        "status": row.get("status"),
        "strategy": row.get("strategy"),
        "duration_s": row.get("duration_s"),
        "attempts": attempts,
    }


def _last_attempt(task_dir: Path) -> Optional[Tuple[int, Path]]:
    """The highest numbered ``attempt-<n>`` folder of a task, or None."""
    best: Optional[Tuple[int, Path]] = None
    if not task_dir.is_dir():
        return None
    for entry in task_dir.iterdir():
        found = _ATTEMPT_DIR_RE.match(entry.name)
        if found and entry.is_dir() and (best is None or int(found.group(1)) > best[0]):
            best = (int(found.group(1)), entry)
    return best


def _tail(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return "...(truncated)...\n" + text[len(text) - max(max_chars, 0) :]


def _failed_log_lines(site, run_dir: Path, task_id: str, names: Dict[str, str], max_log_chars: int) -> List[str]:
    last = _last_attempt(run_dir / "tasks" / task_id) if task_id else None
    if last is None:
        return []
    number, folder = last
    lines: List[str] = []
    for name in _LOG_NAMES:
        try:
            text = (folder / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Masked before cutting, so the cut can never leave half of a key or host visible.
        lines += [
            "",
            "--- %s attempt-%d %s (tail) ---" % (names[task_id], number, name),
            _tail(_mask(text, site, names, run_dir.name), max_log_chars) or "(empty)",
        ]
    return lines


def _run_lines(site, runs_root: Path, run_id: Optional[str], max_log_chars: int) -> List[str]:
    if run_id is None:
        run_ids = sorted(entry.name for entry in runs_root.iterdir() if entry.is_dir()) if runs_root.is_dir() else []
        if not run_ids:
            return ["== run ==", "(no runs found)"]
        run_id = run_ids[-1]
    run_dir = runs_root / run_id
    if not run_dir.is_dir():
        raise LlmManagerError("run not found: %s (run ids are the folder names under %s)" % (run_id, runs_root))

    rows = _read_rows(run_dir / "results.jsonl")
    names: Dict[str, str] = {}
    latest: Dict[str, dict] = {}  # a resumed run's later line replaces the earlier one
    for row in rows:
        task_id = str(row.get("task_id", ""))
        names.setdefault(task_id, "task-%d" % (len(names) + 1))
        latest[task_id] = row

    counts = ["%s=%d" % (status, sum(1 for row in latest.values() if row.get("status") == status)) for status in _STATUSES]
    lines = [
        "== run %s ==" % run_id,
        "state: %s" % _state_status(run_dir / "state.json"),
        "counts: total=%d %s" % (len(latest), " ".join(counts)),
        "results:",
    ]
    lines += [json.dumps(_safe_row(site, row, names, run_id), ensure_ascii=False) for row in rows]
    for task_id, row in latest.items():
        if row.get("status") in (STATUS_FAILED, STATUS_ERROR):
            lines += _failed_log_lines(site, run_dir, task_id, names, max_log_chars)
    return lines


def build_feedback(
    site,
    *,
    runs_root: Path,
    run_id: Optional[str] = None,
    tool_versions: Optional[Dict[str, str]] = None,
    probe_text: str = "",
    check_outputs: Optional[Dict[str, str]] = None,
    max_log_chars: int = 2000,
) -> str:
    """The feedback bundle as one redacted text: versions, site summary, probe, checks and one run."""
    lines = [
        NOTE,
        "",
        "== versions ==",
        "llmmanager: %s" % __version__,
        "python: %s" % platform.python_version(),
        "platform: %s" % platform.platform(),
    ]
    lines += ["%s: %s" % (name, str(value).strip()) for name, value in sorted((tool_versions or {}).items())]
    lines += ["", "== site =="] + _site_lines(site)
    lines += ["", "== probe ==", probe_text.strip() or "(not collected)"]
    lines += ["", "== config checks =="]
    if not check_outputs:
        lines.append("(not collected)")
    for name, output in sorted((check_outputs or {}).items()):
        lines += ["--- %s ---" % name, str(output).strip()]
    lines += [""] + _run_lines(site, Path(runs_root), run_id, max_log_chars)
    return redact("\n".join(lines) + "\n", site)
