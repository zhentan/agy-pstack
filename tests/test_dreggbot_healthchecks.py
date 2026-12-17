#!/usr/bin/env python3
"""Unit tests for Dr. Eggbot's transcript-healthcheck and routine-healthcheck skills & scripts."""

from __future__ import annotations

import ast
import hashlib
import http.server
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "plugins" / "dr-eggbot"

TRANSCRIPT_SKILL_DIR = PLUGIN_ROOT / "skills" / "transcript-healthcheck"
TRANSCRIPT_SKILL_MD = TRANSCRIPT_SKILL_DIR / "SKILL.md"
SCAN_TRANSCRIPTS_PY = TRANSCRIPT_SKILL_DIR / "scripts" / "scan-transcripts.py"

ROUTINE_SKILL_DIR = PLUGIN_ROOT / "skills" / "routine-healthcheck"
ROUTINE_SKILL_MD = ROUTINE_SKILL_DIR / "SKILL.md"
AUDIT_ROUTINES_PY = ROUTINE_SKILL_DIR / "scripts" / "audit-routines.py"

MAX_SKILL_BYTES = 24_000
FORBIDDEN_FRONTMATTER_KEYS = {"icon", "color"}
FORBIDDEN_FLAGS = (
    "--dangerously-skip-permissions",
    "--yolo",
    "--no-sandbox",
)

SYNTHETIC_SECRETS = (
    "https://user:s3cr3t-tok3n-xyz@example.com/api",
    "s3cr3t-tok3n-xyz",
    "Bearer sk-supersecret12345",
    "sk-supersecret12345",
    "AKIAIOSFODNN7EXAMPLE",
)


