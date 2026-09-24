"""SQLite persistence for the fleet registry.

Device counters and presence survive ingest restarts: the registry is a
write-through cache over a single table. Scale-tested shape: one row per
device (100k devices = 100k small rows), upserted on every event — cheap on
edge hardware and trivially backup-able.
"""

from __future__ import annotations

import sqlite3
import threading

_SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    gw TEXT PRIMARY KEY,
    firmware TEXT,
    last_seen_ts REAL,
    last_status TEXT,
    last_status_ts REAL,
    telemetry_count INTEGER NOT NULL DEFAULT 0,
    reconciliation_count INTEGER NOT NULL DEFAULT 0,
    last_reconciliation TEXT,
    last_seq INTEGER,
    gap_count INTEGER NOT NULL DEFAULT 0,
    dup_count INTEGER NOT NULL DEFAULT 0
);
"""


class DeviceStore:
    def __init__(self, path: str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert(self, row: tuple) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO devices (gw, firmware, last_seen_ts, last_status,
                    last_status_ts, telemetry_count, reconciliation_count,
                    last_reconciliation, last_seq, gap_count, dup_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(gw) DO UPDATE SET
                    firmware=excluded.firmware,
                    last_seen_ts=excluded.last_seen_ts,
                    last_status=excluded.last_status,
                    last_status_ts=excluded.last_status_ts,
                    telemetry_count=excluded.telemetry_count,
                    reconciliation_count=excluded.reconciliation_count,
                    last_reconciliation=excluded.last_reconciliation,
                    last_seq=excluded.last_seq,
                    gap_count=excluded.gap_count,
                    dup_count=excluded.dup_count
                """,
                row,
            )
            self._conn.commit()

    def load_all(self) -> list[tuple]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT gw, firmware, last_seen_ts, last_status, last_status_ts, "
                "telemetry_count, reconciliation_count, last_reconciliation, "
                "last_seq, gap_count, dup_count FROM devices ORDER BY gw"
            )
            return cur.fetchall()
