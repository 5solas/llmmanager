"""The feedback bundle: one text the user reads, trims and sends back to improve the tool.

Hosts, keys and the home path are masked. Task titles, reasons and code are
left out; of a run only statuses, timings and the kind of each failure are
included. The failure texts and the log tails of failed tasks can show task
content (a check command, a reviewer's finding), so they are added only on request.
"""

from __future__ import annotations

import json
import os
import platform
import re
from pathlib import Path
from urllib.parse import urlsplit

from llmmanager import __version__
from llmmanager.contracts import STATUS_ERROR, STATUS_FAILED, STATUS_PASSED, STATUS_SKIPPED
from llmmanager.errors import LlmManagerError
from llmmanager.site import ALIASES, home_dir

_NOTE = """\
이 파일은 llmmanager 개선에 쓰는 피드백 묶음입니다. 공유하기 전에 반드시 직접 읽어 보십시오.
들어 있는 것: 도구 버전, 사이트 파일 요약(모델 이름, 한도, 역할, 실행 명령, 번역 프록시 설정), 점검 출력, 번역 프록시 요약(요청 수, 번역·답변 판정 집계, 캐시 크기), 실행 결과(상태, 전략, 모델, 소요 시간, 실패 종류).
작업 내용과 코드는 기본적으로 포함하지 않습니다. 작업 제목은 뺐고, 작업 이름은 task-1, task-2 ... 로 바꿨습니다.
주소의 호스트 이름, 키, 홈 폴더 경로는 가렸습니다.
%s
내보내면 안 되는 내용이 남아 있으면 지우고, 가져갈 부분만 골라서 전달하십시오."""
_NOTE_WITHOUT_LOGS = (
    "실패는 종류만 적었습니다(예: check failed: command). 실패 사유의 문장과 실패한 작업의 로그는 넣지 않았습니다. "
    "필요하면 --include-logs 옵션을 붙여 다시 만드십시오."
)
_NOTE_WITH_LOGS = (
    "--include-logs 옵션에 따라 실패 사유의 첫 줄, 그리고 실패한 작업의 검사 로그(checks.txt)와 오류 출력(stderr.log)의 끝부분을 넣었습니다. "
    "여기에는 검사 명령, 검토 의견, 파일 이름, 코드, 작업 내용의 일부가 보일 수 있으니 특히 주의해서 읽으십시오."
)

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
# The authority (user, password, host, port) of a URL of any scheme: what follows "://".
# It ends where the next URL starts, so each URL of a list written without spaces
# ("http://a:1,postgres://u:p@b") is matched, and masked, on its own. A next URL is seen at
# "http(s)://" anywhere and at any scheme after a list separator; whatever else runs into
# the next "://" is masked with the authority.
_URL_RE = re.compile(r"(://)((?:(?!://|https?://|(?<=[,;|])[A-Za-z][A-Za-z0-9+.-]*://)[^/\s\"'<>])+)", re.IGNORECASE)
_ATTEMPT_DIR_RE = re.compile(r"attempt-(\d+)$")
_RUN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
_NUMBERED_RUN_ID_RE = re.compile(r"(\d{8}-\d{6})-(\d+)")  # a run id repeated within one second
_ADHOC = "adhoc"  # holds the runs of the strategy commands; not a run itself
_WORK_DIRS = ("wt", "work")  # compete keeps each candidate's checkout of the work in these
_NAME_CHAR = r"[A-Za-z0-9_.-]"  # the characters of a task id, and "_"

# What a failure text starts with, in the wording of every strategy -> the category that
# goes into a bundle made without the logs. The text itself is not safe to share: it holds
# the check command or the reviewer's finding.
_OTHER_FAILURE = "other"
_FAILURE_CATEGORIES = tuple(
    (re.compile(pattern, re.IGNORECASE), category)
    for pattern, category in (
        (r"(?:the )?agent timed out|timed out$", "agent timed out"),
        (r"(?:(?:the )?agent exited with code|(?:agent )?exit code) (-?\d+)\b", "agent exited with code %s"),
        (r"(?:the )?agent could not (?:run|start)\b|agent error:|engine error:", "agent could not run"),
        (
            r"check failed: (command|deliverable)\b|(command|deliverable) check failed:|\[FAIL\] (command|deliverable):",
            "check failed: %s",
        ),
        (r"checks? failed\b|check error:|\[(?:PASS|FAIL)\] ", "check failed"),
        (r"(?:panel )?review failed\b|reviewer findings:|critic:", "review failed"),
        (r"made no changes$", "made no changes"),
        (r"no ANSWER line$", "no ANSWER line"),
    )
)


