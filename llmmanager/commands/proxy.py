"""`llmmanager proxy`: run the Korean input translation proxy, check it, or manage its cache (design 5.3)."""

from __future__ import annotations

import argparse
import dataclasses
import errno
import importlib
import logging
import socket
import sys
from pathlib import Path

from llmmanager import httpapi
from llmmanager.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, add_site_argument, site_from_args
from llmmanager.errors import LlmManagerError
from llmmanager.site import LOOPBACK_HOSTS, Site
from llmmanager.translate import check

REQUIRES = ("httpx", "starlette", "uvicorn")
CACHE_FILE_NAME = "translation-cache.sqlite3"
PROXY_LOG_DIR = "proxy"


def _load_create_app():
    return importlib.import_module("llmmanager.translate.app").create_app


def _state_dir(site: Site) -> Path:
    return site.path("state_dir").resolve()


def cache_path(site: Site) -> Path:
    return _state_dir(site) / CACHE_FILE_NAME


def log_folder(site: Site) -> Path:
    return _state_dir(site) / PROXY_LOG_DIR


def _with_listen(site: Site, host: str | None, port: int | None) -> tuple[Site, list[str]]:
    """The site with ``--host``/``--port`` applied, and the warnings about differing from the site file."""
    if host is None and port is None:
        return site, []
    section = dict(site.translation)
    warnings: list[str] = []
    if host is not None:
        if host not in LOOPBACK_HOSTS:
            raise LlmManagerError("--host %s: the proxy has no authentication and listens on loopback only" % host)
        if host != section["listen_host"]:
            warnings.append("--host %s 는 사이트 값(%s)과 다릅니다" % (host, section["listen_host"]))
        section["listen_host"] = host
    if port is not None:
        if not 1 <= port <= 65535:
            raise LlmManagerError("--port must be 1-65535")
        if port != section["listen_port"]:
            warnings.append("--port %d 는 사이트 값(%s)과 다릅니다" % (port, section["listen_port"]))
        section["listen_port"] = port
    if warnings:
        warnings = [
            "경고: %s. 생성된 에이전트 설정은 사이트 값을 가리키므로 어긋납니다. "
            "사이트 파일을 고친 뒤 render, install을 다시 하세요." % "; ".join(warnings)
        ]
    return dataclasses.replace(site, translation=section), warnings


_ADDRESS_MISSING = {errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, 10047, 10049}  # 10047/10049: Winsock codes


def _bind_ok(host: str, port: int) -> bool | None:
    """True if ``host:port`` can be bound, False if it is taken, None if this machine lacks that address."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        probe = socket.socket(family, socket.SOCK_STREAM)
    except OSError:
        return None
    with probe:
        if sys.platform != "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as exc:
            if exc.errno in _ADDRESS_MISSING or getattr(exc, "winerror", None) in _ADDRESS_MISSING:
                return None
            return False
    return True


def _port_is_free(host: str, port: int) -> bool:
    if host == "localhost":
        # Clients may resolve localhost to either address; a listener on ::1 would take their requests.
        return _bind_ok("127.0.0.1", port) is True and _bind_ok("::1", port) is not False
    return _bind_ok(host, port) is True


class AbortedPassthroughFilter(logging.Filter):
    """Drop uvicorn's traceback for a deliberately aborted passthrough; the proxy already warned in one line."""

    def filter(self, record: logging.LogRecord) -> bool:
        from llmmanager.translate.common import PassthroughAborted

        exc_info = record.exc_info
        return not (exc_info and isinstance(exc_info[1], PassthroughAborted))


def install_log_filter() -> None:
    logger = logging.getLogger("uvicorn.error")
    if not any(isinstance(existing, AbortedPassthroughFilter) for existing in logger.filters):
        logger.addFilter(AbortedPassthroughFilter())


def _disabled_message() -> str:
    return "번역 프록시가 꺼져 있습니다 (translation.enabled 가 false). 사이트 파일에서 켠 뒤 render, install을 하세요."


def _serve(site: Site) -> int:
    host = str(site.translation["listen_host"])
    port = int(site.translation["listen_port"])
    if not _port_is_free(host, port):
        reason = "포트 %d 가 이미 쓰이고 있습니다 (%s)." % (port, host)
        state, data = check.fetch_health(site, 3.0)
        if state == "ok":
            reason += " 그 포트에서 번역 프록시가 돌고 있습니다: %s." % check.describe_foreign(data)
        print("error: " + reason, file=sys.stderr)
        return EXIT_FAILED

    import uvicorn

    from llmmanager.translate.cache import TranslationCache
    from llmmanager.translate.log import ProxyLog

    create_app = _load_create_app()
    cache_file = cache_path(site)
    logs = log_folder(site)
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache = TranslationCache(cache_file)
    try:
        log = ProxyLog(logs, bool(site.translation["log_text"]), sys.stderr)
        app = create_app(site, cache=cache, log=log, user=check.current_user() or None)
        translator = site.model(str(site.translation["translator"]))
        print(
            "번역 프록시 시작: 듣는 주소 %s, upstream %s, 번역기 %s, 캐시 %s, 로그 폴더 %s, 사이트 지문 %s"
            % (
                site.proxy_base_url(),
                site.model("strong").base_url,
                translator.model_id,
                cache_file,
                logs,
                site.fingerprint,
            ),
            flush=True,
        )
        install_log_filter()
        uvicorn.run(
            app,
            host=host,
            port=port,
            log_level="warning",
            server_header=False,
            date_header=False,
            timeout_graceful_shutdown=5,
        )
    except KeyboardInterrupt:
        pass
    finally:
        cache.close()
    return EXIT_OK


