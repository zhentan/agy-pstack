#!/usr/bin/env python3
"""Cross-project nightly transcript scanner, secret redactor, and telemetry sink (stdlib only).

Security & privacy defaults:
- NEVER globs ~/.gemini/antigravity/brain/*/ directly.
- Discovers eligible workspace projectIds from ~/.gemini/config/projects/*.json
  filtered to --projects-root while excluding benchmarks/results, blind-judge-inbox,
  hidden dot-dirs (.pstack-evolve, .worktrees, .archive, etc.), /tmp, and --memory-dir.
- Queries ConversationService/ListConversations strictly on loopback, bypassing env
  proxies, rejecting all 3xx redirects, and never reflecting HTTP error bodies.
- Enforces open-time symlink containment (O_NOFOLLOW + dir_fd traversal).
- Passes every extracted user snippet through redact_secrets(), and writes strictly
  aggregate numeric counts (zero prose/secrets) to daily_telemetry.jsonl.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import io
import json
import math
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

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
MAX_PROJECT_JSON_BYTES = 1 * 1024 * 1024
MAX_TRANSCRIPT_BYTES = 8 * 1024 * 1024
MAX_INBOX_BYTES = 256 * 1024
MAX_SNIPPETS_PER_CONV = 3
MAX_SNIPPET_CHARS = 240
AUDIT_SPIKE_THRESHOLD = 4
DEFAULT_PROJECTS_ROOT = Path.home() / "Projects"
DEFAULT_MEMORY_DIR = Path(
    os.environ.get("PSTACK_MEMORY_DIR", str(DEFAULT_PROJECTS_ROOT / ".pstack-evolve" / "memory"))
)
DEFAULT_PROJECTS_CONFIG_DIR = Path.home() / ".gemini" / "config" / "projects"
DEFAULT_APP_DATA_DIR = Path.home() / ".gemini" / "antigravity"
DEFAULT_ROUTINE_ID = "pstack-evolve-dream"

ERROR_STATUSES = {"ERROR", "FAILED", "FAILURE", "TIMEOUT", "TIMED_OUT"}
DENIAL_STATUSES = {"DENIED", "REJECTED", "PERMISSION_DENIED", "BLOCKED", "FORBIDDEN"}
STALLED_STATUSES = ERROR_STATUSES | DENIAL_STATUSES | {"CANCELLED", "CANCELED"}

NONZERO_EXIT_RE = re.compile(
    r"(?:command exited with code|exited with (?:status|code))\s+([1-9]\d*)\b",
    re.IGNORECASE,
)
TIMESTAMP_PREAMBLE_RE = re.compile(r"^(?:(?:Created At|Completed At):\s*[^\n]*\n)+", re.IGNORECASE)
READ_FILE_BODY_RE = re.compile(r"^Showing lines \d+-\d+ of \d+", re.IGNORECASE)
READ_ONLY_TOOLS = frozenset({"read_file", "view_file", "read_board", "grep_search", "find_by_name", "list_dir"})
DENIAL_RE = re.compile(
    r"(?:permission\s+denied|auto[-\s]?denied|access\s+denied|operation\s+not\s+permitted|"
    r"\b403\s+forbidden\b|blocked\s+by\s+(?:policy|sandbox))",
    re.IGNORECASE,
)
CODEX_EXEC_RE = re.compile(r"\bcodex(?:-[a-z0-9_-]+)?(?:\s+\S+){0,2}\s+exec\b", re.IGNORECASE)
EXCLUDED_TITLE_RE = re.compile(r"(?:^bench\s+|pstack-evolve-dream)", re.IGNORECASE)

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

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(https?://[^/\s:@]+:)[^@\s/]+(@)"),
    re.compile(r'(?i)(["\']?x-(?:antigravity|codeium)-csrf-token["\']?\s*[:=]\s*["\']?)[^"\'\s`,;]+'),
    re.compile(
        r'(?i)(["\']?(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|token)["\']?\s*[:=]\s*)"[^"\n]*"'
    ),
    re.compile(
        r"(?i)([\"']?(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|token)[\"']?\s*[:=]\s*)'[^'\n]*'"
    ),
    re.compile(
        r'(?i)(\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|token)\s*[:=]\s*)[^\s"\'`,;]+'
    ),
)
_HIGH_ENTROPY_CANDIDATE_RE = re.compile(r"(?<![/\\A-Za-z0-9._-])[A-Za-z0-9+/=_-]{32,}(?![/\\A-Za-z0-9._-])")


def _shannon_entropy(token: str) -> float:
    counts = Counter(token)
    length = len(token)
    if length == 0:
        return 0.0
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _is_likely_secret_token(token: str) -> bool:
    if len(token) < 32 or "/" in token or "." in token:
        return False
    has_upper = any(c.isupper() for c in token)
    has_lower = any(c.islower() for c in token)
    has_digit = any(c.isdigit() for c in token)
    classes = int(has_upper) + int(has_lower) + int(has_digit)
    if classes < 2:
        return False
    return _shannon_entropy(token) >= 4.0


def redact_secrets(text: str) -> str:
    """Scrub API keys, JWTs, Bearer/CSRF tokens, URL creds, PEM keys, JSON/quoted assignments, and high-entropy secrets."""
    cleaned = _PEM_BLOCK_RE.sub("[REDACTED]", text)
    for pat in _SECRET_PATTERNS:
        if pat.groups == 2:
            cleaned = pat.sub(r"\1[REDACTED]\2", cleaned)
        elif pat.groups == 1:
            if pat.pattern.endswith('"[^"\\n]*"'):
                cleaned = pat.sub(r'\1"[REDACTED]"', cleaned)
            elif pat.pattern.endswith("'[^'\\n]*'"):
                cleaned = pat.sub(r"\1'[REDACTED]'", cleaned)
            else:
                cleaned = pat.sub(r"\1[REDACTED]", cleaned)
        else:
            cleaned = pat.sub("[REDACTED]", cleaned)

    def _scrub_entropy(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok == "[REDACTED]":
            return tok
        return "[REDACTED]" if _is_likely_secret_token(tok) else tok

    cleaned = _HIGH_ENTROPY_CANDIDATE_RE.sub(_scrub_entropy, cleaned)
    return cleaned


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def _reject(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        raise urllib.error.HTTPError(req.full_url, code, f"HTTP {code} redirect blocked", headers, fp)

    redirect_request = http_error_301 = http_error_302 = http_error_303 = http_error_307 = http_error_308 = _reject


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
        raise ValueError("ANTIGRAVITY_LS_ADDRESS must not include credentials.")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("ANTIGRAVITY_LS_ADDRESS must not include a path, query, or fragment.")
    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError(f"ANTIGRAVITY_LS_ADDRESS must be loopback, got {host!r}")
    port = parsed.port
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("ANTIGRAVITY_LS_ADDRESS port out of range.")
    host_part = "[::1]" if host == "::1" else host
    netloc = f"{host_part}:{port}" if port is not None else host_part
    return f"{scheme}://{netloc}/product.v1.ConversationService/ListConversations"


def _post_list_conversations(
    url: str,
    csrf_token: str,
    payload: dict[str, Any],
    timeout: float = 15.0,
) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf_token,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:
            pass
        raise RuntimeError(
            f"ListConversations failed with HTTP {exc.code} (redirects and proxies disabled)."
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"ListConversations connection failed ({type(exc.reason).__name__})."
        ) from exc
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"ListConversations I/O error ({type(exc).__name__}).") from exc
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON from ListConversations: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("ListConversations returned non-object JSON.")
    return parsed


def _open_contained_binary(
    scope_root: Path,
    rel_parts: tuple[str, ...],
) -> tuple[io.BufferedReader | None, str | None]:
    if not rel_parts or any(p in ("", ".", "..") or "/" in p or "\\" in p for p in rel_parts):
        return None, "symlink_blocked"
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_directory = getattr(os, "O_DIRECTORY", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)

    try:
        if stat.S_ISLNK(os.lstat(scope_root).st_mode):
            return None, "symlink_blocked"
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "unreadable"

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

    cur_fd: int | None = None
    try:
        cur_fd = os.open(scope_root, os.O_RDONLY | o_directory | o_nofollow)
        for part in rel_parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | o_directory | o_nofollow, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = nxt
        file_fd = os.open(rel_parts[-1], os.O_RDONLY | o_nofollow | o_nonblock, dir_fd=cur_fd)
        os.close(cur_fd)
        cur_fd = None
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            os.close(file_fd)
            return None, "unreadable"
        return os.fdopen(file_fd, "rb"), None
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


def _file_uri_to_path(uri: str) -> Path | None:
    if not isinstance(uri, str) or not uri.startswith("file://"):
        return None
    parsed = urllib.parse.urlsplit(uri)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        return None
    local = urllib.parse.unquote(parsed.path)
    if not local or "\x00" in local:
        return None
    return Path(os.path.abspath(local))


def _extract_project_paths(data: dict[str, Any]) -> list[Path]:
    out: list[Path] = []
    pr = data.get("projectResources")
    if not isinstance(pr, dict):
        return out
    resources = pr.get("resources")
    if not isinstance(resources, list):
        return out
    for item in resources:
        if not isinstance(item, dict):
            continue
        candidates: list[Any] = [item.get("folderUri"), item.get("workspaceUri")]
        gf = item.get("gitFolder")
        if isinstance(gf, dict):
            candidates.append(gf.get("folderUri"))
        for raw_uri in candidates:
            p = _file_uri_to_path(raw_uri) if isinstance(raw_uri, str) else None
            if p is not None:
                out.append(p)
    return out


def _classify_workspace_path(path: Path, projects_root: Path, memory_dir: Path) -> tuple[bool, str]:
    """Return (eligible, reason) for a candidate project workspace path."""
    p_abs = Path(os.path.abspath(str(path)))
    proot = Path(os.path.abspath(str(projects_root)))
    mdir = Path(os.path.abspath(str(memory_dir)))

    posix = p_abs.as_posix()
    proot_posix = proot.as_posix()
    proot_is_ephemeral = any(
        proot_posix == e or proot_posix.startswith(e + "/") for e in ("/tmp", "/var/tmp", "/dev/shm")
    )
    if not proot_is_ephemeral:
        for ephem in ("/tmp", "/var/tmp", "/dev/shm"):
            if posix == ephem or posix.startswith(ephem + "/"):
                return False, "ephemeral_path"

    if p_abs == mdir or mdir in p_abs.parents:
        return False, "memory_dir"

    if "/benchmarks/results/" in posix or posix.endswith("/benchmarks/results") or "blind-judge-inbox" in posix:
        return False, "benchmark_artifact"

    if p_abs == proot:
        return True, "projects_root"

    if proot not in p_abs.parents:
        if any(posix == e or posix.startswith(e + "/") for e in ("/tmp", "/var/tmp", "/dev/shm")):
            return False, "ephemeral_path"
        return False, "outside_projects_root"

    rel = p_abs.relative_to(proot)
    if rel.parts and rel.parts[0].startswith("."):
        return False, f"hidden_dir:{rel.parts[0]}"

    return True, "included"


def discover_workspace_projects(
    projects_dir: Path = DEFAULT_PROJECTS_CONFIG_DIR,
    projects_root: Path = DEFAULT_PROJECTS_ROOT,
    memory_dir: Path = DEFAULT_MEMORY_DIR,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Discover eligible projectIds under projects_root from ~/.gemini/config/projects/*.json."""
    included: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    if not projects_dir.is_dir() or projects_dir.is_symlink():
        return included, excluded

    for entry in sorted(projects_dir.iterdir()):
        if not entry.name.endswith(".json"):
            continue
        fh, err = _open_contained_binary(projects_dir, (entry.name,))
        if err is not None or fh is None:
            excluded.append({"project_id": entry.stem, "reason": f"unreadable:{err}"})
            continue
        try:
            with fh:
                raw = fh.read(MAX_PROJECT_JSON_BYTES + 1)
            if len(raw) > MAX_PROJECT_JSON_BYTES:
                excluded.append({"project_id": entry.stem, "reason": "oversized_json"})
                continue
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            excluded.append({"project_id": entry.stem, "reason": "invalid_json"})
            continue
        if not isinstance(data, dict):
            excluded.append({"project_id": entry.stem, "reason": "non_object_json"})
            continue

        pid = str(data.get("id") or entry.stem)
        name = str(data.get("name") or pid)
        paths = _extract_project_paths(data)
        if not paths:
            excluded.append({"project_id": pid, "name": name, "reason": "no_resources"})
            continue

        matched_paths: list[str] = []
        exclude_reasons: list[str] = []
        for p in paths:
            ok, reason = _classify_workspace_path(p, projects_root, memory_dir)
            if ok:
                matched_paths.append(str(p))
            else:
                exclude_reasons.append(reason)

        if matched_paths and not any(r in ("memory_dir", "benchmark_artifact") for r in exclude_reasons):
            included.append({"project_id": pid, "name": name, "paths": matched_paths})
        else:
            excluded.append(
                {
                    "project_id": pid,
                    "name": name,
                    "reason": exclude_reasons[0] if exclude_reasons else "excluded",
                }
            )
    return included, excluded


