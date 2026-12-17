#!/usr/bin/env python3
"""Read-only Antigravity sidecar routine auditor (stdlib only).

Audits user sidecars (~/.gemini/config/sidecars/<id>/sidecar.json), plugin
sidecars (~/.gemini/config/plugins/<plugin>/sidecars/<sidecar>/sidecar.json),
read-only enabled state from ~/.gemini/config/config.json, canonical runtime
logs/events under ~/.gemini/antigravity/sidecar_data/<sidecarId>/, and optional
Eggbot runs.jsonl telemetry under ${XDG_STATE_HOME:-~/.local/state}/eggbots/.

Security & privacy defaults:
- Strictly read-only: NEVER modifies config.json or any sidecar file.
- Enforces open-time symlink containment (O_NOFOLLOW + dir_fd traversal).
- Emits ONLY structured, non-sensitive metadata (finding codes, counts,
  file:line references) — never raw log lines, event error text, prompt text,
  or runs.jsonl notes.
"""

from __future__ import annotations

import argparse
import errno
import io
import json
import os
import posixpath
import re
import stat
import sys
import urllib.parse
import zoneinfo
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_STALE_DAYS = 14
MAX_LOG_LINES_PER_FILE = 5000
MAX_TAIL_BYTES = 2 * 1024 * 1024  # 2 MiB bounded tail read cap
MAX_EVENT_BYTES = 1 * 1024 * 1024  # 1 MiB cap for event JSON
MAX_CONFIG_BYTES = 2 * 1024 * 1024
MAX_ERROR_LOCATIONS = 5

VALID_RESTART_POLICIES = {"always", "on-failure", "never"}
VALID_GRANT_KINDS = {
    "command",
    "read_file",
    "write_file",
    "mcp",
    "read_url",
    "execute_url",
}
SCRIPT_EXTENSIONS = (".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl")

MONTH_NAMES = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}
DOW_NAMES = {
    "SUN": 0,
    "MON": 1,
    "TUE": 2,
    "WED": 3,
    "THU": 4,
    "FRI": 5,
    "SAT": 6,
}

OK_RESULTS = {"ok", "success", "passed", "noop", "empty", "clean"}
ERROR_RESULTS = {"error", "fail", "failed", "failure", "timeout", "crashed"}
ESCALATED_RESULTS = {"escalated", "escalate", "blocked", "needs_human", "human_review"}

CRON_TZ_PREFIX_RE = re.compile(r"^(CRON_TZ|TZ)=([^\s]+)\s+(.+)$")
RAW_TZ_OFFSET_RE = re.compile(r"^[+-]\d")
SHORT_TZ_ABBREV_RE = re.compile(r"^[A-Z]{2,5}$")

GRANT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\((.*)\)$")
WORKSPACE_ARG_REF_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_-]*)\}$")
EPHEMERAL_PATH_PREFIX_RE = re.compile(r"^/(?:tmp|var/tmp|dev/shm)(?:/|$)")
EMBEDDED_EPHEMERAL_RE = re.compile(r"(?:^|[\s'\"=(])(/(?:tmp|var/tmp|dev/shm)/[^\s'\",;)]+)")
EMBEDDED_ABS_SCRIPT_RE = re.compile(
    r"(?:^|[\s'\"=(])(/[^\s'\",;)]+\.(?:py|sh|bash|js|ts|rb|pl))\b"
)

BENIGN_LOG_ERROR_RE = re.compile(
    r"(?:\b0\s+errors?\b|\berrors?\s*[:=]\s*0\b|\berror_count\s*[:=]\s*0\b|"
    r"\bno\s+errors?\b|\"error\"\s*:\s*\"\")",
    re.IGNORECASE,
)
LOG_TRACEBACK_RE = re.compile(r"traceback \(most recent call last\):", re.IGNORECASE)
LOG_DENIED_RE = re.compile(
    r"(?:permission\s+denied|auto[-\s]?denied|access\s+denied|operation\s+not\s+permitted|"
    r"\bpermissionerror\b|\b403\s+forbidden\b|\bforbidden\b|\bunauthorized\b|\bnot\s+allowed\b)",
    re.IGNORECASE,
)
LOG_ERROR_RE = re.compile(
    r"(?:\b(?:error|exception|fatal|critical|panic)\b|"
    r"(?:exit(?:ed)?\s+with\s+)?(?:exit\s+)?code\s+[1-9]\d*\b)",
    re.IGNORECASE,
)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_rfc3339(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("`", "'")


def _safe_path_exists(path_str: str) -> bool:
    if "\x00" in path_str:
        return False
    try:
        return Path(path_str).expanduser().exists()
    except (ValueError, OSError):
        return False


def _safe_realpath(path_str: str) -> str | None:
    if "\x00" in path_str:
        return None
    try:
        return os.path.realpath(path_str)
    except (ValueError, OSError):
        return None


def _check_root_dir_nofollow(root_path: Path) -> str | None:
    """Validate a root directory itself is not a symlink using lstat + O_NOFOLLOW open.

    Returns None if valid existing directory, 'missing' if absent,
    'symlink_blocked' if symlink, or 'unreadable' otherwise.
    """
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_directory = getattr(os, "O_DIRECTORY", 0)
    try:
        lst = os.lstat(root_path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if stat.S_ISLNK(lst.st_mode):
        return "symlink_blocked"
    if not stat.S_ISDIR(lst.st_mode):
        return "unreadable"
    try:
        fd = os.open(root_path, os.O_RDONLY | o_directory | o_nofollow)
        os.close(fd)
        return None
    except FileNotFoundError:
        return "missing"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return "symlink_blocked"
        return "unreadable"


def _open_contained_binary(
    scope_root: Path,
    rel_parts: tuple[str, ...],
) -> tuple[io.BufferedReader | None, os.stat_result | None, str | None]:
    """Open a regular file under scope_root enforcing O_NOFOLLOW on root & every component, and O_NONBLOCK for FIFOs.

    Returns (binary_fh, fstat_result, None) on success, or (None, None, status)
    where status is 'missing', 'symlink_blocked', or 'unreadable'.
    """
    if not rel_parts or any(p in ("", ".", "..") or "/" in p or "\\" in p for p in rel_parts):
        return None, None, "symlink_blocked"

    root_err = _check_root_dir_nofollow(scope_root)
    if root_err is not None:
        return None, None, root_err

    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)

    cur_path = scope_root
    for part in rel_parts:
        cur_path = cur_path / part
        try:
            st = os.lstat(cur_path)
        except FileNotFoundError:
            return None, None, "missing"
        except OSError:
            return None, None, "unreadable"
        if stat.S_ISLNK(st.st_mode):
            return None, None, "symlink_blocked"

    root_real = os.path.realpath(scope_root)
    cand_real = os.path.realpath(scope_root.joinpath(*rel_parts))
    try:
        if os.path.commonpath([root_real, cand_real]) != root_real:
            return None, None, "symlink_blocked"
    except ValueError:
        return None, None, "symlink_blocked"

    cur_fd: int | None = None
    try:
        cur_fd = os.open(scope_root, os.O_RDONLY | o_directory | o_nofollow)
        for part in rel_parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | o_directory | o_nofollow, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        file_fd = os.open(rel_parts[-1], os.O_RDONLY | o_nofollow | o_nonblock, dir_fd=cur_fd)
        os.close(cur_fd)
        cur_fd = None

        fst = os.fstat(file_fd)
        if not stat.S_ISREG(fst.st_mode):
            os.close(file_fd)
            return None, None, "unreadable"
        return os.fdopen(file_fd, "rb"), fst, None
    except FileNotFoundError:
        return None, None, "missing"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, None, "symlink_blocked"
        return None, None, "unreadable"
    finally:
        if cur_fd is not None:
            try:
                os.close(cur_fd)
            except OSError:
                pass


def _open_explicit_file_nofollow(
    file_path: Path,
) -> tuple[io.BufferedReader | None, os.stat_result | None, str | None]:
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)
    try:
        lst = os.lstat(file_path)
    except FileNotFoundError:
        return None, None, "missing"
    except OSError:
        return None, None, "unreadable"
    if stat.S_ISLNK(lst.st_mode):
        return None, None, "symlink_blocked"

    parent_fd: int | None = None
    try:
        parent_fd = os.open(file_path.parent, os.O_RDONLY | o_directory)
        file_fd = os.open(file_path.name, os.O_RDONLY | o_nofollow | o_nonblock, dir_fd=parent_fd)
        os.close(parent_fd)
        parent_fd = None
        fst = os.fstat(file_fd)
        if not stat.S_ISREG(fst.st_mode):
            os.close(file_fd)
            return None, None, "unreadable"
        return os.fdopen(file_fd, "rb"), fst, None
    except FileNotFoundError:
        return None, None, "missing"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, None, "symlink_blocked"
        return None, None, "unreadable"
    finally:
        if parent_fd is not None:
            try:
                os.close(parent_fd)
            except OSError:
                pass