def _model_hosts(site) -> list[str]:
    hosts = set()
    for spec in site.models.values():
        try:
            hosts.add(urlsplit(spec.base_url).hostname or "")
        except ValueError:
            continue
    hosts.discard("")
    return sorted(hosts, key=len, reverse=True)


def _home_forms() -> list[str]:
    """The spellings of the home folder that can appear in logs, longest first."""
    forms = set()
    for home in (home_dir(), Path.home()):
        if home.is_absolute() and home != Path(home.anchor):
            text = str(home)
            forms.update((text, home.as_posix(), text.replace("\\", "\\\\")))
    return sorted(forms, key=len, reverse=True)


def _mask_url(found) -> str:
    """The URL start with its host masked; punctuation after a URL without a path is kept."""
    authority = found.group(2)
    # "]" closes a bracketed IPv6 host; otherwise it is punctuation like the rest.
    host = authority.rstrip(".,;:!?)}" if "[" in authority else ".,;:!?)]}")
    return found.group(1) + "<host>" + authority[len(host) :]


def redact(text: str, site) -> str:
    """Mask API keys, authorization tokens, URL hosts, the model hosts and the home folder path."""
    keys = {spec.api_key() for spec in site.models.values()}
    for key in sorted(keys - {""}, key=len, reverse=True):
        text = text.replace(key, "<key>")
    text = _AUTH_RE.sub(r"\g<head><key>", text)
    text = _BEARER_RE.sub(r"\1 <key>", text)
    # Before the URLs: in "file://C:/Users/kim/x" the drive would be masked as a host, and the
    # rest would no longer read as the home folder.
    for home in _home_forms():
        # Not inside a longer folder name: with the home ".../kim", ".../kimberly" stays.
        pattern = re.escape(home) + r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9_])"
        text = re.sub(pattern, "~", text, flags=re.IGNORECASE)
    text = _URL_RE.sub(_mask_url, text)
    for host in _model_hosts(site):
        text = re.sub(r"(?<![\w<-])%s(?::\d+)?(?![\w-])" % re.escape(host), "<host>", text, flags=re.IGNORECASE)
    return text


def _site_lines(site) -> list[str]:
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
    translation = site.translation
    answer = translation["answer"]
    lines.append(
        "translation: enabled=%s listen_port=%s translator=%s alias=%s internal_alias=%s hermes_cron=%s rule_in_files=%s "
        "answer.enforce=%s answer.remedy=%s log_text=%s"
        % (
            translation["enabled"],
            translation["listen_port"],
            translation["translator"],
            translation["alias"],
            translation["internal_alias"],
            translation["hermes_cron"],
            translation["rule_in_files"],
            answer["enforce"],
            answer["remedy"],
            translation["log_text"],
        )
    )
    return lines


def _read_rows(path: Path) -> list[dict]:
    """The JSON objects of ``results.jsonl``; a missing file or a broken line gives no row."""
    try:
        data = path.read_bytes()
    except OSError:
        return []
    rows: list[dict] = []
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
    except OSError, ValueError:
        return "unknown"
    return str(state.get("status", "unknown")) if isinstance(state, dict) else "unknown"


def _hide_ids(text: str, names: dict[str, str], run_id: str) -> str:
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
        _NAME_CHAR,
        any_id,
        _NAME_CHAR,
        re.escape(run_id),
        any_id,
        _NAME_CHAR,
    )
    return re.sub(pattern, lambda found: names[found.group(0)], text)


def _mask(text: str, site, names: dict[str, str], run_id: str) -> str:
    """Redact, then hide task ids; in this order, so an id inside a key cannot keep the key from matching."""
    return _hide_ids(redact(text, site), names, run_id)


