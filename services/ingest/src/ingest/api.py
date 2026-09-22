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
    ) -> None:
        self._registry = registry
        self._handler = handler
        self._clock = clock
        api = self

        class _Routes(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib naming
                if self.path == "/health":
                    body = {"status": "ok"}
                    self._write(200, body)
                elif self.path == "/api/fleet":
                    body = api._fleet_snapshot()
                    self._write(200, body)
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
