"""Embedded time-series store for edge telemetry — the low-resource historian.

Design constraints (the point of this module): tens of thousands of messages
per minute on edge-class hardware (<1 vCPU, <100 MB RAM), on disk budgets of
a few GB, with a data lifecycle (retention + downsampled rollups + purge)
that keeps the footprint flat forever.

Techniques, all measurable via /metrics:
- append-only narrow rows (fixed columns, no JSON blobs)
- batched WAL writes (one transaction per flush, not per message)
- bounded in-memory queue with drop-oldest accounting — the edge truth is
  that under burst the newest data matters more than the oldest
- incremental 1-minute rollups (avg/min/max/count) so dashboards never scan
  raw history
- batched retention deletes that never hold a write lock long
- tiny page cache (2 MB) so ingest never competes with the OS for RAM
"""

from __future__ import annotations

import sqlite3
import threading
import time

_SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry (
    ts REAL NOT NULL,
    gw TEXT NOT NULL,
    seq INTEGER,
    temp REAL,
    vib REAL,
    power REAL
);
CREATE INDEX IF NOT EXISTS ix_tel_gw_ts ON telemetry (gw, ts);
CREATE TABLE IF NOT EXISTS rollup_1m (
    minute INTEGER NOT NULL,
    gw TEXT NOT NULL,
    n INTEGER NOT NULL,
    t_min REAL, t_max REAL, t_avg REAL,
    v_min REAL, v_max REAL, v_avg REAL,
    p_min REAL, p_max REAL, p_avg REAL,
    PRIMARY KEY (minute, gw)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ts_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_DELETE_BATCH = 5_000


class TelemetryStore:
    def __init__(
        self,
        path: str,
        flush_rows: int = 200,
        flush_interval_s: float = 2.0,
        queue_bound: int = 5_000,
    ) -> None:
        self._lock = threading.Lock()
        self._buffer: list[tuple] = []
        self._queue_bound = queue_bound
        self._flush_rows = flush_rows
        self._flush_interval_s = flush_interval_s
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA cache_size=-2000")  # 2 MB page cache cap
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        self._stop = threading.Event()
        self._flusher: threading.Thread | None = None
        self.written_rows = 0
        self.dropped_rows = 0
        self.flush_count = 0

    def close(self) -> None:
        self._stop.set()
        if self._flusher is not None:
            self._flusher.join(timeout=10)
        self.flush()
        with self._lock:
            self._conn.close()

    def start(self) -> None:
        self._flusher = threading.Thread(target=self._flush_loop, daemon=True)
        self._flusher.start()

    def _flush_loop(self) -> None:  # pragma: no cover - timing loop
        while not self._stop.wait(self._flush_interval_s):
            self.flush()

    def append(self, gw: str, ts: float, seq: int,
               temp: float | None, vib: float | None, power: float | None) -> bool:
        """Enqueue one reading. Returns False when the bounded queue dropped
        the OLDEST row to make room (burst behaviour: newest wins)."""
        dropped = False
        with self._lock:
            self._buffer.append((ts, gw, seq, temp, vib, power))
            if len(self._buffer) > self._queue_bound:
                self._buffer.pop(0)
                self.dropped_rows += 1
                dropped = True
        if len(self._buffer) >= self._flush_rows:
            self.flush()
        return not dropped

    def flush(self) -> int:
        with self._lock:
            batch = self._buffer
            self._buffer = []
        if not batch:
            return 0
        self._conn.executemany(
            "INSERT INTO telemetry (ts, gw, seq, temp, vib, power) VALUES (?, ?, ?, ?, ?, ?)",
            batch,
        )
        self._conn.commit()
        self.written_rows += len(batch)
        self.flush_count += 1
        return len(batch)

    def rollup(self, up_to_minute: int | None = None) -> int:
        """Incrementally fold raw rows into 1-minute rollups. Watermarked so
        repeated calls are cheap; rows newer than the current partial minute
        are left for the next pass."""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM ts_meta WHERE key='rollup_watermark'"
            ).fetchone()
        watermark = int(row[0]) if row else 0
        cutoff = up_to_minute if up_to_minute is not None else int(time.time() // 60)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO rollup_1m (minute, gw, n, t_min, t_max, t_avg,
                                       v_min, v_max, v_avg, p_min, p_max, p_avg)
                SELECT CAST(ts/60 AS INTEGER), gw, COUNT(*),
                       MIN(temp), MAX(temp), AVG(temp),
                       MIN(vib),  MAX(vib),  AVG(vib),
                       MIN(power), MAX(power), AVG(power)
                FROM telemetry
                WHERE CAST(ts/60 AS INTEGER) > ? AND CAST(ts/60 AS INTEGER) < ?
                GROUP BY 1, 2
                ON CONFLICT(minute, gw) DO UPDATE SET
                    n=n, t_min=t_min, t_max=t_max, t_avg=t_avg,
                    v_min=v_min, v_max=v_max, v_avg=v_avg,
                    p_min=p_min, p_max=p_max, p_avg=p_avg
                """,
                (watermark, cutoff),
            )
            self._conn.execute(
                "INSERT INTO ts_meta (key, value) VALUES ('rollup_watermark', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(cutoff - 1),),
            )
            self._conn.commit()
            cur = self._conn.execute(
                "SELECT COUNT(*) FROM rollup_1m WHERE minute > ?", (watermark,)
            )
            return int(cur.fetchone()[0])

    def retention_purge(self, hours: float, now: float | None = None) -> int:
        """Delete raw rows older than the retention window in bounded batches
        (never a long write lock). Rollups survive raw deletion — the
        downsampled history is the long-term record."""
        cutoff = (now if now is not None else time.time()) - hours * 3600
        deleted_total = 0
        while True:
            with self._lock:
                cur = self._conn.execute(
                    "DELETE FROM telemetry WHERE rowid IN "
                    "(SELECT rowid FROM telemetry WHERE ts < ? LIMIT ?)",
                    (cutoff, _DELETE_BATCH),
                )
                self._conn.commit()
            deleted = cur.rowcount
            deleted_total += deleted
            if deleted < _DELETE_BATCH:
                break
        return deleted_total

    def history(
        self, gw: str, from_ts: float, to_ts: float, rollup: bool = False, limit: int = 5_000
    ) -> list[dict]:
        table = "rollup_1m" if rollup else "telemetry"
        with self._lock:
            if rollup:
                cur = self._conn.execute(
                    "SELECT minute, n, t_min, t_max, t_avg FROM rollup_1m "
                    "WHERE gw = ? AND minute >= ? AND minute <= ? ORDER BY minute LIMIT ?",
                    (gw, int(from_ts // 60), int(to_ts // 60), limit),
                )
                return [
                    {"minute": m, "n": n, "t_min": a, "t_max": b, "t_avg": c}
                    for m, n, a, b, c in cur.fetchall()
                ]
            cur = self._conn.execute(
                "SELECT ts, seq, temp, vib, power FROM telemetry "
                "WHERE gw = ? AND ts >= ? AND ts <= ? ORDER BY ts LIMIT ?",
                (gw, from_ts, to_ts, limit),
            )
            return [
                {"ts": ts, "seq": seq, "temp": t, "vib": v, "power": p}
                for ts, seq, t, v, p in cur.fetchall()
            ]

    def stats(self) -> dict:
        with self._lock:
            page_count = int(
                self._conn.execute("PRAGMA page_count").fetchone()[0]
            )
            page_size = int(
                self._conn.execute("PRAGMA page_size").fetchone()[0]
            )
            rows = int(self._conn.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0])
            rollups = int(self._conn.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0])
        return {
            "rows": rows,
            "rollup_rows": rollups,
            "db_bytes": page_count * page_size,
            "bytes_per_row": round((page_count * page_size) / rows, 2) if rows else 0.0,
            "written_rows": self.written_rows,
            "dropped_rows": self.dropped_rows,
            "flush_count": self.flush_count,
        }