def _check_all(site: Site) -> int:
    failed = False
    translation = site.translation
    print(
        "[ok] config: translation 켜짐, 주소 %s, 번역기 %s, 대화 별칭 %s / %s"
        % (site.proxy_base_url(), translation["translator"], translation["alias"], translation["internal_alias"])
    )
    strong = site.model("strong")
    try:
        entries = httpapi.list_models(strong, timeout=10)
        ids = [entry.get("id") for entry in entries]
        if strong.model_id in ids:
            print("[ok] upstream: %s 에 모델 %s 있음" % (strong.base_url, strong.model_id))
        else:
            failed = True
            print("[fail] upstream: 모델 %s 가 /models 에 없습니다 (있는 것: %s)" % (strong.model_id, ids))
    except httpapi.HttpError as exc:
        failed = True
        print("[fail] upstream: %s 에 연결할 수 없습니다: %s" % (strong.base_url, exc))
    for finding in check.translator_findings(site):
        print(finding.line())
        failed = failed or finding.status == check.FAIL
    _, proxy_lines = check.check_running_proxy(site)
    for line in proxy_lines:
        print(line)
    return EXIT_FAILED if failed else EXIT_OK


def _run(args: argparse.Namespace) -> int:
    site = site_from_args(args)
    if not site.translation_enabled():
        print("error: " + _disabled_message(), file=sys.stderr)
        return EXIT_USAGE
    site, warnings = _with_listen(site, args.host, args.port)
    for warning in warnings:
        print(warning, file=sys.stderr)
    if args.health:
        ok, message = check.health(site)
        print(message)
        return EXIT_OK if ok else EXIT_FAILED
    if args.check:
        return _check_all(site)
    return _serve(site)


def _run_cache(args: argparse.Namespace) -> int:
    from llmmanager.translate.cache import TranslationCache

    given = [
        name
        for name, value in (
            ("--host", args.host),
            ("--port", args.port),
            ("--check", args.check),
            ("--health", args.health),
        )
        if value not in (None, False)
    ]
    if given:
        raise LlmManagerError("%s does not apply to 'proxy cache'; give the options after 'cache'" % ", ".join(given))
    site = site_from_args(args)
    path = cache_path(site)
    if not path.exists():
        print("캐시 파일이 없습니다: %s" % path)
        return EXIT_OK if args.stats or args.clear else EXIT_FAILED
    with TranslationCache(path) as cache:
        if args.stats:
            stats = cache.stats()
            print("캐시 파일: %s" % path)
            print(
                "행 수: %d, 파일 크기: %d bytes, journal_mode: %s"
                % (stats["rows"], stats["bytes"], stats["journal_mode"])
            )
            return EXIT_OK
        if args.show is not None:
            found = cache.find(args.show)
            for key, source, target in found:
                print("%s\n  원문: %s\n  번역: %s" % (key, source, target))
            if not found:
                print("찾지 못했습니다: %s" % args.show)
            return EXIT_OK if found else EXIT_FAILED
        if args.forget is not None:
            found = cache.find(args.forget)
            # A key prefix that fits several rows must not delete them unseen; an exact source text may.
            if len(found) > 1 and not any(source == args.forget for _, source, _ in found):
                print("키 앞자리 %s 에 맞는 행이 %d개입니다. 더 긴 앞자리를 주세요:" % (args.forget, len(found)))
                for key, source, _ in found:
                    print("  %s  %s" % (key, source[:60].replace("\n", " ")))
                return EXIT_FAILED
            count = cache.forget(args.forget)
            print("삭제한 행: %d" % count)
            return EXIT_OK if count else EXIT_FAILED
        count = cache.clear()
        print("삭제한 행: %d" % count)
        return EXIT_OK


def register(subparsers) -> None:
    """Register ``proxy`` and ``proxy cache``."""
    parser = subparsers.add_parser("proxy", help="run the Korean input translation proxy")
    add_site_argument(parser)
    parser.add_argument("--host", default=None, help="listen host (loopback only); overrides the site file")
    parser.add_argument("--port", type=int, default=None, help="listen port; overrides the site file")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="validate the setup and call the translator once; no server")
    mode.add_argument("--health", action="store_true", help="check that the running proxy matches this site (exit 0/1)")
    parser.set_defaults(func=_run, requires=REQUIRES)

    sub = parser.add_subparsers(dest="proxy_command", metavar="<subcommand>")
    cache = sub.add_parser("cache", help="inspect or edit the translation cache")
    cache.add_argument("--site", default=argparse.SUPPRESS, help="path to the site file")
    action = cache.add_mutually_exclusive_group(required=True)
    action.add_argument("--stats", action="store_true", help="row count and file size")
    action.add_argument("--show", metavar="TEXT_OR_SHA", help="show cached translations of a source text or key prefix")
    action.add_argument("--forget", metavar="TEXT_OR_SHA", help="delete those entries")
    action.add_argument("--clear", action="store_true", help="delete every entry")
    cache.set_defaults(func=_run_cache, requires=())
