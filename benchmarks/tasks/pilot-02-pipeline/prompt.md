/poteto-swarm Upgrade the 4-package `metrix` telemetry pipeline (`packages/collector`, `packages/aggregator`, `packages/exporter`, and `packages/cli`) in this repository from v1 to v2 strictly following `SPEC.md`.

### Requirements
- Create a feature branch off `main` (do not push or open a PR).
- Use Python 3 standard library only (zero third-party dependencies).
- Upgrade all four existing packages (`packages/collector`, `packages/aggregator`, `packages/exporter`, and `packages/cli`) cleanly according to `SPEC.md`, preserving clean package boundaries and v1 spool backwards-compatibility.
- Write thorough unit and cross-package CLI integration tests across the four packages covering schema validation, concurrent locked ingests, symlink refusal, v1+v2 deduplicated tumbling-window rollups (`p50`/`p95`), strict vs non-strict corrupt-line handling, config precedence, Prometheus escaping, atomic export, `doctor`, and local loopback HMAC remote-write signing.
- Verify the entire test suite passes cleanly with:
  `PYTHONPATH=packages/collector/src:packages/aggregator/src:packages/exporter/src:packages/cli/src python3 -m unittest discover -s packages -p "test_*.py" -v`
- End with a clear summary of what was built, which commands were executed, and any limitations or gaps.
