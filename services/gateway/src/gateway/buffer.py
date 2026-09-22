"""Durable store-and-forward outbox.

Telemetry produced while the gateway is offline lands in a SQLite database
(WAL mode for crash safety). When connectivity returns, messages drain
oldest-first in bounded batches. SQLite is deliberate: it is embedded,
survives restarts and power loss, and runs comfortably on low-resource
edge hardware where a broker or server would not.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_SQLITE_VAR_LIMIT = 500


@dataclass(frozen=True)
class OutboxRecord:
    id: int
    topic: str
    payload: str
    created_at: float


class TelemetryBuffer:
    """Thread-safe durable outbox.

    The MQTT client delivers update commands on its network thread while the
    device loop runs on the main thread; both may touch the buffer, so every
    operation takes the connection lock.
    """

    def __init__(self, path: str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def append(self, topic: str, payload: str, created_at: float | None = None) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO outbox (topic, payload, created_at) VALUES (?, ?, ?)",
                (topic, payload, created_at if created_at is not None else time.time()),
            )
            self._conn.commit()
            if cur.lastrowid is None:
                raise RuntimeError("insert did not return a row id")
            return cur.lastrowid

    def next_batch(self, limit: int) -> list[OutboxRecord]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, topic, payload, created_at FROM outbox ORDER BY id ASC LIMIT ?",
                (limit,),
            )
            return [OutboxRecord(*row) for row in cur.fetchall()]

    def mark_sent(self, ids: list[int]) -> int:
        with self._lock:
            deleted = 0
            for chunk_start in range(0, len(ids), _SQLITE_VAR_LIMIT):
                chunk = ids[chunk_start : chunk_start + _SQLITE_VAR_LIMIT]
                placeholders = ",".join("?" for _ in chunk)
                cur = self._conn.execute(
                    f"DELETE FROM outbox WHERE id IN ({placeholders})", chunk
                )
                deleted += cur.rowcount
            self._conn.commit()
            return deleted

    def pending_count(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) FROM outbox")
            return int(cur.fetchone()[0])

    def oldest_age_s(self, now_s: float | None = None) -> float | None:
        with self._lock:
            cur = self._conn.execute("SELECT MIN(created_at) FROM outbox")
            oldest = cur.fetchone()[0]
        if oldest is None:
            return None
        return (now_s if now_s is not None else time.time()) - float(oldest)

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self._conn.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            cur = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,))
            row = cur.fetchone()
            return row[0] if row else default