def _check_contained_dir(scope_root: Path, rel_parts: tuple[str, ...]) -> tuple[Path | None, str | None]:
    """Verify scope_root itself and every directory component below it is a real directory (not a symlink)."""
    if any(p in ("", ".", "..") or "/" in p or "\\" in p for p in rel_parts):
        return None, "symlink_blocked"
    root_err = _check_root_dir_nofollow(scope_root)
    if root_err is not None:
        return None, root_err
    cur = scope_root
    for part in rel_parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return None, "missing"
        except OSError:
            return None, "unreadable"
        if stat.S_ISLNK(st.st_mode):
            return None, "symlink_blocked"
        if not stat.S_ISDIR(st.st_mode):
            return None, "unreadable"
    root_real = os.path.realpath(scope_root)
    cur_real = os.path.realpath(cur)
    try:
        if os.path.commonpath([root_real, cur_real]) != root_real:
            return None, "symlink_blocked"
    except ValueError:
        return None, "symlink_blocked"
    return cur, None


def _read_tail_lines_bounded(
    fh: io.BufferedReader,
    file_size: int,
    max_lines: int = MAX_LOG_LINES_PER_FILE,
    max_bytes: int = MAX_TAIL_BYTES,
) -> tuple[list[tuple[int | None, str]], bool]:
    """Read at most the bounded tail slice (max_bytes) and decode once as strict UTF-8.

    When seeking into a file larger than max_bytes, discards bytes up to and including
    the first newline (0x0A never appears inside a multibyte UTF-8 sequence) before
    strictly decoding the complete tail buffer, so a valid multibyte character at any
    chunk boundary never causes a false UnicodeDecodeError.
    """
    truncated = False
    if file_size > max_bytes:
        fh.seek(file_size - max_bytes)
        truncated = True

    raw_tail = fh.read(max_bytes)
    if truncated:
        nl_idx = raw_tail.find(b"\n")
        if nl_idx == -1:
            return [], True
        raw_tail = raw_tail[nl_idx + 1 :]

    if not raw_tail:
        return [], truncated

    raw_lines = raw_tail.split(b"\n")
    if raw_lines and raw_lines[-1] == b"":
        raw_lines.pop()

    total_lines = len(raw_lines)
    if total_lines > max_lines:
        kept_raw = raw_lines[-max_lines:]
        start_line = total_lines - max_lines + 1
        line_truncated = True
    else:
        kept_raw = raw_lines
        start_line = 1
        line_truncated = False

    decoded_lines: list[str] = []
    for raw_ln in kept_raw:
        if raw_ln.endswith(b"\r"):
            raw_ln = raw_ln[:-1]
        decoded_lines.append(raw_ln.decode("utf-8", errors="strict"))

    if truncated:
        return [(None, ln) for ln in decoded_lines], True
    if line_truncated:
        return [(start_line + idx, ln) for idx, ln in enumerate(decoded_lines)], True
    return [(idx + 1, ln) for idx, ln in enumerate(decoded_lines)], False


def _parse_cron_atom(token: str, min_val: int, max_val: int, names: dict[str, int] | None = None) -> int | None:
    up = token.upper()
    if names and up in names:
        return names[up]
    if not (token.isascii() and token.isdigit()):
        return None
    val = int(token)
    if min_val <= val <= max_val:
        return val
    return None


def _parse_cron_field(
    field: str,
    min_val: int,
    max_val: int,
    names: dict[str, int] | None = None,
) -> set[int] | None:
    """Validate and expand a standard cron field (supports *, ranges, lists, steps, and optional names)."""
    if not field:
        return None
    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            return None
        step = 1
        base = part
        has_step = "/" in part
        if has_step:
            pieces = part.split("/")
            if len(pieces) != 2:
                return None
            base, step_s = pieces
            if not (step_s.isascii() and step_s.isdigit()) or int(step_s) <= 0:
                return None
            step = int(step_s)

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2:
                return None
            lo = _parse_cron_atom(bounds[0], min_val, max_val, names)
            hi = _parse_cron_atom(bounds[1], min_val, max_val, names)
            if lo is None or hi is None or lo > hi:
                return None
            start, end = lo, hi
        else:
            val = _parse_cron_atom(base, min_val, max_val, names)
            if val is None:
                return None
            if has_step:
                start, end = val, max_val
            else:
                start, end = val, val
        values.update(range(start, end + 1, step))
    return values if values else None


def _load_config_readonly(config_path: Path) -> tuple[dict[str, Any], str | None]:
    fh, fst, err = _open_explicit_file_nofollow(config_path)
    if err == "missing":
        return {}, None
    if err == "symlink_blocked":
        return {}, f"symlink_blocked: {config_path}"
    if err == "unreadable" or fh is None or fst is None:
        return {}, f"unreadable: {config_path}"
    try:
        with fh:
            raw_bytes = fh.read(MAX_CONFIG_BYTES + 1)
            if len(raw_bytes) > MAX_CONFIG_BYTES:
                return {}, f"config too large: {config_path}"
            text = raw_bytes.decode("utf-8")
            data = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {}, f"invalid config.json ({type(exc).__name__})"
    if not isinstance(data, dict):
        return {}, "invalid config.json (top-level value is not an object)"
    return data, None


def _resolve_config_state(
    config_data: dict[str, Any],
    routine_id: str,
    source: str,
    plugin_name: str | None,
) -> tuple[bool, str | None]:
    """Resolve (enabled, project_id) strictly by canonical sidecarId (<sidecar> or <plugin>/<sidecar>).

    A routine is enabled ONLY when its config.json sidecars entry explicitly sets `"enabled": true`
    (and its owning plugin is not disabled). An entry containing only `projectId` evaluates as disabled.
    """
    if source == "plugin" and plugin_name:
        plugins_cfg = config_data.get("plugins")
        if isinstance(plugins_cfg, dict):
            p_entry = plugins_cfg.get(plugin_name)
            if isinstance(p_entry, dict) and p_entry.get("disabled") is True:
                return False, None

    sidecars_cfg = config_data.get("sidecars")
    if not isinstance(sidecars_cfg, dict):
        return False, None

    if routine_id not in sidecars_cfg:
        return False, None
    entry = sidecars_cfg[routine_id]
    if not isinstance(entry, dict):
        return False, None

    enabled = entry.get("enabled") is True
    raw_pid = entry.get("projectId")
    project_id = raw_pid.strip() if isinstance(raw_pid, str) and raw_pid.strip() else None
    return enabled, project_id


