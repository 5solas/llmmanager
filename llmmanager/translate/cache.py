"""SQLite translation cache with WAL concurrency and in-process single-flight."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from llmmanager.translate import common
from llmmanager.translate.common import Direction, TranslateResult

logger = logging.getLogger(__name__)

_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_QUERY_BATCH_SIZE = 500
_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS translations (
    key TEXT PRIMARY KEY,
    direction TEXT NOT NULL,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    created REAL NOT NULL,
    used REAL NOT NULL
)
"""


def cache_key(direction: Direction, model_id: str, text: str) -> str:
    """Deterministic SHA-256 cache key scoped by prompt version, model, direction and source text."""
    payload = "%s\0%s\0%s\0%s" % (common.PROMPT_VERSION, model_id, direction, text)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_sha_prefix(value: str) -> bool:
    return len(value) >= 4 and all(character in _HEX_CHARS for character in value)


class TranslationCache:
    """Persistent SQLite cache (with memory fallback) and in-process single-flight deduplication."""

    def __init__(self, path: Path | None) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[str, asyncio.Future[TranslateResult]] = {}
        self._path: Path | None = None
        self.memory_fallback: bool = False
        self._closed: bool = False

        if path is None:
            self._connection = self._open_memory()
            return

        target_path = Path(path)
        try:
            self._connection = self._open_file(target_path)
            self._path = target_path
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Failed to open translation cache %s (%s); falling back to memory.", target_path, exc)
            self.memory_fallback = True
            self._connection = self._open_memory()

    def _open_memory(self) -> sqlite3.Connection:
        connection = sqlite3.connect(":memory:", check_same_thread=False)
        connection.execute(_CREATE_TABLE_SQL)
        connection.commit()
        return connection

    def _open_file(self, target_path: Path) -> sqlite3.Connection:
        if target_path.is_dir():
            raise OSError("Cache path is a directory: %s" % target_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(target_path), timeout=5.0, check_same_thread=False)
        try:
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(_CREATE_TABLE_SQL)
            connection.commit()
        except BaseException:
            connection.close()
            raise
        return connection

    def _get_many_sync(self, keys: list[str]) -> dict[str, str]:
        unique_keys = list(dict.fromkeys(keys))
        if not unique_keys:
            return {}
        now = time.time()
        found: dict[str, str] = {}
        with self._lock:
            for offset in range(0, len(unique_keys), _QUERY_BATCH_SIZE):
                batch = unique_keys[offset : offset + _QUERY_BATCH_SIZE]
                placeholders = ",".join("?" for _ in batch)
                rows = self._connection.execute(
                    "SELECT key, target FROM translations WHERE key IN (%s)" % placeholders,
                    batch,
                ).fetchall()
                for row_key, row_target in rows:
                    found[str(row_key)] = str(row_target)
            if found:
                hit_keys = list(found.keys())
                for offset in range(0, len(hit_keys), _QUERY_BATCH_SIZE):
                    batch = hit_keys[offset : offset + _QUERY_BATCH_SIZE]
                    placeholders = ",".join("?" for _ in batch)
                    self._connection.execute(
                        "UPDATE translations SET used = ? WHERE key IN (%s)" % placeholders,
                        [now, *batch],
                    )
                self._connection.commit()
        return found

    async def get_many(self, keys: list[str]) -> dict[str, str]:
        if not keys:
            return {}
        return await asyncio.to_thread(self._get_many_sync, keys)

    def _put_sync(self, key: str, direction: Direction, source: str, target: str) -> None:
        now = time.time()
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO translations (key, direction, source, target, created, used)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    direction = excluded.direction,
                    source = excluded.source,
                    target = excluded.target,
                    used = excluded.used
                """,
                (key, direction, source, target, now, now),
            )
            self._connection.commit()

    async def put(self, key: str, direction: Direction, source: str, target: str) -> None:
        await asyncio.to_thread(self._put_sync, key, direction, source, target)

    async def once(self, key: str, make: Callable[[], Awaitable[TranslateResult]]) -> TranslateResult:
        """Deduplicate concurrent translations of the same key within this process."""
        existing = self._inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)

        future: asyncio.Future[TranslateResult] = asyncio.get_running_loop().create_future()
        self._inflight[key] = future
        try:
            result = await make()
        except asyncio.CancelledError:
            if not future.done():
                future.cancel()
            raise
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
                # Mark exception retrieved so an unawaited future does not emit a warning on GC.
                future.exception()
            raise
        else:
            if not future.done():
                future.set_result(result)
            return result
        finally:
            if self._inflight.get(key) is future:
                del self._inflight[key]

    def stats(self) -> dict[str, int]:
        with self._lock:
            row = self._connection.execute("SELECT COUNT(*) FROM translations").fetchone()
            row_count = int(row[0]) if row is not None else 0
        byte_size = 0
        if self._path is not None and not self.memory_fallback:
            for candidate in (self._path, Path(str(self._path) + "-wal")):
                try:
                    byte_size += candidate.stat().st_size
                except OSError:
                    pass
        return {"rows": row_count, "bytes": byte_size}

    def _match_clause(self, text_or_sha: str) -> tuple[str, tuple[str, ...]]:
        if _is_sha_prefix(text_or_sha):
            return "source = ? OR key LIKE ?", (text_or_sha, text_or_sha.lower() + "%")
        return "source = ?", (text_or_sha,)

    def find(self, text_or_sha: str) -> list[tuple[str, str, str]]:
        if not text_or_sha:
            return []
        where_clause, params = self._match_clause(text_or_sha)
        with self._lock:
            rows = self._connection.execute(
                "SELECT key, source, target FROM translations WHERE %s ORDER BY used DESC, key ASC" % where_clause,
                params,
            ).fetchall()
        return [(str(row[0]), str(row[1]), str(row[2])) for row in rows]

    def forget(self, text_or_sha: str) -> int:
        if not text_or_sha:
            return 0
        where_clause, params = self._match_clause(text_or_sha)
        with self._lock:
            cursor = self._connection.execute("DELETE FROM translations WHERE %s" % where_clause, params)
            self._connection.commit()
            return int(cursor.rowcount)

    def clear(self) -> int:
        with self._lock:
            cursor = self._connection.execute("DELETE FROM translations")
            self._connection.commit()
            return int(cursor.rowcount)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._connection.close()
                self._closed = True

    def __enter__(self) -> TranslationCache:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()