def _extract_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            t = _extract_text(item)
            if t:
                parts.append(t)
        return "\n".join(parts)
    if isinstance(val, dict):
        for k in ("text", "content", "message", "output", "stderr", "error"):
            if k in val and val[k]:
                return _extract_text(val[k])
        return json.dumps(val, ensure_ascii=False)
    return str(val)


def _command_digest(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    for k in ("CommandLine", "command", "cmd", "Path", "path", "TargetFile", "file"):
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            norm = " ".join(v.strip().split())
            return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return ""


def _parse_args_dict(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str) and raw_args.strip().startswith("{"):
        try:
            obj = json.loads(raw_args)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return {}


def _reject_symlink_chain_for_write(path: Path) -> None:
    expanded = Path(os.path.abspath(os.path.expanduser(path)))
    cur = Path(expanded.anchor)
    for part in expanded.parts[1:]:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ValueError(f"cannot inspect path {cur}: {exc}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"refusing symlink in path chain: {cur}")


def _append_line_nofollow(path: Path, line: str) -> None:
    _reject_symlink_chain_for_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_chain_for_write(path)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | o_nofollow, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(line)


def _is_excluded_conversation(conv: dict[str, Any]) -> bool:
    ann = conv.get("annotations") if isinstance(conv.get("annotations"), dict) else {}
    meta = conv.get("metadata") if isinstance(conv.get("metadata"), dict) else {}
    for raw_title in (ann.get("title"), meta.get("title"), conv.get("title")):
        if isinstance(raw_title, str) and raw_title.strip() and EXCLUDED_TITLE_RE.search(raw_title.strip()):
            return True
    return False


def scan_transcript_signals(
    transcript_path: Path,
    *,
    scope_root: Path,
    rel_parts: tuple[str, ...],
    retry_threshold: int = 2,
    max_bytes: int = MAX_TRANSCRIPT_BYTES,
    run_state: str = "",
) -> dict[str, Any]:
    """Read a contained transcript.jsonl (tail-bounded) and extract friction metrics + redacted snippets."""
    result: dict[str, Any] = {
        "transcript_path": str(transcript_path),
        "symlink_blocked": False,
        "missing": False,
        "unreadable": False,
        "truncated": False,
        "lines_scanned": 0,
        "malformed_lines": 0,
        "corrections": 0,
        "retry_loops": 0,
        "tool_errors": 0,
        "permission_denials": 0,
        "stalls": 0,
        "audit_rounds": 0,
        "audit_spike": False,
        "snippets": [],
    }
    fh, err = _open_contained_binary(scope_root, rel_parts)
    if err == "symlink_blocked":
        result["symlink_blocked"] = True
        return result
    if err == "missing":
        result["missing"] = True
        return result
    if err is not None or fh is None:
        result["unreadable"] = True
        return result

    try:
        with fh:
            fsize = os.fstat(fh.fileno()).st_size
            if fsize > max_bytes:
                fh.seek(fsize - max_bytes)
                raw_bytes = fh.read(max_bytes)
                result["truncated"] = True
                nl_idx = raw_bytes.find(b"\n")
                raw_bytes = raw_bytes[nl_idx + 1 :] if nl_idx != -1 else b""
            else:
                raw_bytes = fh.read(max_bytes)
    except OSError:
        result["unreadable"] = True
        return result

    fail_counts: Counter[tuple[str, str]] = Counter()
    pending_calls: deque[tuple[str, dict[str, Any]]] = deque()
    last_status = ""
    for line_no, raw_line in enumerate(raw_bytes.decode("utf-8", errors="replace").splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        result["lines_scanned"] += 1
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            result["malformed_lines"] += 1
            continue
        if not isinstance(obj, dict):
            result["malformed_lines"] += 1
            continue

        ev_type = str(obj.get("type") or obj.get("stepType") or "").upper()
        status = str(obj.get("status") or "").upper()
        if status:
            last_status = status

        if ev_type == "SYSTEM_MESSAGE":
            continue

        if ev_type == "USER_INPUT":
            pending_calls.clear()
            text = _extract_text(obj.get("content") or obj.get("text")).strip()
            matched_labels = [lbl for lbl, pat in USER_CORRECTION_PATTERNS if pat.search(text)]
            if matched_labels:
                result["corrections"] += 1
                if len(result["snippets"]) < MAX_SNIPPETS_PER_CONV:
                    one_line = " ".join(redact_secrets(text).split())
                    if len(one_line) > MAX_SNIPPET_CHARS:
                        one_line = one_line[: MAX_SNIPPET_CHARS - 3].rstrip() + "..."
                    result["snippets"].append(
                        {"line": line_no, "markers": matched_labels[:3], "text": one_line}
                    )
            continue

        if ev_type == "PLANNER_RESPONSE":
            tcalls = obj.get("tool_calls")
            if isinstance(tcalls, list):
                for tc in tcalls:
                    if not isinstance(tc, dict):
                        continue
                    tc_name = str(tc.get("name") or tc.get("tool") or "tool")
                    tc_args = _parse_args_dict(tc.get("arguments") or tc.get("args"))
                    pending_calls.append((tc_name, tc_args))
                    cmd_str = str(tc_args.get("CommandLine") or tc_args.get("command") or "")
                    if CODEX_EXEC_RE.search(cmd_str):
                        result["audit_rounds"] += 1
            continue

        # Tool / GENERIC result events
        own_tool = obj.get("tool") or obj.get("name")
        own_args = _parse_args_dict(obj.get("args") or obj.get("arguments"))
        if own_tool or own_args:
            tool_name = str(own_tool or ev_type or "tool")
            args_dict = own_args
            cmd_str = str(args_dict.get("CommandLine") or args_dict.get("command") or "")
            if CODEX_EXEC_RE.search(cmd_str):
                result["audit_rounds"] += 1
        elif pending_calls:
            tool_name, args_dict = pending_calls.popleft()
        else:
            tool_name = str(ev_type or "tool")
            args_dict = {}

        out_text = _extract_text(obj.get("output") or obj.get("content") or obj.get("error"))
        body_no_preamble = TIMESTAMP_PREAMBLE_RE.sub("", out_text.lstrip())
        if tool_name in READ_ONLY_TOOLS and READ_FILE_BODY_RE.match(body_no_preamble):
            continue

        is_denial = status in DENIAL_STATUSES or bool(DENIAL_RE.search(body_no_preamble))
        is_error = (
            status in ERROR_STATUSES
            or bool(NONZERO_EXIT_RE.search(body_no_preamble))
            or (isinstance(obj.get("exit_code"), int) and obj["exit_code"] != 0)
        )
        if is_denial:
            result["permission_denials"] += 1
        elif is_error:
            result["tool_errors"] += 1
            digest = _command_digest(args_dict)
            if digest:
                fail_counts[(tool_name, digest)] += 1

    result["retry_loops"] = sum(1 for cnt in fail_counts.values() if cnt >= retry_threshold)
    result["audit_spike"] = result["audit_rounds"] >= AUDIT_SPIKE_THRESHOLD
    if last_status in STALLED_STATUSES or run_state.strip().upper() in STALLED_STATUSES:
        result["stalls"] = 1
    return result


def read_inbox_items(memory_dir: Path) -> list[str]:
    """Read non-empty, non-comment bullets from <memory-dir>/inbox.md (redacted)."""
    fh, err = _open_contained_binary(memory_dir, ("inbox.md",))
    if err is not None or fh is None:
        return []
    try:
        with fh:
            raw = fh.read(MAX_INBOX_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return []
    items: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("<!--") or s.startswith("Drop quick notes"):
            continue
        cleaned = redact_secrets(s.lstrip("-* ").strip())
        if cleaned:
            items.append(cleaned[:MAX_SNIPPET_CHARS])
    return items


def append_daily_telemetry(telemetry_path: Path, report: dict[str, Any]) -> dict[str, Any]:
    """Append strictly aggregate numeric counts (zero prose/secrets) to daily_telemetry.jsonl."""
    totals = report.get("totals") or {}
    gen_at = str(report.get("generated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    row = {
        "date": gen_at[:10],
        "ts": gen_at,
        "window_hours": int(report.get("window_hours", 24)),
        "projects_scanned": int(report.get("projects_scanned", 0)),
        "conversations_scanned": int(totals.get("conversations", 0)),
        "corrections": int(totals.get("corrections", 0)),
        "retry_loops": int(totals.get("retry_loops", 0)),
        "tool_errors": int(totals.get("tool_errors", 0)),
        "permission_denials": int(totals.get("permission_denials", 0)),
        "stalls": int(totals.get("stalls", 0)),
        "audit_spikes": int(totals.get("audit_spikes", 0)),
        "inbox_items": len(report.get("inbox_items") or []),
    }
    _append_line_nofollow(telemetry_path, json.dumps(row, sort_keys=True) + "\n")
    return row


def _default_eggbot_state_dir() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "state")
    return base / "eggbots"


def append_routine_run_log(
    state_dir: Path | None = None,
    result: str = "ok",
    note: str = "",
    routine_id: str = DEFAULT_ROUTINE_ID,
) -> Path:
    """Append an Eggbot-compatible runs.jsonl entry monitored by /routine-healthcheck."""
    root = state_dir or _default_eggbot_state_dir()
    log_path = root / routine_id / "runs.jsonl"
    entry = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "result": result.strip().lower(),
        "note": redact_secrets(note.strip())[:160],
    }
    _append_line_nofollow(log_path, json.dumps(entry, sort_keys=True) + "\n")
    return log_path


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


def run_scan(
    *,
    projects_root: Path = DEFAULT_PROJECTS_ROOT,
    memory_dir: Path = DEFAULT_MEMORY_DIR,
    projects_config_dir: Path = DEFAULT_PROJECTS_CONFIG_DIR,
    app_data_dir: Path = DEFAULT_APP_DATA_DIR,
    hours: int = 24,
    project_id_override: str | None = None,
    offline_transcripts_dir: Path | None = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours) if hours > 0 else None
    warnings: list[str] = []
    partial_discovery = False

    included_projects, excluded_projects = discover_workspace_projects(
        projects_dir=projects_config_dir,
        projects_root=projects_root,
        memory_dir=memory_dir,
    )
    if project_id_override:
        included_projects = [{"project_id": project_id_override, "name": project_id_override, "paths": []}]

    conversations: list[dict[str, Any]] = []
    totals = Counter()

    if offline_transcripts_dir is not None:
        root = offline_transcripts_dir
        if root.is_dir() and not root.is_symlink():
            for dp, dnames, fnames in os.walk(root, followlinks=False):
                dnames[:] = sorted(d for d in dnames if not (Path(dp) / d).is_symlink())
                for fn in sorted(fnames):
                    if fn != "transcript.jsonl":
                        continue
                    fp = Path(dp) / fn
                    rel = fp.relative_to(root)
                    sig = scan_transcript_signals(fp, scope_root=root, rel_parts=rel.parts)
                    cid = rel.parts[0] if rel.parts else fp.stem
                    conversations.append({"conversation_id": cid, "project": "offline", **sig})
    else:
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if not ls_addr or not csrf:
            partial_discovery = True
            warnings.append("ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN not set; skipped LS scan.")
        else:
            url = _build_ls_url(ls_addr)
            seen_cids: set[str] = set()
            for proj in included_projects:
                pid = proj["project_id"]
                page_token = ""
                seen_tokens: set[str] = set()
                max_pages = 10
                for page_idx in range(max_pages):
                    body: dict[str, Any] = {"projectId": pid, "pageSize": 50, "includeArchived": True}
                    if page_token:
                        body["pageToken"] = page_token
                    try:
                        resp = _post_list_conversations(url, csrf, body)
                    except RuntimeError as exc:
                        partial_discovery = True
                        warnings.append(f"project {pid}: {exc}")
                        break
                    for conv in resp.get("conversations") or []:
                        if not isinstance(conv, dict):
                            continue
                        cid = str(conv.get("id") or "")
                        if not cid or cid in seen_cids or "/" in cid or "\\" in cid or ".." in cid or "\x00" in cid:
                            continue
                        if _is_excluded_conversation(conv):
                            continue
                        state_obj = conv.get("state") if isinstance(conv.get("state"), dict) else {}
                        meta_obj = conv.get("metadata") if isinstance(conv.get("metadata"), dict) else {}
                        ts = _parse_rfc3339(state_obj.get("updateTime") or meta_obj.get("createTime"))
                        if cutoff is not None and ts is not None and ts < cutoff:
                            continue
                        seen_cids.add(cid)
                        rel_parts = ("brain", cid, ".system_generated", "logs", "transcript.jsonl")
                        tpath = app_data_dir.joinpath(*rel_parts)
                        sig = scan_transcript_signals(
                            tpath,
                            scope_root=app_data_dir,
                            rel_parts=rel_parts,
                            run_state=str(state_obj.get("runState") or ""),
                        )
                        conversations.append(
                            {
                                "conversation_id": cid,
                                "project_id": pid,
                                "project_name": proj.get("name", pid),
                                "update_time": ts.isoformat() if ts else None,
                                **sig,
                            }
                        )
                    next_token = str(resp.get("nextPageToken") or "")
                    if not next_token:
                        break
                    if next_token in seen_tokens:
                        partial_discovery = True
                        warnings.append(f"project {pid}: repeated nextPageToken stopped pagination")
                        break
                    seen_tokens.add(next_token)
                    page_token = next_token
                    if page_idx == max_pages - 1:
                        partial_discovery = True
                        warnings.append(f"project {pid}: ListConversations page cap ({max_pages}) reached")

    for c in conversations:
        totals["conversations"] += 1
        totals["corrections"] += int(c.get("corrections", 0))
        totals["retry_loops"] += int(c.get("retry_loops", 0))
        totals["tool_errors"] += int(c.get("tool_errors", 0))
        totals["permission_denials"] += int(c.get("permission_denials", 0))
        totals["stalls"] += int(c.get("stalls", 0))
        totals["audit_spikes"] += 1 if c.get("audit_spike") else 0

    inbox_items = read_inbox_items(memory_dir)
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_hours": hours,
        "projects_scanned": len(included_projects),
        "included_projects": included_projects,
        "excluded_projects": excluded_projects,
        "partial_discovery": partial_discovery,
        "warnings": warnings,
        "totals": {
            "conversations": totals["conversations"],
            "corrections": totals["corrections"],
            "retry_loops": totals["retry_loops"],
            "tool_errors": totals["tool_errors"],
            "permission_denials": totals["permission_denials"],
            "stalls": totals["stalls"],
            "audit_spikes": totals["audit_spikes"],
        },
        "conversations": conversations,
        "inbox_items": inbox_items,
    }


def render_markdown(report: dict[str, Any]) -> str:
    t = report["totals"]
    lines = [
        f"# Nightly Dream Scan ({report['generated_at']}, last {report['window_hours']}h)",
        "",
        f"- **Projects scanned:** {report['projects_scanned']} (excluded: {len(report['excluded_projects'])})",
        f"- **Conversations:** {t['conversations']} | **Corrections:** {t['corrections']} | "
        f"**Retry loops:** {t['retry_loops']} | **Tool errors:** {t['tool_errors']} | "
        f"**Audit spikes:** {t['audit_spikes']} | **Inbox items:** {len(report['inbox_items'])}",
    ]
    if report["warnings"]:
        lines.append(f"- **Warnings:** {'; '.join(report['warnings'])}")
    lines.append("")
    if report["inbox_items"]:
        lines.append("## Inbox Items")
        for item in report["inbox_items"]:
            lines.append(f"- {item}")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-project nightly transcript scanner for pstack-evolve.")
    parser.add_argument("--projects-root", type=Path, default=DEFAULT_PROJECTS_ROOT)
    parser.add_argument("--memory-dir", type=Path, default=DEFAULT_MEMORY_DIR)
    parser.add_argument("--projects-config-dir", type=Path, default=DEFAULT_PROJECTS_CONFIG_DIR)
    parser.add_argument("--app-data-dir", type=Path, default=DEFAULT_APP_DATA_DIR)
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--project-id", default=None)
    parser.add_argument("--offline-transcripts-dir", type=Path, default=None)
    parser.add_argument("--append-telemetry", type=Path, default=None)
    parser.add_argument("--log-run", choices=("ok", "noop", "error", "escalated"), default=None)
    parser.add_argument("--note", default="")
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args(argv)

    if args.log_run is not None:
        log_path = append_routine_run_log(
            state_dir=args.state_dir,
            result=args.log_run,
            note=args.note,
        )
        print(json.dumps({"logged": str(log_path), "result": args.log_run}))
        return 0

    report = run_scan(
        projects_root=args.projects_root,
        memory_dir=args.memory_dir,
        projects_config_dir=args.projects_config_dir,
        app_data_dir=args.app_data_dir,
        hours=args.hours,
        project_id_override=args.project_id,
        offline_transcripts_dir=args.offline_transcripts_dir,
    )
    if args.append_telemetry is not None:
        append_daily_telemetry(args.append_telemetry, report)

    if args.format == "markdown":
        print(render_markdown(report))
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
