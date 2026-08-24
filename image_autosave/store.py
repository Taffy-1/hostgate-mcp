from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from threading import Lock
from typing import Iterable


@dataclass(frozen=True, slots=True)
class AutosaveEvent:
    event_id: int
    timestamp: str
    kind: str
    file_id: str | None
    path: str | None
    size_bytes: int | None
    width: int | None
    height: int | None
    sha256: str | None
    detail: str | None


class AutosaveStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS autosave_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    file_id TEXT,
                    path TEXT,
                    size_bytes INTEGER,
                    width INTEGER,
                    height INTEGER,
                    sha256 TEXT,
                    detail TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_autosave_events_time
                    ON autosave_events(event_id DESC);
                CREATE TABLE IF NOT EXISTS extension_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    last_seen TEXT,
                    extension_version TEXT,
                    page_url TEXT
                );
                """
            )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def record_event(
        self,
        kind: str,
        *,
        file_id: str | None = None,
        path: str | None = None,
        size_bytes: int | None = None,
        width: int | None = None,
        height: int | None = None,
        sha256: str | None = None,
        detail: str | None = None,
    ) -> int:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO autosave_events (
                    timestamp, kind, file_id, path, size_bytes,
                    width, height, sha256, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self._now(), kind, file_id, path, size_bytes,
                    width, height, sha256, detail,
                ),
            )
            return int(cursor.lastrowid)

    def heartbeat(
        self,
        *,
        extension_version: str | None,
        page_url: str | None,
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO extension_state (id, last_seen, extension_version, page_url)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    last_seen=excluded.last_seen,
                    extension_version=excluded.extension_version,
                    page_url=excluded.page_url
                """,
                (self._now(), extension_version, page_url),
            )

    def extension_state(self) -> dict[str, str | None]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT last_seen, extension_version, page_url FROM extension_state WHERE id=1"
            ).fetchone()
        if row is None:
            return {"last_seen": None, "extension_version": None, "page_url": None}
        return {
            "last_seen": row["last_seen"],
            "extension_version": row["extension_version"],
            "page_url": row["page_url"],
        }

    def recent_events(self, limit: int = 50) -> tuple[AutosaveEvent, ...]:
        limit = max(1, min(int(limit), 500))
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, timestamp, kind, file_id, path, size_bytes,
                       width, height, sha256, detail
                FROM autosave_events
                ORDER BY event_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return tuple(AutosaveEvent(**dict(row)) for row in rows)

    def counts(self) -> dict[str, int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT kind, COUNT(*) AS count FROM autosave_events GROUP BY kind"
            ).fetchall()
        counts = {str(row["kind"]): int(row["count"]) for row in rows}
        return {
            "saved": counts.get("saved", 0),
            "duplicate": counts.get("duplicate", 0),
            "rejected": counts.get("rejected", 0),
            "error": counts.get("error", 0),
        }

    def latest_saved(self) -> AutosaveEvent | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT event_id, timestamp, kind, file_id, path, size_bytes,
                       width, height, sha256, detail
                FROM autosave_events
                WHERE kind='saved'
                ORDER BY event_id DESC
                LIMIT 1
                """
            ).fetchone()
        return AutosaveEvent(**dict(row)) if row is not None else None
