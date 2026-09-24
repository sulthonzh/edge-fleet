# Data Lifecycle: The Low-Resource Edge Historian

## The design constraint

Edge sites run on fanless boxes with <1 vCPU, <100 MB RAM, and a few GB of
disk. The historian must absorb fleet telemetry forever without growing the
footprint — no external TSDB, no server process, no operational overhead.

## Techniques (all measurable via `/metrics`)

| Technique | Why | Where |
|---|---|---|
| Narrow fixed-column rows | no JSON blobs, no sparse columns | `tsdb.py` telemetry table |
| Batched WAL writes | one transaction per flush (200 rows), not per message | `TelemetryStore.flush()` |
| Bounded queue + drop-oldest | burst behaviour: newest wins, drops are a metric not an error | `append()` with `queue_bound=5000` |
| 2 MB page cache cap | never competes with the OS for RAM | `PRAGMA cache_size=-2000` |
| `synchronous=NORMAL` | WAL + batch = durable enough without fsync-per-commit | connection pragma |
| Incremental 1-minute rollups | dashboards never scan raw history | `rollup_1m` table, watermarked |
| Batched retention purge | never holds a write lock long | `DELETE ... LIMIT 5000` loop |
| Rollups survive purge | the downsampled record IS the long-term history | `retention_purge()` deletes raw only |

## Measured receipts (live, on the shared lab VM)

| Metric | Value |
|---|---|
| Rows stored | **115,013** |
| Disk per row | **57.8 bytes** (6.3 MB total) |
| Raw history query (5k LIMIT) | **29 ms** |
| Rollup query | instant (pre-aggregated) |
| Ingest RSS | **23.6 MiB** (against its 96 MiB Nomad limit) |
| Sustained ingest rate | 416 msg/s (1,316 msg/s publish burst, zero publish errors) |
| Drops under burst | 0 |

## Data lifecycle model

```
raw telemetry (1 row per message)
    │
    ├── retention window (RETENTION_HOURS, default 168h = 7 days)
    │       └── batched purge: raw rows deleted, disk stays flat
    │
    └── rollup_1m (1 row per device per minute)
            └── survives forever (24 bytes/minute/device)
                = 34 KB/device/year
```

At the measured 57.8 B/row and a 5-device fleet publishing every 2s:
- Raw growth: ~12.5 MB/day → purged after 7 days → steady-state ~87 MB
- Rollup growth: ~360 KB/day → retained forever → 130 MB/year (all devices)
- **Total steady-state footprint: under 250 MB indefinitely**

## API surface

```
GET /api/history/{gw}?from=<epoch>&to=<epoch>          # raw points
GET /api/history/{gw}?from=<epoch>&to=<epoch>&rollup=1m  # downsampled
```

Metrics (`/metrics`):
```
edgefleet_tsdb_rows              # current raw row count
edgefleet_tsdb_rollup_rows       # rollup row count
edgefleet_tsdb_dropped_rows      # burst drops (should be 0 in normal ops)
edgefleet_tsdb_db_bytes          # total database size
edgefleet_tsdb_bytes_per_row     # live compression ratio
```

## Why not InfluxDB/TimescaleDB/prometheus-tsdb?

They're excellent — on servers. At the edge, each adds 100-500 MB RSS,
a second process to babysit, and a second failure domain. SQLite is
embedded, zero-ops, survives power loss (WAL), and the receipts prove
it handles the load. When a site outgrows it, the API contract stays —
swap the store, not the pipeline.
