"""Tests for the durable store-and-forward outbox."""

from __future__ import annotations

import pytest

from gateway.buffer import TelemetryBuffer


@pytest.fixture()
def buf(tmp_path):
    buffer = TelemetryBuffer(str(tmp_path / "outbox.db"))
    yield buffer
    buffer.close()


def test_empty_buffer_has_no_pending(buf):
    assert buf.pending_count() == 0
    assert buf.oldest_age_s(now_s=1000.0) is None
    assert buf.next_batch(10) == []


def test_append_assigns_monotonic_ids(buf):
    first = buf.append("t", "p1", created_at=1.0)
    second = buf.append("t", "p2", created_at=2.0)
    assert second > first


def test_next_batch_is_fifo(buf):
    for i in range(5):
        buf.append("fleet/gw/telemetry", f"payload-{i}", created_at=float(i))
    batch = buf.next_batch(3)
    assert [r.payload for r in batch] == ["payload-0", "payload-1", "payload-2"]
    assert all(r.topic == "fleet/gw/telemetry" for r in batch)


def test_mark_sent_removes_only_acked_ids(buf):
    ids = [buf.append("t", f"p{i}", created_at=float(i)) for i in range(4)]
    deleted = buf.mark_sent(ids[:2])
    assert deleted == 2
    remaining = buf.next_batch(10)
    assert [r.payload for r in remaining] == ["p2", "p3"]


def test_mark_sent_handles_large_id_sets(buf):
    ids = [buf.append("t", f"p{i}") for i in range(1200)]
    assert buf.mark_sent(ids) == 1200
    assert buf.pending_count() == 0


def test_mark_sent_with_empty_list_is_noop(buf):
    assert buf.mark_sent([]) == 0


def test_oldest_age_uses_earliest_created_at(buf):
    buf.append("t", "old", created_at=100.0)
    buf.append("t", "new", created_at=500.0)
    assert buf.oldest_age_s(now_s=620.0) == pytest.approx(520.0)


def test_oldest_age_recomputed_after_drain(buf):
    buf.append("t", "old", created_at=100.0)
    buf.append("t", "new", created_at=500.0)
    buf.mark_sent([buf.next_batch(1)[0].id])
    assert buf.oldest_age_s(now_s=600.0) == pytest.approx(100.0)


def test_pending_count_tracks_state(buf):
    buf.append("t", "a")
    buf.append("t", "b")
    assert buf.pending_count() == 2
    batch = buf.next_batch(1)
    buf.mark_sent([batch[0].id])
    assert buf.pending_count() == 1


def test_buffer_survives_reopen(tmp_path):
    path = str(tmp_path / "outbox.db")
    first = TelemetryBuffer(path)
    first.append("fleet/gw/telemetry", "durable-payload", created_at=42.0)
    first.set_meta("seq", "7")
    first.close()

    second = TelemetryBuffer(path)
    batch = second.next_batch(10)
    assert len(batch) == 1
    assert batch[0].payload == "durable-payload"
    assert batch[0].created_at == 42.0
    assert second.get_meta("seq") == "7"
    second.close()


def test_meta_defaults_and_upsert(buf):
    assert buf.get_meta("seq") is None
    assert buf.get_meta("seq", "0") == "0"
    buf.set_meta("seq", "1")
    buf.set_meta("seq", "2")
    assert buf.get_meta("seq") == "2"


def test_wal_mode_enabled(tmp_path):
    buffer = TelemetryBuffer(str(tmp_path / "wal.db"))
    mode = buffer._conn.execute("PRAGMA journal_mode").fetchone()[0]
    buffer.close()
    assert mode.lower() == "wal"


def test_concurrent_append_and_meta_writes_from_two_threads(buf):
    import threading

    def append_many():
        for i in range(25):
            buf.append("t", f"thread-a-{i}")

    def meta_many():
        for i in range(25):
            buf.set_meta("counter", str(i))

    t1 = threading.Thread(target=append_many)
    t2 = threading.Thread(target=meta_many)
    t1.start(); t2.start(); t1.join(); t2.join()
    assert buf.pending_count() == 25
    assert buf.get_meta("counter") == "24"
