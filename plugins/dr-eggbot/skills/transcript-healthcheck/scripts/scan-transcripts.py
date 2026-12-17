#!/usr/bin/env python3
"""Workspace-scoped Antigravity transcript friction scanner (stdlib only).

Discovers conversations via ConversationService/ListConversations filtered to
ANTIGRAVITY_PROJECT_ID (including child subagent/swarm conversations) and scans
each transcript.jsonl for tool errors, permission denials, retry loops,
user-correction markers, and stalled/abandoned runs.

Security & privacy defaults:
- NEVER globs ~/.gemini/antigravity/brain/*/ directly.
- Restricts LS API requests strictly to loopback addresses, bypasses env proxies,
  blocks all 3xx redirects so CSRF tokens cannot leak, and never reflects HTTP
  error response bodies.
- Enforces open-time symlink containment (O_NOFOLLOW + dir_fd traversal).
- Emits ONLY structured, non-sensitive metadata (error class, tool name, numeric
  exit code/counts, and file:line references) — never raw command arguments,
  stderr text, or user prompt excerpts.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import io
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MAX_TOP_PAGES = 50
MAX_CHILD_PAGES = 20
MAX_CHILD_DEPTH = 3
DEFAULT_DAYS = 7
DEFAULT_RETRY_THRESHOLD = 2
DEFAULT_MARKDOWN_LIMIT = 25

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

REQUIRED_LS_ENV = (
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_CSRF_TOKEN",
    "ANTIGRAVITY_PROJECT_ID",
)

READ_ONLY_INSPECTION_TOOLS = {
    "read_file",
    "view_file",
    "read_board",
    "search_web",
    "grep_search",
    "find_by_name",
    "list_dir",
}

ERROR_STATUSES = {"ERROR", "FAILED", "FAILURE", "TIMEOUT", "TIMED_OUT"}
DENIAL_STATUSES = {"DENIED", "REJECTED", "PERMISSION_DENIED", "BLOCKED", "FORBIDDEN"}
STALLED_STATUSES = ERROR_STATUSES | DENIAL_STATUSES | {"CANCELLED", "CANCELED"}

TIMESTAMP_PREAMBLE_RE = re.compile(
    r"^(?:(?:Created At|Completed At):\s*[^\n]*\n)+",
    re.IGNORECASE,
)
READ_FILE_BODY_RE = re.compile(r"^Showing lines \d+-\d+ of \d+", re.IGNORECASE)
ZERO_EXIT_RE = re.compile(
    r"(?:command exited with code|exited with (?:status|code))\s+0\b",
    re.IGNORECASE,
)
NONZERO_EXIT_RE = re.compile(
    r"(?:command exited with code|exited with (?:status|code))\s+([1-9]\d*)\b",
    re.IGNORECASE,
)
LEADING_TOOL_ERROR_RE = re.compile(
    r"^(?:error(?:\s+executing\s+tool)?\s*:|tool\s+(?:execution\s+)?(?:failed|error)|"
    r"command\s+failed|file\s+not\s+found|no\s+such\s+file|invalid\s+argument|"
    r"failed\s+to\s+)",
    re.IGNORECASE,
)
TRACEBACK_RE = re.compile(r"traceback \(most recent call last\):", re.IGNORECASE)

DENIAL_RE = re.compile(
    r"(?:permission\s+denied|auto[-\s]?denied|user\s+(?:denied|rejected)|"
    r"(?:denied|rejected)\s+by\s+(?:user|policy|sandbox)|"
    r"(?:approval|command|tool|action)\s+denied|"
    r"blocked\s+by\s+(?:policy|sandbox)|sandbox\s+(?:policy|blocked|denied)|"
    r"operation\s+not\s+permitted|\beacces\b|access\s+denied|"
    r"accessdeniedexception|403\s+forbidden|port\s+\d+\s+not\s+allowed|"
    r"\bnot\s+allowed\b)",
    re.IGNORECASE,
)

USER_CORRECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("no,", re.compile(r"(?:^|[\s(])no\s*,|^\s*no[.!](?:\s|$)", re.IGNORECASE)),
    ("nope", re.compile(r"\bnope\b", re.IGNORECASE)),
    ("instead", re.compile(r"\binstead\b", re.IGNORECASE)),
    ("don't", re.compile(r"\b(?:don't|dont|do not)\b", re.IGNORECASE)),
    ("stop", re.compile(r"\bstop\b", re.IGNORECASE)),
    ("wrong", re.compile(r"\bwrong\b", re.IGNORECASE)),
    ("actually", re.compile(r"\bactually\b", re.IGNORECASE)),
    ("revert", re.compile(r"\b(?:revert|undo)\b", re.IGNORECASE)),
    ("not what I asked", re.compile(r"\bnot what i\b", re.IGNORECASE)),
    ("still broken", re.compile(r"\bstill broken\b", re.IGNORECASE)),
    ("why did you", re.compile(r"\bwhy did you\b", re.IGNORECASE)),
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject all 3xx redirects so CSRF tokens can never be forwarded off-origin."""

    def _reject(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP {code} redirect blocked",
            headers,
            fp,
        )

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        return self._reject(req, fp, code, msg, headers)

    def http_error_301(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self._reject(req, fp, code, msg, headers)

    def http_error_302(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self._reject(req, fp, code, msg, headers)

    def http_error_303(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self._reject(req, fp, code, msg, headers)

    def http_error_307(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self._reject(req, fp, code, msg, headers)

    def http_error_308(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self._reject(req, fp, code, msg, headers)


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


def _extract_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("text", "content", "message", "output"):
                    if key in item and item[key]:
                        parts.append(_extract_text(item[key]))
                        break
        return "\n".join(p for p in parts if p)
    if isinstance(value, dict):
        for key in ("message", "text", "content", "output", "stderr", "error"):
            if key in value and value[key]:
                return _extract_text(value[key])
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _extract_internal_target_digest(args: Any) -> str:
    """Compute a non-reversible digest of command/path args for retry-loop grouping ONLY.

    Never emitted to JSON or Markdown.
    """
    if not isinstance(args, dict):
        return ""
    for key in (
        "CommandLine",
        "command",
        "cmd",
        "Path",
        "path",
        "TargetFile",
        "file",
        "url",
        "Url",
        "Uri",
        "query",
        "Query",
    ):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            raw = val.strip()
            if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
                try:
                    unwrapped = json.loads(raw)
                    if isinstance(unwrapped, str):
                        raw = unwrapped
                except json.JSONDecodeError:
                    pass
            normalized = " ".join(raw.strip().split())
            return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return ""


def _safe_conv_id(cid: str) -> bool:
    return bool(cid) and "/" not in cid and "\\" not in cid and ".." not in cid and cid not in (".", "..")


def _build_ls_url(address: str) -> str:
    raw = address.strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise ValueError("ANTIGRAVITY_LS_ADDRESS must be a valid loopback host[:port].")
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError("ANTIGRAVITY_LS_ADDRESS scheme must be http or https.")
        scheme = parsed.scheme.lower()
    else:
        if raw.startswith("//"):
            raise ValueError("ANTIGRAVITY_LS_ADDRESS must not start with '//'.")
        parsed = urllib.parse.urlsplit(f"http://{raw}")
        scheme = "http"

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("ANTIGRAVITY_LS_ADDRESS must not include embedded credentials.")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("ANTIGRAVITY_LS_ADDRESS must not include a path, query, or fragment.")

    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError(
            "ANTIGRAVITY_LS_ADDRESS must target a local loopback host (127.0.0.1, localhost, or [::1])."
        )

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("ANTIGRAVITY_LS_ADDRESS has an invalid port.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("ANTIGRAVITY_LS_ADDRESS port must be between 1 and 65535.")

    host_part = "[::1]" if host == "::1" else host
    netloc = f"{host_part}:{port}" if port is not None else host_part
    return f"{scheme}://{netloc}/product.v1.ConversationService/ListConversations"


def _post_list_conversations(
    url: str,
    csrf_token: str,
    payload: dict[str, Any],
    timeout: float = 15.0,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf_token,
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"ConversationService/ListConversations failed with HTTP {exc.code}. "
            "Redirects and proxies are disabled; refusing to fall back to globbing ~/.gemini/antigravity/brain/*/."
        ) from exc
    except urllib.error.URLError as exc:
        reason_name = type(exc.reason).__name__
        raise RuntimeError(
            f"ConversationService/ListConversations connection failed ({reason_name}). "
            "If blocked by the terminal sandbox, rerun outside the sandbox; "
            "refusing to fall back to globbing ~/.gemini/antigravity/brain/*/."
        ) from exc

    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON from ConversationService/ListConversations: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("Unexpected non-object response from ConversationService/ListConversations.")
    return parsed


def _open_contained_text(
    scope_root: Path,
    rel_parts: tuple[str, ...],
) -> tuple[io.TextIOBase | None, str | None]:
    """Open a file under scope_root enforcing O_NOFOLLOW at every path component below scope_root.

    Returns (text_handle, None) on success, or (None, status) where status is one of:
    'missing', 'symlink_blocked', 'unreadable'.
    """
    if not rel_parts or any(p in ("", ".", "..") or "/" in p or "\\" in p for p in rel_parts):
        return None, "symlink_blocked"

    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)

    # First reject a symlink at scope_root itself.
    try:
        root_lst = os.lstat(scope_root)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "unreadable"
    if stat.S_ISLNK(root_lst.st_mode):
        return None, "symlink_blocked"

    # First verify containment syntactically & via realpath against scope_root.
    root_real = os.path.realpath(scope_root)
    candidate = scope_root.joinpath(*rel_parts)

    # Check lexical components below scope_root for symlinks before opening.
    cur_path = scope_root
    for part in rel_parts:
        cur_path = cur_path / part
        try:
            st = os.lstat(cur_path)
        except FileNotFoundError:
            return None, "missing"
        except OSError:
            return None, "unreadable"
        if stat.S_ISLNK(st.st_mode):
            return None, "symlink_blocked"

    try:
        cand_real = os.path.realpath(candidate)
        if os.path.commonpath([root_real, cand_real]) != root_real:
            return None, "symlink_blocked"
    except ValueError:
        return None, "symlink_blocked"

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
            return None, "non_regular"
        return os.fdopen(file_fd, "r", encoding="utf-8", errors="replace"), None
    except FileNotFoundError:
        return None, "missing"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, "symlink_blocked"
        return None, "unreadable"
    finally:
        if cur_fd is not None:
            try:
                os.close(cur_fd)
            except OSError:
                pass


def _open_explicit_file_nofollow(file_path: Path) -> tuple[io.TextIOBase | None, str | None]:
    """Open an explicitly supplied file path without following a symlink or blocking on a FIFO."""
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)
    try:
        st = os.lstat(file_path)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "unreadable"
    if stat.S_ISLNK(st.st_mode):
        return None, "symlink_blocked"

    parent_fd: int | None = None
    try:
        parent_fd = os.open(file_path.parent, os.O_RDONLY | o_directory)
        file_fd = os.open(file_path.name, os.O_RDONLY | o_nofollow | o_nonblock, dir_fd=parent_fd)
        os.close(parent_fd)
        parent_fd = None
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            os.close(file_fd)
            return None, "non_regular"
        return os.fdopen(file_fd, "r", encoding="utf-8", errors="replace"), None
    except FileNotFoundError:
        return None, "missing"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, "symlink_blocked"
        return None, "unreadable"
    finally:
        if parent_fd is not None:
            try:
                os.close(parent_fd)
            except OSError:
                pass


def _safe_contained_mtime(scope_root: Path, rel_parts: tuple[str, ...]) -> datetime | None:
    cur = scope_root
    for part in rel_parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode):
            return None
    if stat.S_ISREG(st.st_mode):
        return datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
    return None


def _conversation_timestamp(
    conv: dict[str, Any],
    app_data_dir: Path,
    cid: str,
) -> datetime | None:
    state = conv.get("state") if isinstance(conv.get("state"), dict) else {}
    metadata = conv.get("metadata") if isinstance(conv.get("metadata"), dict) else {}
    for raw_ts in (state.get("updateTime"), metadata.get("createTime")):
        parsed = _parse_rfc3339(raw_ts)
        if parsed is not None:
            return parsed
    return _safe_contained_mtime(app_data_dir, ("brain", cid, ".system_generated", "logs", "transcript.jsonl"))


def _within_window(ts: datetime | None, cutoff: datetime | None) -> bool:
    if cutoff is None or ts is None:
        return True
    return ts >= cutoff


def discover_via_ls_api(
    app_data_dir: Path,
    days: int,
    max_pages: int = MAX_TOP_PAGES,
    max_child_pages: int = MAX_CHILD_PAGES,
    max_depth: int = MAX_CHILD_DEPTH,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str], bool]:
    missing = [name for name in REQUIRED_LS_ENV if not os.environ.get(name, "").strip()]
    if missing:
        missing_str = ", ".join(missing)
        raise SystemExit(
            f"error: missing required Antigravity Language Server environment variable(s): {missing_str}.\n"
            "Refusing to glob ~/.gemini/antigravity/brain/*/ directly because brain directories are flat "
            "UUIDs shared across all projects and globbing crosses workspace boundaries.\n"
            "Run inside an Antigravity workspace with LS env vars set, or pass --transcript <path> "
            "or --transcripts-dir <path> for an explicit offline scan."
        )

    ls_address = os.environ["ANTIGRAVITY_LS_ADDRESS"].strip()
    csrf_token = os.environ["ANTIGRAVITY_CSRF_TOKEN"].strip()
    project_id = os.environ["ANTIGRAVITY_PROJECT_ID"].strip()
    try:
        url = _build_ls_url(ls_address)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc

    cutoff = _now_utc() - timedelta(days=days) if days > 0 else None
    discovery_warnings: list[str] = []
    discovery_partial = False

    top_convs: list[dict[str, Any]] = []
    page_token = ""
    seen_tokens: set[str] = set()
    for page_idx in range(max_pages):
        body: dict[str, Any] = {
            "projectId": project_id,
            "pageSize": 100,
            "includeArchived": True,
        }
        if page_token:
            body["pageToken"] = page_token
        resp = _post_list_conversations(url, csrf_token, body)
        batch = resp.get("conversations") or []
        if isinstance(batch, list):
            for item in batch:
                if isinstance(item, dict):
                    top_convs.append(item)
        next_token = resp.get("nextPageToken") or ""
        if not next_token:
            break
        if next_token in seen_tokens:
            discovery_partial = True
            discovery_warnings.append("repeated nextPageToken stopped top-level ListConversations pagination")
            break
        seen_tokens.add(next_token)
        page_token = next_token
        if page_idx == max_pages - 1:
            discovery_partial = True
            discovery_warnings.append(
                f"top-level ListConversations page cap ({max_pages}) reached; older conversations may be omitted"
            )

    # Traverse ALL parents for children regardless of --days, applying lookback cutoff only to inclusion.
    discovered: list[dict[str, Any]] = []
    traversed_ids: set[str] = set()
    included_ids: set[str] = set()
    queue: deque[tuple[str, int]] = deque()

    def _visit(conv: dict[str, Any], depth: int, parent_fallback: str | None = None) -> None:
        nonlocal discovery_partial
        cid = conv.get("id")
        if not isinstance(cid, str) or not _safe_conv_id(cid) or cid in traversed_ids:
            return
        traversed_ids.add(cid)

        if depth < max_depth:
            queue.append((cid, depth + 1))
        else:
            discovery_partial = True
            discovery_warnings.append(
                f"child traversal depth cap ({max_depth}) reached at conversation {cid}"
            )

        ts = _conversation_timestamp(conv, app_data_dir, cid)
        if not _within_window(ts, cutoff):
            return
        if cid in included_ids:
            return
        included_ids.add(cid)

        metadata = conv.get("metadata") if isinstance(conv.get("metadata"), dict) else {}
        state = conv.get("state") if isinstance(conv.get("state"), dict) else {}
        parent_id = metadata.get("parentConversationId") or parent_fallback or None
        rel_parts = ("brain", cid, ".system_generated", "logs", "transcript.jsonl")
        discovered.append(
            {
                "conversation_id": cid,
                "parent_conversation_id": parent_id,
                "run_state": str(state.get("runState") or ""),
                "update_time": ts.isoformat() if ts else None,
                "transcript_path": app_data_dir.joinpath(*rel_parts),
                "scope_root": app_data_dir,
                "rel_parts": rel_parts,
                "open_mode": "contained",
            }
        )

    for conv in top_convs:
        _visit(conv, depth=0)

    while queue:
        parent_cid, depth = queue.popleft()
        child_token = ""
        seen_child_tokens: set[str] = set()
        for cpage_idx in range(max_child_pages):
            cbody: dict[str, Any] = {
                "projectId": project_id,
                "parentConversationId": parent_cid,
                "pageSize": 100,
                "includeArchived": True,
            }
            if child_token:
                cbody["pageToken"] = child_token
            cresp = _post_list_conversations(url, csrf_token, cbody)
            cbatch = cresp.get("conversations") or []
            if isinstance(cbatch, list):
                for child in cbatch:
                    if isinstance(child, dict):
                        _visit(child, depth=depth, parent_fallback=parent_cid)
            next_ctoken = cresp.get("nextPageToken") or ""
            if not next_ctoken:
                break
            if next_ctoken in seen_child_tokens:
                discovery_partial = True
                discovery_warnings.append(
                    f"repeated nextPageToken stopped child pagination for {parent_cid}"
                )
                break
            seen_child_tokens.add(next_ctoken)
            child_token = next_ctoken
            if cpage_idx == max_child_pages - 1:
                discovery_partial = True
                discovery_warnings.append(
                    f"child ListConversations page cap ({max_child_pages}) reached for {parent_cid}"
                )

    scope = {
        "mode": "ls_api",
        "project_id": project_id,
        "days": days,
        "lookback_applied": days > 0,
        "lookback_scope": "ls_api",
        "app_data_dir": str(app_data_dir),
        "discovery_partial": discovery_partial,
    }
    return discovered, scope, discovery_warnings, discovery_partial


def _infer_conv_id(path: Path) -> str:
    parts = path.parts
    if len(parts) >= 4 and parts[-2] == "logs" and parts[-3] == ".system_generated":
        return parts[-4]
    return path.stem


def discover_explicit_targets(
    transcripts: list[str],
    transcripts_dir: str | None,
    days: int,
    app_data_dir: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str], int]:
    discovered: list[dict[str, Any]] = []
    warnings: list[str] = []
    symlink_blocked_during_discovery = 0
    seen_paths: set[str] = set()

    for raw_path in transcripts:
        path = Path(raw_path).expanduser()
        key = os.path.abspath(str(path))
        if key in seen_paths:
            continue
        seen_paths.add(key)
        try:
            lst = os.lstat(path)
        except FileNotFoundError:
            raise SystemExit(f"error: transcript file not found: {path}")
        except OSError:
            discovered.append(
                {
                    "conversation_id": _infer_conv_id(path),
                    "parent_conversation_id": None,
                    "run_state": "",
                    "update_time": None,
                    "transcript_path": path,
                    "scope_root": path.parent,
                    "rel_parts": (path.name,),
                    "open_mode": "explicit_file",
                }
            )
            continue

        if stat.S_ISLNK(lst.st_mode):
            symlink_blocked_during_discovery += 1
            warnings.append(f"symlink_blocked: {path}")
            continue
        if not stat.S_ISREG(lst.st_mode):
            raise SystemExit(f"error: transcript path is not a regular file: {path}")

        mtime = datetime.fromtimestamp(lst.st_mtime, tz=timezone.utc)
        discovered.append(
            {
                "conversation_id": _infer_conv_id(path),
                "parent_conversation_id": None,
                "run_state": "",
                "update_time": mtime.isoformat(),
                "transcript_path": path,
                "scope_root": path.parent,
                "rel_parts": (path.name,),
                "open_mode": "explicit_file",
            }
        )

    if transcripts_dir:
        root = Path(transcripts_dir).expanduser()
        if root.is_symlink() or not root.is_dir():
            raise SystemExit(f"error: transcripts directory not found or is a symlink: {root}")
        cutoff = _now_utc() - timedelta(days=days) if days > 0 else None

        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dp = Path(dirpath)
            # Prune symlinked subdirectories so we never traverse outside root.
            safe_dirs: list[str] = []
            for dname in sorted(dirnames):
                sub = dp / dname
                try:
                    if stat.S_ISLNK(os.lstat(sub).st_mode):
                        symlink_blocked_during_discovery += 1
                        warnings.append(f"symlink_blocked: {sub}")
                        continue
                except OSError:
                    continue
                safe_dirs.append(dname)
            dirnames[:] = safe_dirs

            for fname in sorted(filenames):
                if not fname.endswith(".jsonl"):
                    continue
                fpath = dp / fname
                try:
                    lst = os.lstat(fpath)
                except OSError:
                    continue
                if stat.S_ISLNK(lst.st_mode):
                    symlink_blocked_during_discovery += 1
                    warnings.append(f"symlink_blocked: {fpath}")
                    continue
                if stat.S_ISDIR(lst.st_mode):
                    continue
                if fname == "transcript_full.jsonl":
                    sib = dp / "transcript.jsonl"
                    try:
                        if stat.S_ISREG(os.lstat(sib).st_mode):
                            continue
                    except OSError:
                        pass
                key = os.path.abspath(str(fpath))
                if key in seen_paths:
                    continue
                mtime = datetime.fromtimestamp(lst.st_mtime, tz=timezone.utc)
                if stat.S_ISREG(lst.st_mode) and not _within_window(mtime, cutoff):
                    continue
                seen_paths.add(key)
                rel = fpath.relative_to(root)
                discovered.append(
                    {
                        "conversation_id": _infer_conv_id(fpath),
                        "parent_conversation_id": None,
                        "run_state": "",
                        "update_time": mtime.isoformat(),
                        "transcript_path": fpath,
                        "scope_root": root,
                        "rel_parts": rel.parts,
                        "open_mode": "contained",
                    }
                )

    if transcripts and not transcripts_dir:
        mode = "explicit_files"
        lookback_applied = False
        lookback_scope = "explicit_override"
    elif transcripts_dir and not transcripts:
        mode = "transcripts_dir"
        lookback_applied = days > 0
        lookback_scope = "directory_only"
    else:
        mode = "explicit_mixed"
        lookback_applied = days > 0
        lookback_scope = "mixed"

    scope = {
        "mode": mode,
        "project_id": os.environ.get("ANTIGRAVITY_PROJECT_ID") or None,
        "days": days,
        "lookback_applied": lookback_applied,
        "lookback_scope": lookback_scope,
        "app_data_dir": str(app_data_dir),
        "discovery_partial": False,
    }
    return discovered, scope, warnings, symlink_blocked_during_discovery


def scan_transcript_file(
    conv_meta: dict[str, Any],
    retry_threshold: int = DEFAULT_RETRY_THRESHOLD,
) -> dict[str, Any]:
    cid = conv_meta["conversation_id"]
    tpath: Path = conv_meta["transcript_path"]

    result: dict[str, Any] = {
        "conversation_id": cid,
        "parent_conversation_id": conv_meta.get("parent_conversation_id"),
        "run_state": conv_meta.get("run_state", ""),
        "transcript_path": str(tpath),
        "missing_transcript": False,
        "unreadable_transcript": False,
        "symlink_blocked": False,
        "lines_scanned": 0,
        "malformed_lines": 0,
        "stalled": False,
        "stalled_reason_code": None,
        "stalled_line": None,
        "pending_tool_calls_count": 0,
        "tool_errors": [],
        "permission_denials": [],
        "retry_loops": [],
        "user_corrections": [],
        "failing_tools": Counter(),
        "warnings": [],
    }

    open_mode = conv_meta.get("open_mode", "explicit_file")
    if open_mode == "contained":
        fh, err_state = _open_contained_text(conv_meta["scope_root"], tuple(conv_meta["rel_parts"]))
    else:
        fh, err_state = _open_explicit_file_nofollow(tpath)

    if err_state == "missing":
        result["missing_transcript"] = True
        return result
    if err_state == "symlink_blocked":
        result["symlink_blocked"] = True
        result["warnings"].append(f"symlink_blocked: {tpath}")
        return result
    if err_state == "non_regular":
        result["unreadable_transcript"] = True
        result["warnings"].append(f"non_regular_file: {tpath}")
        return result
    if err_state == "unreadable" or fh is None:
        result["unreadable_transcript"] = True
        result["warnings"].append(f"unreadable_transcript: {tpath}")
        return result

    pending_tool_calls: list[tuple[str | None, str, str]] = []
    streak_key: tuple[str, str] | None = None
    streak_lines: list[int] = []

    last_event_kind: str = ""
    last_status: str = ""
    last_line_no: int = 0

    def flush_streak() -> None:
        nonlocal streak_key, streak_lines
        if streak_key is not None and len(streak_lines) >= retry_threshold:
            tool_name, _digest = streak_key
            start_line = streak_lines[0]
            end_line = streak_lines[-1]
            result["retry_loops"].append(
                {
                    "conversation_id": cid,
                    "line": start_line,
                    "end_line": end_line,
                    "ref": f"{cid}:{start_line}-{end_line}",
                    "transcript_path": str(tpath),
                    "tool": tool_name,
                    "error_class": "consecutive_tool_failures",
                    "count": len(streak_lines),
                }
            )
        streak_key = None
        streak_lines = []

    try:
        with fh:
            for line_no, raw_line in enumerate(fh, start=1):
                if not raw_line.strip():
                    continue
                result["lines_scanned"] += 1
                try:
                    obj = json.loads(raw_line)
                except json.JSONDecodeError:
                    result["malformed_lines"] += 1
                    continue
                if not isinstance(obj, dict):
                    result["malformed_lines"] += 1
                    continue

                source = str(obj.get("source") or "").upper()
                role = str(obj.get("role") or "").lower()
                ev_type = str(obj.get("type") or "").upper()
                status = str(obj.get("status") or "").upper()
                step_index = obj.get("step_index") if isinstance(obj.get("step_index"), int) else None

                content_raw = _extract_text(
                    obj.get("content")
                    if obj.get("content") is not None
                    else (
                        obj.get("text")
                        if obj.get("text") is not None
                        else (
                            obj.get("output")
                            if obj.get("output") is not None
                            else obj.get("message")
                        )
                    )
                )
                stderr_raw = _extract_text(obj.get("stderr"))
                error_raw = _extract_text(obj.get("error"))
                combined_output = "\n".join(p for p in (error_raw, stderr_raw, content_raw) if p)

                # 1. System messages: never flag as user corrections or tool errors.
                if (
                    source == "SYSTEM"
                    or role == "system"
                    or ev_type == "SYSTEM_MESSAGE"
                    or content_raw.lstrip().startswith("The following is a <SYSTEM_MESSAGE>")
                ):
                    continue

                last_line_no = line_no
                last_status = status

                # 2. User messages: detect user-correction markers (emit marker labels ONLY).
                if source == "USER" or role == "user" or ev_type in {"USER_INPUT", "USER_MESSAGE", "USER"}:
                    flush_streak()
                    pending_tool_calls.clear()
                    last_event_kind = "user"
                    matched_markers = [
                        label for label, pat in USER_CORRECTION_PATTERNS if pat.search(content_raw)
                    ]
                    if matched_markers:
                        result["user_corrections"].append(
                            {
                                "conversation_id": cid,
                                "line": line_no,
                                "step_index": step_index,
                                "ref": f"{cid}:{line_no}",
                                "transcript_path": str(tpath),
                                "error_class": "user_correction",
                                "markers": matched_markers,
                            }
                        )
                    continue

                # 3. Model / planner responses (may queue tool_calls).
                if ev_type == "PLANNER_RESPONSE" or isinstance(obj.get("tool_calls"), list):
                    pending_tool_calls.clear()
                    tool_calls = obj.get("tool_calls")
                    if isinstance(tool_calls, list) and tool_calls:
                        for tc in tool_calls:
                            if isinstance(tc, dict):
                                call_id_raw = tc.get("call_id") or tc.get("tool_call_id") or tc.get("id")
                                call_id = str(call_id_raw).strip() if isinstance(call_id_raw, str) and call_id_raw.strip() else None
                                tname = str(tc.get("name") or tc.get("tool") or "unknown_tool")
                                tdigest = _extract_internal_target_digest(tc.get("args") or tc.get("arguments"))
                                pending_tool_calls.append((call_id, tname, tdigest))
                        last_event_kind = "planner_with_tools"
                    else:
                        flush_streak()
                        last_event_kind = "planner_final"
                    if status in ERROR_STATUSES or error_raw.strip():
                        result["tool_errors"].append(
                            {
                                "conversation_id": cid,
                                "line": line_no,
                                "step_index": step_index,
                                "ref": f"{cid}:{line_no}",
                                "transcript_path": str(tpath),
                                "tool": "planner",
                                "error_class": "planner_error",
                                "exit_code": None,
                            }
                        )
                        result["failing_tools"]["planner"] += 1
                        last_event_kind = "tool_failure"
                    continue

                # 4. Tool results / executions.
                is_tool_event = (
                    ev_type
                    in {
                        "GENERIC",
                        "TOOL_RESULT",
                        "TOOL_RESPONSE",
                        "RUN_COMMAND",
                        "TOOL_ERROR",
                        "ERROR",
                        "PERMISSION_DENIED",
                        "DENIED",
                    }
                    or source == "TOOL"
                    or role == "tool"
                    or any(k in obj for k in ("tool", "tool_name", "exit_code", "return_code", "returncode", "is_error"))
                    or bool(pending_tool_calls)
                )
                if not is_tool_event:
                    continue

                res_call_id_raw = obj.get("call_id") or obj.get("tool_call_id") or obj.get("id")
                res_call_id = str(res_call_id_raw).strip() if isinstance(res_call_id_raw, str) and res_call_id_raw.strip() else None
                explicit_tool = str(obj.get("tool") or obj.get("tool_name") or obj.get("name") or "").strip()
                explicit_digest = _extract_internal_target_digest(obj)

                matched_entry: tuple[str | None, str, str] | None = None
                if res_call_id and pending_tool_calls:
                    for p_idx, entry in enumerate(pending_tool_calls):
                        if entry[0] == res_call_id:
                            matched_entry = pending_tool_calls.pop(p_idx)
                            break
                if matched_entry is None and explicit_tool and pending_tool_calls:
                    for p_idx, entry in enumerate(pending_tool_calls):
                        if entry[1] == explicit_tool:
                            matched_entry = pending_tool_calls.pop(p_idx)
                            break
                if matched_entry is None and not res_call_id and not explicit_tool and pending_tool_calls:
                    matched_entry = pending_tool_calls.pop(0)

                if matched_entry is not None:
                    _, queued_tool, queued_digest = matched_entry
                    tool_name = explicit_tool or queued_tool
                    target_digest = explicit_digest or queued_digest
                elif explicit_tool:
                    tool_name = explicit_tool
                    target_digest = explicit_digest
                else:
                    tool_name = "run_command" if ev_type == "RUN_COMMAND" else "unknown_tool"
                    target_digest = explicit_digest

                stripped_content = TIMESTAMP_PREAMBLE_RE.sub("", content_raw or "").lstrip()
                is_read_file_body = (
                    tool_name.lower() in READ_ONLY_INSPECTION_TOOLS
                    and bool(READ_FILE_BODY_RE.match(stripped_content))
                )

                exit_code_val: int | None = None
                for ec_key in ("exit_code", "return_code", "returncode"):
                    val = obj.get(ec_key)
                    if isinstance(val, int) and not isinstance(val, bool):
                        exit_code_val = val
                        break

                has_explicit_zero_exit = exit_code_val == 0 or (
                    exit_code_val is None and bool(ZERO_EXIT_RE.match(stripped_content))
                )
                if exit_code_val is None and not has_explicit_zero_exit and not is_read_file_body:
                    m_ec = NONZERO_EXIT_RE.search(stripped_content) or NONZERO_EXIT_RE.search(stderr_raw)
                    if m_ec:
                        exit_code_val = int(m_ec.group(1))

                has_explicit_error_flag = (
                    ev_type in {"TOOL_ERROR", "ERROR"}
                    or status in ERROR_STATUSES
                    or obj.get("is_error") is True
                    or obj.get("ok") is False
                    or obj.get("success") is False
                    or (exit_code_val is not None and exit_code_val != 0)
                    or bool(error_raw.strip())
                )

                # Check permission denial first so denials stay cleanly categorized.
                is_inspection_tool = tool_name.lower() in READ_ONLY_INSPECTION_TOOLS
                denial_class: str | None = None
                if status in DENIAL_STATUSES:
                    denial_class = "status_denied"
                elif ev_type in {"PERMISSION_DENIED", "DENIED"}:
                    denial_class = "type_denied"
                elif has_explicit_zero_exit and not has_explicit_error_flag:
                    denial_class = None
                elif is_read_file_body:
                    if error_raw.strip() and DENIAL_RE.search(error_raw):
                        denial_class = "policy_or_permission_denied"
                elif is_inspection_tool and not has_explicit_error_flag:
                    head_text = stripped_content[:240]
                    if LEADING_TOOL_ERROR_RE.match(head_text) and DENIAL_RE.search(head_text):
                        denial_class = "policy_or_permission_denied"
                else:
                    if combined_output and DENIAL_RE.search(combined_output):
                        denial_class = "policy_or_permission_denied"

                error_class: str | None = None
                if denial_class is None:
                    if ev_type in {"TOOL_ERROR", "ERROR"}:
                        error_class = "tool_error_type"
                    elif exit_code_val is not None and exit_code_val != 0:
                        error_class = "nonzero_exit"
                    elif status in ERROR_STATUSES:
                        error_class = "status_error"
                    elif obj.get("is_error") is True or obj.get("ok") is False or obj.get("success") is False:
                        error_class = "explicit_error_flag"
                    elif error_raw.strip():
                        error_class = "explicit_error_field"
                    elif not is_read_file_body and not has_explicit_zero_exit:
                        if LEADING_TOOL_ERROR_RE.match(stripped_content):
                            error_class = "leading_error"
                        elif not is_inspection_tool and TRACEBACK_RE.search(combined_output):
                            error_class = "traceback"

                if denial_class is not None or error_class is not None:
                    bucket = "permission_denials" if denial_class is not None else "tool_errors"
                    result[bucket].append(
                        {
                            "conversation_id": cid,
                            "line": line_no,
                            "step_index": step_index,
                            "ref": f"{cid}:{line_no}",
                            "transcript_path": str(tpath),
                            "tool": tool_name,
                            "error_class": denial_class or error_class,
                            "exit_code": exit_code_val,
                        }
                    )
                    result["failing_tools"][tool_name] += 1
                    last_event_kind = "tool_failure"

                    key = (tool_name, target_digest)
                    if streak_key == key:
                        streak_lines.append(line_no)
                    else:
                        flush_streak()
                        streak_key = key
                        streak_lines = [line_no]
                else:
                    flush_streak()
                    last_event_kind = "tool_success"
    except (OSError, UnicodeDecodeError):
        result["unreadable_transcript"] = True
        result["warnings"].append(f"unreadable_transcript: {tpath}")
        return result

    flush_streak()

    # Detect stalled / abandoned runs (including partial tool batches with remaining pending calls).
    run_state = result["run_state"]
    update_dt = _parse_rfc3339(conv_meta.get("update_time"))
    current_conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    is_active_running = (
        run_state == "RUN_STATE_RUNNING"
        and update_dt is not None
        and (_now_utc() - update_dt) <= timedelta(hours=1)
    )
    if run_state == "RUN_STATE_CANCELLING":
        result["stalled"] = True
        result["stalled_reason_code"] = "run_state_cancelling"
        result["stalled_line"] = last_line_no or None
    elif (
        run_state == "RUN_STATE_RUNNING"
        and update_dt is not None
        and (_now_utc() - update_dt) > timedelta(hours=1)
    ):
        result["stalled"] = True
        result["stalled_reason_code"] = "run_state_running_stale"
        result["stalled_line"] = last_line_no or None
    elif not is_active_running and (last_status in STALLED_STATUSES or last_event_kind == "tool_failure"):
        result["stalled"] = True
        result["stalled_reason_code"] = "unresolved_failure"
        result["stalled_line"] = last_line_no or None
        result["pending_tool_calls_count"] = len(pending_tool_calls)
    elif not is_active_running and cid != current_conv_id and pending_tool_calls:
        result["stalled"] = True
        result["stalled_reason_code"] = "unreturned_tool_calls"
        result["stalled_line"] = last_line_no or None
        result["pending_tool_calls_count"] = len(pending_tool_calls)

    return result


def build_report(
    discovered: list[dict[str, Any]],
    scope: dict[str, Any],
    discovery_warnings: list[str] | None = None,
    discovery_partial: bool = False,
    pre_warnings: list[str] | None = None,
    pre_symlink_blocked: int = 0,
    retry_threshold: int = DEFAULT_RETRY_THRESHOLD,
) -> dict[str, Any]:
    conv_summaries: list[dict[str, Any]] = []
    tool_errors: list[dict[str, Any]] = []
    permission_denials: list[dict[str, Any]] = []
    retry_loops: list[dict[str, Any]] = []
    user_corrections: list[dict[str, Any]] = []
    stalled_runs: list[dict[str, Any]] = []
    failing_tools: Counter[str] = Counter()

    warnings: list[str] = list(pre_warnings or [])
    d_warnings: list[str] = list(discovery_warnings or [])

    missing_transcripts = 0
    unreadable_transcripts = 0
    symlink_blocked = pre_symlink_blocked
    malformed_lines = 0
    scanned_count = 0

    for conv_meta in discovered:
        scanned = scan_transcript_file(conv_meta, retry_threshold=retry_threshold)
        if scanned["missing_transcript"]:
            missing_transcripts += 1
        elif scanned["symlink_blocked"]:
            symlink_blocked += 1
        elif scanned["unreadable_transcript"]:
            unreadable_transcripts += 1
        else:
            scanned_count += 1

        warnings.extend(scanned["warnings"])
        malformed_lines += scanned["malformed_lines"]
        tool_errors.extend(scanned["tool_errors"])
        permission_denials.extend(scanned["permission_denials"])
        retry_loops.extend(scanned["retry_loops"])
        user_corrections.extend(scanned["user_corrections"])
        failing_tools.update(scanned["failing_tools"])
        if scanned["stalled"]:
            stalled_runs.append(
                {
                    "conversation_id": scanned["conversation_id"],
                    "transcript_path": scanned["transcript_path"],
                    "reason_code": scanned["stalled_reason_code"],
                    "line": scanned["stalled_line"],
                    "pending_tool_calls": scanned["pending_tool_calls_count"],
                }
            )
        conv_summaries.append(
            {
                "conversation_id": scanned["conversation_id"],
                "parent_conversation_id": scanned["parent_conversation_id"],
                "run_state": scanned["run_state"],
                "transcript_path": scanned["transcript_path"],
                "missing_transcript": scanned["missing_transcript"],
                "unreadable_transcript": scanned["unreadable_transcript"],
                "symlink_blocked": scanned["symlink_blocked"],
                "lines_scanned": scanned["lines_scanned"],
                "malformed_lines": scanned["malformed_lines"],
                "stalled": scanned["stalled"],
                "stalled_reason_code": scanned["stalled_reason_code"],
                "counts": {
                    "tool_errors": len(scanned["tool_errors"]),
                    "permission_denials": len(scanned["permission_denials"]),
                    "retry_loops": len(scanned["retry_loops"]),
                    "user_corrections": len(scanned["user_corrections"]),
                },
            }
        )

    top_failing = [
        {"tool": tool, "count": count}
        for tool, count in failing_tools.most_common(10)
    ]

    return {
        "schema_version": 2,
        "generated_at": _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scope": scope,
        "discovery_partial": discovery_partial,
        "discovery_warnings": d_warnings,
        "warnings": warnings,
        "summary": {
            "conversations_discovered": len(discovered),
            "conversations_scanned": scanned_count,
            "missing_transcripts": missing_transcripts,
            "unreadable_transcripts": unreadable_transcripts,
            "symlink_blocked": symlink_blocked,
            "malformed_lines": malformed_lines,
            "tool_errors": len(tool_errors),
            "permission_denials": len(permission_denials),
            "retry_loops": len(retry_loops),
            "user_corrections": len(user_corrections),
            "stalled_runs": len(stalled_runs),
        },
        "top_failing_tools": top_failing,
        "conversations": conv_summaries,
        "findings": {
            "tool_errors": tool_errors,
            "permission_denials": permission_denials,
            "retry_loops": retry_loops,
            "user_corrections": user_corrections,
            "stalled_runs": stalled_runs,
        },
    }


def render_markdown(report: dict[str, Any], limit: int = DEFAULT_MARKDOWN_LIMIT) -> str:
    s = report["summary"]
    scope = report["scope"]
    findings = report["findings"]

    lookback_scope = scope.get("lookback_scope", "")
    if lookback_scope == "explicit_override" or scope["mode"] == "explicit_files":
        lookback_str = "Lookback: N/A (explicit --transcript override)"
    elif lookback_scope == "mixed" or scope["mode"] == "explicit_mixed":
        if scope.get("lookback_applied", True):
            lookback_str = f"Lookback: {scope['days']}d (directory scan; explicit --transcript files bypass lookback)"
        else:
            lookback_str = "Lookback: disabled (--days 0; explicit --transcript files bypass lookback)"
    elif not scope.get("lookback_applied", True):
        lookback_str = "Lookback: disabled (--days 0)"
    else:
        lookback_str = f"Lookback: `{scope['days']}` day(s)"

    lines: list[str] = [
        "# Transcript Healthcheck Report",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Scope:** `{scope['mode']}`"
        + (f" (project `{scope['project_id']}`)" if scope.get("project_id") else ""),
        f"- **{lookback_str}**",
        f"- **Conversations:** {s['conversations_scanned']} scanned / {s['conversations_discovered']} discovered"
        + (f" ({s['missing_transcripts']} missing)" if s["missing_transcripts"] else "")
        + (f" ({s['unreadable_transcripts']} unreadable)" if s["unreadable_transcripts"] else "")
        + (f" ({s['symlink_blocked']} symlink blocked)" if s["symlink_blocked"] else ""),
        f"- **Malformed JSONL lines tolerated:** {s['malformed_lines']}",
        "- **Privacy:** Structured metadata only (tool name, error class, counts, and `conversationId:line` refs; no raw command args, stderr, or user text).",
        "",
    ]

    if report.get("discovery_partial") or report.get("discovery_warnings"):
        lines.append("## Discovery Warnings (Partial Scan)")
        lines.append("")
        for w in report.get("discovery_warnings", []):
            lines.append(f"- {_md_escape(w)}")
        lines.append("")

    if report.get("warnings"):
        lines.append("## Scan Warnings")
        lines.append("")
        for w in report["warnings"][:limit]:
            lines.append(f"- `{_md_escape(w)}`")
        if len(report["warnings"]) > limit:
            lines.append(f"- _...and {len(report['warnings']) - limit} more._")
        lines.append("")

    lines.extend(
        [
            "| Signal | Count |",
            "| :--- | ---: |",
            f"| Retry Loops | {s['retry_loops']} |",
            f"| Permission Denials | {s['permission_denials']} |",
            f"| Tool Errors | {s['tool_errors']} |",
            f"| User Corrections | {s['user_corrections']} |",
            f"| Stalled / Abandoned Runs | {s['stalled_runs']} |",
            "",
        ]
    )

    if report["top_failing_tools"]:
        lines.append("## Top Failing Tools")
        lines.append("")
        for item in report["top_failing_tools"]:
            lines.append(f"- `{item['tool']}`: {item['count']} failure(s)")
        lines.append("")

    def _emit_section(title: str, items: list[dict[str, Any]], fmt_item: Any) -> None:
        lines.append(f"## {title} ({len(items)})")
        lines.append("")
        if not items:
            lines.append("_None detected._")
            lines.append("")
            return
        for item in items[:limit]:
            lines.append(fmt_item(item))
        if len(items) > limit:
            lines.append(f"- _...and {len(items) - limit} more (use `--format json` for full list)._")
        lines.append("")

    _emit_section(
        "Retry Loops",
        findings["retry_loops"],
        lambda x: (
            f"- `{x['ref']}` — `{_md_escape(x['tool'])}` failed **{x['count']}x** consecutively "
            f"(`{x['error_class']}`)"
        ),
    )
    _emit_section(
        "Permission Denials",
        findings["permission_denials"],
        lambda x: (
            f"- `{x['ref']}` — `{_md_escape(x['tool'])}` (`{x['error_class']}`"
            + (f", exit={x['exit_code']}" if x.get("exit_code") is not None else "")
            + ")"
        ),
    )
    _emit_section(
        "Tool Errors",
        findings["tool_errors"],
        lambda x: (
            f"- `{x['ref']}` — `{_md_escape(x['tool'])}` (`{x['error_class']}`"
            + (f", exit={x['exit_code']}" if x.get("exit_code") is not None else "")
            + ")"
        ),
    )
    _emit_section(
        "User Corrections",
        findings["user_corrections"],
        lambda x: f"- `{x['ref']}` — markers `{', '.join(x['markers'])}`",
    )
    _emit_section(
        "Stalled / Abandoned Runs",
        findings["stalled_runs"],
        lambda x: (
            f"- `{x['conversation_id']}` — `{x['reason_code']}`"
            + (f" at line {x['line']}" if x.get("line") else "")
            + (f" ({x['pending_tool_calls']} pending tool call(s))" if x.get("pending_tool_calls") else "")
        ),
    )

    lines.append("## Conversations Scanned")
    lines.append("")
    if not report["conversations"]:
        lines.append("_No conversations matched the scope._")
    else:
        lines.append("| Conversation | Parent | Lines | Malformed | Errors | Denials | Loops | Corrections |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for c in report["conversations"]:
            cnt = c["counts"]
            parent = c["parent_conversation_id"] or "-"
            lines.append(
                f"| `{c['conversation_id']}` | `{parent}` | {c['lines_scanned']} | "
                f"{c['malformed_lines']} | {cnt['tool_errors']} | {cnt['permission_denials']} | "
                f"{cnt['retry_loops']} | {cnt['user_corrections']} |"
            )
    lines.append("")
    return "\n".join(lines)


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {value!r}") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must be >= 0")
    return parsed


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {value!r}") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be > 0")
    return parsed


