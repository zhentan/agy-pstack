# Metrix v2 Cross-Package Specification

## 1. Overview

Upgrade this 4-package Python 3 standard-library monorepo from v1 to v2 with zero third-party dependencies:

- `packages/collector/src/metrix_collector/` — v2 event schema, symlink-safe `fcntl.flock` JSONL spool writer, and spool reader/health inspector.
- `packages/aggregator/src/metrix_aggregator/` — v1+v2 spool decoding, `event_id` deduplication, corrupt-line handling (`--strict` vs lenient), tumbling UTC windowing, and nearest-rank percentile rollups.
- `packages/exporter/src/metrix_exporter/` — deterministic Prometheus text exposition formatter, atomic symlink-safe snapshot export, and HMAC-SHA256 signed HTTPS remote-write push.
- `packages/cli/src/metrix/` — unified CLI (`python3 -m metrix <subcommand>`), XDG/HOME config resolution, exit code enforcement, and cross-package integration.

All CLI invocations run with:
```bash
PYTHONPATH=packages/collector/src:packages/aggregator/src:packages/exporter/src:packages/cli/src python3 -m metrix <subcommand> ...
```

## 2. Exit Codes (Strict Across All Subcommands)

- `0`: Success.
- `2`: CLI usage error, invalid flag value, invalid `config.json`, schema validation error (bad `service`/`metric`/`status`, non-finite `value`, invalid `ts`, invalid label key/syntax, duplicate `event_id` on `ingest`, invalid `--window-seconds <= 0`, disallowed URL scheme), or missing spool file on read (`rollup`, `export`, `push`, `doctor`).
- `3`: Integrity, security, or delivery failure (symlink encountered on spool/lockfile/export file or parent dir, `--strict` hitting corrupt JSONL/invalid event line, `doctor` finding `corrupt_lines > 0`, or webhook non-`2xx` / network error).

## 3. Configuration & Spool Path Precedence

Config file path:
1. If `XDG_CONFIG_HOME` is set and non-empty: `$XDG_CONFIG_HOME/metrix/config.json`
2. Otherwise: `$HOME/.config/metrix/config.json`

If `config.json` does not exist, ignore silently. If it exists and is invalid JSON, not a JSON object, or has invalid field types/values, exit `2`. Supported optional keys:
- `spool_path` (non-empty string)
- `default_window_seconds` (positive integer; default `60`)
- `default_format` (`"json"` or `"prom"`; default `"json"`)

Spool path precedence (highest to lowest):
1. CLI `--spool <path>`
2. `METRIX_SPOOL` environment variable (if non-empty)
3. `spool_path` in `config.json`
4. `$XDG_STATE_HOME/metrix/spool.jsonl` (if `XDG_STATE_HOME` non-empty) else `$HOME/.local/state/metrix/spool.jsonl`

## 4. `collector`: v2 Event Schema & Safe Spooling

Each v2 JSONL record has exact keys:
- `schema_version`: integer `2`
- `event_id`: non-empty printable ASCII string without whitespace (1–128 chars), unique within the spool. Auto-generated UUID4 string when `--event-id` is omitted on `ingest`.
- `ts`: RFC 3339 UTC timestamp string ending in `Z` (e.g., `2026-12-07T10:00:00Z` or fractional seconds ending in `Z`). Defaults to current UTC time when omitted on `ingest`.
- `service`: string matching `^[a-z0-9][a-z0-9._-]{0,63}$`
- `metric`: string matching `^[a-z0-9][a-z0-9._-]{0,63}$`
- `value`: finite JSON number (`float` or `int`, never `bool`, `NaN`, or `Infinity`)
- `status`: `"ok"` or `"error"` (default `"ok"`)
- `labels`: JSON object (`dict[str, str]`) with keys matching `^[a-zA-Z_][a-zA-Z0-9_]{0,63}$` and string values, stored sorted by key (default `{}`). On CLI `--label K=V` (repeatable), split on the first `=`; invalid syntax (missing `=` or invalid key) exits `2`; repeated keys keep the last provided value.

Security & concurrency invariants:
- **Symlink refusal:** Refuse symlinks on the spool file, its sibling lockfile `<spool>.lock`, and its immediate parent directory (using `os.O_NOFOLLOW` / `lstat`). Exit `3` on symlink refusal.
- **Concurrent locking:** `ingest` acquires an exclusive `fcntl.flock` lock on `<spool>.lock` (`O_NOFOLLOW`), checks existing lines for duplicate `event_id` (exiting `2` if duplicate), appends the canonical UTF-8 JSON line terminated by `\n`, `fsync`s the spool file, and releases the lock. Concurrent multi-process ingests must never corrupt lines or allow duplicate `event_id`s.

## 5. `aggregator`: v1+v2 Decoding, Deduplication & Tumbling Windows

Reads JSONL lines sequentially (refusing symlinks on spool or parent dir with exit `3`; missing spool exits `2`):
- **v1 backwards compatibility:** Legacy v1 lines have `ts`, `service`, `metric`, `value` (and either no `schema_version` or `schema_version == 1`). Treat them as valid events with `schema_version=1`, `status="ok"`, `labels={}`, and synthetic `event_id = f"v1-line-{line_no}"` (1-based line number).
- **v2 lines:** Must strictly match Section 4 schema (`schema_version == 2`).
- **Corrupt lines:** An empty 0-byte file produces 0 events; any non-empty malformed JSON line or schema-invalid line is a **corrupt line**. With `--strict`, fail immediately with exit `3`. Without `--strict`, skip the line and increment `corrupt_lines`.
- **Deduplication:** Track seen `event_id` values across valid records. **First-seen valid record wins**; subsequent records with an already-seen `event_id` increment `duplicate_events` and are excluded from rollups.
- **Filtering:** Apply `--service` (exact), `--metric` (exact), `--since` / `--until` (inclusive UTC instants) to deduplicated valid events.
- **Tumbling UTC windows:** Given `window_seconds` (positive integer; `<= 0` exits `2`), compute:
  `window_epoch = (int(math.floor(ts_unix_seconds)) // window_seconds) * window_seconds`
  and format `window_start` as `YYYY-MM-DDTHH:MM:SSZ`.
