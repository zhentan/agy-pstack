# Metrix Telemetry Pipeline (v1 → v2 Upgrade)

Four-package Python 3 standard-library monorepo:
- `packages/collector/` — spool ingestion and schema validation
- `packages/aggregator/` — v1+v2 deduplication and tumbling-window percentile rollups
- `packages/exporter/` — Prometheus text exposition, atomic snapshots, and signed HTTPS remote-write
- `packages/cli/` — unified `python3 -m metrix` CLI and config resolution

See [SPEC.md](SPEC.md) for the complete v2 specification.

## Running All Tests

```bash
PYTHONPATH=packages/collector/src:packages/aggregator/src:packages/exporter/src:packages/cli/src \
  python3 -m unittest discover -s packages -p "test_*.py" -v
```