def build_arg_parser() -> argparse.ArgumentParser:
    default_app_data = os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or str(
        Path.home() / ".gemini" / "antigravity"
    )
    parser = argparse.ArgumentParser(
        prog="scan-transcripts.py",
        description=(
            "Scan workspace-scoped Antigravity transcripts for tool errors, permission denials, "
            "retry loops, user corrections, and stalled runs. Emits non-sensitive metadata only "
            "and never globs ~/.gemini/antigravity/brain/*/."
        ),
    )
    parser.add_argument(
        "--days",
        type=_non_negative_int,
        default=DEFAULT_DAYS,
        help="Lookback window in days (default: 7; 0 disables age filter; ignored for explicit --transcript).",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    parser.add_argument(
        "--app-data-dir",
        default=default_app_data,
        help="Antigravity app data dir (default: $ANTIGRAVITY_APP_DATA_DIR or ~/.gemini/antigravity).",
    )
    parser.add_argument(
        "--transcript",
        action="append",
        default=[],
        help="Explicit transcript JSONL file to scan (repeatable; bypasses LS API for offline/testing).",
    )
    parser.add_argument(
        "--transcripts-dir",
        default=None,
        help="Explicit workspace-scoped directory of transcripts to scan (bypasses LS API for testing).",
    )
    parser.add_argument(
        "--max-pages",
        type=_positive_int,
        default=MAX_TOP_PAGES,
        help=f"Maximum top-level ListConversations pages to fetch (default: {MAX_TOP_PAGES}).",
    )
    parser.add_argument(
        "--max-child-pages",
        type=_positive_int,
        default=MAX_CHILD_PAGES,
        help=f"Maximum child ListConversations pages per parent (default: {MAX_CHILD_PAGES}).",
    )
    parser.add_argument(
        "--max-depth",
        type=_positive_int,
        default=MAX_CHILD_DEPTH,
        help=f"Maximum parent->child traversal depth (default: {MAX_CHILD_DEPTH}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    app_data_dir = Path(args.app_data_dir).expanduser()

    try:
        if args.transcript or args.transcripts_dir:
            discovered, scope, pre_warnings, pre_symlink_blocked = discover_explicit_targets(
                transcripts=args.transcript,
                transcripts_dir=args.transcripts_dir,
                days=args.days,
                app_data_dir=app_data_dir,
            )
            discovery_warnings: list[str] = []
            discovery_partial = False
        else:
            discovered, scope, discovery_warnings, discovery_partial = discover_via_ls_api(
                app_data_dir=app_data_dir,
                days=args.days,
                max_pages=args.max_pages,
                max_child_pages=args.max_child_pages,
                max_depth=args.max_depth,
            )
            pre_warnings = []
            pre_symlink_blocked = 0
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    report = build_report(
        discovered=discovered,
        scope=scope,
        discovery_warnings=discovery_warnings,
        discovery_partial=discovery_partial,
        pre_warnings=pre_warnings,
        pre_symlink_blocked=pre_symlink_blocked,
    )
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
