"""Fleet HTTP API (stdlib only): /health, /api/fleet, /api/fleet/{gw}."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ingest.handler import IngestHandler
from ingest.registry import DeviceRegistry


class FleetApi:
    def __init__(
        self,
        registry: DeviceRegistry,
        handler: IngestHandler,
        host: str = "0.0.0.0",
        port: int = 8080,
        clock: Callable[[], float] = time.time,
        ts_store=None,
    ) -> None:
        self._registry = registry
        self._handler = handler
        self._clock = clock
        self._ts_store = ts_store
        api = self

        class _Routes(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib naming
                if self.path == "/health":
                    body = {"status": "ok"}
                    self._write(200, body)
                elif self.path == "/metrics":
                    body = api._metrics_text()
                    payload = body.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; version=0.0.4")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif self.path == "/api/fleet":
                    body = api._fleet_snapshot()
                    self._write(200, body)
                elif self.path.startswith("/api/history/"):
                    from urllib.parse import parse_qs, urlparse

                    parsed = urlparse(self.path)
                    gateway_id = parsed.path[len("/api/history/"):]
                    query = parse_qs(parsed.query)
                    now = api._clock()
                    from_ts = float(query.get("from", [now - 3600])[0])
                    to_ts = float(query.get("to", [now])[0])
                    rollup = query.get("rollup", [""])[0] == "1m"
                    if api._ts_store is None:
                        self._write(503, {"error": "history store not configured"})
                    else:
                        self._write(200, {
                            "gw": gateway_id,
                            "from": from_ts,
                            "to": to_ts,
                            "rollup": rollup,
                            "points": api._ts_store.history(gateway_id, from_ts, to_ts, rollup=rollup),
                        })
                elif self.path.startswith("/api/fleet/"):
                    gateway_id = self.path[len("/api/fleet/"):]
                    body = api._device(gateway_id)
                    if body is None:
                        self._write(404, {"error": f"unknown gateway: {gateway_id}"})
                    else:
                        self._write(200, body)
                else:
                    self._write(404, {"error": "not found"})

            def _write(self, status: int, body: dict) -> None:
                payload = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format, *args):
                return

        self._server = ThreadingHTTPServer((host, port), _Routes)
        self._thread: threading.Thread | None = None

    def _fleet_snapshot(self) -> dict:
        now = self._clock()
        devices = self._registry.snapshot(now)
        by_state: dict[str, int] = {}
        for device in devices:
            by_state[device["state"]] = by_state.get(device["state"], 0) + 1
        return {
            "now": now,
            "total": len(devices),
            "by_state": by_state,
            "ingest": self._handler.stats,
            "devices": devices,
        }

    def _device(self, gateway_id: str) -> dict | None:
        return self._registry.device(gateway_id, self._clock())

    def _metrics_text(self) -> str:
        now = self._clock()
        snapshot = self._registry.snapshot(now)
        lines = []
        for state, count in sorted(self._by_state(snapshot).items()):
            lines.append(f'edgefleet_devices{{state="{state}"}} {count}')
        stats = self._handler.stats
        lines.append(f'edgefleet_ingest_messages_total{{kind="processed"}} {stats["processed"]}')
        lines.append(f'edgefleet_ingest_messages_total{{kind="dropped"}} {stats["dropped"]}')
        if self._ts_store is not None:
            ts = self._ts_store.stats()
            lines.append(f'edgefleet_tsdb_rows {ts["rows"]}')
            lines.append(f'edgefleet_tsdb_rollup_rows {ts["rollup_rows"]}')
            lines.append(f'edgefleet_tsdb_dropped_rows {ts["dropped_rows"]}')
            lines.append(f'edgefleet_tsdb_db_bytes {ts["db_bytes"]}')
            lines.append(f'edgefleet_tsdb_bytes_per_row {ts["bytes_per_row"]}')
        for device in snapshot:
            gw = device["gw"]
            lines.append(f'edgefleet_device_telemetry_total{{gw="{gw}"}} {device["telemetry_count"]}')
            lines.append(f'edgefleet_device_seq_gaps_total{{gw="{gw}"}} {device["gap_count"]}')
            lines.append(f'edgefleet_device_seq_dups_total{{gw="{gw}"}} {device["dup_count"]}')
            age = now - device["last_seen_ts"] if device["last_seen_ts"] else -1.0
            lines.append(f'edgefleet_device_last_seen_age_seconds{{gw="{gw}"}} {round(max(age, 0.0), 3)}')
        return "\n".join(lines) + "\n"

    @staticmethod
    def _by_state(snapshot: list[dict]) -> dict[str, int]:
        by_state: dict[str, int] = {}
        for device in snapshot:
            by_state[device["state"]] = by_state.get(device["state"], 0) + 1
        return by_state

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def start(self) -> None:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
