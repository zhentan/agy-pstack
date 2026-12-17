"""Tests for pstack-evolve dream_scan.py (cross-project nightly scanner) and evolve_report.py."""

from __future__ import annotations

import http.server
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = REPO_ROOT / "plugins" / "pstack-evolve"
DREAM_SCAN_SCRIPT = PLUGIN_SRC / "skills" / "dream" / "scripts" / "dream_scan.py"
EVOLVE_REPORT_SCRIPT = PLUGIN_SRC / "skills" / "dream-review" / "scripts" / "evolve_report.py"
AUDIT_ROUTINES_SCRIPT = (
    REPO_ROOT / "plugins" / "dr-eggbot" / "skills" / "routine-healthcheck" / "scripts" / "audit-routines.py"
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestDreamScan(unittest.TestCase):
    def test_discover_workspace_projects_includes_root_and_children_excludes_bench_dotfiles_and_memory(self) -> None:
        mod = _load_module("dream_scan_disc", DREAM_SCAN_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-dream-disc-") as td:
            root = Path(td)
            projects_root = root / "Projects"
            memory_dir = projects_root / ".pstack-evolve" / "memory"
            projects_json_dir = root / "config" / "projects"
            projects_json_dir.mkdir(parents=True)

            entries = {
                "proj-root": {
                    "id": "proj-root",
                    "name": "Projects",
                    "projectResources": {"resources": [{"folderUri": projects_root.as_uri()}]},
                },
                "proj-repo": {
                    "id": "proj-repo",
                    "name": "OpenRayneo",
                    "projectResources": {
                        "resources": [{"gitFolder": {"folderUri": (projects_root / "OpenRayneo").as_uri()}}]
                    },
                },
                "proj-inbox": {
                    "id": "proj-inbox",
                    "name": "blind-judge-inbox",
                    "projectResources": {
                        "resources": [
                            {
                                "folderUri": (
                                    projects_root / "agy-pstack" / "benchmarks" / "results" / "p1" / "blind-judge-inbox"
                                ).as_uri()
                            }
                        ]
                    },
                },
                "proj-memory": {
                    "id": "proj-memory",
                    "name": "memory",
                    "projectResources": {"resources": [{"folderUri": memory_dir.as_uri()}]},
                },
                "proj-worktree": {
                    "id": "proj-worktree",
                    "name": "wt",
                    "projectResources": {
                        "resources": [{"folderUri": (projects_root / ".worktrees" / "wt1").as_uri()}]
                    },
                },
                "proj-tmp": {
                    "id": "proj-tmp",
                    "name": "bench-p1",
                    "projectResources": {"resources": [{"folderUri": "file:///tmp/bench-p1-run1"}]},
                },
                "proj-empty": {
                    "id": "proj-empty",
                    "name": "CLI Project",
                    "projectResources": {"resources": []},
                },
            }
            for pid, data in entries.items():
                (projects_json_dir / f"{pid}.json").write_text(json.dumps(data), encoding="utf-8")

            included, excluded = mod.discover_workspace_projects(
                projects_dir=projects_json_dir,
                projects_root=projects_root,
                memory_dir=memory_dir,
            )
            inc_ids = {p["project_id"] for p in included}
            exc_ids = {p["project_id"] for p in excluded}
            self.assertEqual(inc_ids, {"proj-root", "proj-repo"})
            self.assertEqual(
                exc_ids,
                {"proj-inbox", "proj-memory", "proj-worktree", "proj-tmp", "proj-empty"},
            )

    def test_redact_secrets_scrubs_all_credential_classes(self) -> None:
        mod = _load_module("dream_scan_red", DREAM_SCAN_SCRIPT)
        jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcDEF1234567890"
        sample = (
            "No, don't commit sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz123456 "
            "or ghp_1234567890abcdefghijklmnopqrstuvwxyz "
            "or gho_9876543210abcdefghijklmnopqrstuvwxyz "
            "or AKIAIOSFODNN7EXAMPLE "
            "or Bearer supersecrettokenvalue123456 "
            f"or {jwt} "
            "or x-antigravity-csrf-token: csrf-secret-9999999 "
            "or password=MySecretPass123! "
            "or -----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY----- "
            "and keep normal python3 -m unittest discover -s tests intact."
        )
        redacted = mod.redact_secrets(sample)
        for leak in (
            "sk-proj-",
            "ghp_1234",
            "gho_9876",
            "AKIAIOSFODNN7EXAMPLE",
            "supersecrettokenvalue",
            "eyJhbGci",
            "csrf-secret-9999999",
            "MySecretPass123",
            "MIIEpAIBAAKCAQEA",
        ):
            self.assertNotIn(leak, redacted, f"Secret leaked: {leak}")
        self.assertIn("[REDACTED]", redacted)
        self.assertIn("python3 -m unittest discover -s tests", redacted)

    def test_ls_client_rejects_non_loopback_and_redirects(self) -> None:
        mod = _load_module("dream_scan_ls", DREAM_SCAN_SCRIPT)
        with self.assertRaises(ValueError):
            mod._build_ls_url("example.com:8080")
        with self.assertRaises(ValueError):
            mod._build_ls_url("192.168.1.10:8080")

        class _RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.send_response(302)
                self.send_header("Location", "http://evil.invalid/steal")
                self.end_headers()
                self.wfile.write(b"SENSITIVE_ERROR_BODY_SHOULD_NOT_ECHO")

            def log_message(self, fmt: str, *args) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), _RedirectHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            url = mod._build_ls_url(f"127.0.0.1:{port}")
            with self.assertRaises(RuntimeError) as ctx:
                mod._post_list_conversations(url, "fake-csrf", {"projectId": "p1"})
            self.assertNotIn("SENSITIVE_ERROR_BODY", str(ctx.exception))
        finally:
            server.shutdown()
            server.server_close()

    def test_scan_extracts_friction_redacted_snippets_and_audit_spikes(self) -> None:
        mod = _load_module("dream_scan_sig", DREAM_SCAN_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-dream-sig-") as td:
            root = Path(td)
            tpath = root / "conv1" / ".system_generated" / "logs" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True)
            lines = [
                json.dumps({"type": "USER_INPUT", "content": "No, actually stop using sk-proj-SecretKeyValue998877665544332211 in tests!"}),
                "{malformed json line",
                json.dumps({"type": "TOOL_CALL", "tool": "run_command", "args": {"CommandLine": "pytest tests/foo.py"}, "status": "ERROR", "output": "Command exited with code 1"}),
                json.dumps({"type": "TOOL_CALL", "tool": "run_command", "args": {"CommandLine": "pytest tests/foo.py"}, "status": "ERROR", "output": "Command exited with code 1"}),
                json.dumps({"type": "TOOL_CALL", "tool": "run_command", "args": {"CommandLine": "codex exec review --base main"}, "status": "OK", "output": "Command exited with code 0"}),
                json.dumps({"type": "TOOL_CALL", "tool": "run_command", "args": {"CommandLine": "codex exec -s read-only"}, "status": "OK", "output": "Command exited with code 0"}),
                json.dumps({"type": "TOOL_CALL", "tool": "run_command", "args": {"CommandLine": "codex exec -s read-only"}, "status": "OK", "output": "Command exited with code 0"}),
                json.dumps({"type": "TOOL_CALL", "tool": "run_command", "args": {"CommandLine": "codex exec -s read-only"}, "status": "OK", "output": "Command exited with code 0"}),
                json.dumps({"type": "TOOL_CALL", "tool": "run_command", "args": {"CommandLine": "cat /etc/shadow"}, "status": "DENIED", "output": "Permission denied"}),
            ]
            tpath.write_text("\n".join(lines) + "\n", encoding="utf-8")

            sig = mod.scan_transcript_signals(
                tpath,
                scope_root=root,
                rel_parts=("conv1", ".system_generated", "logs", "transcript.jsonl"),
            )
            self.assertEqual(sig["malformed_lines"], 1)
            self.assertEqual(sig["corrections"], 1)
            self.assertGreaterEqual(sig["retry_loops"], 1)
            self.assertGreaterEqual(sig["tool_errors"], 2)
            self.assertEqual(sig["permission_denials"], 1)
            self.assertEqual(sig["audit_rounds"], 4)
            self.assertTrue(sig["audit_spike"])
            self.assertEqual(len(sig["snippets"]), 1)
            self.assertLessEqual(len(sig["snippets"][0]["text"]), 240)
            self.assertNotIn("sk-proj-", sig["snippets"][0]["text"])
            self.assertIn("[REDACTED]", sig["snippets"][0]["text"])

            # Symlinked transcript must be refused safely
            sym_path = root / "conv2" / "transcript.jsonl"
            sym_path.parent.mkdir(parents=True)
            os.symlink(tpath, sym_path)
            sym_sig = mod.scan_transcript_signals(
                sym_path,
                scope_root=root,
                rel_parts=("conv2", "transcript.jsonl"),
            )
            self.assertTrue(sym_sig["symlink_blocked"])

    def test_append_telemetry_and_routine_run_log_have_zero_prose_and_pass_healthcheck(self) -> None:
        mod = _load_module("dream_scan_tel", DREAM_SCAN_SCRIPT)
        audit_mod = _load_module("audit_routines_tel", AUDIT_ROUTINES_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-dream-tel-") as td:
            root = Path(td)
            tel_path = root / "metrics" / "daily_telemetry.jsonl"
            fake_report = {
                "generated_at": "2026-12-09T23:00:00Z",
                "window_hours": 24,
                "projects_scanned": 3,
                "totals": {
                    "conversations": 5,
                    "corrections": 2,
                    "retry_loops": 1,
                    "tool_errors": 4,
                    "permission_denials": 0,
                    "stalls": 0,
                    "audit_spikes": 1,
                },
                "inbox_items": ["Remember to test offline mode"],
                "snippets": [{"text": "SECRET_PROSE_MUST_NOT_ENTER_TELEMETRY"}],
            }
            row = mod.append_daily_telemetry(tel_path, fake_report)
            self.assertEqual(row["conversations_scanned"], 5)
            self.assertEqual(row["inbox_items"], 1)
            raw = tel_path.read_text(encoding="utf-8")
            self.assertNotIn("SECRET_PROSE", raw)
            self.assertNotIn("Remember to test offline mode", raw)

            state_dir = root / "state" / "eggbots"
            run_log = mod.append_routine_run_log(state_dir, "ok", note="proposed=2")
            self.assertTrue(run_log.is_file())
            findings: list[dict] = []
            tel = audit_mod._inspect_eggbot_telemetry(
                state_dir=state_dir,
                routine_id="pstack-evolve-dream",
                source="user",
                add_finding=lambda sev, code, msg, ev="": findings.append(
                    {"severity": sev, "code": code, "message": msg}
                ),
            )
            self.assertTrue(tel["present"])
            self.assertEqual(tel["ok_count"], 1)
            self.assertEqual(tel["error_count"], 0)
            self.assertEqual(findings, [])

    def test_real_antigravity_transcript_planner_generic_retry_and_title_exclusion(self) -> None:
        mod = _load_module("dream_scan_real", DREAM_SCAN_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-dream-real-") as td:
            root = Path(td)
            tpath = root / "conv-real" / ".system_generated" / "logs" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True)
            lines = [
                # SYSTEM_MESSAGE mentioning 403 forbidden must NOT count as permission denial or tool error
                json.dumps({"type": "SYSTEM_MESSAGE", "content": "Never ignore 403 forbidden or Command exited with code 1 in hooks."}),
                # PLANNER_RESPONSE + GENERIC read_file body mentioning error must NOT count as tool error
                json.dumps({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file", "arguments": {"Path": "/repo/a.py"}}]}),
                json.dumps({"type": "GENERIC", "status": "DONE", "content": "Created At: 2026-12-09\nShowing lines 1-5 of 5\n1: Command exited with code 1\n2: Permission denied\n"}),
                # Two identical failing run_command calls recorded via PLANNER_RESPONSE -> GENERIC
                json.dumps({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "arguments": {"CommandLine": "pytest tests/x.py"}}]}),
                json.dumps({"type": "GENERIC", "status": "DONE", "content": "Command exited with code 1\nAssertionError"}),
                json.dumps({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "arguments": {"CommandLine": "pytest tests/x.py"}}]}),
                json.dumps({"type": "GENERIC", "status": "DONE", "content": "Command exited with code 1\nAssertionError"}),
                # codex-account wrapper must count toward audit_rounds
                json.dumps({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "arguments": {"CommandLine": "codex-account acct1 exec review --base main"}}]}),
            ]
            tpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
            sig = mod.scan_transcript_signals(
                tpath,
                scope_root=root,
                rel_parts=("conv-real", ".system_generated", "logs", "transcript.jsonl"),
            )
            self.assertEqual(sig["permission_denials"], 0)
            self.assertEqual(sig["tool_errors"], 2)
            self.assertEqual(sig["retry_loops"], 1)
            self.assertEqual(sig["audit_rounds"], 1)

            # Live Antigravity title lives in annotations.title
            self.assertTrue(
                mod._is_excluded_conversation({"annotations": {"title": "Bench full3arm pilot-01 — Run 1"}, "metadata": {}})
            )
            self.assertTrue(
                mod._is_excluded_conversation({"annotations": {"title": "pstack-evolve-dream nightly"}, "metadata": None})
            )
            self.assertFalse(
                mod._is_excluded_conversation({"annotations": {"title": "Implement voice bridge"}, "metadata": {}})
            )

    def test_redact_secrets_handles_json_quoted_and_url_creds_without_corrupting_paths(self) -> None:
        mod = _load_module("dream_scan_red2", DREAM_SCAN_SCRIPT)
        sample = (
            '{"x-antigravity-csrf-token": "csrf-json-secret-999", "password": "my secret pass", "api_key": "tok-abc-123"} '
            'url=https://alice:SuperSecretPass@example.com/repo '
            'File "/home/alice/Projects/agy-pstack/benchmarks/evolve_skill.py"'
        )
        red = mod.redact_secrets(sample)
        for leak in ("csrf-json-secret-999", "my secret pass", "tok-abc-123", "SuperSecretPass"):
            self.assertNotIn(leak, red, f"Leaked: {leak}")
        self.assertIn("/home/alice/Projects/agy-pstack/benchmarks/evolve_skill.py", red)

    def test_tail_truncation_keeps_recent_events_and_rejects_symlink_telemetry_parent(self) -> None:
        mod = _load_module("dream_scan_tail", DREAM_SCAN_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-dream-tail-") as td:
            root = Path(td)
            tpath = root / "big" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True)
            # Build > 2 KB file and pass small max_bytes override to verify tail retention
            filler = json.dumps({"type": "USER_INPUT", "content": "hello " + ("a" * 300)}) + "\n"
            recent = json.dumps({"type": "USER_INPUT", "content": "No, actually fix the tail bug!"}) + "\n"
            tpath.write_text((filler * 12) + recent, encoding="utf-8")
            sig = mod.scan_transcript_signals(
                tpath,
                scope_root=root,
                rel_parts=("big", "transcript.jsonl"),
                max_bytes=1024,
            )
            self.assertTrue(sig["truncated"])
            self.assertEqual(sig["corrections"], 1)
            self.assertEqual(sig["malformed_lines"], 0)

            # Symlinked parent directory for telemetry must be refused
            real_dir = root / "real"
            real_dir.mkdir()
            sym_parent = root / "sym_metrics"
            os.symlink(real_dir, sym_parent)
            with self.assertRaises(ValueError):
                mod.append_daily_telemetry(sym_parent / "daily_telemetry.jsonl", {"totals": {}})


