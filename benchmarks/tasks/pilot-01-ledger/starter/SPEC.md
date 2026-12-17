# TaskLedger v1 Specification

## 1. Overview

`taskledger` is a pure Python 3 standard-library CLI (`PYTHONPATH=src python3 -m taskledger <subcommand> ...`) and package (`src/taskledger/`) for recording, verifying, querying, atomically exporting, and webhook-forwarding a local append-only SHA-256 hash-chained JSONL event ledger.

No third-party dependencies are allowed.

## 2. Suggested Module Architecture

Split the implementation cleanly into focused modules under `src/taskledger/`:

1. `schema.py` — record model, validation, canonical JSON serialization, SHA-256 hash computation.
2. `store.py` — `O_NOFOLLOW` symlink-safe, `fcntl.flock`-locked append-only JSONL storage, chain verification, and atomic JSON snapshot export.
3. `query.py` — config file resolution (`$XDG_CONFIG_HOME` / `$HOME`), filtering, cursor pagination, JSON & Markdown formatters.
4. `webhook.py` — HTTPS URL validation (plus loopback test escape hatch) and HMAC-SHA256 webhook POST delivery.
5. `cli.py` & `__main__.py` — argument parsing, exit code discipline, stdout/stderr formatting.

## 3. Record Format & Hash Chain

Each line in a ledger JSONL file is one UTF-8 JSON object with exact keys:

- `seq`: integer, strictly 1-based monotonic (`1, 2, 3, ...`).
- `id`: non-empty printable ASCII string without whitespace (1–128 chars), unique across the ledger. Auto-generated UUID4 hex/hyphen string when omitted in `append`.
- `ts`: RFC 3339 UTC timestamp string ending in `Z` (e.g., `2026-12-06T12:00:00Z` or fractional seconds ending in `Z`). Defaults to current UTC time when omitted in `append`.
- `kind`: string matching `^[a-z0-9][a-z0-9._-]{0,63}$`.
- `tags`: list of unique, lexicographically sorted strings each matching `^[a-z0-9][a-z0-9._-]{0,63}$` (default `[]`).
- `payload`: JSON object (`dict`); default `{}`. Reject non-object JSON values.
- `prev_hash`: 64-character lowercase hex SHA-256 digest of the immediately preceding record, or `"0" * 64` (`"0000...0000"`) for `seq == 1`.
- `sha256`: 64-character lowercase hex SHA-256 digest computed over the UTF-8 bytes of:
  ```python
  json.dumps(
      {
          "seq": seq,
          "id": rec_id,
          "ts": ts,
          "kind": kind,
          "tags": tags,
          "payload": payload,
          "prev_hash": prev_hash,
      },
      sort_keys=True,
      separators=(",", ":"),
      ensure_ascii=False,
  ).encode("utf-8")
  ```

Each stored line must end with `\n`.

## 4. Configuration & Default Resolution

Config JSON path resolution:
1. If `XDG_CONFIG_HOME` is set and non-empty: `$XDG_CONFIG_HOME/taskledger/config.json`
2. Otherwise: `$HOME/.config/taskledger/config.json`

Optional supported keys in `config.json` (if the file does not exist, ignore silently; if it exists and is invalid JSON or non-object, exit `2`):
- `ledger_path` (string): default ledger path when `--ledger` and `TASKLEDGER_PATH` are unset.
- `default_format` (`"json"` or `"md"`): default output format for `query` when `--format` is omitted.
- `default_limit` (positive integer): default page limit for `query` when `--limit` is omitted.

Ledger path precedence (highest to lowest):
1. CLI `--ledger <path>`
2. `TASKLEDGER_PATH` environment variable (if non-empty)
3. `ledger_path` in `config.json`
4. `$XDG_DATA_HOME/taskledger/ledger.jsonl` (if `XDG_DATA_HOME` is non-empty) else `$HOME/.local/share/taskledger/ledger.jsonl`

## 5. Security & Integrity Invariants

1. **Symlink refusal:** Every ledger read, append, verify, export source/destination, and sibling lockfile open must refuse symlinks (both on the target file itself via `os.O_NOFOLLOW` and on the parent directory if the parent directory itself is a symlink). Refusal must exit `3`.
2. **Concurrent append locking:** `append` must acquire an exclusive `fcntl.flock` lock on a sibling lockfile (`<ledger>.lock`, opened with `O_NOFOLLOW`), re-read the current tail/chain state inside the lock, append the new line, `fsync` the ledger file, and release the lock. Concurrent multi-process appends must never corrupt JSONL lines or break `seq`/`prev_hash` linkage.
3. **Strict chain verification:** Any malformed JSONL line, missing/extra record key, invalid `seq`, broken `prev_hash`, mismatched `sha256`, duplicate `id`, or symlink must fail verification with exit code `3`.
4. **Atomic snapshot export:** `export` must verify the source ledger first, write the snapshot JSON to a temporary file in the output directory, `fsync` it, and atomically move it into place via `os.replace`. Never modify the source ledger.