def _inspect_runtime_data(
    sidecar_data_dir: Path,
    canonical_parts: tuple[str, ...],
    stale_days: int,
    add_finding: Any,
    skip_root: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Inspect canonical sidecar_data/<sidecarId>/{logs,events} with strict symlink containment & bounded reads."""
    now = _now_utc()
    cutoff = now - timedelta(days=stale_days)

    stats: dict[str, Any] = {
        "data_dir": None,
        "log_files": 0,
        "recent_log_files": 0,
        "unreadable_logs": 0,
        "event_files": 0,
        "recent_event_files": 0,
        "unreadable_events": 0,
        "corrupt_events": 0,
        "error_lines": 0,
        "denied_lines": 0,
        "event_errors": 0,
        "last_activity": None,
        "error_locations": [],
    }
    has_traceback = False

    if skip_root:
        return stats, has_traceback

    root_err = _check_root_dir_nofollow(sidecar_data_dir)
    if root_err == "symlink_blocked":
        add_finding(
            "CRITICAL",
            "symlink_blocked",
            "Refused to traverse symlinked `sidecar_data` root directory.",
            str(sidecar_data_dir),
        )
        return stats, has_traceback
    if root_err is not None:
        return stats, has_traceback

    data_dir, dir_err = _check_contained_dir(sidecar_data_dir, canonical_parts)
    if dir_err == "symlink_blocked":
        add_finding(
            "CRITICAL",
            "symlink_blocked",
            "Refused to traverse symlinked runtime `sidecar_data` directory.",
            str(sidecar_data_dir.joinpath(*canonical_parts)),
        )
        return stats, has_traceback
    if dir_err is not None or data_dir is None:
        return stats, has_traceback

    stats["data_dir"] = str(data_dir)
    newest_mtime: datetime | None = None

    def _note_mtime(mtime_sec: float) -> datetime:
        nonlocal newest_mtime
        dt = datetime.fromtimestamp(mtime_sec, tz=timezone.utc)
        if newest_mtime is None or dt > newest_mtime:
            newest_mtime = dt
        return dt

    def _record_location(filename: str, line_no: int | None, error_class: str) -> None:
        if len(stats["error_locations"]) < MAX_ERROR_LOCATIONS:
            stats["error_locations"].append(
                {
                    "file": filename,
                    "line": line_no,
                    "error_class": error_class,
                }
            )

    # 1. logs/
    logs_parts = canonical_parts + ("logs",)
    logs_dir, logs_err = _check_contained_dir(sidecar_data_dir, logs_parts)
    if logs_err == "symlink_blocked":
        add_finding(
            "CRITICAL",
            "symlink_blocked",
            "Refused to traverse symlinked `logs` directory under `sidecar_data`.",
            str(sidecar_data_dir.joinpath(*logs_parts)),
        )
    elif logs_err is None and logs_dir is not None:
        try:
            entries = sorted(os.listdir(logs_dir))
        except OSError:
            entries = []
        for fname in entries:
            file_parts = logs_parts + (fname,)
            try:
                lst = os.lstat(logs_dir / fname)
            except OSError:
                stats["unreadable_logs"] += 1
                continue
            if stat.S_ISLNK(lst.st_mode):
                add_finding(
                    "CRITICAL",
                    "symlink_blocked",
                    f"Refused to read symlinked runtime log file `{fname}`.",
                    fname,
                )
                continue
            if stat.S_ISDIR(lst.st_mode):
                continue

            fh, fst, ferr = _open_contained_binary(sidecar_data_dir, file_parts)
            if ferr == "symlink_blocked":
                add_finding(
                    "CRITICAL",
                    "symlink_blocked",
                    f"Refused to read symlinked runtime log file `{fname}`.",
                    fname,
                )
                continue
            if ferr is not None or fh is None or fst is None:
                stats["unreadable_logs"] += 1
                add_finding(
                    "WARNING",
                    "unreadable_runtime_log",
                    f"Could not read runtime log file `{fname}`.",
                    fname,
                )
                continue

            try:
                with fh:
                    tail_lines, _truncated = _read_tail_lines_bounded(fh, fst.st_size)
            except UnicodeDecodeError:
                stats["unreadable_logs"] += 1
                add_finding(
                    "WARNING",
                    "corrupt_log",
                    f"Runtime log file `{fname}` contains invalid UTF-8/binary bytes and was not counted as activity.",
                    fname,
                )
                continue
            except OSError:
                stats["unreadable_logs"] += 1
                add_finding(
                    "WARNING",
                    "unreadable_runtime_log",
                    f"I/O error while reading runtime log file `{fname}`.",
                    fname,
                )
                continue

            non_empty_count = 0
            for line_no, raw_line in tail_lines:
                line = raw_line.strip()
                if not line:
                    continue
                non_empty_count += 1
                if BENIGN_LOG_ERROR_RE.search(line):
                    continue
                is_tb = bool(LOG_TRACEBACK_RE.search(line))
                is_denied = bool(LOG_DENIED_RE.search(line))
                is_err = bool(LOG_ERROR_RE.search(line))
                if is_tb:
                    has_traceback = True
                if is_denied:
                    stats["denied_lines"] += 1
                    _record_location(fname, line_no, "permission_denied")
                elif is_tb:
                    stats["error_lines"] += 1
                    _record_location(fname, line_no, "traceback")
                elif is_err:
                    stats["error_lines"] += 1
                    _record_location(fname, line_no, "runtime_error")

            # Count activity ONLY after successfully reading valid non-empty content.
            if non_empty_count > 0:
                stats["log_files"] += 1
                dt = _note_mtime(fst.st_mtime)
                if dt >= cutoff:
                    stats["recent_log_files"] += 1

    # 2. events/
    events_parts = canonical_parts + ("events",)
    events_dir, events_err = _check_contained_dir(sidecar_data_dir, events_parts)
    if events_err == "symlink_blocked":
        add_finding(
            "CRITICAL",
            "symlink_blocked",
            "Refused to traverse symlinked `events` directory under `sidecar_data`.",
            str(sidecar_data_dir.joinpath(*events_parts)),
        )
    elif events_err is None and events_dir is not None:
        try:
            ev_entries = sorted(f for f in os.listdir(events_dir) if f.endswith(".json"))
        except OSError:
            ev_entries = []
        for fname in ev_entries:
            file_parts = events_parts + (fname,)
            try:
                lst = os.lstat(events_dir / fname)
            except OSError:
                stats["unreadable_events"] += 1
                continue
            if stat.S_ISLNK(lst.st_mode):
                add_finding(
                    "CRITICAL",
                    "symlink_blocked",
                    f"Refused to read symlinked runtime event file `{fname}`.",
                    fname,
                )
                continue
            if stat.S_ISDIR(lst.st_mode):
                continue

            fh, fst, ferr = _open_contained_binary(sidecar_data_dir, file_parts)
            if ferr == "symlink_blocked":
                add_finding(
                    "CRITICAL",
                    "symlink_blocked",
                    f"Refused to read symlinked runtime event file `{fname}`.",
                    fname,
                )
                continue
            if ferr is not None or fh is None or fst is None:
                stats["unreadable_events"] += 1
                add_finding(
                    "WARNING",
                    "unreadable_runtime_event",
                    f"Could not read runtime event file `{fname}`.",
                    fname,
                )
                continue

            try:
                with fh:
                    raw_bytes = fh.read(MAX_EVENT_BYTES + 1)
                    if len(raw_bytes) > MAX_EVENT_BYTES:
                        stats["corrupt_events"] += 1
                        add_finding(
                            "WARNING",
                            "corrupt_event",
                            f"Runtime event file `{fname}` exceeds size cap and was skipped.",
                            fname,
                        )
                        continue
                    ev_obj = json.loads(raw_bytes.decode("utf-8"))
            except OSError:
                stats["unreadable_events"] += 1
                add_finding(
                    "WARNING",
                    "unreadable_runtime_event",
                    f"I/O error while reading runtime event file `{fname}`.",
                    fname,
                )
                continue
            except (UnicodeDecodeError, json.JSONDecodeError):
                stats["corrupt_events"] += 1
                add_finding(
                    "WARNING",
                    "corrupt_event",
                    f"Runtime event file `{fname}` contains truncated or invalid JSON/UTF-8.",
                    fname,
                )
                continue

            if not isinstance(ev_obj, dict):
                stats["corrupt_events"] += 1
                add_finding(
                    "WARNING",
                    "corrupt_event",
                    f"Runtime event file `{fname}` top-level JSON is not an object.",
                    fname,
                )
                continue

            # Valid event JSON parsed -> count as real activity.
            stats["event_files"] += 1
            dt = _note_mtime(fst.st_mtime)
            if dt >= cutoff:
                stats["recent_event_files"] += 1

            ev_err = ev_obj.get("error")
            if isinstance(ev_err, str) and ev_err.strip():
                stats["event_errors"] += 1
                _record_location(fname, None, "event_error")

    if newest_mtime is not None:
        stats["last_activity"] = newest_mtime.strftime("%Y-%m-%dT%H:%M:%SZ")

    return stats, has_traceback


def _inspect_eggbot_telemetry(
    state_dir: Path,
    routine_id: str,
    source: str,
    add_finding: Any,
    skip_root: bool = False,
) -> dict[str, Any]:
    """Consume optional Eggbot runs.jsonl telemetry for single-segment global routines.

    Emits ONLY aggregate counts and canonical UTC timestamps — NEVER raw note text.
    """
    telemetry: dict[str, Any] = {
        "present": False,
        "runs_logged": 0,
        "ok_count": 0,
        "error_count": 0,
        "escalated_count": 0,
        "malformed_lines": 0,
        "last_run_ts": None,
    }

    if skip_root or source != "user" or "/" in routine_id:
        return telemetry

    state_root_err = _check_root_dir_nofollow(state_dir)
    if state_root_err == "symlink_blocked":
        add_finding(
            "CRITICAL",
            "symlink_blocked",
            "Refused to traverse symlinked `state_dir` telemetry root directory.",
            str(state_dir),
        )
        return telemetry
    if state_root_err is not None:
        return telemetry

    rel_parts = (routine_id, "runs.jsonl")
    fh, fst, err = _open_contained_binary(state_dir, rel_parts)
    if err == "missing":
        return telemetry
    if err == "symlink_blocked":
        add_finding(
            "CRITICAL",
            "symlink_blocked",
            "Refused to read symlinked Eggbot `runs.jsonl` telemetry path.",
            f"{routine_id}/runs.jsonl",
        )
        return telemetry
    if err is not None or fh is None or fst is None:
        add_finding(
            "WARNING",
            "unreadable_telemetry",
            "Could not read Eggbot `runs.jsonl` telemetry file.",
            f"{routine_id}/runs.jsonl",
        )
        return telemetry

    telemetry["present"] = True
    try:
        with fh:
            tail_lines, _truncated = _read_tail_lines_bounded(fh, fst.st_size)
    except UnicodeDecodeError:
        add_finding(
            "WARNING",
            "telemetry_malformed",
            "Eggbot `runs.jsonl` telemetry file contains invalid UTF-8 bytes.",
            f"{routine_id}/runs.jsonl",
        )
        return telemetry
    except OSError:
        add_finding(
            "WARNING",
            "unreadable_telemetry",
            "I/O error reading Eggbot `runs.jsonl` telemetry file.",
            f"{routine_id}/runs.jsonl",
        )
        return telemetry

    newest_ts: datetime | None = None
    for _line_no, raw_line in tail_lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            telemetry["malformed_lines"] += 1
            continue
        if not isinstance(obj, dict):
            telemetry["malformed_lines"] += 1
            continue

        result_raw = obj.get("result")
        if not isinstance(result_raw, str) or not result_raw.strip():
            telemetry["malformed_lines"] += 1
            continue

        telemetry["runs_logged"] += 1
        res_l = result_raw.strip().lower()
        if res_l in OK_RESULTS:
            telemetry["ok_count"] += 1
        elif res_l in ERROR_RESULTS:
            telemetry["error_count"] += 1
        elif res_l in ESCALATED_RESULTS:
            telemetry["escalated_count"] += 1

        parsed_ts = _parse_rfc3339(obj.get("ts"))
        if parsed_ts is not None and (newest_ts is None or parsed_ts > newest_ts):
            newest_ts = parsed_ts

    if newest_ts is not None:
        telemetry["last_run_ts"] = newest_ts.strftime("%Y-%m-%dT%H:%M:%SZ")

    if telemetry["error_count"] >= 3:
        add_finding(
            "CRITICAL",
            "telemetry_failures",
            f"Eggbot telemetry records {telemetry['error_count']} failed run(s) out of {telemetry['runs_logged']} logged.",
            f"{routine_id}/runs.jsonl",
        )
    elif telemetry["error_count"] > 0:
        add_finding(
            "WARNING",
            "telemetry_failures",
            f"Eggbot telemetry records {telemetry['error_count']} failed run(s) out of {telemetry['runs_logged']} logged.",
            f"{routine_id}/runs.jsonl",
        )

    if telemetry["escalated_count"] >= 3:
        add_finding(
            "WARNING",
            "telemetry_escalations",
            f"Eggbot telemetry records {telemetry['escalated_count']} escalated run(s); review decision rules.",
            f"{routine_id}/runs.jsonl",
        )

    if telemetry["malformed_lines"] > 0:
        add_finding(
            "WARNING",
            "telemetry_malformed",
            f"Eggbot telemetry contains {telemetry['malformed_lines']} malformed JSONL line(s).",
            f"{routine_id}/runs.jsonl",
        )

    return telemetry


def _extract_declared_arguments(data: dict[str, Any]) -> tuple[set[str], set[str]]:
    workspace_keys: set[str] = set()
    non_workspace_keys: set[str] = set()
    args_decl = data.get("arguments")
    if not isinstance(args_decl, list):
        return workspace_keys, non_workspace_keys
    for item in args_decl:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        k = key.strip()
        if isinstance(item.get("workspace_arg"), dict):
            workspace_keys.add(k)
        else:
            non_workspace_keys.add(k)
    return workspace_keys, non_workspace_keys


def _check_access_grants(grants: Any, add_finding: Any) -> None:
    if not isinstance(grants, list):
        add_finding(
            "CRITICAL",
            "invalid_access_grant",
            "`agent_permissions.access_grants` must be a list of grant strings.",
            "agent_permissions.access_grants",
        )
        return

    for idx, grant in enumerate(grants):
        if not isinstance(grant, str) or not grant.strip():
            add_finding(
                "CRITICAL",
                "invalid_access_grant",
                f"Empty or non-string entry at `agent_permissions.access_grants[{idx}]`.",
                f"access_grants[{idx}]",
            )
            continue

        trimmed = grant.strip()
        grant_ref = f"access_grants[{idx}]"
        m = GRANT_RE.match(trimmed)
        if not m:
            add_finding(
                "CRITICAL",
                "invalid_access_grant",
                f"Malformed access grant syntax at `{grant_ref}`.",
                grant_ref,
            )
            continue

        kind = m.group(1).lower()
        inner = m.group(2).strip()

        if kind == "allow" or kind not in VALID_GRANT_KINDS:
            canonical_invalid = "allow(*)" if (kind == "allow" and inner == "*") else grant_ref
            add_finding(
                "CRITICAL",
                "invalid_access_grant",
                f"Invalid access grant wrapper at `{grant_ref}` (use concrete command/read_file/write_file/mcp/read_url/execute_url grants).",
                canonical_invalid,
            )
            continue

        if "\x00" in inner:
            add_finding(
                "CRITICAL",
                "invalid_access_grant",
                f"Access grant at `{grant_ref}` contains an invalid NUL byte.",
                grant_ref,
            )
            continue

        is_root_path = False
        if kind in {"read_file", "write_file"} and inner.startswith("/"):
            collapsed_inner = re.sub(r"^/+", "/", inner)
            norm_inner = re.sub(r"^/+", "/", posixpath.normpath(collapsed_inner))
            real_inner = _safe_realpath(collapsed_inner)
            if norm_inner == "/" or real_inner == "/":
                is_root_path = True

        if (
            not inner
            or is_root_path
            or inner in {"*", "* *", "*/*", "/", "/*", "~", "~/", "$HOME", "$HOME/"}
            or (kind == "command" and inner.startswith("*"))
            or (kind == "mcp" and (inner == "*" or inner.startswith("*/") or inner.endswith("/*")))
            or (kind in {"read_url", "execute_url"} and inner in {"*", "*.*", "http://*", "https://*"})
        ):
            canonical_inner = "/" if is_root_path else "*"
            canonical_broad = f"{kind}({canonical_inner})"
            add_finding(
                "CRITICAL",
                "broad_access_grant",
                f"Overly broad wildcard or root access grant `{canonical_broad}` at `{grant_ref}`; narrow to explicit commands, paths, tools, or domains.",
                canonical_broad,
            )
            continue

        if kind in {"read_file", "write_file"} and EPHEMERAL_PATH_PREFIX_RE.match(inner):
            add_finding(
                "CRITICAL",
                "ephemeral_path",
                f"Access grant at `{grant_ref}` points to an ephemeral temporary path.",
                grant_ref,
            )
        elif kind == "read_file" and (inner.startswith("/") or inner.startswith("~/")):
            if not _safe_path_exists(inner):
                add_finding(
                    "WARNING",
                    "missing_path",
                    f"Access grant at `{grant_ref}` references a local path that does not exist.",
                    grant_ref,
                )


def _check_paths(
    data: dict[str, Any],
    builtin: str | None,
    command: str | None,
    args_list: list[str],
    add_finding: Any,
) -> None:
    seen_path_findings: set[tuple[str, str]] = set()

    def _emit_path_once(severity: str, code: str, message: str, evidence: str) -> None:
        key = (code, evidence)
        if key in seen_path_findings:
            return
        seen_path_findings.add(key)
        add_finding(severity, code, message, evidence)

    # 1. Command field (never echo raw command text in findings)
    if command:
        cmd_s = command.strip()
        if EPHEMERAL_PATH_PREFIX_RE.match(cmd_s):
            _emit_path_once(
                "CRITICAL",
                "ephemeral_path",
                "`command` points to an ephemeral temporary path.",
                "command",
            )
        elif cmd_s.startswith("/") or cmd_s.startswith("~/"):
            if not _safe_path_exists(cmd_s):
                _emit_path_once(
                    "CRITICAL",
                    "missing_path",
                    "`command` target does not exist on disk.",
                    "command",
                )
        elif cmd_s.startswith("./") or cmd_s.startswith("../") or cmd_s.lower().endswith(SCRIPT_EXTENSIONS):
            _emit_path_once(
                "WARNING",
                "relative_path",
                "`command` uses a relative path; use a durable absolute path.",
                "command",
            )

    # 2. Args entries (skip args[0] cron string for schedule; NEVER echo raw arg/prompt text)
    start_idx = 1 if builtin == "schedule" else 0
    prompt_sep_idx: int | None = None
    if builtin == "schedule":
        for idx in range(1, len(args_list)):
            if args_list[idx] == "--":
                prompt_sep_idx = idx
                break

    for idx in range(start_idx, len(args_list)):
        arg = args_list[idx]
        if not arg:
            continue
        arg_ref = f"args[{idx}]"
        in_prompt = prompt_sep_idx is not None and idx > prompt_sep_idx

        if EPHEMERAL_PATH_PREFIX_RE.match(arg.strip()):
            _emit_path_once(
                "CRITICAL",
                "ephemeral_path_in_args",
                f"`{arg_ref}` references an ephemeral temporary path.",
                arg_ref,
            )
            continue
        if EMBEDDED_EPHEMERAL_RE.search(arg):
            _emit_path_once(
                "CRITICAL",
                "ephemeral_path_in_args",
                f"`{arg_ref}` references an ephemeral temporary path.",
                arg_ref,
            )

        if in_prompt:
            for script_path in EMBEDDED_ABS_SCRIPT_RE.findall(arg):
                if EPHEMERAL_PATH_PREFIX_RE.match(script_path):
                    continue
                if not _safe_path_exists(script_path):
                    _emit_path_once(
                        "CRITICAL",
                        "missing_path",
                        f"Script referenced in prompt (`{arg_ref}`) does not exist.",
                        arg_ref,
                    )
            continue

        stripped = arg.strip()
        if " " in stripped:
            for script_path in EMBEDDED_ABS_SCRIPT_RE.findall(stripped):
                if EPHEMERAL_PATH_PREFIX_RE.match(script_path):
                    continue
                if not _safe_path_exists(script_path):
                    _emit_path_once(
                        "CRITICAL",
                        "missing_path",
                        f"Script referenced in `{arg_ref}` does not exist.",
                        arg_ref,
                    )
            continue

        if stripped.startswith("--") and "=" in stripped:
            _, flag_val = stripped.split("=", 1)
            if EPHEMERAL_PATH_PREFIX_RE.match(flag_val):
                _emit_path_once(
                    "CRITICAL",
                    "ephemeral_path_in_args",
                    f"`{arg_ref}` flag points to an ephemeral temporary path.",
                    arg_ref,
                )
            elif flag_val.startswith("/") and not _safe_path_exists(flag_val):
                _emit_path_once(
                    "CRITICAL",
                    "missing_path",
                    f"`{arg_ref}` flag points to a non-existent path.",
                    arg_ref,
                )
            continue

        if stripped.startswith("/") and not stripped.startswith("//"):
            if not _safe_path_exists(stripped):
                _emit_path_once(
                    "CRITICAL",
                    "missing_path",
                    f"`{arg_ref}` points to a non-existent local path.",
                    arg_ref,
                )
        elif stripped.startswith("./") or stripped.startswith("../") or stripped.lower().endswith(SCRIPT_EXTENSIONS):
            _emit_path_once(
                "WARNING",
                "relative_path",
                f"`{arg_ref}` uses a relative script path; use a durable absolute path.",
                arg_ref,
            )

    # 3. agent_permissions.workspace_uris
    perms = data.get("agent_permissions")
    workspace_keys, non_workspace_keys = _extract_declared_arguments(data)
    if isinstance(perms, dict) and "workspace_uris" in perms:
        uris = perms["workspace_uris"]
        if not isinstance(uris, list):
            add_finding(
                "CRITICAL",
                "invalid_permissions",
                "`agent_permissions.workspace_uris` must be a list of file:// URIs or declared `${workspace_arg}` references.",
                "agent_permissions.workspace_uris",
            )
        else:
            for idx, uri in enumerate(uris):
                uri_ref = f"workspace_uris[{idx}]"
                if not isinstance(uri, str) or not uri.strip():
                    add_finding(
                        "CRITICAL",
                        "invalid_workspace_uri",
                        f"Empty or non-string entry at `{uri_ref}`.",
                        uri_ref,
                    )
                    continue
                raw_uri = uri.strip()

                # Handle ${key} argument references declared via sidecar.json `arguments`
                m_arg = WORKSPACE_ARG_REF_RE.match(raw_uri)
                if m_arg:
                    arg_key = m_arg.group(1)
                    if arg_key in workspace_keys:
                        continue
                    if arg_key in non_workspace_keys:
                        add_finding(
                            "CRITICAL",
                            "invalid_workspace_uri",
                            f"`{uri_ref}` references argument `${{{arg_key}}}` which is not declared with `workspace_arg`.",
                            uri_ref,
                        )
                    else:
                        add_finding(
                            "CRITICAL",
                            "invalid_workspace_uri",
                            f"`{uri_ref}` references undeclared workspace argument `${{{arg_key}}}`.",
                            uri_ref,
                        )
                    continue
                if "${" in raw_uri:
                    add_finding(
                        "CRITICAL",
                        "invalid_workspace_uri",
                        f"`{uri_ref}` uses malformed or unsupported argument interpolation.",
                        uri_ref,
                    )
                    continue

                if not raw_uri.startswith("file://"):
                    add_finding(
                        "CRITICAL",
                        "invalid_workspace_uri",
                        f"`{uri_ref}` must be a `file://` URI or declared `${{workspace_arg}}`.",
                        uri_ref,
                    )
                    continue

                try:
                    parsed_uri = urllib.parse.urlsplit(raw_uri)
                except ValueError:
                    add_finding(
                        "CRITICAL",
                        "invalid_workspace_uri",
                        f"`{uri_ref}` is a malformed URI.",
                        uri_ref,
                    )
                    continue

                if (
                    parsed_uri.scheme != "file"
                    or parsed_uri.netloc not in ("", "localhost")
                    or parsed_uri.query
                    or parsed_uri.fragment
                ):
                    add_finding(
                        "CRITICAL",
                        "invalid_workspace_uri",
                        f"`{uri_ref}` is not a valid local `file://` URI.",
                        uri_ref,
                    )
                    continue

                local_path = urllib.parse.unquote(parsed_uri.path)
                if "\x00" in local_path or not local_path.startswith("/"):
                    add_finding(
                        "CRITICAL",
                        "invalid_workspace_uri",
                        f"`{uri_ref}` must reference a valid absolute path with no NUL bytes.",
                        uri_ref,
                    )
                    continue

                # Collapse repeated leading slashes (POSIX posixpath.normpath('//') keeps '//')
                collapsed_path = re.sub(r"^/+", "/", local_path)
                norm_path = re.sub(r"^/+", "/", posixpath.normpath(collapsed_path))
                try:
                    resolved_path = os.path.realpath(collapsed_path)
                except (ValueError, OSError):
                    add_finding(
                        "CRITICAL",
                        "invalid_workspace_uri",
                        f"`{uri_ref}` could not be resolved as a valid local path.",
                        uri_ref,
                    )
                    continue

                if norm_path == "/" or resolved_path == "/":
                    _emit_path_once(
                        "CRITICAL",
                        "overly_broad_permission",
                        f"`{uri_ref}` grants access to filesystem root (`/`).",
                        uri_ref,
                    )
                    continue

                if EPHEMERAL_PATH_PREFIX_RE.match(norm_path):
                    _emit_path_once(
                        "CRITICAL",
                        "ephemeral_path",
                        f"`{uri_ref}` points to an ephemeral temporary path.",
                        uri_ref,
                    )
                    continue

                try:
                    target_p = Path(collapsed_path)
                    exists = target_p.exists()
                    is_dir = target_p.is_dir() if exists else False
                except (ValueError, OSError):
                    add_finding(
                        "CRITICAL",
                        "invalid_workspace_uri",
                        f"`{uri_ref}` could not be inspected on disk.",
                        uri_ref,
                    )
                    continue

                if not exists:
                    _emit_path_once(
                        "CRITICAL",
                        "missing_path",
                        f"`{uri_ref}` path does not exist on disk.",
                        uri_ref,
                    )
                elif not is_dir:
                    _emit_path_once(
                        "CRITICAL",
                        "workspace_uri_not_directory",
                        f"`{uri_ref}` points to a non-directory path (expected a workspace directory).",
                        uri_ref,
                    )


def _invokes_agentapi_new_conversation(
    builtin: str | None,
    command: str | None,
    args_list: list[str],
) -> bool:
    """Return True if a sidecar invokes `agentapi new-conversation` (via schedule or direct command)."""
    if builtin == "schedule":
        rest = args_list[1:]
        cmd_start = 0
        while cmd_start < len(rest) and rest[cmd_start] == "--reuse-conversation":
            cmd_start += 1
        cmd_tail = rest[cmd_start:]
        if (
            len(cmd_tail) >= 2
            and os.path.basename(cmd_tail[0].strip()) == "agentapi"
            and cmd_tail[1].strip() == "new-conversation"
        ):
            return True
        return False

    if command is not None and os.path.basename(command.strip()) == "agentapi":
        for arg in args_list:
            tok = arg.strip()
            if tok == "--":
                break
            if not tok or tok.startswith("-"):
                continue
            return tok == "new-conversation"
    return False


def _check_schedule_config(
    data: dict[str, Any],
    args_list: list[str],
    add_finding: Any,
) -> None:
    if not args_list or not args_list[0].strip():
        add_finding(
            "CRITICAL",
            "missing_schedule",
            'Scheduled sidecar (`"builtin": "schedule"`) is missing cron schedule in `args[0]`.',
            "args[0]",
        )
    else:
        raw_sched = args_list[0].strip()
        tz_match = CRON_TZ_PREFIX_RE.match(raw_sched)
        if not tz_match:
            add_finding(
                "WARNING",
                "missing_cron_tz",
                "Schedule in `args[0]` is missing a `CRON_TZ=<IANA>` (or `TZ=`) prefix and will drift with host timezone.",
                "args[0]",
            )
            cron_expr = raw_sched
        else:
            tz_val = tz_match.group(2)
            cron_expr = tz_match.group(3).strip()
            if RAW_TZ_OFFSET_RE.match(tz_val) or (
                SHORT_TZ_ABBREV_RE.match(tz_val) and tz_val != "UTC"
            ):
                add_finding(
                    "CRITICAL",
                    "invalid_timezone",
                    "Schedule timezone in `args[0]` is not a valid IANA zone (e.g. `America/Los_Angeles` or `UTC`).",
                    "CRON_TZ",
                )
            else:
                try:
                    zoneinfo.ZoneInfo(tz_val)
                except (zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError):
                    add_finding(
                        "CRITICAL",
                        "invalid_timezone",
                        "Schedule timezone in `args[0]` is not a recognized IANA timezone.",
                        "CRON_TZ",
                    )

        # Strict 5-field cron only per Antigravity sidecars.md (no @daily/@every macros).
        fields = cron_expr.split()
        if len(fields) == 5:
            specs = (
                ("minute", fields[0], 0, 59, None),
                ("hour", fields[1], 0, 23, None),
                ("day-of-month", fields[2], 1, 31, None),
                ("month", fields[3], 1, 12, MONTH_NAMES),
                ("day-of-week", fields[4], 0, 7, DOW_NAMES),
            )
            bad_fields: list[str] = []
            parsed_sets: dict[str, set[int]] = {}
            for fname, raw_f, lo, hi, names in specs:
                pset = _parse_cron_field(raw_f, lo, hi, names)
                if pset is None:
                    bad_fields.append(fname)
                else:
                    parsed_sets[fname] = pset
            if bad_fields:
                add_finding(
                    "CRITICAL",
                    "invalid_cron_expression",
                    f"Invalid cron field(s) in `args[0]`: {', '.join(bad_fields)}.",
                    "args[0]",
                )
            elif len(parsed_sets["minute"]) > 12:
                add_finding(
                    "WARNING",
                    "overly_frequent_schedule",
                    f"Schedule fires {len(parsed_sets['minute'])}x/hour (every <5 min), risking excessive token spend.",
                    "args[0]",
                )
        else:
            add_finding(
                "CRITICAL",
                "invalid_cron_expression",
                f"Expected strict 5-field cron expression in `args[0]`, got {len(fields)} field(s).",
                "args[0]",
            )

    # Require a non-empty executable token right after args[0] (and optional --reuse-conversation)
    rest = args_list[1:]
    cmd_start = 0
    while cmd_start < len(rest) and rest[cmd_start] == "--reuse-conversation":
        cmd_start += 1
    if cmd_start >= len(rest) or not rest[cmd_start].strip():
        add_finding(
            "CRITICAL",
            "missing_schedule_command",
            "Scheduled sidecar is missing a non-empty executable command after the cron expression in `args`.",
            "args[1:]",
        )
    else:
        # Check `--` separator for `agentapi new-conversation`
        cmd_tail = rest[cmd_start:]
        if (
            len(cmd_tail) >= 2
            and os.path.basename(cmd_tail[0].strip()) == "agentapi"
            and cmd_tail[1].strip() == "new-conversation"
        ):
            after_subcmd = cmd_tail[2:]
            if "--" not in after_subcmd:
                add_finding(
                    "WARNING",
                    "missing_prompt_separator",
                    'Missing `"--"` separator before the `agentapi new-conversation` prompt string in `args`.',
                    "args[1:]",
                )
            else:
                sep_pos = after_subcmd.index("--")
                prompt_args = [p for p in after_subcmd[sep_pos + 1 :] if p.strip()]
                if not prompt_args:
                    add_finding(
                        "WARNING",
                        "missing_prompt_separator",
                        '`agentapi new-conversation --` has no prompt text following `"--"`.',
                        "args[1:]",
                    )

    # Omitted restart_policy defaults to "always" per Antigravity sidecars.md.
    if "restart_policy" in data:
        rp = data["restart_policy"]
        if not isinstance(rp, str) or rp not in VALID_RESTART_POLICIES:
            add_finding(
                "CRITICAL",
                "invalid_restart_policy",
                f"Invalid `restart_policy` type/value (`{type(rp).__name__}`); expected `'always'`.",
                "restart_policy",
            )
        elif rp != "always":
            add_finding(
                "WARNING",
                "invalid_restart_policy",
                f'Scheduled sidecar sets `"restart_policy": "{rp}"`; expected `"always"` (or omit to default to `"always"`).',
                f"restart_policy={rp}",
            )


def audit_single_routine(
    scope_root: Path,
    config_rel_parts: tuple[str, ...],
    routine_id: str,
    source: str,
    plugin_name: str | None,
    sidecar_name: str,
    config_data: dict[str, Any],
    sidecar_data_dir: Path,
    state_dir: Path,
    stale_days: int,
    pre_symlink_blocked: bool = False,
    skip_data_root: bool = False,
    skip_state_root: bool = False,
) -> dict[str, Any]:
    config_path = scope_root.joinpath(*config_rel_parts)
    findings: list[dict[str, str]] = []

    def add_finding(severity: str, code: str, message: str, evidence: str = "") -> None:
        findings.append(
            {
                "severity": severity,
                "code": code,
                "message": message,
                "evidence": evidence,
            }
        )

    enabled, project_id = _resolve_config_state(config_data, routine_id, source, plugin_name)
    canonical_data_parts = (sidecar_name,) if source == "user" else (plugin_name or "", sidecar_name)
    runtime_stats, has_traceback = _inspect_runtime_data(
        sidecar_data_dir,
        canonical_data_parts,
        stale_days=stale_days,
        add_finding=add_finding,
        skip_root=skip_data_root,
    )
    telemetry_stats = _inspect_eggbot_telemetry(
        state_dir=state_dir,
        routine_id=routine_id,
        source=source,
        add_finding=add_finding,
        skip_root=skip_state_root,
    )

    display_name = sidecar_name
    builtin: str | None = None
    command: str | None = None
    has_restart_policy = False
    raw_restart_policy: Any = None

    parsed: Any = None
    if pre_symlink_blocked:
        add_finding(
            "CRITICAL",
            "symlink_blocked",
            "Refused to read symlinked sidecar directory or `sidecar.json`.",
            str(config_path),
        )
    else:
        fh, fst, ferr = _open_contained_binary(scope_root, config_rel_parts)
        if ferr == "symlink_blocked":
            add_finding(
                "CRITICAL",
                "symlink_blocked",
                "Refused to read symlinked `sidecar.json`.",
                str(config_path),
            )
        elif ferr is not None or fh is None or fst is None:
            add_finding(
                "CRITICAL",
                "unreadable_config",
                f"Could not read `{config_path.name}` ({ferr}).",
                str(config_path),
            )
        else:
            try:
                with fh:
                    raw_bytes = fh.read(MAX_CONFIG_BYTES + 1)
                    if len(raw_bytes) > MAX_CONFIG_BYTES:
                        add_finding(
                            "CRITICAL",
                            "invalid_json",
                            f"`{config_path.name}` exceeds maximum supported size.",
                            str(config_path),
                        )
                    else:
                        parsed = json.loads(raw_bytes.decode("utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                add_finding(
                    "CRITICAL",
                    "invalid_json",
                    f"Invalid JSON or UTF-8 in `{config_path.name}` ({type(exc).__name__}).",
                    str(config_path),
                )
            else:
                if not isinstance(parsed, dict):
                    add_finding(
                        "CRITICAL",
                        "invalid_json",
                        f"`{config_path.name}` must contain a JSON object at top level.",
                        str(config_path),
                    )
                    parsed = None

    if isinstance(parsed, dict):
        if isinstance(parsed.get("display_name"), str) and parsed["display_name"].strip():
            display_name = parsed["display_name"].strip()
        raw_builtin = parsed.get("builtin")
        raw_command = parsed.get("command")
        builtin = raw_builtin.strip() if isinstance(raw_builtin, str) and raw_builtin.strip() else None
        command = raw_command.strip() if isinstance(raw_command, str) and raw_command.strip() else None
        if "restart_policy" in parsed:
            has_restart_policy = True
            raw_restart_policy = parsed["restart_policy"]

        if builtin is None and command is None:
            add_finding(
                "CRITICAL",
                "missing_entrypoint",
                'Sidecar config must specify either `"builtin"` or `"command"` (neither found).',
                str(config_path),
            )
        elif builtin is not None and command is not None:
            add_finding(
                "CRITICAL",
                "conflicting_entrypoint",
                '`"builtin"` and `"command"` are mutually exclusive; specify only one.',
                str(config_path),
            )

        raw_args = parsed.get("args", [])
        args_list: list[str] = []
        if not isinstance(raw_args, list) or not all(isinstance(a, str) for a in raw_args):
            add_finding(
                "CRITICAL",
                "invalid_args",
                '`"args"` must be a list of strings.',
                "args",
            )
        else:
            args_list = raw_args

        if builtin == "schedule":
            _check_schedule_config(parsed, args_list, add_finding)
        elif has_restart_policy:
            if not isinstance(raw_restart_policy, str) or raw_restart_policy not in VALID_RESTART_POLICIES:
                add_finding(
                    "CRITICAL",
                    "invalid_restart_policy",
                    f"Invalid `restart_policy` type/value (`{type(raw_restart_policy).__name__}`); expected one of {sorted(VALID_RESTART_POLICIES)}.",
                    "restart_policy",
                )

        uses_agentapi = _invokes_agentapi_new_conversation(builtin, command, args_list)
        if enabled and uses_agentapi and not project_id:
            add_finding(
                "CRITICAL",
                "missing_project_id",
                "Enabled `agentapi new-conversation` sidecar lacks a non-empty `projectId` in `config.json`.",
                "config.json",
            )

        perms = parsed.get("agent_permissions")
        if perms is not None:
            if not isinstance(perms, dict):
                add_finding(
                    "CRITICAL",
                    "invalid_permissions",
                    "`agent_permissions` must be a JSON object.",
                    "agent_permissions",
                )
            elif "access_grants" in perms:
                _check_access_grants(perms["access_grants"], add_finding)

        _check_paths(parsed, builtin, command, args_list, add_finding)
    else:
        uses_agentapi = False

    # Runtime log / event findings (structured locations only — never raw log/event lines!)
    total_runtime_errors = (
        runtime_stats["error_lines"] + runtime_stats["denied_lines"] + runtime_stats["event_errors"]
    )
    if total_runtime_errors > 0:
        first_loc = runtime_stats["error_locations"][0] if runtime_stats["error_locations"] else None
        if first_loc is not None:
            loc_ev = (
                f"{first_loc['file']}:{first_loc['line']}"
                if first_loc.get("line") is not None
                else str(first_loc["file"])
            )
        else:
            loc_ev = str(runtime_stats["data_dir"] or routine_id)

        if runtime_stats["denied_lines"] > 0 or has_traceback or total_runtime_errors >= 3:
            add_finding(
                "CRITICAL",
                "failing_runtime_logs",
                f"Runtime logs/events show {runtime_stats['error_lines']} error line(s), "
                f"{runtime_stats['denied_lines']} denial line(s), and {runtime_stats['event_errors']} error event(s).",
                loc_ev,
            )
        else:
            add_finding(
                "WARNING",
                "runtime_log_errors",
                f"Runtime logs/events show {runtime_stats['error_lines']} error line(s) and "
                f"{runtime_stats['event_errors']} error event(s).",
                loc_ev,
            )

    if enabled:
        total_files = runtime_stats["log_files"] + runtime_stats["event_files"]
        recent_files = runtime_stats["recent_log_files"] + runtime_stats["recent_event_files"]
        if total_files == 0:
            add_finding(
                "WARNING",
                "silent_routine",
                "Enabled routine has no valid runtime logs or events under `sidecar_data`.",
                str(sidecar_data_dir.joinpath(*canonical_data_parts)),
            )
        elif recent_files == 0:
            add_finding(
                "WARNING",
                "stale_routine",
                f"Enabled routine has no valid log/event activity in the last {stale_days} day(s) "
                f"(last activity: {runtime_stats['last_activity']}).",
                str(runtime_stats["data_dir"]),
            )

    # Emit only non-sensitive structured execution metadata (never echo raw command/builtin strings)
    if builtin is not None and command is None:
        execution_mode = "builtin"
    elif command is not None and builtin is None:
        execution_mode = "command"
    else:
        execution_mode = "unknown"

    if builtin is None:
        safe_builtin: str | None = None
    elif builtin == "schedule":
        safe_builtin = "schedule"
    else:
        safe_builtin = "other"

    if not has_restart_policy:
        safe_rp: str | None = None
    elif isinstance(raw_restart_policy, str) and raw_restart_policy in VALID_RESTART_POLICIES:
        safe_rp = raw_restart_policy
    else:
        safe_rp = "invalid"

    return {
        "id": routine_id,
        "source": source,
        "plugin": plugin_name,
        "display_name": display_name,
        "config_path": str(config_path),
        "enabled": enabled,
        "execution_mode": execution_mode,
        "builtin": safe_builtin,
        "uses_agentapi": uses_agentapi,
        "restart_policy": safe_rp,
        "runtime": runtime_stats,
        "telemetry": telemetry_stats,
        "findings": findings,
    }


def run_audit(
    sidecars_dir: Path,
    plugins_dir: Path,
    sidecar_data_dir: Path,
    state_dir: Path,
    config_json: Path,
    stale_days: int = DEFAULT_STALE_DAYS,
) -> dict[str, Any]:
    config_data, config_note = _load_config_readonly(config_json)
    routines: list[dict[str, Any]] = []
    root_findings: list[dict[str, str]] = []

    sidecars_root_err = _check_root_dir_nofollow(sidecars_dir)
    if sidecars_root_err == "symlink_blocked":
        root_findings.append(
            {
                "routine_id": "<sidecars_dir>",
                "severity": "CRITICAL",
                "code": "symlink_blocked",
                "message": "Refused to traverse symlinked `sidecars_dir` root directory.",
                "evidence": str(sidecars_dir),
            }
        )

    plugins_root_err = _check_root_dir_nofollow(plugins_dir)
    if plugins_root_err == "symlink_blocked":
        root_findings.append(
            {
                "routine_id": "<plugins_dir>",
                "severity": "CRITICAL",
                "code": "symlink_blocked",
                "message": "Refused to traverse symlinked `plugins_dir` root directory.",
                "evidence": str(plugins_dir),
            }
        )

    data_root_err = _check_root_dir_nofollow(sidecar_data_dir)
    skip_data_root = False
    if data_root_err == "symlink_blocked":
        skip_data_root = True
        root_findings.append(
            {
                "routine_id": "<sidecar_data_dir>",
                "severity": "CRITICAL",
                "code": "symlink_blocked",
                "message": "Refused to traverse symlinked `sidecar_data` root directory.",
                "evidence": str(sidecar_data_dir),
            }
        )

    state_root_err = _check_root_dir_nofollow(state_dir)
    skip_state_root = False
    if state_root_err == "symlink_blocked":
        skip_state_root = True
        root_findings.append(
            {
                "routine_id": "<state_dir>",
                "severity": "CRITICAL",
                "code": "symlink_blocked",
                "message": "Refused to traverse symlinked `state_dir` telemetry root directory.",
                "evidence": str(state_dir),
            }
        )

    # 1. Discover user sidecars without following directory symlinks.
    if sidecars_root_err is None:
        try:
            user_entries = sorted(os.listdir(sidecars_dir))
        except OSError:
            user_entries = []
        for sid in user_entries:
            entry_path = sidecars_dir / sid
            try:
                lst = os.lstat(entry_path)
            except OSError:
                continue
            if stat.S_ISLNK(lst.st_mode):
                routines.append(
                    audit_single_routine(
                        scope_root=sidecars_dir,
                        config_rel_parts=(sid, "sidecar.json"),
                        routine_id=sid,
                        source="user",
                        plugin_name=None,
                        sidecar_name=sid,
                        config_data=config_data,
                        sidecar_data_dir=sidecar_data_dir,
                        state_dir=state_dir,
                        stale_days=stale_days,
                        pre_symlink_blocked=True,
                        skip_data_root=skip_data_root,
                        skip_state_root=skip_state_root,
                    )
                )
                continue
            if not stat.S_ISDIR(lst.st_mode):
                continue
            sc_path = entry_path / "sidecar.json"
            try:
                os.lstat(sc_path)
            except FileNotFoundError:
                continue
            except OSError:
                pass
            routines.append(
                audit_single_routine(
                    scope_root=sidecars_dir,
                    config_rel_parts=(sid, "sidecar.json"),
                    routine_id=sid,
                    source="user",
                    plugin_name=None,
                    sidecar_name=sid,
                    config_data=config_data,
                    sidecar_data_dir=sidecar_data_dir,
                    state_dir=state_dir,
                    stale_days=stale_days,
                    skip_data_root=skip_data_root,
                    skip_state_root=skip_state_root,
                )
            )

    # 2. Discover plugin sidecars strictly as <plugin>/<sidecar>, without following symlinks.
    if plugins_root_err is None:
        try:
            plugin_entries = sorted(os.listdir(plugins_dir))
        except OSError:
            plugin_entries = []
        for plugin_name in plugin_entries:
            p_path = plugins_dir / plugin_name
            try:
                p_st = os.lstat(p_path)
            except OSError:
                continue
            if stat.S_ISLNK(p_st.st_mode) or not stat.S_ISDIR(p_st.st_mode):
                continue
            sc_root = p_path / "sidecars"
            try:
                sr_st = os.lstat(sc_root)
            except OSError:
                continue
            if stat.S_ISLNK(sr_st.st_mode) or not stat.S_ISDIR(sr_st.st_mode):
                continue
            try:
                sc_entries = sorted(os.listdir(sc_root))
            except OSError:
                continue
            for sidecar_name in sc_entries:
                s_path = sc_root / sidecar_name
                rid = f"{plugin_name}/{sidecar_name}"
                try:
                    s_st = os.lstat(s_path)
                except OSError:
                    continue
                if stat.S_ISLNK(s_st.st_mode):
                    routines.append(
                        audit_single_routine(
                            scope_root=plugins_dir,
                            config_rel_parts=(plugin_name, "sidecars", sidecar_name, "sidecar.json"),
                            routine_id=rid,
                            source="plugin",
                            plugin_name=plugin_name,
                            sidecar_name=sidecar_name,
                            config_data=config_data,
                            sidecar_data_dir=sidecar_data_dir,
                            state_dir=state_dir,
                            stale_days=stale_days,
                            pre_symlink_blocked=True,
                            skip_data_root=skip_data_root,
                            skip_state_root=skip_state_root,
                        )
                    )
                    continue
                if not stat.S_ISDIR(s_st.st_mode):
                    continue
                sc_file = s_path / "sidecar.json"
                try:
                    os.lstat(sc_file)
                except FileNotFoundError:
                    continue
                except OSError:
                    pass
                routines.append(
                    audit_single_routine(
                        scope_root=plugins_dir,
                        config_rel_parts=(plugin_name, "sidecars", sidecar_name, "sidecar.json"),
                        routine_id=rid,
                        source="plugin",
                        plugin_name=plugin_name,
                        sidecar_name=sidecar_name,
                        config_data=config_data,
                        sidecar_data_dir=sidecar_data_dir,
                        state_dir=state_dir,
                        stale_days=stale_days,
                        skip_data_root=skip_data_root,
                        skip_state_root=skip_state_root,
                    )
                )

    flat_findings: list[dict[str, str]] = list(root_findings)
    counts = {"CRITICAL": 0, "WARNING": 0, "INFO": 0}
    for rf in root_findings:
        sev = rf["severity"]
        if sev in counts:
            counts[sev] += 1

    healthy = 0
    for r in routines:
        if not r["findings"]:
            healthy += 1
        for f in r["findings"]:
            sev = f["severity"]
            if sev in counts:
                counts[sev] += 1
            flat_findings.append({"routine_id": r["id"], **f})

    return {
        "schema_version": 2,
        "generated_at": _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "paths": {
            "sidecars_dir": str(sidecars_dir),
            "plugins_dir": str(plugins_dir),
            "sidecar_data_dir": str(sidecar_data_dir),
            "state_dir": str(state_dir),
            "config_json": str(config_json),
        },
        "config_read_note": config_note,
        "summary": {
            "routines_audited": len(routines),
            "healthy": healthy,
            "with_findings": len(routines) - healthy,
            "critical": counts["CRITICAL"],
            "warning": counts["WARNING"],
            "info": counts["INFO"],
            "total_findings": len(flat_findings),
        },
        "routines": routines,
        "findings": flat_findings,
    }


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines: list[str] = [
        "# Routine Healthcheck Report",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Routines Audited:** {s['routines_audited']} ({s['healthy']} healthy, {s['with_findings']} with findings)",
        f"- **Findings:** {s['critical']} `CRITICAL`, {s['warning']} `WARNING`, {s['info']} `INFO`",
        "- **Privacy:** Structured metadata only (finding codes, counts, and `file:line` pointers; no raw log lines, event error strings, or telemetry notes).",
        "- **Dashboard:** Enable, disable, or inspect permissions in [Open Automations Dashboard](sidecar://dashboard) (never hand-edit `config.json`).",
        "",
    ]

    if report.get("config_read_note"):
        lines.append(
            f"> Note: could not read `config.json` (`{_md_escape(report['config_read_note'])}`); enabled states default to false."
        )
        lines.append("")

    for sev in ("CRITICAL", "WARNING", "INFO"):
        sev_items = [f for f in report["findings"] if f["severity"] == sev]
        if not sev_items:
            continue
        lines.append(f"## {sev} ({len(sev_items)})")
        lines.append("")
        for item in sev_items:
            ev = f" — ref: `{_md_escape(item['evidence'])}`" if item.get("evidence") else ""
            lines.append(
                f"- **`{item['routine_id']}`** (`{item['code']}`): {_md_escape(item['message'])}{ev}"
            )
        lines.append("")

    lines.append("## Routine Inventory")
    lines.append("")
    if not report["routines"]:
        lines.append("_No sidecar routines found._")
    else:
        lines.append("| Routine | Source | Enabled | Findings | Log Files | Log/Event Errors | Runs Telemetry |")
        lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | :--- |")
        for r in report["routines"]:
            rt = r["runtime"]
            tel = r["telemetry"]
            err_total = rt["error_lines"] + rt["denied_lines"] + rt["event_errors"]
            status_str = "0 (healthy)" if not r["findings"] else str(len(r["findings"]))
            tel_str = (
                f"{tel['runs_logged']} ({tel['ok_count']} ok / {tel['error_count']} err / {tel['escalated_count']} esc)"
                if tel["present"]
                else "-"
            )
            lines.append(
                f"| `{r['id']}` | {r['source']} | {'yes' if r['enabled'] else 'no'} | "
                f"{status_str} | {rt['log_files']} | {err_total} | {tel_str} |"
            )
    lines.append("")
    return "\n".join(lines)


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {value!r}") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be > 0")
    return parsed


def _default_state_dir() -> str:
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "state")
    return str(base / "eggbots")


def build_arg_parser() -> argparse.ArgumentParser:
    home = Path.home()
    parser = argparse.ArgumentParser(
        prog="audit-routines.py",
        description=(
            "Read-only audit of Antigravity sidecar routines (~/.gemini/config/sidecars/, "
            "plugin sidecars, sidecar_data runtime logs, and optional Eggbot runs.jsonl). "
            "Emits non-sensitive metadata only and never modifies config.json."
        ),
    )
    parser.add_argument(
        "--sidecars-dir",
        default=str(home / ".gemini" / "config" / "sidecars"),
        help="User sidecars directory (default: ~/.gemini/config/sidecars).",
    )
    parser.add_argument(
        "--plugins-dir",
        default=str(home / ".gemini" / "config" / "plugins"),
        help="Installed plugins directory (default: ~/.gemini/config/plugins).",
    )
    parser.add_argument(
        "--sidecar-data-dir",
        default=str(home / ".gemini" / "antigravity" / "sidecar_data"),
        help="Sidecar runtime data directory (default: ~/.gemini/antigravity/sidecar_data).",
    )
    parser.add_argument(
        "--state-dir",
        default=_default_state_dir(),
        help="Optional Eggbot runs.jsonl telemetry root (default: ${XDG_STATE_HOME:-~/.local/state}/eggbots).",
    )
    parser.add_argument(
        "--config-json",
        default=str(home / ".gemini" / "config" / "config.json"),
        help="Read-only config.json path for enabled-state lookup (default: ~/.gemini/config/config.json).",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    parser.add_argument(
        "--stale-days",
        type=_positive_int,
        default=DEFAULT_STALE_DAYS,
        help="Days without valid logs/events before an enabled routine is flagged stale (default: 14).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    report = run_audit(
        sidecars_dir=Path(args.sidecars_dir).expanduser(),
        plugins_dir=Path(args.plugins_dir).expanduser(),
        sidecar_data_dir=Path(args.sidecar_data_dir).expanduser(),
        state_dir=Path(args.state_dir).expanduser(),
        config_json=Path(args.config_json).expanduser(),
        stale_days=args.stale_days,
    )
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