class TestEvolveReport(unittest.TestCase):
    def test_record_decision_appends_sanitized_jsonl(self) -> None:
        mod = _load_module("evolve_report_dec", EVOLVE_REPORT_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-rep-dec-") as td:
            mem = Path(td)
            row = mod.record_decision(
                mem,
                date="2026-12-09",
                proposal_id="P1",
                category="TASTE_RULE",
                action="approve",
                reason="rejected sk-proj-VerySecretKey1234567890abcdef",
            )
            self.assertEqual(row["action"], "approve")
            self.assertNotIn("sk-proj-", row["reason"])
            self.assertIn("[REDACTED]", row["reason"])
            log_file = mem / "metrics" / "dream_decisions.jsonl"
            self.assertTrue(log_file.is_file())
            loaded = json.loads(log_file.read_text(encoding="utf-8").strip())
            self.assertEqual(loaded["proposal_id"], "P1")

            with self.assertRaises(ValueError):
                mod.record_decision(
                    mem,
                    date="2026-12-09",
                    proposal_id="P2",
                    category="TASTE_RULE",
                    action="silently_mutate",
                )

    def test_add_eval_case_creates_dev_or_holdout_case_and_rejects_traversal(self) -> None:
        mod = _load_module("evolve_report_case", EVOLVE_REPORT_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-rep-case-") as td:
            mem = Path(td)
            cdir = mod.add_eval_case(
                mem,
                skill="code-review",
                case_id="missing-test-evidence",
                split="dev",
                input_text="Review a diff that claims tests passed without running them.",
                expected_text="Must flag unsupported verification claim.",
            )
            self.assertEqual(cdir, mem / "evals" / "code-review" / "cases" / "missing-test-evidence")
            self.assertTrue((cdir / "input.md").is_file())
            self.assertTrue((cdir / "expected.md").is_file())
            self.assertTrue((mem / "evals" / "code-review" / "grader.md").is_file())

            hdir = mod.add_eval_case(
                mem,
                skill="code-review",
                case_id="holdout-01",
                split="holdout",
                input_text="Locked holdout input",
            )
            self.assertEqual(hdir, mem / "evals" / "code-review" / "holdout_cases" / "holdout-01")

            # Refuses duplicate without force=True
            with self.assertRaises(FileExistsError):
                mod.add_eval_case(
                    mem,
                    skill="code-review",
                    case_id="missing-test-evidence",
                    split="dev",
                    input_text="overwrite attempt",
                )

            # Refuses path traversal
            with self.assertRaises(ValueError):
                mod.add_eval_case(
                    mem,
                    skill="../escape",
                    case_id="c1",
                    split="dev",
                    input_text="bad",
                )
            with self.assertRaises(ValueError):
                mod.add_eval_case(
                    mem,
                    skill="code-review",
                    case_id="../escape",
                    split="dev",
                    input_text="bad",
                )

    def test_report_verdicts_insufficient_improving_flat_and_regressing(self) -> None:
        mod = _load_module("evolve_report_rep", EVOLVE_REPORT_SCRIPT)
        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)

        # 1. INSUFFICIENT DATA when empty
        with tempfile.TemporaryDirectory(prefix="pstack-rep-1-") as td:
            mem = Path(td)
            data, md = mod.build_progress_report(mem, now=now)
            self.assertEqual(data["verdict"], "INSUFFICIENT DATA")
            self.assertIn("INSUFFICIENT DATA", md)

        # 2. IMPROVING when 7d friction drops >= 10% vs prior 7d with 0 bloat violations
        with tempfile.TemporaryDirectory(prefix="pstack-rep-2-") as td:
            mem = Path(td)
            (mem / "metrics").mkdir(parents=True)
            (mem / "taste.md").write_text("# Taste\n- keep short\n", encoding="utf-8")
            rows = []
            # Prior 7 days (Dec 1..4): high friction (4 corrections / 2 convs = 2.0/conv)
            for d in range(1, 5):
                rows.append(
                    json.dumps(
                        {
                            "date": f"2026-12-0{d}",
                            "ts": f"2026-12-0{d}T23:00:00Z",
                            "conversations_scanned": 2,
                            "corrections": 4,
                            "retry_loops": 2,
                            "tool_errors": 4,
                            "audit_spikes": 1,
                        }
                    )
                )
            # Corrupt line must be skipped cleanly
            rows.append("{not valid json")
            # Recent 7 days (Dec 5..9): low friction (1 correction / 2 convs = 0.5/conv)
            for d in range(5, 10):
                rows.append(
                    json.dumps(
                        {
                            "date": f"2026-12-0{d}",
                            "ts": f"2026-12-0{d}T23:00:00Z",
                            "conversations_scanned": 2,
                            "corrections": 1,
                            "retry_loops": 0,
                            "tool_errors": 1,
                            "audit_spikes": 0,
                        }
                    )
                )
            (mem / "metrics" / "daily_telemetry.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
            data, md = mod.build_progress_report(mem, now=now)
            self.assertEqual(data["verdict"], "IMPROVING")
            self.assertEqual(data["telemetry"]["malformed_lines"], 1)
            self.assertIn("IMPROVING", md)

        # 3. FLAT when friction unchanged across windows
        with tempfile.TemporaryDirectory(prefix="pstack-rep-3-") as td:
            mem = Path(td)
            (mem / "metrics").mkdir(parents=True)
            rows = [
                json.dumps(
                    {
                        "date": f"2026-12-0{d}",
                        "ts": f"2026-12-0{d}T23:00:00Z",
                        "conversations_scanned": 2,
                        "corrections": 2,
                        "retry_loops": 0,
                        "tool_errors": 0,
                        "audit_spikes": 0,
                    }
                )
                for d in range(1, 10)
            ]
            (mem / "metrics" / "daily_telemetry.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
            data, _ = mod.build_progress_report(mem, now=now)
            self.assertEqual(data["verdict"], "FLAT (TUNE SIGNAL)")

        # 4. REGRESSING (PRUNE) when bloat cap violated or skill eval shows OVERFIT_WARNING
        with tempfile.TemporaryDirectory(prefix="pstack-rep-4-") as td:
            mem = Path(td)
            (mem / "metrics").mkdir(parents=True)
            (mem / "taste.md").write_text("\n".join(f"- rule {i}" for i in range(95)) + "\n", encoding="utf-8")
            eval_dir = mem / "evals" / "my-skill"
            eval_dir.mkdir(parents=True)
            (eval_dir / "eval_log.tsv").write_text(
                "iter\tts\tsha\ttarget\thypothesis\tbytes_delta\tdev_pass_rate\tblind_verdict\twall_s\tgross_tokens\tdecision\treason\n"
                "0\t2026-12-09T00:00:00Z\taaa1111\tskills/my-skill/SKILL.md\tbaseline\t0\t0.500\t-\t1.0\t100\tBASELINE\tbaseline\n"
                "1\t2026-12-09T00:01:00Z\tbbb2222\tskills/my-skill/SKILL.md\ttweak\t120\t1.000\t-\t1.0\t100\tKEEP\timproved\n"
                "holdout\t2026-12-09T00:02:00Z\tbbb2222\tskills/my-skill/SKILL.md\tholdout\t120\t0.500\t-\t1.0\t100\tOVERFIT_WARNING\tholdout dropped 1.000 -> 0.500\n",
                encoding="utf-8",
            )
            data, md = mod.build_progress_report(mem, now=now)
            self.assertEqual(data["verdict"], "REGRESSING (PRUNE)")
            self.assertTrue(data["hygiene"]["bloat_violations"])
            self.assertIn("OVERFIT_WARNING", md)

    def test_report_resets_overfit_on_newer_passing_run_handles_null_counters_and_blocks_force_symlink(self) -> None:
        mod = _load_module("evolve_report_edge", EVOLVE_REPORT_SCRIPT)
        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory(prefix="pstack-rep-edge-") as td:
            mem = Path(td)
            (mem / "metrics").mkdir(parents=True)
            # Null / non-numeric counters in daily_telemetry.jsonl must not crash
            (mem / "metrics" / "daily_telemetry.jsonl").write_text(
                json.dumps({"date": "2026-12-09", "conversations_scanned": None, "corrections": "bad"}) + "\n",
                encoding="utf-8",
            )
            # Older OVERFIT_WARNING followed by newer BASELINE + KEEP + HOLDOUT_PASS must clear overfit_warning
            eval_dir = mem / "evals" / "my-skill"
            eval_dir.mkdir(parents=True)
            (eval_dir / "eval_log.tsv").write_text(
                "iter\tts\tsha\ttarget\thypothesis\tbytes_delta\tdev_pass_rate\tblind_verdict\twall_s\tgross_tokens\tdecision\treason\n"
                "0\t2026-12-08T00:00:00Z\taaa1111\tskills/my-skill/SKILL.md\tbaseline\t0\t0.500\t-\t1.0\t100\tBASELINE\tbaseline\n"
                "holdout\t2026-12-08T00:02:00Z\taaa1111\tskills/my-skill/SKILL.md\tholdout\t50\t0.250\t-\t1.0\t100\tOVERFIT_WARNING\tholdout 0.500 -> 0.250\n"
                "0\t2026-12-09T00:00:00Z\tbbb2222\tskills/my-skill/SKILL.md\tbaseline\t0\t0.500\t-\t1.0\t100\tBASELINE\tbaseline\n"
                "1\t2026-12-09T00:01:00Z\tccc3333\tskills/my-skill/SKILL.md\timprove\t20\t1.000\t-\t1.0\t100\tKEEP\timproved\n"
                "holdout\t2026-12-09T00:02:00Z\tccc3333\tskills/my-skill/SKILL.md\tholdout\t20\t1.000\t-\t1.0\t100\tHOLDOUT_PASS\tholdout 0.500 -> 1.000\n",
                encoding="utf-8",
            )
            data, _ = mod.build_progress_report(mem, rule_path=None, now=now)
            self.assertEqual(data["verdict"], "IMPROVING")
            self.assertFalse(data["eval_curves"][0]["overfit_warning"])

            # add_eval_case --force must refuse symlinked input.md
            victim = mem / "victim.txt"
            victim.write_text("KEEP_ME\n", encoding="utf-8")
            cdir = mem / "evals" / "my-skill" / "cases" / "sym-case"
            cdir.mkdir(parents=True)
            os.symlink(victim, cdir / "input.md")
            with self.assertRaises(ValueError):
                mod.add_eval_case(
                    mem,
                    skill="my-skill",
                    case_id="sym-case",
                    split="dev",
                    input_text="overwrite attempt",
                    force=True,
                )
            self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP_ME\n")


if __name__ == "__main__":
    unittest.main()