def parse_frontmatter(path: Path) -> tuple[dict[str, str], str]:
    """Minimal stdlib YAML frontmatter parser for SKILL.md validation."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise AssertionError(f"{path}: missing opening YAML frontmatter delimiter '---'")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise AssertionError(f"{path}: missing closing YAML frontmatter delimiter '---'")

    fm: dict[str, str] = {}
    current_key: str | None = None
    multiline_parts: list[str] = []

    for raw_line in lines[1:end_idx]:
        if current_key is not None and (raw_line.startswith(" ") or raw_line.startswith("\t")):
            multiline_parts.append(raw_line.strip())
            fm[current_key] = " ".join(multiline_parts).strip()
            continue
        current_key = None
        multiline_parts = []
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in raw_line:
            raise AssertionError(f"{path}: invalid frontmatter line: {raw_line!r}")
        key, val = raw_line.split(":", 1)
        key = key.strip()
        val = val.strip()
        if val in (">", ">-", "|", "|-"):
            current_key = key
            multiline_parts = []
            fm[key] = ""
        else:
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            fm[key] = val

    body = "\n".join(lines[end_idx + 1 :])
    return fm, body


def extract_top_level_imports(script_path: Path) -> set[str]:
    tree = ast.parse(script_path.read_text(encoding="utf-8"), filename=str(script_path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                modules.add(node.module.split(".")[0])
    return modules


def snapshot_tree(root: Path) -> dict[str, tuple[str, str, int]]:
    """Recursively snapshot every entry under root: rel_path -> (kind, sha256_or_target, mtime_ns)."""
    snap: dict[str, tuple[str, str, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        rel_dir = str(dp.relative_to(root))
        st_dir = dp.lstat()
        snap[rel_dir] = ("dir", "", st_dir.st_mtime_ns)
        for name in sorted(dirnames):
            p = dp / name
            rel = str(p.relative_to(root))
            lst = p.lstat()
            if stat.S_ISLNK(lst.st_mode):
                snap[rel] = ("symlink", os.readlink(p), lst.st_mtime_ns)
        for name in sorted(filenames):
            p = dp / name
            rel = str(p.relative_to(root))
            lst = p.lstat()
            if stat.S_ISLNK(lst.st_mode):
                snap[rel] = ("symlink", os.readlink(p), lst.st_mtime_ns)
            else:
                digest = hashlib.sha256(p.read_bytes()).hexdigest()
                snap[rel] = ("file", digest, lst.st_mtime_ns)
    return snap


def _write_transcript(app_data_dir: Path, conv_id: str, lines: list[str]) -> Path:
    tpath = app_data_dir / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tpath


class TestHealthcheckSkills(unittest.TestCase):
    def test_transcript_skill_frontmatter_and_guidance(self) -> None:
        self.assertTrue(TRANSCRIPT_SKILL_MD.is_file(), f"Missing {TRANSCRIPT_SKILL_MD}")
        raw_bytes = TRANSCRIPT_SKILL_MD.read_bytes()
        self.assertLess(len(raw_bytes), MAX_SKILL_BYTES, "transcript-healthcheck SKILL.md exceeds 24KB")

        fm, body = parse_frontmatter(TRANSCRIPT_SKILL_MD)
        self.assertEqual(fm.get("name"), "transcript-healthcheck")
        self.assertEqual(fm.get("disable-model-invocation"), "true")
        self.assertTrue(fm.get("description"), "description must be non-empty")
        desc_lower = fm["description"].lower()
        self.assertTrue(
            any(neg in desc_lower for neg in ("don't use", "do not use", "not for")),
            f"description should include a negative trigger: {fm['description']!r}",
        )
        self.assertFalse(
            FORBIDDEN_FRONTMATTER_KEYS.intersection(fm.keys()),
            f"Forbidden frontmatter keys found: {FORBIDDEN_FRONTMATTER_KEYS.intersection(fm.keys())}",
        )

        full_text = raw_bytes.decode("utf-8")
        for flag in FORBIDDEN_FLAGS:
            self.assertNotIn(flag, full_text)

        self.assertIn("scripts/scan-transcripts.py", body)
        self.assertIn("ListConversations", body)
        self.assertIn("ANTIGRAVITY_PROJECT_ID", body)
        self.assertIn("~/.gemini/antigravity/brain/*/", body)
        self.assertIn("encode-lessons-in-structure", body)
        self.assertIn("conversationId:line", body)
        self.assertIn("metadata", body.lower())

    def test_routine_skill_frontmatter_and_guidance(self) -> None:
        self.assertTrue(ROUTINE_SKILL_MD.is_file(), f"Missing {ROUTINE_SKILL_MD}")
        raw_bytes = ROUTINE_SKILL_MD.read_bytes()
        self.assertLess(len(raw_bytes), MAX_SKILL_BYTES, "routine-healthcheck SKILL.md exceeds 24KB")

        fm, body = parse_frontmatter(ROUTINE_SKILL_MD)
        self.assertEqual(fm.get("name"), "routine-healthcheck")
        self.assertEqual(fm.get("disable-model-invocation"), "true")
        self.assertTrue(fm.get("description"), "description must be non-empty")
        desc_lower = fm["description"].lower()
        self.assertTrue(
            any(neg in desc_lower for neg in ("don't use", "do not use", "not for")),
            f"description should include a negative trigger: {fm['description']!r}",
        )
        self.assertFalse(
            FORBIDDEN_FRONTMATTER_KEYS.intersection(fm.keys()),
            f"Forbidden frontmatter keys found: {FORBIDDEN_FRONTMATTER_KEYS.intersection(fm.keys())}",
        )

        full_text = raw_bytes.decode("utf-8")
        for flag in FORBIDDEN_FLAGS:
            self.assertNotIn(flag, full_text)

        self.assertIn("scripts/audit-routines.py", body)
        self.assertIn("CRITICAL", body)
        self.assertIn("WARNING", body)
        self.assertIn("INFO", body)
        self.assertIn("CRON_TZ", body)
        self.assertIn("access_grants", body)
        self.assertIn("config.json", body)
        self.assertIn("runs.jsonl", body)
        self.assertIn("--state-dir", body)
        self.assertIn("[Open Automations Dashboard](sidecar://dashboard)", body)

    def test_scripts_executable_stdlib_and_help(self) -> None:
        for script in (SCAN_TRANSCRIPTS_PY, AUDIT_ROUTINES_PY):
            self.assertTrue(script.is_file(), f"Missing {script}")
            mode = stat.S_IMODE(script.stat().st_mode)
            self.assertTrue(
                bool(mode & 0o100),
                f"{script} must be owner-executable (0o100), got {oct(mode)}",
            )

            first_line = script.read_text(encoding="utf-8").splitlines()[0]
            self.assertEqual(first_line, "#!/usr/bin/env python3")

            imports = extract_top_level_imports(script)
            non_stdlib = imports - sys.stdlib_module_names
            self.assertEqual(non_stdlib, set(), f"{script} uses non-stdlib imports: {non_stdlib}")

            proc = subprocess.run(
                [str(script), "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"{script} --help failed: {proc.stderr}")
            self.assertIn("usage:", proc.stdout.lower())


class _MockLSState:
    def __init__(self, expected_token: str, expected_project: str, now_iso: str, old_iso: str) -> None:
        self.expected_token = expected_token
        self.expected_project = expected_project
        self.now_iso = now_iso
        self.old_iso = old_iso
        self.requests: list[dict[str, Any]] = []
        self.headers_seen: list[dict[str, str]] = []


def _make_ls_handler(state: _MockLSState) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/product.v1.ConversationService/ListConversations":
                self.send_response(404)
                self.end_headers()
                return

            proto = self.headers.get("Connect-Protocol-Version")
            csrf = self.headers.get("x-antigravity-csrf-token")
            state.headers_seen.append(
                {
                    "Connect-Protocol-Version": proto or "",
                    "x-antigravity-csrf-token": csrf or "",
                }
            )
            if proto != "1" or csrf != state.expected_token:
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b'{"error": "forbidden"}')
                return

            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            body = json.loads(raw)
            state.requests.append(body)

            if body.get("projectId") != state.expected_project:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error": "wrong projectId"}')
                return

            parent_id = body.get("parentConversationId")
            page_token = body.get("pageToken", "")

            if parent_id == "conv-top-1":
                payload = {
                    "conversations": [
                        {
                            "id": "conv-child-1",
                            "metadata": {
                                "projectId": state.expected_project,
                                "parentConversationId": "conv-top-1",
                                "createTime": state.now_iso,
                            },
                            "annotations": {"title": "Subagent worker"},
                            "state": {"runState": "RUN_STATE_IDLE", "updateTime": state.now_iso},
                        }
                    ],
                    "nextPageToken": "",
                }
            elif parent_id:
                payload = {"conversations": [], "nextPageToken": ""}
            elif page_token == "":
                payload = {
                    "conversations": [
                        {
                            "id": "conv-top-1",
                            "metadata": {
                                "projectId": state.expected_project,
                                "createTime": state.now_iso,
                            },
                            "annotations": {"title": "API refactor"},
                            "state": {"runState": "RUN_STATE_IDLE", "updateTime": state.now_iso},
                        },
                        {
                            "id": "conv-old-1",
                            "metadata": {
                                "projectId": state.expected_project,
                                "createTime": state.old_iso,
                            },
                            "annotations": {"title": "Ancient chat"},
                            "state": {"runState": "RUN_STATE_IDLE", "updateTime": state.old_iso},
                        },
                    ],
                    "nextPageToken": "page-2",
                }
            elif page_token == "page-2":
                payload = {
                    "conversations": [
                        {
                            "id": "conv-top-2",
                            "metadata": {
                                "projectId": state.expected_project,
                                "createTime": state.now_iso,
                            },
                            "annotations": {"title": "Clean docs update"},
                            "state": {"runState": "RUN_STATE_IDLE", "updateTime": state.now_iso},
                        }
                    ],
                    "nextPageToken": "",
                }
            else:
                payload = {"conversations": [], "nextPageToken": ""}

            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    return Handler


class TestScanTranscripts(unittest.TestCase):
    def test_refuses_to_glob_when_ls_env_vars_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_data = Path(tmp) / "antigravity"
            _write_transcript(
                app_data,
                "secret-other-project",
                [json.dumps({"source": "USER", "type": "USER_INPUT", "content": "No, wrong project secret"})],
            )
            env = {
                k: v
                for k, v in os.environ.items()
                if k
                not in (
                    "ANTIGRAVITY_LS_ADDRESS",
                    "ANTIGRAVITY_CSRF_TOKEN",
                    "ANTIGRAVITY_PROJECT_ID",
                    "ANTIGRAVITY_APP_DATA_DIR",
                )
            }
            proc = subprocess.run(
                [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--app-data-dir", str(app_data)],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0, "Expected non-zero exit when LS env vars are unset")
            combined = (proc.stderr + "\n" + proc.stdout).lower()
            self.assertIn("brain", combined)
            self.assertTrue(
                "glob" in combined or "refus" in combined,
                f"Error should explain why it refuses to glob brain/*/: {combined}",
            )
            self.assertNotIn("secret-other-project", proc.stdout)
            self.assertNotIn("wrong project secret", proc.stdout)

    def test_ls_api_pagination_children_detectors_and_readonly_tree(self) -> None:
        now = datetime.now(timezone.utc)
        now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        old_iso = (now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

        state = _MockLSState(
            expected_token="csrf-secret-123",
            expected_project="proj-alpha",
            now_iso=now_iso,
            old_iso=old_iso,
        )
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_ls_handler(state))
        host, port = server.server_address
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                app_data = Path(tmp) / "antigravity"

                conv_top_1_lines = [
                    json.dumps(
                        {
                            "step_index": 1,
                            "source": "SYSTEM",
                            "type": "SYSTEM_MESSAGE",
                            "status": "DONE",
                            "content": "System note: stop if wrong credentials appear.",
                        }
                    ),
                    "{malformed json line without closing brace",
                    json.dumps(
                        {
                            "step_index": 2,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "tool_calls": [{"name": "read_file", "args": {"Path": "/repo/app.py"}}],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 3,
                            "source": "MODEL",
                            "type": "GENERIC",
                            "status": "DONE",
                            "content": "Showing lines 1-3 of 3\n1: class MyError(Exception):\n2:     pass\n3: # Permission denied comment",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 4,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "tool_calls": [
                                {"name": "run_command", "args": {"CommandLine": "echo 'permission denied docs'"}}
                            ],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 5,
                            "source": "MODEL",
                            "type": "GENERIC",
                            "status": "DONE",
                            "content": "Created At: 2026-12-05\nCommand exited with code 0.\n\nCommand output:\npermission denied docs\nCommand exited with code 1.\n",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 6,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "tool_calls": [{"name": "edit_file", "args": {"Path": "/repo/api.py"}}],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 7,
                            "source": "MODEL",
                            "type": "GENERIC",
                            "status": "ERROR",
                            "content": "Error: Target text not found in /repo/api.py",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 8,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "tool_calls": [
                                {"name": "run_command", "args": {"CommandLine": "pytest tests/api.py"}}
                            ],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 9,
                            "source": "MODEL",
                            "type": "GENERIC",
                            "status": "DONE",
                            "content": "Created At: 2026-12-05\nCommand exited with code 1.\nAssertionError: 400 != 200",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 10,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "tool_calls": [
                                {"name": "run_command", "args": {"CommandLine": "pytest tests/api.py"}}
                            ],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 11,
                            "source": "MODEL",
                            "type": "GENERIC",
                            "status": "DONE",
                            "content": "Created At: 2026-12-05\nCommand exited with code 1.\nAssertionError: 400 != 200",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 12,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "tool_calls": [
                                {"name": "run_command", "args": {"CommandLine": "pytest tests/api.py"}}
                            ],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 13,
                            "source": "MODEL",
                            "type": "GENERIC",
                            "status": "DONE",
                            "content": "Created At: 2026-12-05\nCommand exited with code 1.\nAssertionError: 400 != 200",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 14,
                            "source": "USER",
                            "type": "USER_INPUT",
                            "status": "DONE",
                            "content": "No, don't use pytest here, run python3 -m unittest instead.",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 15,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "content": "Switched to unittest and verified all tests pass.",
                        }
                    ),
                ]
                _write_transcript(app_data, "conv-top-1", conv_top_1_lines)

                _write_transcript(
                    app_data,
                    "conv-top-2",
                    [
                        json.dumps({"source": "USER", "type": "USER_INPUT", "status": "DONE", "content": "Update README"}),
                        json.dumps({"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Updated README."}),
                    ],
                )
                _write_transcript(
                    app_data,
                    "conv-old-1",
                    [
                        json.dumps({"source": "USER", "type": "USER_INPUT", "status": "DONE", "content": "No, stop, wrong old message"}),
                    ],
                )
                _write_transcript(
                    app_data,
                    "conv-child-1",
                    [
                        json.dumps(
                            {
                                "step_index": 1,
                                "source": "MODEL",
                                "type": "PLANNER_RESPONSE",
                                "status": "DONE",
                                "tool_calls": [
                                    {"name": "run_command", "args": {"CommandLine": "curl https://example.com"}}
                                ],
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 2,
                                "source": "MODEL",
                                "type": "GENERIC",
                                "status": "DENIED",
                                "content": "Command auto-denied: permission denied by sandbox policy",
                            }
                        ),
                    ],
                )
                _write_transcript(
                    app_data,
                    "conv-unrelated-project",
                    [
                        json.dumps({"source": "USER", "type": "USER_INPUT", "status": "DONE", "content": "No, wrong unrelated secret"}),
                    ],
                )

                before_snap = snapshot_tree(app_data)

                env = os.environ.copy()
                env["ANTIGRAVITY_LS_ADDRESS"] = f"{host}:{port}"
                env["ANTIGRAVITY_CSRF_TOKEN"] = "csrf-secret-123"
                env["ANTIGRAVITY_PROJECT_ID"] = "proj-alpha"

                proc_json = subprocess.run(
                    [
                        sys.executable,
                        str(SCAN_TRANSCRIPTS_PY),
                        "--days",
                        "7",
                        "--format",
                        "json",
                        "--app-data-dir",
                        str(app_data),
                    ],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc_json.returncode, 0, f"stderr: {proc_json.stderr}")
                report = json.loads(proc_json.stdout)

                scanned_ids = {c["conversation_id"] for c in report["conversations"]}
                self.assertEqual(scanned_ids, {"conv-top-1", "conv-top-2", "conv-child-1"})
                self.assertNotIn("conv-unrelated-project", scanned_ids)
                self.assertNotIn("conv-old-1", scanned_ids)
                self.assertFalse(report["discovery_partial"])
                self.assertTrue(report["scope"]["lookback_applied"])

                summary = report["summary"]
                self.assertEqual(summary["conversations_scanned"], 3)
                self.assertEqual(summary["malformed_lines"], 1)
                self.assertEqual(summary["tool_errors"], 4)  # edit_file + 3x pytest
                self.assertEqual(summary["permission_denials"], 1)
                self.assertEqual(summary["retry_loops"], 1)
                self.assertEqual(summary["user_corrections"], 1)
                self.assertEqual(summary["stalled_runs"], 1)

                findings = report["findings"]
                error_tools = {e["tool"] for e in findings["tool_errors"]}
                self.assertIn("edit_file", error_tools)
                self.assertIn("run_command", error_tools)
                self.assertNotIn("read_file", error_tools)
                for err in findings["tool_errors"]:
                    self.assertNotIn("snippet", err)
                    self.assertNotIn("target", err)
                    self.assertIn("error_class", err)

                loop = findings["retry_loops"][0]
                self.assertEqual(loop["conversation_id"], "conv-top-1")
                self.assertEqual(loop["tool"], "run_command")
                self.assertEqual(loop["count"], 3)
                self.assertEqual(loop["line"], 10)
                self.assertEqual(loop["end_line"], 14)
                self.assertNotIn("target", loop)
                self.assertNotIn("snippet", loop)

                denial = findings["permission_denials"][0]
                self.assertEqual(denial["conversation_id"], "conv-child-1")
                self.assertEqual(denial["line"], 2)
                self.assertIn("error_class", denial)
                self.assertNotIn("snippet", denial)

                self.assertEqual(len(findings["user_corrections"]), 1)
                corr = findings["user_corrections"][0]
                self.assertEqual(corr["conversation_id"], "conv-top-1")
                self.assertEqual(corr["line"], 15)
                self.assertIn("instead", corr["markers"])
                self.assertNotIn("snippet", corr)

                proc_md = subprocess.run(
                    [
                        sys.executable,
                        str(SCAN_TRANSCRIPTS_PY),
                        "--days",
                        "7",
                        "--format",
                        "markdown",
                        "--app-data-dir",
                        str(app_data),
                    ],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc_md.returncode, 0, f"stderr: {proc_md.stderr}")
                md = proc_md.stdout
                self.assertIn("Transcript Healthcheck", md)
                self.assertIn("conv-top-1:10-14", md)
                self.assertIn("conv-child-1:2", md)
                self.assertIn("run_command", md)
                self.assertIn("Retry Loops", md)
                self.assertIn("Permission Denials", md)
                self.assertIn("User Corrections", md)
                # Raw command args and user excerpts must NOT be emitted by default
                self.assertNotIn("pytest tests/api.py", md)
                self.assertNotIn("AssertionError: 400 != 200", md)
                self.assertNotIn("run python3 -m unittest instead", md)
                self.assertNotIn("conv-unrelated-project", md)
                self.assertNotIn("conv-old-1", md)

                # Entire fixture tree must remain completely untouched
                self.assertEqual(snapshot_tree(app_data), before_snap)
        finally:
            server.shutdown()
            server.server_close()

    def test_no_credential_disclosure_in_transcript_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "secrets.jsonl"
            tpath.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "step_index": 1,
                                "source": "MODEL",
                                "type": "PLANNER_RESPONSE",
                                "status": "DONE",
                                "tool_calls": [
                                    {
                                        "name": "run_command",
                                        "args": {
                                            "CommandLine": "curl -H 'Authorization: Bearer sk-supersecret12345' https://user:s3cr3t-tok3n-xyz@example.com/api"
                                        },
                                    }
                                ],
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 2,
                                "source": "MODEL",
                                "type": "GENERIC",
                                "status": "ERROR",
                                "exit_code": 22,
                                "stderr": "curl failed for https://user:s3cr3t-tok3n-xyz@example.com/api key=AKIAIOSFODNN7EXAMPLE",
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 3,
                                "source": "USER",
                                "type": "USER_INPUT",
                                "status": "DONE",
                                "content": "No, stop using Bearer sk-supersecret12345 and AKIAIOSFODNN7EXAMPLE instead!",
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 4,
                                "source": "MODEL",
                                "type": "GENERIC",
                                "status": "DENIED",
                                "tool": "run_command",
                                "command": "aws s3 ls AKIAIOSFODNN7EXAMPLE",
                                "content": "auto-denied for https://user:s3cr3t-tok3n-xyz@example.com/api",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_")}
            for fmt in ("json", "markdown"):
                proc = subprocess.run(
                    [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--transcript", str(tpath), "--format", fmt],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                combined = proc.stdout + "\n" + proc.stderr
                for secret in SYNTHETIC_SECRETS:
                    self.assertNotIn(secret, combined, f"Leaked secret {secret!r} in {fmt} transcript report")

    def test_ls_csrf_security_loopback_redirects_proxy_and_no_err_body(self) -> None:
        trap_hits: list[dict[str, Any]] = []

        class TrapHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                trap_hits.append({"method": "POST", "path": self.path, "csrf": self.headers.get("x-antigravity-csrf-token")})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"conversations": []}')

            def do_GET(self) -> None:  # noqa: N802
                trap_hits.append({"method": "GET", "path": self.path, "csrf": self.headers.get("x-antigravity-csrf-token")})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"conversations": []}')

        trap_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), TrapHandler)
        trap_host, trap_port = trap_server.server_address
        trap_thread = threading.Thread(target=trap_server.serve_forever, daemon=True)
        trap_thread.start()

        mode = {"status": 302}

        class RedirectOrErrorHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                st = mode["status"]
                if st in (301, 302, 303):
                    self.send_response(st)
                    self.send_header("Location", f"http://{trap_host}:{trap_port}/steal")
                    self.end_headers()
                elif st == 500:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"INTERNAL SECRET BODY: Bearer sk-supersecret12345")
                else:
                    body = b'{"conversations": []}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        ls_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirectOrErrorHandler)
        ls_host, ls_port = ls_server.server_address
        ls_thread = threading.Thread(target=ls_server.serve_forever, daemon=True)
        ls_thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                base_env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_")}
                base_env["ANTIGRAVITY_CSRF_TOKEN"] = "top-secret-csrf-token"
                base_env["ANTIGRAVITY_PROJECT_ID"] = "proj-sec"

                # 1. Non-loopback / credentialed / path-bearing addresses must be rejected
                for bad_addr in (
                    "evil.example.com:8080",
                    "169.254.169.254:80",
                    "http://user:pass@127.0.0.1:8080",
                    f"127.0.0.1:{ls_port}/extra",
                    f"127.0.0.1:{ls_port}?foo=bar",
                    "ftp://127.0.0.1:8080",
                ):
                    env = base_env.copy()
                    env["ANTIGRAVITY_LS_ADDRESS"] = bad_addr
                    proc = subprocess.run(
                        [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--app-data-dir", tmp],
                        capture_output=True,
                        text=True,
                        env=env,
                        check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0, f"Should reject address {bad_addr!r}")
                    self.assertNotIn("top-secret-csrf-token", proc.stderr + proc.stdout)

                # 2. 301/302/303 redirects MUST NOT be followed (zero trap hits)
                for code in (301, 302, 303):
                    mode["status"] = code
                    env = base_env.copy()
                    env["ANTIGRAVITY_LS_ADDRESS"] = f"{ls_host}:{ls_port}"
                    proc = subprocess.run(
                        [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--app-data-dir", tmp],
                        capture_output=True,
                        text=True,
                        env=env,
                        check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0, f"Redirect {code} must fail, not follow")
                    self.assertEqual(trap_hits, [], f"Redirect {code} leaked request to trap server: {trap_hits}")

                # 3. HTTP error body MUST NOT be reflected
                mode["status"] = 500
                env = base_env.copy()
                env["ANTIGRAVITY_LS_ADDRESS"] = f"{ls_host}:{ls_port}"
                proc_err = subprocess.run(
                    [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--app-data-dir", tmp],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertNotEqual(proc_err.returncode, 0)
                self.assertIn("500", proc_err.stderr)
                self.assertNotIn("sk-supersecret12345", proc_err.stderr + proc_err.stdout)
                self.assertNotIn("INTERNAL SECRET BODY", proc_err.stderr + proc_err.stdout)

                # 4. Env proxy MUST be bypassed for LS request
                mode["status"] = 200
                env = base_env.copy()
                env["ANTIGRAVITY_LS_ADDRESS"] = f"{ls_host}:{ls_port}"
                env["HTTP_PROXY"] = f"http://{trap_host}:{trap_port}"
                env["http_proxy"] = f"http://{trap_host}:{trap_port}"
                proc_proxy = subprocess.run(
                    [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--app-data-dir", tmp, "--format", "json"],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc_proxy.returncode, 0, proc_proxy.stderr)
                self.assertEqual(trap_hits, [], f"Env proxy was not bypassed: {trap_hits}")
        finally:
            ls_server.shutdown()
            ls_server.server_close()
            trap_server.shutdown()
            trap_server.server_close()

    def test_symlink_containment_blocks_brain_and_transcripts_dir_escapes(self) -> None:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if body.get("parentConversationId"):
                    payload = {"conversations": [], "nextPageToken": ""}
                else:
                    payload = {
                        "conversations": [
                            {"id": "conv-good", "state": {"updateTime": now_iso}},
                            {"id": "conv-linked-dir", "state": {"updateTime": now_iso}},
                            {"id": "conv-linked-file", "state": {"updateTime": now_iso}},
                        ],
                        "nextPageToken": "",
                    }
                enc = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(enc)))
                self.end_headers()
                self.wfile.write(enc)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host, port = server.server_address
        threading.Thread(target=server.serve_forever, daemon=True).start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                outside = root / "outside-project"
                outside_logs = outside / ".system_generated" / "logs"
                outside_logs.mkdir(parents=True)
                outside_transcript = outside_logs / "transcript.jsonl"
                outside_transcript.write_text(
                    json.dumps({"source": "USER", "type": "USER_INPUT", "content": "No, stop, wrong outside secret"})
                    + "\n",
                    encoding="utf-8",
                )

                app_data = root / "antigravity"
                _write_transcript(
                    app_data,
                    "conv-good",
                    [json.dumps({"source": "USER", "type": "USER_INPUT", "content": "Normal task"})],
                )
                # Symlinked brain dir
                (app_data / "brain" / "conv-linked-dir").symlink_to(outside)
                # Symlinked transcript.jsonl inside real brain dir
                linked_logs = app_data / "brain" / "conv-linked-file" / ".system_generated" / "logs"
                linked_logs.mkdir(parents=True)
                (linked_logs / "transcript.jsonl").symlink_to(outside_transcript)

                env = os.environ.copy()
                env["ANTIGRAVITY_LS_ADDRESS"] = f"{host}:{port}"
                env["ANTIGRAVITY_CSRF_TOKEN"] = "tok"
                env["ANTIGRAVITY_PROJECT_ID"] = "proj"

                proc = subprocess.run(
                    [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--app-data-dir", str(app_data), "--format", "json"],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                rep = json.loads(proc.stdout)
                self.assertEqual(rep["summary"]["conversations_scanned"], 1)
                self.assertEqual(rep["summary"]["user_corrections"], 0)
                self.assertGreaterEqual(rep["summary"]["symlink_blocked"], 2)
                self.assertTrue(any("symlink_blocked" in w for w in rep["warnings"]))

                # Also test --transcripts-dir with symlinked .jsonl and symlinked subdir
                tdir = root / "scoped-dir"
                tdir.mkdir()
                (tdir / "good.jsonl").write_text(
                    json.dumps({"source": "USER", "type": "USER_INPUT", "content": "Clean"}) + "\n",
                    encoding="utf-8",
                )
                (tdir / "escaped.jsonl").symlink_to(outside_transcript)
                (tdir / "escaped-dir").symlink_to(outside)

                clean_env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_")}
                proc_dir = subprocess.run(
                    [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--transcripts-dir", str(tdir), "--format", "json"],
                    capture_output=True,
                    text=True,
                    env=clean_env,
                    check=False,
                )
                self.assertEqual(proc_dir.returncode, 0, proc_dir.stderr)
                rep_dir = json.loads(proc_dir.stdout)
                self.assertEqual(rep_dir["summary"]["conversations_scanned"], 1)
                self.assertEqual(rep_dir["summary"]["user_corrections"], 0)
                self.assertGreaterEqual(rep_dir["summary"]["symlink_blocked"], 2)
        finally:
            server.shutdown()
            server.server_close()

    def test_old_parent_traverses_recent_child_and_discloses_partial_discovery(self) -> None:
        now = datetime.now(timezone.utc)
        now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        old_iso = (now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

        scenario = {"mode": "old_parent_recent_child"}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                parent = body.get("parentConversationId")
                token = body.get("pageToken", "")
                m = scenario["mode"]

                if m == "old_parent_recent_child":
                    if not parent:
                        payload = {
                            "conversations": [{"id": "old-parent", "state": {"updateTime": old_iso}}],
                            "nextPageToken": "",
                        }
                    elif parent == "old-parent":
                        payload = {
                            "conversations": [
                                {
                                    "id": "recent-child",
                                    "metadata": {"parentConversationId": "old-parent"},
                                    "state": {"updateTime": now_iso},
                                }
                            ],
                            "nextPageToken": "",
                        }
                    else:
                        payload = {"conversations": [], "nextPageToken": ""}
                elif m == "repeated_token":
                    if not parent:
                        payload = {
                            "conversations": [{"id": "c-repeat", "state": {"updateTime": now_iso}}],
                            "nextPageToken": "loop-tok",
                        }
                    else:
                        payload = {"conversations": [], "nextPageToken": ""}
                elif m == "page_cap":
                    if not parent:
                        next_idx = int(token or "0") + 1
                        payload = {
                            "conversations": [{"id": f"c-page-{next_idx}", "state": {"updateTime": now_iso}}],
                            "nextPageToken": str(next_idx),
                        }
                    else:
                        payload = {"conversations": [], "nextPageToken": ""}
                else:  # depth_cap
                    if not parent:
                        payload = {"conversations": [{"id": "d0", "state": {"updateTime": now_iso}}], "nextPageToken": ""}
                    elif parent == "d0":
                        payload = {"conversations": [{"id": "d1", "state": {"updateTime": now_iso}}], "nextPageToken": ""}
                    elif parent == "d1":
                        payload = {"conversations": [{"id": "d2", "state": {"updateTime": now_iso}}], "nextPageToken": ""}
                    else:
                        payload = {"conversations": [], "nextPageToken": ""}

                enc = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(enc)))
                self.end_headers()
                self.wfile.write(enc)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host, port = server.server_address
        threading.Thread(target=server.serve_forever, daemon=True).start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                app_data = Path(tmp) / "antigravity"
                _write_transcript(app_data, "old-parent", [json.dumps({"source": "USER", "content": "No, old"})])
                _write_transcript(app_data, "recent-child", [json.dumps({"source": "USER", "content": "No, fix child"})])

                env = os.environ.copy()
                env["ANTIGRAVITY_LS_ADDRESS"] = f"{host}:{port}"
                env["ANTIGRAVITY_CSRF_TOKEN"] = "tok"
                env["ANTIGRAVITY_PROJECT_ID"] = "proj"

                # (a) Old parent with recent child -> child MUST be included, parent excluded
                scenario["mode"] = "old_parent_recent_child"
                proc = subprocess.run(
                    [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--days", "7", "--app-data-dir", str(app_data), "--format", "json"],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                rep = json.loads(proc.stdout)
                ids = {c["conversation_id"] for c in rep["conversations"]}
                self.assertEqual(ids, {"recent-child"})
                self.assertEqual(rep["summary"]["user_corrections"], 1)
                self.assertFalse(rep["discovery_partial"])

                # (b) Repeated nextPageToken sets discovery_partial=True + warning
                scenario["mode"] = "repeated_token"
                proc_rep = subprocess.run(
                    [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--app-data-dir", str(app_data), "--format", "json"],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc_rep.returncode, 0, proc_rep.stderr)
                rep_r = json.loads(proc_rep.stdout)
                self.assertTrue(rep_r["discovery_partial"])
                self.assertTrue(rep_r["discovery_warnings"])

                # (c) Page cap sets discovery_partial=True and shows Markdown warning
                scenario["mode"] = "page_cap"
                proc_cap = subprocess.run(
                    [
                        sys.executable,
                        str(SCAN_TRANSCRIPTS_PY),
                        "--app-data-dir",
                        str(app_data),
                        "--max-pages",
                        "2",
                        "--format",
                        "markdown",
                    ],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc_cap.returncode, 0, proc_cap.stderr)
                self.assertIn("Partial", proc_cap.stdout)

                # (d) Depth cap sets discovery_partial=True
                scenario["mode"] = "depth_cap"
                proc_depth = subprocess.run(
                    [
                        sys.executable,
                        str(SCAN_TRANSCRIPTS_PY),
                        "--app-data-dir",
                        str(app_data),
                        "--max-depth",
                        "1",
                        "--format",
                        "json",
                    ],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc_depth.returncode, 0, proc_depth.stderr)
                rep_d = json.loads(proc_depth.stdout)
                self.assertTrue(rep_d["discovery_partial"])
                self.assertTrue(any("depth" in w.lower() for w in rep_d["discovery_warnings"]))
        finally:
            server.shutdown()
            server.server_close()

    def test_partial_tool_batch_stall_and_explicit_tool_error_type(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # (a) 2 queued tool calls, only 1 succeeds before EOF -> MUST flag stalled
            t_partial = root / "partial-batch.jsonl"
            t_partial.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "step_index": 1,
                                "source": "MODEL",
                                "type": "PLANNER_RESPONSE",
                                "status": "DONE",
                                "tool_calls": [
                                    {"name": "read_file", "args": {"Path": "/a.py"}},
                                    {"name": "run_command", "args": {"CommandLine": "make test"}},
                                ],
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 2,
                                "source": "MODEL",
                                "type": "GENERIC",
                                "status": "DONE",
                                "content": "Showing lines 1-1 of 1\n1: ok\n",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # (b) Explicit TOOL_ERROR with plain diagnostic text (no error field, no exit_code)
            t_err = root / "tool-error.jsonl"
            t_err.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "step_index": 1,
                                "source": "TOOL",
                                "type": "TOOL_ERROR",
                                "tool": "my_custom_tool",
                                "content": "upstream connection reset by peer",
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 2,
                                "source": "MODEL",
                                "type": "PLANNER_RESPONSE",
                                "status": "DONE",
                                "content": "Acknowledged failure.",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # (c) Parallel tool calls completed in reverse order -> 0 pending, 0 stalls
            t_reverse = root / "parallel-reverse.jsonl"
            t_reverse.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "step_index": 1,
                                "source": "MODEL",
                                "type": "PLANNER_RESPONSE",
                                "status": "DONE",
                                "tool_calls": [
                                    {"id": "call-1", "name": "tool_a", "args": {"Path": "/a.py"}},
                                    {"id": "call-2", "name": "tool_b", "args": {"Path": "/b.py"}},
                                ],
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 2,
                                "source": "TOOL",
                                "type": "TOOL_RESULT",
                                "tool": "tool_b",
                                "status": "DONE",
                                "content": "ok b",
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 3,
                                "source": "TOOL",
                                "type": "TOOL_RESULT",
                                "tool": "tool_a",
                                "status": "DONE",
                                "content": "ok a",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # (d) Parallel calls matched by call_id in reverse order (even same tool name)
            t_reverse_id = root / "parallel-reverse-id.jsonl"
            t_reverse_id.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "step_index": 1,
                                "source": "MODEL",
                                "type": "PLANNER_RESPONSE",
                                "status": "DONE",
                                "tool_calls": [
                                    {"id": "cid-1", "name": "run_command", "args": {"CommandLine": "echo 1"}},
                                    {"id": "cid-2", "name": "run_command", "args": {"CommandLine": "echo 2"}},
                                ],
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 2,
                                "source": "TOOL",
                                "type": "TOOL_RESULT",
                                "call_id": "cid-2",
                                "status": "DONE",
                                "exit_code": 0,
                                "content": "2",
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 3,
                                "source": "TOOL",
                                "type": "TOOL_RESULT",
                                "call_id": "cid-1",
                                "status": "DONE",
                                "exit_code": 0,
                                "content": "1",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_")}
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCAN_TRANSCRIPTS_PY),
                    "--transcript",
                    str(t_partial),
                    "--transcript",
                    str(t_err),
                    "--transcript",
                    str(t_reverse),
                    "--transcript",
                    str(t_reverse_id),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rep = json.loads(proc.stdout)

            stalled_ids = {s["conversation_id"]: s for s in rep["findings"]["stalled_runs"]}
            self.assertIn("partial-batch", stalled_ids)
            self.assertEqual(stalled_ids["partial-batch"]["reason_code"], "unreturned_tool_calls")
            self.assertEqual(stalled_ids["partial-batch"]["pending_tool_calls"], 1)
            self.assertNotIn("parallel-reverse", stalled_ids)
            self.assertNotIn("parallel-reverse-id", stalled_ids)

            err_tools = [e["tool"] for e in rep["findings"]["tool_errors"]]
            self.assertIn("my_custom_tool", err_tools)

    def test_fifo_transcript_does_not_hang(self) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo unavailable on this platform")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fifo_path = root / "hanging.jsonl"
            os.mkfifo(fifo_path)
            good_path = root / "ok.jsonl"
            good_path.write_text(
                json.dumps({"source": "USER", "type": "USER_INPUT", "content": "No, fix it."}) + "\n",
                encoding="utf-8",
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_")}
            proc = subprocess.run(
                [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--transcripts-dir", str(root), "--format", "json"],
                capture_output=True,
                text=True,
                env=env,
                timeout=5,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rep = json.loads(proc.stdout)
            self.assertEqual(rep["summary"]["conversations_scanned"], 1)
            self.assertGreaterEqual(rep["summary"]["unreadable_transcripts"], 1)
            self.assertTrue(any("non_regular" in w or "unreadable" in w for w in rep["warnings"]))

    def test_unreadable_transcript_does_not_abort_fleet_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "good.jsonl"
            good.write_text(
                json.dumps({"source": "USER", "type": "USER_INPUT", "content": "No, wrong flag"}) + "\n",
                encoding="utf-8",
            )
            bad = root / "unreadable.jsonl"
            bad.write_text("{}", encoding="utf-8")
            bad.chmod(0o000)

            try:
                if os.geteuid() == 0:
                    self.skipTest("Running as root bypasses chmod 000 read check")
                env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_")}
                proc = subprocess.run(
                    [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--transcripts-dir", str(root), "--format", "json"],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                rep = json.loads(proc.stdout)
                self.assertEqual(rep["summary"]["conversations_scanned"], 1)
                self.assertEqual(rep["summary"]["unreadable_transcripts"], 1)
                self.assertEqual(rep["summary"]["user_corrections"], 1)
                self.assertTrue(any("unreadable" in w.lower() for w in rep["warnings"]))
            finally:
                bad.chmod(0o644)

    def test_offline_transcript_and_transcripts_dir_modes_and_lookback_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            t1 = root / "sample.jsonl"
            t1.write_text(
                "\n".join(
                    [
                        json.dumps({"source": "USER", "type": "USER_INPUT", "content": "Actually, stop and fix the typo."}),
                        "{corrupt",
                        json.dumps({"type": "TOOL_RESULT", "tool": "run_command", "command": "make test", "exit_code": 2, "stderr": "make: error"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_")}

            proc_file = subprocess.run(
                [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--transcript", str(t1), "--format", "json"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc_file.returncode, 0, proc_file.stderr)
            rep_file = json.loads(proc_file.stdout)
            self.assertEqual(rep_file["summary"]["conversations_scanned"], 1)
            self.assertEqual(rep_file["summary"]["malformed_lines"], 1)
            self.assertEqual(rep_file["summary"]["user_corrections"], 1)
            self.assertEqual(rep_file["summary"]["tool_errors"], 1)
            self.assertFalse(rep_file["scope"]["lookback_applied"])

            proc_file_md = subprocess.run(
                [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--transcript", str(t1), "--format", "markdown"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc_file_md.returncode, 0, proc_file_md.stderr)
            self.assertIn("Lookback: N/A (explicit --transcript override)", proc_file_md.stdout)

            proc_dir = subprocess.run(
                [sys.executable, str(SCAN_TRANSCRIPTS_PY), "--transcripts-dir", str(root), "--format", "json"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc_dir.returncode, 0, proc_dir.stderr)
            rep_dir = json.loads(proc_dir.stdout)
            self.assertEqual(rep_dir["summary"]["conversations_scanned"], 1)
            self.assertTrue(rep_dir["scope"]["lookback_applied"])
            self.assertEqual(rep_dir["scope"]["lookback_scope"], "directory_only")

            # Mixed mode (--transcript + --transcripts-dir)
            extra = Path(tmp) / "extra_dir"
            extra.mkdir()
            t2 = extra / "explicit_extra.jsonl"
            t2.write_text(json.dumps({"source": "USER", "content": "Hello"}) + "\n", encoding="utf-8")
            proc_mixed_json = subprocess.run(
                [
                    sys.executable,
                    str(SCAN_TRANSCRIPTS_PY),
                    "--days",
                    "7",
                    "--transcript",
                    str(t2),
                    "--transcripts-dir",
                    str(root),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc_mixed_json.returncode, 0, proc_mixed_json.stderr)
            rep_mixed = json.loads(proc_mixed_json.stdout)
            self.assertEqual(rep_mixed["scope"]["lookback_scope"], "mixed")

            proc_mixed_md = subprocess.run(
                [
                    sys.executable,
                    str(SCAN_TRANSCRIPTS_PY),
                    "--days",
                    "7",
                    "--transcript",
                    str(t2),
                    "--transcripts-dir",
                    str(root),
                    "--format",
                    "markdown",
                ],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc_mixed_md.returncode, 0, proc_mixed_md.stderr)
            self.assertIn(
                "Lookback: 7d (directory scan; explicit --transcript files bypass lookback)",
                proc_mixed_md.stdout,
            )


class TestAuditRoutines(unittest.TestCase):
    def test_synthetic_sidecars_defects_healthy_and_readonly_full_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            state_dir = root / "state"

            # (a) Location-independent healthy scheduled sidecar using declared ${repo_dir} workspace_arg
            healthy_dir = sidecars_dir / "healthy-digest"
            healthy_dir.mkdir(parents=True)
            (healthy_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": [
                            "CRON_TZ=America/Los_Angeles 0 9 * * 1-5",
                            "agentapi",
                            "new-conversation",
                            "--",
                            "Summarize open pull requests and flag failing checks.",
                        ],
                        "restart_policy": "always",
                        "display_name": "Weekday PR Digest",
                        "description": "Runs every weekday at 9:00 AM Pacific.",
                        "arguments": [
                            {"key": "repo_dir", "workspace_arg": {"label": "Repository"}}
                        ],
                        "agent_permissions": {
                            "workspace_uris": ["${repo_dir}"],
                            "access_grants": [
                                "command(gh pr list)",
                            ],
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            healthy_logs = sidecar_data_dir / "healthy-digest" / "logs"
            healthy_logs.mkdir(parents=True)
            (healthy_logs / "sidecar.log").write_text(
                "2026-12-05T16:00:00Z INFO scheduled run completed successfully (0 errors)\n",
                encoding="utf-8",
            )

            # (b) Broken scheduled sidecar
            broken_dir = sidecars_dir / "broken-bot"
            broken_dir.mkdir(parents=True)
            (broken_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": [
                            "* * * * *",
                            "agentapi",
                            "new-conversation",
                            "Run /tmp/ephemeral.py and report results",
                        ],
                        "restart_policy": "never",
                        "display_name": "Broken Bot",
                        "agent_permissions": {
                            "access_grants": [
                                "command(*)",
                                "read_file(/)",
                                "write_file(*)",
                                "mcp(*)",
                                "read_url(*)",
                                "allow(*)",
                            ]
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            # (c) Plugin sidecar with failing log entries at canonical sidecar_data/myplug/watcher/logs/
            plug_sidecar_dir = plugins_dir / "myplug" / "sidecars" / "watcher"
            plug_sidecar_dir.mkdir(parents=True)
            (plug_sidecar_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "command": "/bin/sh",
                        "args": ["-c", "echo watching"],
                        "restart_policy": "always",
                        "display_name": "MyPlug Watcher",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            plug_logs = sidecar_data_dir / "myplug" / "watcher" / "logs"
            plug_logs.mkdir(parents=True)
            (plug_logs / "sidecar.log").write_text(
                "\n".join(
                    [
                        "2026-12-05T15:00:00Z INFO starting watcher",
                        "2026-12-05T15:01:00Z ERROR failed to connect to upstream API",
                        "Traceback (most recent call last):",
                        '  File "/app/watch.py", line 12, in <module>',
                        "PermissionError: permission denied accessing socket",
                        "2026-12-05T15:02:00Z ERROR command auto-denied by policy",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # (d) Invalid JSON sidecar & missing builtin/command sidecar
            bad_json_dir = sidecars_dir / "corrupt-sidecar"
            bad_json_dir.mkdir(parents=True)
            (bad_json_dir / "sidecar.json").write_text("{invalid json", encoding="utf-8")

            missing_exec_dir = sidecars_dir / "no-exec-sidecar"
            missing_exec_dir.mkdir(parents=True)
            (missing_exec_dir / "sidecar.json").write_text(
                json.dumps({"display_name": "No Exec", "restart_policy": "always"}),
                encoding="utf-8",
            )

            # (e) Read-only config.json (healthy routine includes required projectId for agentapi new-conversation)
            config_json = root / "config.json"
            config_json.write_text(
                json.dumps(
                    {
                        "sidecars": {
                            "healthy-digest": {"enabled": True, "projectId": "proj-healthy"},
                            "broken-bot": {"enabled": True, "projectId": "proj-broken"},
                        },
                        "userSettings": {"keepMe": True},
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            before_snap = snapshot_tree(root)

            base_cmd = [
                sys.executable,
                str(AUDIT_ROUTINES_PY),
                "--sidecars-dir",
                str(sidecars_dir),
                "--plugins-dir",
                str(plugins_dir),
                "--sidecar-data-dir",
                str(sidecar_data_dir),
                "--state-dir",
                str(state_dir),
                "--config-json",
                str(config_json),
            ]

            proc_json = subprocess.run([*base_cmd, "--format", "json"], capture_output=True, text=True, check=False)
            self.assertEqual(proc_json.returncode, 0, f"stderr: {proc_json.stderr}")
            report = json.loads(proc_json.stdout)

            routines_by_id = {r["id"]: r for r in report["routines"]}
            self.assertEqual(routines_by_id["healthy-digest"]["findings"], [])

            broken_findings = routines_by_id["broken-bot"]["findings"]
            broken_codes = {f["code"] for f in broken_findings}
            self.assertIn("missing_cron_tz", broken_codes)
            self.assertIn("overly_frequent_schedule", broken_codes)
            self.assertIn("missing_prompt_separator", broken_codes)
            self.assertIn("invalid_restart_policy", broken_codes)
            self.assertIn("ephemeral_path_in_args", broken_codes)
            self.assertTrue("broad_access_grant" in broken_codes or "invalid_access_grant" in broken_codes)
            grant_evidence = " ".join(f.get("evidence", "") + " " + f.get("message", "") for f in broken_findings)
            for bad_grant in ("command(*)", "read_file(/)", "write_file(*)", "mcp(*)", "read_url(*)", "allow(*)"):
                self.assertIn(bad_grant, grant_evidence)
            # Raw prompt / arg text must NOT be echoed
            self.assertNotIn("/tmp/ephemeral.py", grant_evidence)

            plug_routine = routines_by_id["myplug/watcher"]
            self.assertEqual(plug_routine["source"], "plugin")
            self.assertGreater(plug_routine["runtime"]["error_lines"] + plug_routine["runtime"]["denied_lines"], 0)
            plug_codes = {f["code"] for f in plug_routine["findings"]}
            self.assertTrue(plug_codes.intersection({"failing_runtime_logs", "runtime_log_errors"}))

            self.assertIn("invalid_json", {f["code"] for f in routines_by_id["corrupt-sidecar"]["findings"]})
            self.assertIn("missing_entrypoint", {f["code"] for f in routines_by_id["no-exec-sidecar"]["findings"]})

            proc_md = subprocess.run([*base_cmd, "--format", "markdown"], capture_output=True, text=True, check=False)
            self.assertEqual(proc_md.returncode, 0, f"stderr: {proc_md.stderr}")
            md = proc_md.stdout
            self.assertIn("Routine Healthcheck", md)
            self.assertIn("CRITICAL", md)
            self.assertIn("WARNING", md)
            self.assertIn("broken-bot", md)
            self.assertIn("myplug/watcher", md)
            self.assertIn("healthy-digest", md)
            self.assertIn("sidecar://dashboard", md)

            # ENTIRE fixture directory tree (not just config.json) must remain unchanged
            self.assertEqual(snapshot_tree(root), before_snap)

    def test_no_credential_disclosure_in_routine_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            state_dir = root / "state"
            plugins_dir.mkdir()

            sc_dir = sidecars_dir / "leaky-bot"
            sc_dir.mkdir(parents=True)
            (sc_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": [
                            "* * * * *",
                            "agentapi",
                            "new-conversation",
                            "/tmp/out secret_alpha_999 Call https://user:s3cr3t-tok3n-xyz@example.com/api with Bearer sk-supersecret12345 and AKIAIOSFODNN7EXAMPLE",
                        ],
                        "restart_policy": "bogus_rp_secret_beta_888",
                    }
                ),
                encoding="utf-8",
            )
            sc_cmd_dir = sidecars_dir / "leaky-cmd"
            sc_cmd_dir.mkdir(parents=True)
            (sc_cmd_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "command": "/usr/bin/run-secret-basename-xyz",
                        "args": ["/tmp/out secret_alpha_999"],
                        "restart_policy": "always",
                        "agent_permissions": {
                            "access_grants": [
                                "short-malformed-secret-xyz",
                                "unknownwrap(wrap-secret-xyz)",
                            ]
                        },
                    }
                ),
                encoding="utf-8",
            )
            sc_builtin_dir = sidecars_dir / "leaky-builtin"
            sc_builtin_dir.mkdir(parents=True)
            (sc_builtin_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "secret-builtin-xyz",
                        "restart_policy": "always",
                    }
                ),
                encoding="utf-8",
            )
            logs_dir = sidecar_data_dir / "leaky-bot" / "logs"
            logs_dir.mkdir(parents=True)
            (logs_dir / "sidecar.log").write_text(
                "ERROR failed calling https://user:s3cr3t-tok3n-xyz@example.com/api header Bearer sk-supersecret12345 key AKIAIOSFODNN7EXAMPLE\n"
                "PermissionError: permission denied for AKIAIOSFODNN7EXAMPLE\n",
                encoding="utf-8",
            )
            events_dir = sidecar_data_dir / "leaky-bot" / "events"
            events_dir.mkdir(parents=True)
            (events_dir / "20261205_000000_ev.json").write_text(
                json.dumps(
                    {
                        "timestampMs": "1000",
                        "error": "HTTP 401 from https://user:s3cr3t-tok3n-xyz@example.com/api using Bearer sk-supersecret12345",
                    }
                ),
                encoding="utf-8",
            )
            runs_dir = state_dir / "leaky-bot"
            runs_dir.mkdir(parents=True)
            (runs_dir / "runs.jsonl").write_text(
                json.dumps(
                    {
                        "ts": "2026-12-05T16:00:00Z",
                        "run_id": "leaky-bot-1",
                        "result": "error",
                        "items": 0,
                        "note": "Failed token Bearer sk-supersecret12345 url https://user:s3cr3t-tok3n-xyz@example.com/api key AKIAIOSFODNN7EXAMPLE",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            for fmt in ("json", "markdown"):
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(AUDIT_ROUTINES_PY),
                        "--sidecars-dir",
                        str(sidecars_dir),
                        "--plugins-dir",
                        str(plugins_dir),
                        "--sidecar-data-dir",
                        str(sidecar_data_dir),
                        "--state-dir",
                        str(state_dir),
                        "--config-json",
                        str(root / "config.json"),
                        "--format",
                        fmt,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                combined = proc.stdout + "\n" + proc.stderr
                for secret in (
                    *SYNTHETIC_SECRETS,
                    "secret_alpha_999",
                    "bogus_rp_secret_beta_888",
                    "run-secret-basename-xyz",
                    "short-malformed-secret-xyz",
                    "wrap-secret-xyz",
                    "secret-builtin-xyz",
                ):
                    self.assertNotIn(secret, combined, f"Leaked secret {secret!r} in {fmt} routine report")
                if fmt == "json":
                    rep = json.loads(proc.stdout)
                    by_id = {r["id"]: r for r in rep["routines"]}
                    self.assertNotIn("command", by_id["leaky-cmd"])
                    self.assertEqual(by_id["leaky-cmd"]["execution_mode"], "command")
                    self.assertIsNone(by_id["leaky-cmd"]["builtin"])
                    self.assertFalse(by_id["leaky-cmd"]["uses_agentapi"])
                    self.assertEqual(by_id["leaky-builtin"]["execution_mode"], "builtin")
                    self.assertEqual(by_id["leaky-builtin"]["builtin"], "other")
                    self.assertEqual(by_id["leaky-bot"]["execution_mode"], "builtin")
                    self.assertEqual(by_id["leaky-bot"]["builtin"], "schedule")
                    self.assertTrue(by_id["leaky-bot"]["uses_agentapi"])

    def test_symlink_containment_blocks_sidecar_log_event_runs_and_config_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "outside-secret"
            outside.mkdir()
            secret_file = outside / "secret.txt"
            secret_file.write_text('{"command":"/bin/sh","secret":"AKIAIOSFODNN7EXAMPLE"}\nERROR AKIAIOSFODNN7EXAMPLE\n', encoding="utf-8")

            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            state_dir = root / "state"
            plugins_dir.mkdir()

            # Symlinked sidecar.json
            s_cfg = sidecars_dir / "linked-cfg"
            s_cfg.mkdir(parents=True)
            (s_cfg / "sidecar.json").symlink_to(secret_file)

            # Real sidecar with symlinked log, event, and runs.jsonl
            s_rt = sidecars_dir / "linked-runtime"
            s_rt.mkdir(parents=True)
            (s_rt / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": ["CRON_TZ=UTC 0 9 * * *", "agentapi", "new-conversation", "--", "Ping."],
                    }
                ),
                encoding="utf-8",
            )
            (sidecar_data_dir / "linked-runtime" / "logs").mkdir(parents=True)
            (sidecar_data_dir / "linked-runtime" / "logs" / "evil.log").symlink_to(secret_file)
            (sidecar_data_dir / "linked-runtime" / "events").mkdir(parents=True)
            (sidecar_data_dir / "linked-runtime" / "events" / "evil.json").symlink_to(secret_file)
            (state_dir / "linked-runtime").mkdir(parents=True)
            (state_dir / "linked-runtime" / "runs.jsonl").symlink_to(secret_file)

            # Symlinked config.json
            cfg_link = root / "config.json"
            cfg_link.symlink_to(secret_file)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--state-dir",
                    str(state_dir),
                    "--config-json",
                    str(cfg_link),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("AKIAIOSFODNN7EXAMPLE", proc.stdout + proc.stderr)
            rep = json.loads(proc.stdout)
            self.assertIn("symlink_blocked", rep["config_read_note"] or "")
            by_id = {r["id"]: r for r in rep["routines"]}
            self.assertIn("symlink_blocked", {f["code"] for f in by_id["linked-cfg"]["findings"]})
            rt_codes = [f["code"] for f in by_id["linked-runtime"]["findings"]]
            self.assertGreaterEqual(rt_codes.count("symlink_blocked"), 3)

            # Root-level symlink test: sidecar_data_dir itself and state_dir itself are symlinks
            linked_data_root = root / "linked_sidecar_data"
            linked_data_root.symlink_to(outside)
            linked_state_root = root / "linked_state_dir"
            linked_state_root.symlink_to(outside)
            proc_roots = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(linked_data_root),
                    "--state-dir",
                    str(linked_state_root),
                    "--config-json",
                    str(root / "missing-config.json"),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_roots.returncode, 0, proc_roots.stderr)
            self.assertNotIn("AKIAIOSFODNN7EXAMPLE", proc_roots.stdout + proc_roots.stderr)
            rep_roots = json.loads(proc_roots.stdout)
            root_sym_findings = [f for f in rep_roots["findings"] if f["code"] == "symlink_blocked"]
            self.assertGreaterEqual(len(root_sym_findings), 2)
            self.assertTrue(
                any("sidecar_data" in f["message"] or "sidecar_data" in f["routine_id"] for f in root_sym_findings)
            )
            self.assertTrue(
                any("state_dir" in f["message"] or "state_dir" in f["routine_id"] for f in root_sym_findings)
            )

    def test_fifo_runtime_log_does_not_hang(self) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo unavailable on this platform")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            plugins_dir.mkdir()

            d = sidecars_dir / "fifo-bot"
            d.mkdir(parents=True)
            (d / "sidecar.json").write_text(
                json.dumps({"command": "/bin/sh", "args": ["-c", "true"]}),
                encoding="utf-8",
            )
            logs_dir = sidecar_data_dir / "fifo-bot" / "logs"
            logs_dir.mkdir(parents=True)
            os.mkfifo(logs_dir / "pipe.log")

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(root / "config.json"),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}
            self.assertGreaterEqual(by_id["fifo-bot"]["runtime"]["unreadable_logs"], 1)
            self.assertEqual(by_id["fifo-bot"]["runtime"]["log_files"], 0)
            self.assertIn("unreadable_runtime_log", {f["code"] for f in by_id["fifo-bot"]["findings"]})

    def test_eggbot_runs_jsonl_telemetry_and_no_note_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            state_dir = root / "state"
            plugins_dir.mkdir()

            for sid in ("bot-with-runs", "bot-without-runs"):
                d = sidecars_dir / sid
                d.mkdir(parents=True)
                (d / "sidecar.json").write_text(
                    json.dumps(
                        {
                            "builtin": "schedule",
                            "args": ["CRON_TZ=UTC 0 9 * * *", "agentapi", "new-conversation", "--", "Digest."],
                        }
                    ),
                    encoding="utf-8",
                )

            runs_file = state_dir / "bot-with-runs" / "runs.jsonl"
            runs_file.parent.mkdir(parents=True)
            runs_file.write_text(
                "\n".join(
                    [
                        json.dumps({"ts": "2026-12-04T09:00:00Z", "run_id": "r1", "result": "ok", "items": 2, "note": "Bearer sk-supersecret12345"}),
                        json.dumps({"ts": "2026-12-05T09:00:00Z", "run_id": "r2", "result": "error", "items": 0, "note": "AKIAIOSFODNN7EXAMPLE"}),
                        json.dumps({"ts": "2026-12-05T10:00:00Z", "run_id": "r3", "result": "escalated", "items": 1, "note": "https://user:s3cr3t-tok3n-xyz@example.com/api"}),
                        "{broken json line",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            proc_json = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--state-dir",
                    str(state_dir),
                    "--config-json",
                    str(root / "config.json"),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
            for secret in SYNTHETIC_SECRETS:
                self.assertNotIn(secret, proc_json.stdout)
            rep = json.loads(proc_json.stdout)
            by_id = {r["id"]: r for r in rep["routines"]}

            # Missing runs.jsonl must produce 0 warnings
            self.assertEqual(by_id["bot-without-runs"]["findings"], [])
            self.assertFalse(by_id["bot-without-runs"]["telemetry"]["present"])

            # Present runs.jsonl must emit aggregate counts & findings without raw note text
            tel = by_id["bot-with-runs"]["telemetry"]
            self.assertTrue(tel["present"])
            self.assertEqual(tel["runs_logged"], 3)
            self.assertEqual(tel["ok_count"], 1)
            self.assertEqual(tel["error_count"], 1)
            self.assertEqual(tel["escalated_count"], 1)
            self.assertEqual(tel["malformed_lines"], 1)
            self.assertEqual(tel["last_run_ts"], "2026-12-05T10:00:00Z")
            codes = {f["code"] for f in by_id["bot-with-runs"]["findings"]}
            self.assertIn("telemetry_failures", codes)
            self.assertIn("telemetry_malformed", codes)

            proc_md = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--state-dir",
                    str(state_dir),
                    "--config-json",
                    str(root / "config.json"),
                    "--format",
                    "markdown",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_md.returncode, 0, proc_md.stderr)
            for secret in SYNTHETIC_SECRETS:
                self.assertNotIn(secret, proc_md.stdout)

    def test_invalid_utf8_and_non_hashable_restart_policy_do_not_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            plugins_dir.mkdir()

            # Invalid UTF-8 config.json
            bad_cfg = root / "config.json"
            bad_cfg.write_bytes(b"\xff\xfe\xfd invalid utf-8")

            # Invalid UTF-8 sidecar.json
            utf8_dir = sidecars_dir / "bad-utf8"
            utf8_dir.mkdir(parents=True)
            (utf8_dir / "sidecar.json").write_bytes(b"\xff\xfe\x00not-utf8")

            # Non-hashable restart_policy: list & dict on command sidecars
            list_dir = sidecars_dir / "list-rp"
            list_dir.mkdir(parents=True)
            (list_dir / "sidecar.json").write_text(
                json.dumps({"command": "/bin/sh", "args": ["-c", "true"], "restart_policy": ["always"]}),
                encoding="utf-8",
            )
            dict_dir = sidecars_dir / "dict-rp"
            dict_dir.mkdir(parents=True)
            (dict_dir / "sidecar.json").write_text(
                json.dumps({"command": "/bin/sh", "args": ["-c", "true"], "restart_policy": {"mode": "always"}}),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(bad_cfg),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rep = json.loads(proc.stdout)
            self.assertTrue(rep["config_read_note"])
            by_id = {r["id"]: r for r in rep["routines"]}
            self.assertIn("invalid_json", {f["code"] for f in by_id["bad-utf8"]["findings"]})
            self.assertIn("invalid_restart_policy", {f["code"] for f in by_id["list-rp"]["findings"]})
            self.assertIn("invalid_restart_policy", {f["code"] for f in by_id["dict-rp"]["findings"]})

    def test_canonical_plugin_ids_zero_cross_attribution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"

            valid_cmd = json.dumps({"command": "/bin/sh", "args": ["-c", "true"]})

            # Global `check` (enabled, healthy log)
            (sidecars_dir / "check").mkdir(parents=True)
            (sidecars_dir / "check" / "sidecar.json").write_text(valid_cmd, encoding="utf-8")
            (sidecar_data_dir / "check" / "logs").mkdir(parents=True)
            (sidecar_data_dir / "check" / "logs" / "sidecar.log").write_text("INFO healthy global check\n", encoding="utf-8")

            # Plugin `alpha/check` (disabled, failing log)
            (plugins_dir / "alpha" / "sidecars" / "check").mkdir(parents=True)
            (plugins_dir / "alpha" / "sidecars" / "check" / "sidecar.json").write_text(valid_cmd, encoding="utf-8")
            (sidecar_data_dir / "alpha" / "check" / "logs").mkdir(parents=True)
            (sidecar_data_dir / "alpha" / "check" / "logs" / "sidecar.log").write_text("ERROR alpha check failed\n", encoding="utf-8")

            # Plugin `beta/check` (disabled, no logs - must NOT inherit global `check` enabled/logs!)
            (plugins_dir / "beta" / "sidecars" / "check").mkdir(parents=True)
            (plugins_dir / "beta" / "sidecars" / "check" / "sidecar.json").write_text(valid_cmd, encoding="utf-8")

            # Plugin `alpha/job-a` (enabled, healthy log) and `alpha/job-b` (enabled, no canonical logs)
            (plugins_dir / "alpha" / "sidecars" / "job-a").mkdir(parents=True)
            (plugins_dir / "alpha" / "sidecars" / "job-a" / "sidecar.json").write_text(valid_cmd, encoding="utf-8")
            (sidecar_data_dir / "alpha" / "job-a" / "logs").mkdir(parents=True)
            (sidecar_data_dir / "alpha" / "job-a" / "logs" / "sidecar.log").write_text("INFO job-a ok\n", encoding="utf-8")

            (plugins_dir / "alpha" / "sidecars" / "job-b").mkdir(parents=True)
            (plugins_dir / "alpha" / "sidecars" / "job-b" / "sidecar.json").write_text(valid_cmd, encoding="utf-8")

            # Stray non-canonical `sidecar_data/alpha/logs/` must NOT be attributed to alpha/job-b!
            (sidecar_data_dir / "alpha" / "logs").mkdir(parents=True)
            (sidecar_data_dir / "alpha" / "logs" / "stray.log").write_text("ERROR stray plugin log\n", encoding="utf-8")

            config_json = root / "config.json"
            config_json.write_text(
                json.dumps(
                    {
                        "sidecars": {
                            "check": {"enabled": True},
                            "alpha/job-a": {"enabled": True},
                            "alpha/job-b": {"enabled": True},
                        }
                    }
                ),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(config_json),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}

            self.assertTrue(by_id["check"]["enabled"])
            self.assertEqual(by_id["check"]["findings"], [])

            self.assertFalse(by_id["alpha/check"]["enabled"])
            self.assertEqual(by_id["alpha/check"]["runtime"]["error_lines"], 1)

            self.assertFalse(by_id["beta/check"]["enabled"])
            self.assertEqual(by_id["beta/check"]["runtime"]["log_files"], 0)
            self.assertEqual(by_id["beta/check"]["findings"], [])

            self.assertTrue(by_id["alpha/job-a"]["enabled"])
            self.assertEqual(by_id["alpha/job-a"]["findings"], [])

            self.assertTrue(by_id["alpha/job-b"]["enabled"])
            self.assertEqual(by_id["alpha/job-b"]["runtime"]["log_files"], 0)
            self.assertEqual(by_id["alpha/job-b"]["runtime"]["error_lines"], 0)
            self.assertIn("silent_routine", {f["code"] for f in by_id["alpha/job-b"]["findings"]})

    def test_workspace_uris_file_root_and_workspace_arg_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            plugins_dir.mkdir()

            def _mk(name: str, extra: dict[str, Any]) -> None:
                d = sidecars_dir / name
                d.mkdir(parents=True)
                cfg: dict[str, Any] = {
                    "builtin": "schedule",
                    "args": ["CRON_TZ=UTC 0 9 * * *", "agentapi", "new-conversation", "--", "Check."],
                }
                cfg.update(extra)
                (d / "sidecar.json").write_text(json.dumps(cfg), encoding="utf-8")

            # 1. file:/// (filesystem root) and file://// (POSIX double-slash root) -> overly_broad_permission
            _mk("root-uri", {"agent_permissions": {"workspace_uris": ["file:///"]}})
            _mk("double-slash-root", {"agent_permissions": {"workspace_uris": ["file:////"]}})
            # 2. Declared ${repo_dir} workspace_arg -> 0 findings
            _mk(
                "declared-arg",
                {
                    "arguments": [{"key": "repo_dir", "workspace_arg": {"label": "Repo"}}],
                    "agent_permissions": {"workspace_uris": ["${repo_dir}"]},
                },
            )
            # 3. Declared non-workspace arg ${branch} -> invalid_workspace_uri
            _mk(
                "non-ws-arg",
                {
                    "arguments": [{"key": "branch", "string_arg": {"label": "Branch"}}],
                    "agent_permissions": {"workspace_uris": ["${branch}"]},
                },
            )
            # 4. Undeclared ${missing} -> invalid_workspace_uri
            _mk("undeclared-arg", {"agent_permissions": {"workspace_uris": ["${missing}"]}})
            # 5. Malformed URI causing urlsplit ValueError -> invalid_workspace_uri without aborting fleet
            _mk("malformed-uri", {"agent_permissions": {"workspace_uris": ["file://[invalid"]}})
            # 5b. Percent-encoded NUL byte (%00) -> invalid_workspace_uri without aborting fleet
            _mk("nul-byte-uri", {"agent_permissions": {"workspace_uris": ["file:///tmp/bad%00path"]}})
            # 6. Regular file URI (existing file outside /tmp) -> workspace_uri_not_directory
            _mk("regular-file-uri", {"agent_permissions": {"workspace_uris": ["file:///etc/hosts"]}})
            # 7. Valid existing durable absolute file:// URI (use /usr which exists outside /tmp)
            _mk("valid-uri", {"agent_permissions": {"workspace_uris": ["file:///usr"]}})

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(root / "config.json"),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}

            self.assertIn("overly_broad_permission", {f["code"] for f in by_id["root-uri"]["findings"]})
            self.assertIn("overly_broad_permission", {f["code"] for f in by_id["double-slash-root"]["findings"]})
            self.assertEqual(by_id["declared-arg"]["findings"], [])
            self.assertIn("invalid_workspace_uri", {f["code"] for f in by_id["non-ws-arg"]["findings"]})
            self.assertIn("invalid_workspace_uri", {f["code"] for f in by_id["undeclared-arg"]["findings"]})
            self.assertIn("invalid_workspace_uri", {f["code"] for f in by_id["malformed-uri"]["findings"]})
            self.assertIn("invalid_workspace_uri", {f["code"] for f in by_id["nul-byte-uri"]["findings"]})
            self.assertIn("workspace_uri_not_directory", {f["code"] for f in by_id["regular-file-uri"]["findings"]})
            self.assertEqual(by_id["valid-uri"]["findings"], [])

    def test_strict_schedule_validation_cron_zoneinfo_and_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            plugins_dir.mkdir()

            cases = {
                "bad-hour": ["CRON_TZ=UTC 0 25 * * *", "agentapi", "new-conversation", "--", "Hi."],
                "six-field-cron": ["CRON_TZ=UTC 0 0 9 * * *", "agentapi", "new-conversation", "--", "Hi."],
                "macro-daily": ["CRON_TZ=UTC @daily", "agentapi", "new-conversation", "--", "Hi."],
                "macro-every": ["CRON_TZ=UTC @every 5m", "agentapi", "new-conversation", "--", "Hi."],
                "bad-zone": ["CRON_TZ=Mars/Phobos 0 9 * * *", "agentapi", "new-conversation", "--", "Hi."],
                "no-cmd": ["CRON_TZ=UTC 0 9 * * *"],
                "no-cmd-reuse": ["CRON_TZ=UTC 0 9 * * *", "--reuse-conversation"],
                "empty-exe": ["CRON_TZ=UTC 0 9 * * *", "", "arg"],
                "valid-named-cron": ["CRON_TZ=America/New_York 0 9 * JAN MON-FRI", "agentapi", "new-conversation", "--", "Hi."],
            }
            for name, args in cases.items():
                d = sidecars_dir / name
                d.mkdir(parents=True)
                (d / "sidecar.json").write_text(
                    json.dumps({"builtin": "schedule", "args": args}),
                    encoding="utf-8",
                )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(root / "config.json"),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}

            self.assertIn("invalid_cron_expression", {f["code"] for f in by_id["bad-hour"]["findings"]})
            self.assertIn("invalid_cron_expression", {f["code"] for f in by_id["six-field-cron"]["findings"]})
            self.assertIn("invalid_cron_expression", {f["code"] for f in by_id["macro-daily"]["findings"]})
            self.assertIn("invalid_cron_expression", {f["code"] for f in by_id["macro-every"]["findings"]})
            self.assertIn("invalid_timezone", {f["code"] for f in by_id["bad-zone"]["findings"]})
            self.assertIn("missing_schedule_command", {f["code"] for f in by_id["no-cmd"]["findings"]})
            self.assertIn("missing_schedule_command", {f["code"] for f in by_id["no-cmd-reuse"]["findings"]})
            self.assertIn("missing_schedule_command", {f["code"] for f in by_id["empty-exe"]["findings"]})
            self.assertEqual(by_id["valid-named-cron"]["findings"], [])

    def test_corrupt_event_does_not_suppress_silent_routine_and_bounded_log_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            plugins_dir.mkdir()

            # (a) Enabled routine with ONLY a corrupt/truncated event file -> BOTH corrupt_event & silent_routine
            corrupt_dir = sidecars_dir / "corrupt-ev-bot"
            corrupt_dir.mkdir(parents=True)
            (corrupt_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": ["CRON_TZ=UTC 0 12 * * *", "agentapi", "new-conversation", "--", "Ping."],
                    }
                ),
                encoding="utf-8",
            )
            ev_dir = sidecar_data_dir / "corrupt-ev-bot" / "events"
            ev_dir.mkdir(parents=True)
            (ev_dir / "truncated.json").write_text('{"timestampMs": "123"', encoding="utf-8")

            # (b) Routine with 5,500 log lines where first 10 lines have ERROR and last 5,490 are INFO
            # Bounded 5,000-line tail should inspect only the last 5,000 lines (0 errors in tail!)
            big_dir = sidecars_dir / "big-log-bot"
            big_dir.mkdir(parents=True)
            (big_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": ["CRON_TZ=UTC 0 12 * * *", "agentapi", "new-conversation", "--", "Ping."],
                    }
                ),
                encoding="utf-8",
            )
            big_logs = sidecar_data_dir / "big-log-bot" / "logs"
            big_logs.mkdir(parents=True)
            lines = ["ERROR old error outside tail"] * 10 + ["INFO healthy line"] * 5490
            (big_logs / "sidecar.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

            # (c) Stale routine with old valid event containing error
            stale_dir = sidecars_dir / "stale-bot"
            stale_dir.mkdir(parents=True)
            (stale_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": ["CRON_TZ=UTC 0 12 * * *", "agentapi", "new-conversation", "--", "Check."],
                    }
                ),
                encoding="utf-8",
            )
            stale_events = sidecar_data_dir / "stale-bot" / "events"
            stale_events.mkdir(parents=True)
            ev_file = stale_events / "20261101_000000_ev.json"
            ev_file.write_text(json.dumps({"timestampMs": "1000", "error": "runner timed out"}), encoding="utf-8")
            old_ts = time.time() - 30 * 86400
            os.utime(ev_file, (old_ts, old_ts))

            # (d) Enabled routine with ONLY a recent invalid-UTF-8/binary log file -> corrupt_log + silent_routine
            bin_dir = sidecars_dir / "binary-log-bot"
            bin_dir.mkdir(parents=True)
            (bin_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": ["CRON_TZ=UTC 0 12 * * *", "agentapi", "new-conversation", "--", "Check."],
                    }
                ),
                encoding="utf-8",
            )
            bin_logs = sidecar_data_dir / "binary-log-bot" / "logs"
            bin_logs.mkdir(parents=True)
            (bin_logs / "sidecar.log").write_bytes(b"\xff\xfe\xfd\x80\x81 invalid utf8 log bytes\n")

            # (e) Enabled routine with >70 KB valid UTF-8 line where multibyte char straddles 65,536-byte boundary
            utf8_span_dir = sidecars_dir / "utf8-span-bot"
            utf8_span_dir.mkdir(parents=True)
            (utf8_span_dir / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": ["CRON_TZ=UTC 0 12 * * *", "agentapi", "new-conversation", "--", "Check."],
                    }
                ),
                encoding="utf-8",
            )
            utf8_span_logs = sidecar_data_dir / "utf8-span-bot" / "logs"
            utf8_span_logs.mkdir(parents=True)
            # 65535 ASCII bytes + 4-byte UTF-8 emoji '🚀' straddling byte 65536 + >5KB trailing ASCII
            spanning_line = ("INFO " + "a" * 65530 + "🚀" + "é" + "b" * 6000 + "\n").encode("utf-8")
            self.assertGreater(len(spanning_line), 70_000)
            (utf8_span_logs / "sidecar.log").write_bytes(spanning_line)

            config_json = root / "config.json"
            config_json.write_text(
                json.dumps(
                    {
                        "sidecars": {
                            "corrupt-ev-bot": {"enabled": True, "projectId": "p1"},
                            "big-log-bot": {"enabled": True, "projectId": "p2"},
                            "stale-bot": {"enabled": True, "projectId": "p3"},
                            "binary-log-bot": {"enabled": True, "projectId": "p4"},
                            "utf8-span-bot": {"enabled": True, "projectId": "p5"},
                        }
                    }
                ),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(config_json),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}

            corrupt_codes = {f["code"] for f in by_id["corrupt-ev-bot"]["findings"]}
            self.assertIn("corrupt_event", corrupt_codes)
            self.assertIn("silent_routine", corrupt_codes)
            self.assertEqual(by_id["corrupt-ev-bot"]["runtime"]["event_files"], 0)
            self.assertEqual(by_id["corrupt-ev-bot"]["runtime"]["corrupt_events"], 1)

            self.assertEqual(by_id["big-log-bot"]["runtime"]["error_lines"], 0)
            self.assertEqual(by_id["big-log-bot"]["findings"], [])

            stale_codes = {f["code"] for f in by_id["stale-bot"]["findings"]}
            self.assertIn("stale_routine", stale_codes)
            self.assertTrue(stale_codes.intersection({"runtime_log_errors", "failing_runtime_logs"}))

            bin_codes = {f["code"] for f in by_id["binary-log-bot"]["findings"]}
            self.assertGreaterEqual(by_id["binary-log-bot"]["runtime"]["unreadable_logs"], 1)
            self.assertEqual(by_id["binary-log-bot"]["runtime"]["recent_log_files"], 0)
            self.assertIn("corrupt_log", bin_codes)
            self.assertIn("silent_routine", bin_codes)

            self.assertEqual(by_id["utf8-span-bot"]["runtime"]["recent_log_files"], 1)
            self.assertEqual(by_id["utf8-span-bot"]["runtime"]["unreadable_logs"], 0)
            self.assertEqual(by_id["utf8-span-bot"]["findings"], [])

    def test_exact_enabled_and_missing_project_id_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            plugins_dir.mkdir()

            for name in ("proj-only-disabled", "enabled-no-proj", "enabled-with-proj"):
                d = sidecars_dir / name
                d.mkdir(parents=True)
                (d / "sidecar.json").write_text(
                    json.dumps(
                        {
                            "builtin": "schedule",
                            "args": ["CRON_TZ=UTC 0 9 * * *", "agentapi", "new-conversation", "--", "Ping."],
                        }
                    ),
                    encoding="utf-8",
                )
                logs = sidecar_data_dir / name / "logs"
                logs.mkdir(parents=True)
                (logs / "sidecar.log").write_text("INFO ok\n", encoding="utf-8")

            # Direct `command: "agentapi"` sidecars creating conversations
            for name in ("direct-agentapi-no-proj", "direct-agentapi-with-proj"):
                d = sidecars_dir / name
                d.mkdir(parents=True)
                (d / "sidecar.json").write_text(
                    json.dumps(
                        {
                            "command": "agentapi",
                            "args": ["new-conversation", "--", "Ping."],
                        }
                    ),
                    encoding="utf-8",
                )
                logs = sidecar_data_dir / name / "logs"
                logs.mkdir(parents=True)
                (logs / "sidecar.log").write_text("INFO ok\n", encoding="utf-8")

            config_json = root / "config.json"
            config_json.write_text(
                json.dumps(
                    {
                        "sidecars": {
                            "proj-only-disabled": {"projectId": "proj-1"},
                            "enabled-no-proj": {"enabled": True},
                            "enabled-with-proj": {"enabled": True, "projectId": "proj-ok"},
                            "direct-agentapi-no-proj": {"enabled": True},
                            "direct-agentapi-with-proj": {"enabled": True, "projectId": "proj-direct"},
                        }
                    }
                ),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(config_json),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}

            self.assertFalse(by_id["proj-only-disabled"]["enabled"])
            self.assertEqual(by_id["proj-only-disabled"]["findings"], [])

            self.assertTrue(by_id["enabled-no-proj"]["enabled"])
            self.assertIn("missing_project_id", {f["code"] for f in by_id["enabled-no-proj"]["findings"]})

            self.assertTrue(by_id["enabled-with-proj"]["enabled"])
            self.assertEqual(by_id["enabled-with-proj"]["findings"], [])

            self.assertTrue(by_id["direct-agentapi-no-proj"]["enabled"])
            self.assertTrue(by_id["direct-agentapi-no-proj"]["uses_agentapi"])
            self.assertIn("missing_project_id", {f["code"] for f in by_id["direct-agentapi-no-proj"]["findings"]})

            self.assertTrue(by_id["direct-agentapi-with-proj"]["enabled"])
            self.assertTrue(by_id["direct-agentapi-with-proj"]["uses_agentapi"])
            self.assertNotIn("missing_project_id", {f["code"] for f in by_id["direct-agentapi-with-proj"]["findings"]})
            self.assertEqual(by_id["direct-agentapi-with-proj"]["findings"], [])

    def test_unicode_superscript_cron_does_not_abort_fleet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            plugins_dir.mkdir()

            for name, expr in (
                ("a-super-digit", "CRON_TZ=UTC ² 9 * * *"),
                ("b-super-step", "CRON_TZ=UTC */² 9 * * *"),
                ("z-valid-after", "CRON_TZ=UTC 0 9 * * *"),
            ):
                d = sidecars_dir / name
                d.mkdir(parents=True)
                (d / "sidecar.json").write_text(
                    json.dumps(
                        {
                            "builtin": "schedule",
                            "args": [expr, "agentapi", "new-conversation", "--", "Check."],
                        }
                    ),
                    encoding="utf-8",
                )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(root / "config.json"),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}
            self.assertIn("z-valid-after", by_id)
            self.assertEqual(by_id["z-valid-after"]["findings"], [])
            self.assertIn("invalid_cron_expression", {f["code"] for f in by_id["a-super-digit"]["findings"]})
            self.assertIn("invalid_cron_expression", {f["code"] for f in by_id["b-super-step"]["findings"]})

    def test_tail_slice_precedes_strict_utf8_and_preserves_u2028_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            state_dir = root / "state"
            plugins_dir.mkdir()

            # 1) Log with one older corrupt byte line followed by 5,000 valid recent lines.
            d_log = sidecars_dir / "old-corrupt-recent-ok"
            d_log.mkdir(parents=True)
            (d_log / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": ["CRON_TZ=UTC 0 9 * * *", "agentapi", "new-conversation", "--", "Hi."],
                    }
                ),
                encoding="utf-8",
            )
            logs_dir = sidecar_data_dir / "old-corrupt-recent-ok" / "logs"
            logs_dir.mkdir(parents=True)
            (logs_dir / "sidecar.log").write_bytes(
                b"\xff\xfe bad old line\n" + (b"INFO healthy line\n" * 5000)
            )

            # 2) Telemetry runs.jsonl containing U+2028 (Line Separator) inside a single valid JSONL record.
            d_tel = sidecars_dir / "u2028-telemetry"
            d_tel.mkdir(parents=True)
            (d_tel / "sidecar.json").write_text(
                json.dumps(
                    {
                        "builtin": "schedule",
                        "args": ["CRON_TZ=UTC 0 9 * * *", "agentapi", "new-conversation", "--", "Hi."],
                    }
                ),
                encoding="utf-8",
            )
            tel_logs = sidecar_data_dir / "u2028-telemetry" / "logs"
            tel_logs.mkdir(parents=True)
            (tel_logs / "sidecar.log").write_text("INFO ok\n", encoding="utf-8")
            bot_state = state_dir / "u2028-telemetry"
            bot_state.mkdir(parents=True)
            record = '{"ts":"2026-12-05T12:00:00Z","run_id":"r1","result":"ok","items":1,"note":"line1\u2028line2"}\n'
            (bot_state / "runs.jsonl").write_text(record, encoding="utf-8")

            config_json = root / "config.json"
            config_json.write_text(
                json.dumps(
                    {
                        "sidecars": {
                            "old-corrupt-recent-ok": {"enabled": True, "projectId": "p1"},
                            "u2028-telemetry": {"enabled": True, "projectId": "p2"},
                        }
                    }
                ),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--state-dir",
                    str(state_dir),
                    "--config-json",
                    str(config_json),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}

            self.assertEqual(by_id["old-corrupt-recent-ok"]["runtime"]["recent_log_files"], 1)
            self.assertEqual(by_id["old-corrupt-recent-ok"]["runtime"]["unreadable_logs"], 0)
            self.assertEqual(by_id["old-corrupt-recent-ok"]["findings"], [])

            tel = by_id["u2028-telemetry"]["telemetry"]
            self.assertEqual(tel["runs_logged"], 1)
            self.assertEqual(tel["ok_count"], 1)
            self.assertEqual(tel["malformed_lines"], 0)
            self.assertEqual(by_id["u2028-telemetry"]["findings"], [])

    def test_omitted_vs_explicit_restart_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sidecars_dir = root / "sidecars"
            plugins_dir = root / "plugins"
            sidecar_data_dir = root / "sidecar_data"
            plugins_dir.mkdir()

            def _mk(name: str, extra: dict[str, Any]) -> None:
                d = sidecars_dir / name
                d.mkdir(parents=True)
                cfg: dict[str, Any] = {
                    "builtin": "schedule",
                    "args": ["CRON_TZ=UTC 0 9 * * *", "agentapi", "new-conversation", "--", "Hi."],
                }
                cfg.update(extra)
                (d / "sidecar.json").write_text(json.dumps(cfg), encoding="utf-8")

            _mk("omitted-rp", {})
            _mk("explicit-on-failure", {"restart_policy": "on-failure"})
            _mk("explicit-never", {"restart_policy": "never"})
            _mk("invalid-str-rp", {"restart_policy": "unless-stopped"})

            proc = subprocess.run(
                [
                    sys.executable,
                    str(AUDIT_ROUTINES_PY),
                    "--sidecars-dir",
                    str(sidecars_dir),
                    "--plugins-dir",
                    str(plugins_dir),
                    "--sidecar-data-dir",
                    str(sidecar_data_dir),
                    "--config-json",
                    str(root / "config.json"),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            by_id = {r["id"]: r for r in json.loads(proc.stdout)["routines"]}

            self.assertEqual(by_id["omitted-rp"]["findings"], [])
            self.assertIsNone(by_id["omitted-rp"]["restart_policy"])
            self.assertEqual(by_id["explicit-on-failure"]["findings"][0]["severity"], "WARNING")
            self.assertEqual(by_id["explicit-on-failure"]["findings"][0]["code"], "invalid_restart_policy")
            self.assertEqual(by_id["explicit-on-failure"]["restart_policy"], "on-failure")
            self.assertEqual(by_id["explicit-never"]["findings"][0]["severity"], "WARNING")
            self.assertEqual(by_id["explicit-never"]["findings"][0]["code"], "invalid_restart_policy")
            self.assertEqual(by_id["explicit-never"]["restart_policy"], "never")
            self.assertEqual(by_id["invalid-str-rp"]["findings"][0]["severity"], "CRITICAL")
            self.assertEqual(by_id["invalid-str-rp"]["findings"][0]["code"], "invalid_restart_policy")
            self.assertEqual(by_id["invalid-str-rp"]["restart_policy"], "invalid")


if __name__ == "__main__":
    unittest.main()
