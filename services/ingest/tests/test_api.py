"""Tests for the fleet HTTP API."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from ingest.api import FleetApi
from ingest.handler import IngestHandler
from ingest.registry import DeviceRegistry


@pytest.fixture()
def api():
    registry = DeviceRegistry(stale_after_s=30)
    handler = IngestHandler(registry, clock=lambda: 1000.0)
    server = FleetApi(registry, handler, host="127.0.0.1", port=0, clock=lambda: 1000.0)
    server.start()
    yield server, registry
    server.stop()


def get(server: FleetApi, path: str):
    with urllib.request.urlopen(f"http://127.0.0.1:{server.port}{path}", timeout=5) as response:
        return response.status, json.loads(response.read())


def test_health_endpoint(api):
    server, _ = api
    status, body = get(server, "/health")
    assert status == 200
    assert body == {"status": "ok"}


def test_fleet_endpoint_shape(api):
    server, registry = api
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=1000.0)
    status, body = get(server, "/api/fleet")
    assert status == 200
    assert body["total"] == 1
    assert body["by_state"] == {"online": 1}
    assert body["devices"][0]["gw"] == "gw-1"
    assert body["ingest"] == {"processed": 0, "dropped": 0}


def test_fleet_by_state_counts(api):
    server, registry = api
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=1000.0)
    registry.on_status("gw-2", "offline", ts=1000.0)
    _, body = get(server, "/api/fleet")
    assert body["by_state"] == {"online": 1, "offline": 1}


def test_device_endpoint(api):
    server, registry = api
    registry.on_telemetry("gw-7", "2.1.0", seq=1, ts=1000.0)
    status, body = get(server, "/api/fleet/gw-7")
    assert status == 200
    assert body["gw"] == "gw-7"
    assert body["fw"] == "2.1.0"


def test_unknown_device_is_404(api):
    server, _ = api
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        get(server, "/api/fleet/nobody")
    assert excinfo.value.code == 404


def test_unknown_path_is_404(api):
    server, _ = api
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        get(server, "/nope")
    assert excinfo.value.code == 404


def test_main_module_importable():
    import ingest.main

    assert callable(ingest.main.main)


def test_metrics_endpoint_exposes_fleet_counters(api):
    server, registry = api
    registry.on_telemetry("gw-1", "1.0.0", seq=3, ts=1000.0)
    registry.on_status("gw-2", "offline", ts=1000.0)
    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/metrics", timeout=5) as response:
        body = response.read().decode()
    assert response.status == 200
    assert 'edgefleet_devices{state="online"} 1' in body
    assert 'edgefleet_devices{state="offline"} 1' in body
    assert 'edgefleet_device_telemetry_total{gw="gw-1"} 1' in body
    assert "edgefleet_ingest_messages_total" in body


class TestRegistryPersistence:
    def test_roundtrip_through_store(self, tmp_path):
        import json as jsonlib

        from ingest.registry import DeviceRegistry
        from ingest.store import DeviceStore

        path = str(tmp_path / "registry.db")
        store = DeviceStore(path)
        first = DeviceRegistry(stale_after_s=30, on_change=store.upsert)
        first.on_telemetry("gw-1", "3.0.0", seq=7, ts=100.0)
        first.on_telemetry("gw-1", "3.0.0", seq=9, ts=101.0)
        first.on_status("gw-1", "offline", ts=102.0)
        store.close()

        reopened = DeviceStore(path)
        second = DeviceRegistry(stale_after_s=30)
        for row in reopened.load_all():
            second.load_row(row)
        device = second.device("gw-1", now_ts=103.0)
        assert device["fw"] == "3.0.0"
        assert device["telemetry_count"] == 2
        assert device["last_seq"] == 9
        assert device["gap_count"] == 1
        assert device["state"] == "offline"
        reopened.close()


class TestHistoryEndpoint:
    @pytest.fixture()
    def hist_api(self):
        from ingest.tsdb import TelemetryStore
        import tempfile, os

        registry = DeviceRegistry(stale_after_s=30)
        tmpdir = tempfile.mkdtemp()
        store = TelemetryStore(os.path.join(tmpdir, "ts.db"), flush_rows=5)
        handler = IngestHandler(registry, clock=lambda: 1000.0, ts_store=store)
        server = FleetApi(registry, handler, host="127.0.0.1", port=0, clock=lambda: 2000.0, ts_store=store)
        server.start()
        yield server, store
        server.stop()
        store.close()

    def test_history_returns_points(self, hist_api):
        server, store = hist_api
        store.append("gw-9", 1500.0, 1, 20.0, 2.0, 100.0)
        store.append("gw-9", 1510.0, 2, 21.0, 2.1, 101.0)
        store.flush()
        status, body = get(server, "/api/history/gw-9?from=1400&to=1600")
        assert status == 200
        assert body["gw"] == "gw-9"
        assert len(body["points"]) == 2
        assert body["points"][0]["temp"] == 20.0

    def test_rollup_mode(self, hist_api):
        server, store = hist_api
        for i in range(6):
            store.append("gw-9", 960.0 + i, 1, 10.0 + i, 1.0, 1.0)
        store.flush()
        store.rollup(up_to_minute=17)
        _, body = get(server, "/api/history/gw-9?from=900&to=1100&rollup=1m")
        assert any(p["minute"] == 16 for p in body["points"])
        point = [p for p in body["points"] if p["minute"] == 16][0]
        assert point["n"] == 6

    def test_tsdb_metrics_exposed(self, hist_api):
        server, store = hist_api
        store.append("gw-9", 1900.0, 1, 1.0, 1.0, 1.0)
        store.flush()
        import urllib.request

        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/metrics", timeout=5) as r:
            body = r.read().decode()
        assert "edgefleet_tsdb_rows 1" in body
        assert "edgefleet_tsdb_db_bytes" in body
