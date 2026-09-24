"""Tests for the embedded time-series historian: batched writes, bounded
queue drops, retention purge, rollups, history queries, stats."""

from __future__ import annotations

import time

import pytest

from ingest.tsdb import TelemetryStore


@pytest.fixture()
def store(tmp_path):
    s = TelemetryStore(
        str(tmp_path / "ts.db"), flush_rows=10, flush_interval_s=3600, queue_bound=50
    )
    yield s
    s.close()


def reading(ts, seq=1):
    return ("gw-1", ts, seq, 42.5, 3.25, 250.0)


class TestAppendFlush:
    def test_flush_persists_rows(self, store):
        for i in range(10):
            store.append(*reading(1000.0 + i, seq=i))
        # autoflush fires at the flush_rows threshold (10)
        assert store.stats()["written_rows"] == 10
        history = store.history("gw-1", 0, 2000)
        assert len(history) == 10
        assert history[0]["seq"] == 0 and history[-1]["seq"] == 9

    def test_autoflush_at_threshold(self, store):
        for i in range(10):
            store.append(*reading(float(i)))
        assert store.stats()["written_rows"] >= 10
        assert store._buffer == [] or len(store._buffer) < 10

    def test_drops_oldest_under_burst(self, tmp_path):
        # autoflush disabled (huge threshold) so the bounded queue is the
        # only pressure valve, exactly like a stalled-disk burst
        store = TelemetryStore(
            str(tmp_path / "burst.db"), flush_rows=100_000, flush_interval_s=3600, queue_bound=5
        )
        try:
            dropped_any = False
            for i in range(20):
                ok = store.append(*reading(float(i), seq=i))
                dropped_any = dropped_any or not ok
            assert dropped_any
            assert store.dropped_rows == 15
            store.flush()
            # newest survived
            history = store.history("gw-1", 19, 19.1)
            assert history and history[-1]["seq"] == 19
            # oldest gone
            assert store.history("gw-1", 0, 1.0) == []
        finally:
            store.close()

    def test_history_scopes_to_window(self, store):
        for i in range(12):
            store.append(*reading(float(i)))
        store.flush()
        window = store.history("gw-1", 5, 9)
        assert [h["ts"] for h in window] == [5, 6, 7, 8, 9]

    def test_history_limit(self, store):
        for i in range(20):
            store.append(*reading(float(i)))
        store.flush()
        assert len(store.history("gw-1", 0, 100, limit=5)) == 5


class TestRollup:
    def test_rollup_aggregates_per_minute(self, store):
        # 3 rows in minute 16 (ts 960-961), 2 rows in minute 17
        for ts, temp in ((960.0, 10.0), (960.5, 20.0), (961.0, 30.0), (1020.0, 40.0), (1021.0, 60.0)):
            store.append("gw-1", ts, 1, temp, 1.0, 1.0)
        store.flush()
        created = store.rollup(up_to_minute=18)
        assert created == 2
        rows = store.history("gw-1", 900, 1100, rollup=True)
        by_minute = {r["minute"]: r for r in rows}
        assert by_minute[16]["n"] == 3
        assert by_minute[16]["t_min"] == 10.0
        assert by_minute[16]["t_max"] == 30.0
        assert by_minute[16]["t_avg"] == pytest.approx(20.0)
        assert by_minute[17]["n"] == 2

    def test_rollup_is_incremental(self, store):
        store.append("gw-1", 960.0, 1, 10.0, 1.0, 1.0)
        store.flush()
        store.rollup(up_to_minute=17)
        assert store.rollup(up_to_minute=18) == 0  # nothing new

    def test_rollup_excludes_partial_current_minute(self, store):
        store.append("gw-1", 1195.0, 1, 10.0, 1.0, 1.0)  # minute 19
        store.flush()
        store.rollup(up_to_minute=20)  # cutoff excludes minute 20, includes 19
        rows = store.history("gw-1", 0, 1300, rollup=True)
        assert any(r["minute"] == 19 for r in rows)


class TestRetention:
    def test_purge_deletes_only_expired_rows(self, store):
        for i in range(15):
            store.append("gw-1", float(i), seq=i, temp=1.0, vib=1.0, power=1.0)
        store.flush()
        now = 10.0
        deleted = store.retention_purge(hours=1, now=now)  # cutoff = now-3600
        assert deleted == 0  # nothing older than an hour in test time
        deleted = store.retention_purge(hours=0.0001, now=now)
        # cutoff ~ now-0.36s -> rows ts<9.64 -> ts 0..9 deleted
        assert deleted == 10
        remaining = store.history("gw-1", 0, 100)
        assert [h["ts"] for h in remaining] == [10, 11, 12, 13, 14]

    def test_purge_uses_batched_deletes(self, store, monkeypatch):
        import ingest.tsdb as tsdb

        monkeypatch.setattr(tsdb, "_DELETE_BATCH", 4)
        for i in range(10):
            store.append("gw-1", float(i), 1, 1.0, 1.0, 1.0)
        store.flush()
        assert store.retention_purge(hours=-1) == 10  # cutoff in the future


class TestStats:
    def test_stats_reports_footprint(self, store):
        for i in range(10):
            store.append(*reading(float(i)))
        store.flush()
        stats = store.stats()
        assert stats["rows"] == 10
        assert stats["written_rows"] == 10
        assert stats["dropped_rows"] == 0
        assert stats["db_bytes"] > 0
        assert stats["bytes_per_row"] > 0

    def test_stats_empty_db(self, store):
        stats = store.stats()
        assert stats["rows"] == 0
        assert stats["bytes_per_row"] == 0.0


class TestDurability:
    def test_survives_reopen(self, tmp_path):
        path = str(tmp_path / "ts.db")
        first = TelemetryStore(path, flush_rows=5)
        for i in range(5):
            first.append(*reading(float(i), seq=i))
        first.close()

        second = TelemetryStore(path)
        history = second.history("gw-1", 0, 10)
        assert [h["seq"] for h in history] == [0, 1, 2, 3, 4]
        second.close()