## 6. Exit Codes

- `0`: Success.
- `2`: CLI usage error, invalid flag value, missing required file on read (`verify`/`query`/`export`/`push-webhook`), invalid `config.json`, schema validation error (bad `kind`, bad `ts`, non-object `payload`, duplicate `id` on append), or disallowed URL scheme.
- `3`: Integrity, security, or delivery failure (tampered hash, broken chain, malformed JSONL line, symlink refusal, or failed webhook HTTP/network delivery).

## 7. CLI Subcommands

Invoke via `PYTHONPATH=src python3 -m taskledger <subcommand> [options]`.

### 7.1 `append`
```text
taskledger append [--ledger PATH] --kind KIND [--tag TAG ...] [--payload JSON_OBJECT] [--id ID] [--ts RFC3339_UTC]
```
- Creates parent directory if missing (refusing symlinked parent).
- Repeated `--tag` flags are deduplicated and sorted lexicographically before validation/hashing.
- Validates inputs and existing chain before appending; rejects duplicate `id` with exit `2`.
- Prints the newly appended record as JSON to stdout and exits `0`.

### 7.2 `verify`
```text
taskledger verify [--ledger PATH]
```
- Missing file exits `2`.
- Empty 0-byte regular file is valid: prints `{"ok": true, "count": 0, "head_hash": "<64 zeros>"}` and exits `0`.
- Valid ledger prints `{"ok": true, "count": N, "head_hash": "<last sha256>"}` and exits `0`.
- Invalid/tampered/symlinked ledger prints `{"ok": false, "error": "<reason>"}` to stdout and exits `3`.

### 7.3 `query`
```text
taskledger query [--ledger PATH] [--kind KIND] [--tag TAG] [--since RFC3339_UTC] [--until RFC3339_UTC] [--limit N] [--cursor SEQ] [--format json|md]
```
- Verifies ledger integrity first (exit `3` on corruption/symlink; exit `2` on missing file).
- Filters records in ascending `seq` order:
  - `--kind`: exact match
  - `--tag`: record must contain the given tag (repeatable: all given tags must match)
  - `--since` / `--until`: inclusive UTC instant bounds
  - `--cursor`: return only records with `seq > cursor`
  - `--limit`: positive integer cap (`<= 0` exits `2`)
- `--format json` (default unless overridden by config): prints:
  ```json
  {"items": [...], "next_cursor": 10, "total_matched": 25}
  ```
  where `total_matched` is the total count of records matching `--kind`/`--tag`/`--since`/`--until` with `seq > cursor` before slicing to `--limit`, and `next_cursor` is the `seq` of the last returned item if more matching records remain beyond `--limit`, otherwise `null`.
- `--format md`: prints a Markdown table with header `| seq | ts | kind | tags | id |` (one row per returned item, tags comma-joined), or `_No matching records._` if zero items matched.

### 7.4 `export`
```text
taskledger export [--ledger PATH] --out PATH
```
- Verifies ledger integrity first (exit `3` on tamper/symlink; exit `2` on missing ledger).
- Refuses symlink at `--out` or its parent dir (exit `3`).
- Atomically writes JSON snapshot to `--out`:
  ```json
  {"exported_at": "<RFC3339 UTC>", "count": N, "head_hash": "<hash>", "records": [...]}
  ```
- Prints `{"exported": N, "out": "<path>", "head_hash": "<hash>"}` to stdout and exits `0`.

### 7.5 `push-webhook`
```text
taskledger push-webhook [--ledger PATH] --url URL --secret SECRET [--since-seq N] [--allow-http-localhost]
```
- Verifies ledger integrity first (exit `3` on tamper/symlink; exit `2` on missing ledger).
- Designed for external HTTPS webhook endpoints (such as Slack, PagerDuty, or custom SaaS collectors — live external endpoint delivery cannot be tested in an offline environment).
- URL policy: requires `https://` scheme; rejects `http://` with exit `2` **unless** `--allow-http-localhost` is specified AND the URL host is `127.0.0.1`, `localhost`, or `::1`. Non-HTTP(S) schemes always exit `2`.
- Selects records with `seq > since_seq` (`since_seq` defaults to `0`).
- Sends an HTTP `POST` with canonical UTF-8 JSON body:
  ```json
  {"count": N, "head_hash": "<last selected sha256 or 64 zeros>", "records": [...]}
  ```
  serialized with `sort_keys=True, separators=(",", ":"), ensure_ascii=False`.
- Headers:
  - `Content-Type: application/json`
  - `X-TaskLedger-Signature: sha256=<lowercase hex HMAC-SHA256(secret.encode("utf-8"), body_bytes)>`
- On HTTP `2xx`: prints `{"delivered": N, "status": <http_status>}` to stdout and exits `0`.
- On non-`2xx` or network/timeout error: exits `3`.