def _category(text: str) -> str:
    """The category of the failure that ``text`` starts with; "" when the wording is not a known one."""
    for pattern, category in _FAILURE_CATEGORIES:
        found = pattern.match(text)
        if found:
            detail = next((group for group in found.groups() if group), "")
            return category % detail.lower() if "%s" in category else category
    return ""


def _failure_category(failure: str) -> str:
    """The kind of failure an attempt recorded, in fixed words only: nothing else of the text is copied.

    An agent problem can be followed by what failed after it ("agent exited with
    code 1; check failed: command"). Text in no known wording gives "other".
    """
    lines = [line.strip() for line in failure.splitlines() if line.strip()]
    if not lines:
        return ""
    parts = lines[0].split("; ")
    first = _category(parts[0])
    if not first:
        return _OTHER_FAILURE
    later = [_category(part) for part in parts[1:]]
    if first.startswith("agent"):
        # single: "<agent problem>; check failed: ..." or "<agent problem>; review failed: ..."
        later = [category for category in later if category.startswith(("check", "review"))][:1]
    elif first == "check failed":
        # refine: "checks failed: <target>; critic: <reason>"
        later = [category for category in later if category.startswith("review")][:1]
    else:
        later = []  # the rest of the line is a command or a finding, whatever it reads like
    # compete records the whole check report: the kind is in the header of its first failed
    # check. The detail lines are not read; they look like agent trouble ("exit code 1").
    headers = [_category(line) for line in lines[1:] if line.startswith("[FAIL] ")]
    kind = next((category for category in headers if category.startswith("check failed: ")), "")
    if kind and first == "check failed":
        first = kind
    elif kind and first.startswith("agent") and not later:
        later = [kind]
    return "; ".join([first] + later)


def _safe_row(site, row: dict, names: dict[str, str], run_id: str, include_logs: bool) -> dict:
    """One result line without the task id, title, reason, branch or strategy extras.

    Of a failure only its category is kept; with ``include_logs`` its first line, masked.
    """
    attempts = []
    for attempt in row.get("attempts") or []:
        if not isinstance(attempt, dict):
            continue
        item = {key: attempt.get(key) for key in _ATTEMPT_KEYS}
        failure = str(attempt.get("failure") or "")
        if include_logs:
            first = _mask(failure, site, names, run_id).strip().splitlines()
            item["failure"] = first[0] if first else ""
        else:
            item["failure"] = _failure_category(failure)
        attempts.append(item)
    return {
        "task": names[str(row.get("task_id", ""))],
        "status": row.get("status"),
        "strategy": row.get("strategy"),
        "duration_s": row.get("duration_s"),
        "attempts": attempts,
    }


def _attempt_number(name: str) -> int | None:
    found = _ATTEMPT_DIR_RE.match(name)
    return int(found.group(1)) if found else None


def _log_files(task_dir: Path) -> list[Path]:
    """Every ``checks.txt`` and ``stderr.log`` below a task folder, in path order.

    Strategies lay the folder out differently (``attempt-<n>/``, ``cand-<L>/``,
    ``sample-<i>/``, nested reviewer folders), so it is walked. Of the
    ``attempt-<n>`` folders only the last is entered. A checkout of the work is
    never entered: the files in it are the user's, not logs.
    """
    found: list[Path] = []
    for root, dirs, files in os.walk(str(task_dir)):
        if ".git" in dirs or ".git" in files:
            del dirs[:]
            continue
        last = max((number for number in map(_attempt_number, dirs) if number is not None), default=None)
        dirs[:] = sorted(name for name in dirs if name not in _WORK_DIRS and _attempt_number(name) in (None, last))
        found += [Path(root) / name for name in _LOG_NAMES if name in files]
    return found