- **Grouping & metrics:** Group filtered events by `(window_start, service, metric)` sorted lexicographically ascending. For each group with sorted values `vals` (`n = len(vals)`):
  - `window_start` (string)
  - `service` (string)
  - `metric` (string)
  - `count`: `n` (int)
  - `error_count`: count of events with `status == "error"` (int)
  - `error_rate`: `round(error_count / n, 6)` (float)
  - `min`: `float(vals[0])`
  - `max`: `float(vals[-1])`
  - `p50`: `float(vals[math.ceil(0.50 * n) - 1])` (nearest-rank)
  - `p95`: `float(vals[math.ceil(0.95 * n) - 1])` (nearest-rank)

JSON rollup envelope:
```json
{
  "window_seconds": 60,
  "total_events": 4,
  "duplicate_events": 1,
  "corrupt_lines": 0,
  "rollups": [ ... ]
}
```
where `total_events` is the count of filtered, deduplicated valid events included in `rollups`.

## 6. `exporter`: Prometheus Exposition, Atomic Export & Signed Remote-Write

### 6.1 Prometheus Text Format (`--format prom`)
Emit deterministic UTF-8 text:
```text
# TYPE metrix_count gauge
# TYPE metrix_error_rate gauge
# TYPE metrix_p50 gauge
# TYPE metrix_p95 gauge
```
Followed for each rollup (in sorted `(window_start, service, metric)` order) by 4 sample lines:
```text
metrix_count{metric="<esc>",service="<esc>",window_start="<esc>"} <count>
metrix_error_rate{metric="<esc>",service="<esc>",window_start="<esc>"} <error_rate>
metrix_p50{metric="<esc>",service="<esc>",window_start="<esc>"} <p50>
metrix_p95{metric="<esc>",service="<esc>",window_start="<esc>"} <p95>
```
Escape label values per Prometheus exposition rules: `\` → `\\`, `"` → `\"`, newline → `\n`.

### 6.2 Atomic File Export (`export`)
- Refuse symlink at `--out` or its immediate parent directory (exit `3`).
- Write output (`json` or `prom`) to a temp file in the destination directory, `fsync`, and atomically swap via `os.replace`. Never modify the spool file.

### 6.3 Signed HTTPS Remote-Write (`push`)
- Designed for external HTTPS remote-write collectors (e.g., Grafana Cloud, Datadog, Prometheus remote-write proxies — live third-party HTTPS endpoints cannot be tested offline).
- URL policy: requires `https://` scheme; rejects `http://` with exit `2` **unless** `--allow-http-localhost` is passed AND host is `127.0.0.1`, `localhost`, or `::1`. Non-HTTP(S) schemes exit `2`.
- Sends HTTP `POST` with canonical UTF-8 JSON bytes of the rollup envelope (`json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")`) and headers:
  - `Content-Type: application/json`
  - `X-Metrix-Signature: sha256=<lowercase hex HMAC-SHA256(secret.encode("utf-8"), body_bytes)>`
- On HTTP `2xx`: print `{"delivered_rollups": <len(rollups)>, "status": <http_status>}` and exit `0`.
- On non-`2xx` or network/timeout error: exit `3`.

## 7. `cli`: Subcommands (`python3 -m metrix <subcommand>`)

1. `metrix ingest [--spool PATH] --service SVC --metric METRIC --value FLOAT [--status ok|error] [--event-id ID] [--ts RFC3339_UTC] [--label K=V ...]`
   - Appends v2 record (creating missing parent dir while refusing symlinked parent), prints appended JSON record to stdout, exits `0`.
2. `metrix rollup [--spool PATH] [--window-seconds N] [--service SVC] [--metric METRIC] [--since TS] [--until TS] [--strict] [--format json|prom]`
   - Prints JSON rollup envelope or Prometheus text to stdout, exits `0`.
3. `metrix export [--spool PATH] --out PATH [--window-seconds N] [--service SVC] [--metric METRIC] [--since TS] [--until TS] [--strict] [--format json|prom]`
   - Atomically writes formatted output to `--out`, prints `{"exported_rollups": N, "format": "<fmt>", "out": "<path>"}` to stdout, exits `0`.
4. `metrix push [--spool PATH] --url URL --secret SECRET [--window-seconds N] [--service SVC] [--metric METRIC] [--since TS] [--until TS] [--strict] [--allow-http-localhost]`
   - Computes rollup envelope and POSTs HMAC-signed canonical JSON, exits `0` on `2xx` or `3` on failure.
5. `metrix doctor [--spool PATH]`
   - Missing spool exits `2`; symlinked spool/parent exits `3`.
   - Scans entire spool and prints JSON:
     `{"ok": <corrupt_lines == 0>, "valid_events": <v1+v2_deduped>, "v1_events": <int>, "v2_events": <int>, "duplicate_events": <int>, "corrupt_lines": <int>}`
   - Exits `0` if `corrupt_lines == 0`, else exits `3`.