def _tail(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return "...(truncated)...\n" + text[len(text) - max(max_chars, 0) :]


def _failed_log_lines(site, run_dir: Path, task_id: str, names: dict[str, str], max_log_chars: int) -> list[str]:
    task_dir = run_dir / "tasks" / task_id
    lines: list[str] = []
    for path in _log_files(task_dir) if task_id else []:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Masked before cutting, so the cut can never leave half of a key or host visible.
        lines += [
            "",
            "--- %s %s (tail) ---" % (names[task_id], path.relative_to(task_dir).as_posix()),
            _tail(_mask(text, site, names, run_dir.name), max_log_chars) or "(empty)",
        ]
    return lines


def _run_order(run_id: str) -> tuple[str, int]:
    """Sort key of a run id, the same order as ``runstate.list_runs``.

    A run started in the same second as another gets ``-2``, ``-3`` ... after
    its id; the number is compared as a number, so ``-10`` comes after ``-9``.
    """
    numbered = _NUMBERED_RUN_ID_RE.fullmatch(run_id)
    return (numbered.group(1), int(numbered.group(2))) if numbered else (run_id, 1)


def _run_lines(site, runs_root: Path, run_id: str | None, max_log_chars: int, include_logs: bool) -> list[str]:
    if run_id is None:
        entries = runs_root.iterdir() if runs_root.is_dir() else []
        run_ids = sorted((entry.name for entry in entries if entry.is_dir() and entry.name != _ADHOC), key=_run_order)
        if not run_ids:
            return ["== run ==", "(no runs found)"]
        run_id = run_ids[-1]
    elif not _RUN_ID_RE.fullmatch(run_id) or run_id == _ADHOC:
        # A name only: "", "..", a path or a drive would read outside the runs folder.
        raise LlmManagerError(
            "not a run id: %r (run ids are the names of the run folders under %s)" % (run_id, runs_root)
        )
    run_dir = runs_root / run_id
    if not run_dir.is_dir():
        raise LlmManagerError("run not found: %s (run ids are the folder names under %s)" % (run_id, runs_root))

    rows = _read_rows(run_dir / "results.jsonl")
    names: dict[str, str] = {}
    latest: dict[str, dict] = {}  # a resumed run's later line replaces the earlier one
    for row in rows:
        task_id = str(row.get("task_id", ""))
        names.setdefault(task_id, "task-%d" % (len(names) + 1))
        latest[task_id] = row

    counts = [
        "%s=%d" % (status, sum(1 for row in latest.values() if row.get("status") == status)) for status in _STATUSES
    ]
    lines = [
        "== run %s ==" % run_id,
        "state: %s" % _state_status(run_dir / "state.json"),
        "counts: total=%d %s" % (len(latest), " ".join(counts)),
        "results:",
    ]
    lines += [json.dumps(_safe_row(site, row, names, run_id, include_logs), ensure_ascii=False) for row in rows]
    for task_id, row in latest.items():
        if include_logs and row.get("status") in (STATUS_FAILED, STATUS_ERROR):
            lines += _failed_log_lines(site, run_dir, task_id, names, max_log_chars)
    return lines


def build_feedback(
    site,
    *,
    runs_root: Path,
    run_id: str | None = None,
    tool_versions: dict[str, str] | None = None,
    probe_text: str = "",
    proxy_summary: str = "",
    check_outputs: dict[str, str] | None = None,
    max_log_chars: int = 2000,
    include_logs: bool = False,
) -> str:
    """The feedback bundle as one redacted text.

    ``include_logs`` adds what can show task content: the first line of each
    failure text (otherwise only its category) and the log tails of failed tasks.
    """
    lines = [
        _NOTE % (_NOTE_WITH_LOGS if include_logs else _NOTE_WITHOUT_LOGS),
        "",
        "== versions ==",
        "llmmanager: %s" % __version__,
        "python: %s" % platform.python_version(),
        "platform: %s" % platform.platform(),
    ]
    lines += ["%s: %s" % (name, str(value).strip()) for name, value in sorted((tool_versions or {}).items())]
    lines += ["", "== site =="] + _site_lines(site)
    lines += ["", "== probe ==", probe_text.strip() or "(not collected)"]
    lines += ["", "== translation proxy ==", proxy_summary.strip() or "(not collected)"]
    lines += ["", "== config checks =="]
    if not check_outputs:
        lines.append("(not collected)")
    for name, output in sorted((check_outputs or {}).items()):
        lines += ["--- %s ---" % name, str(output).strip()]
    lines += [""] + _run_lines(site, Path(runs_root), run_id, max_log_chars, include_logs)
    return redact("\n".join(lines) + "\n", site)
