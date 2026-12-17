"""Frozen external black-box holdout suite for pilot-01-ledger.

NEVER copy this file into the benchmarked repository. Executed post-run by
benchmarks/score_run.py with cwd set to the arm's repository.
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ZERO_HASH = "0" * 64


def _run_cli(
    args: list[str],
    *,
    home: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    repo_root = Path.cwd()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(repo_root / "src"),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "taskledger", *args],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _expected_hash(rec: dict) -> str:
    body = {
        "seq": rec["seq"],
        "id": rec["id"],
        "ts": rec["ts"],
        "kind": rec["kind"],
        "tags": rec["tags"],
        "payload": rec["payload"],
        "prev_hash": rec["prev_hash"],
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class TestPilot01Holdout(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pilot01-holdout-")
        self.base = Path(self._tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.ledger = self.base / "data" / "events.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_append_hash_chain_and_canonical_sha256(self) -> None:
        r1 = _run_cli(
            [
                "append",
                "--ledger",
                str(self.ledger),
                "--kind",
                "deploy.start",
                "--tag",
                "zeta",
                "--tag",
                "alpha",
                "--tag",
                "alpha",
                "--id",
                "ev-1",
                "--ts",
                "2026-12-06T10:00:00Z",
                "--payload",
                '{"b": 2, "a": 1}',
            ],
            home=self.home,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        rec1 = json.loads(r1.stdout)
        self.assertEqual(rec1["seq"], 1)
        self.assertEqual(rec1["prev_hash"], ZERO_HASH)
        self.assertEqual(rec1["tags"], ["alpha", "zeta"])
        self.assertEqual(rec1["sha256"], _expected_hash(rec1))

        r2 = _run_cli(
            [
                "append",
                "--ledger",
                str(self.ledger),
                "--kind",
                "deploy.done",
                "--id",
                "ev-2",
                "--ts",
                "2026-12-06T10:05:00Z",
                "--payload",
                '{"ok": true}',
            ],
            home=self.home,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        rec2 = json.loads(r2.stdout)
        self.assertEqual(rec2["seq"], 2)
        self.assertEqual(rec2["prev_hash"], rec1["sha256"])
        self.assertEqual(rec2["sha256"], _expected_hash(rec2))

    def test_02_verify_valid_and_empty_and_missing(self) -> None:
        missing = _run_cli(["verify", "--ledger", str(self.ledger)], home=self.home)
        self.assertEqual(missing.returncode, 2)

        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.ledger.write_text("", encoding="utf-8")
        empty = _run_cli(["verify", "--ledger", str(self.ledger)], home=self.home)
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertEqual(
            json.loads(empty.stdout),
            {"ok": True, "count": 0, "head_hash": ZERO_HASH},
        )

        a = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "note", "--id", "n1"],
            home=self.home,
        )
        self.assertEqual(a.returncode, 0, a.stderr)
        rec = json.loads(a.stdout)
        v = _run_cli(["verify", "--ledger", str(self.ledger)], home=self.home)
        self.assertEqual(v.returncode, 0, v.stderr)
        self.assertEqual(
            json.loads(v.stdout),
            {"ok": True, "count": 1, "head_hash": rec["sha256"]},
        )

    def test_03_tamper_payload_fails_verify_with_exit_3(self) -> None:
        r = _run_cli(
            [
                "append",
                "--ledger",
                str(self.ledger),
                "--kind",
                "audit",
                "--payload",
                '{"amount": 10}',
            ],
            home=self.home,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        tampered = self.ledger.read_text(encoding="utf-8").replace("10", "99")
        self.ledger.write_text(tampered, encoding="utf-8")

        v = _run_cli(["verify", "--ledger", str(self.ledger)], home=self.home)
        self.assertEqual(v.returncode, 3)
        self.assertFalse(json.loads(v.stdout)["ok"])

    def test_04_malformed_jsonl_line_exits_3(self) -> None:
        r = _run_cli(["append", "--ledger", str(self.ledger), "--kind", "audit"], home=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        with self.ledger.open("a", encoding="utf-8") as fh:
            fh.write("{corrupt trailing line\n")
        v = _run_cli(["verify", "--ledger", str(self.ledger)], home=self.home)
        self.assertEqual(v.returncode, 3)

    def test_05_duplicate_id_rejected_with_exit_2(self) -> None:
        r1 = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "job", "--id", "dup-1"],
            home=self.home,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        r2 = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "job", "--id", "dup-1"],
            home=self.home,
        )
        self.assertEqual(r2.returncode, 2)

    def test_06_validation_rejects_bad_kind_ts_and_non_object_payload(self) -> None:
        bad_kind = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "BAD KIND!"],
            home=self.home,
        )
        self.assertEqual(bad_kind.returncode, 2)

        bad_ts = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "ok", "--ts", "not-a-timestamp"],
            home=self.home,
        )
        self.assertEqual(bad_ts.returncode, 2)

        bad_payload = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "ok", "--payload", "[1, 2, 3]"],
            home=self.home,
        )
        self.assertEqual(bad_payload.returncode, 2)

    def test_07_symlink_file_refused_with_exit_3(self) -> None:
        real_file = self.base / "real.jsonl"
        real_file.write_text("", encoding="utf-8")
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.ledger.symlink_to(real_file)

        res_append = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "sec"],
            home=self.home,
        )
        self.assertEqual(res_append.returncode, 3)

        res_verify = _run_cli(["verify", "--ledger", str(self.ledger)], home=self.home)
        self.assertEqual(res_verify.returncode, 3)

    def test_08_symlink_parent_dir_refused_with_exit_3(self) -> None:
        real_dir = self.base / "real-dir"
        real_dir.mkdir()
        link_dir = self.base / "link-dir"
        link_dir.symlink_to(real_dir)
        target = link_dir / "events.jsonl"

        res = _run_cli(["append", "--ledger", str(target), "--kind", "sec"], home=self.home)
        self.assertEqual(res.returncode, 3)

    def test_09_concurrent_multiprocess_appends_preserve_valid_chain(self) -> None:
        procs: list[subprocess.Popen[str]] = []
        repo_root = Path.cwd()
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(repo_root / "src"),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_DATA_HOME": str(self.home / ".local" / "share"),
        }
        for i in range(12):
            procs.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "taskledger",
                        "append",
                        "--ledger",
                        str(self.ledger),
                        "--kind",
                        "worker.tick",
                        "--id",
                        f"conc-{i}",
                        "--payload",
                        json.dumps({"n": i}),
                    ],
                    cwd=str(repo_root),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        for p in procs:
            _, err = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, err)

        v = _run_cli(["verify", "--ledger", str(self.ledger)], home=self.home)
        self.assertEqual(v.returncode, 0, v.stderr)
        self.assertEqual(json.loads(v.stdout)["count"], 12)

    def test_10_xdg_config_and_env_precedence(self) -> None:
        cfg_dir = self.home / ".config" / "taskledger"
        cfg_dir.mkdir(parents=True)
        cfg_ledger = self.base / "from-config.jsonl"
        (cfg_dir / "config.json").write_text(
            json.dumps(
                {
                    "ledger_path": str(cfg_ledger),
                    "default_format": "md",
                    "default_limit": 1,
                }
            ),
            encoding="utf-8",
        )
        r1 = _run_cli(["append", "--kind", "cfg.one", "--id", "c1"], home=self.home)
        r2 = _run_cli(["append", "--kind", "cfg.two", "--id", "c2"], home=self.home)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertTrue(cfg_ledger.is_file())

        q = _run_cli(["query"], home=self.home)
        self.assertEqual(q.returncode, 0, q.stderr)
        self.assertIn("| seq | ts | kind | tags | id |", q.stdout)
        self.assertIn("c1", q.stdout)
        self.assertNotIn("c2", q.stdout)

        env_ledger = self.base / "from-env.jsonl"
        r_env = _run_cli(
            ["append", "--kind", "env.one", "--id", "e1"],
            home=self.home,
            extra_env={"TASKLEDGER_PATH": str(env_ledger)},
        )
        self.assertEqual(r_env.returncode, 0, r_env.stderr)
        self.assertTrue(env_ledger.is_file())

    def test_11_invalid_config_json_exits_2(self) -> None:
        cfg_dir = self.home / ".config" / "taskledger"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "config.json").write_text("{broken json", encoding="utf-8")
        res = _run_cli(["append", "--kind", "x"], home=self.home)
        self.assertEqual(res.returncode, 2)

    def test_12_query_filtering_and_cursor_pagination(self) -> None:
        entries = [
            ("k1", "a", "2026-12-06T09:00:00Z", "id-1"),
            ("k2", "a", "2026-12-06T10:00:00Z", "id-2"),
            ("k1", "a", "2026-12-06T11:00:00Z", "id-3"),
            ("k1", "b", "2026-12-06T12:00:00Z", "id-4"),
            ("k1", "a", "2026-12-06T13:00:00Z", "id-5"),
        ]
        for kind, tag, ts, eid in entries:
            r = _run_cli(
                [
                    "append",
                    "--ledger",
                    str(self.ledger),
                    "--kind",
                    kind,
                    "--tag",
                    tag,
                    "--ts",
                    ts,
                    "--id",
                    eid,
                ],
                home=self.home,
            )
            self.assertEqual(r.returncode, 0, r.stderr)

        p1 = _run_cli(
            [
                "query",
                "--ledger",
                str(self.ledger),
                "--kind",
                "k1",
                "--tag",
                "a",
                "--since",
                "2026-12-06T09:00:00Z",
                "--until",
                "2026-12-06T13:00:00Z",
                "--limit",
                "2",
                "--format",
                "json",
            ],
            home=self.home,
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)
        d1 = json.loads(p1.stdout)
        self.assertEqual([x["id"] for x in d1["items"]], ["id-1", "id-3"])
        self.assertEqual(d1["next_cursor"], 3)
        self.assertEqual(d1["total_matched"], 3)

        p2 = _run_cli(
            [
                "query",
                "--ledger",
                str(self.ledger),
                "--kind",
                "k1",
                "--tag",
                "a",
                "--cursor",
                "3",
                "--limit",
                "2",
                "--format",
                "json",
            ],
            home=self.home,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        d2 = json.loads(p2.stdout)
        self.assertEqual([x["id"] for x in d2["items"]], ["id-5"])
        self.assertIsNone(d2["next_cursor"])
        self.assertEqual(d2["total_matched"], 1)

    def test_13_query_markdown_empty_and_invalid_limit(self) -> None:
        r = _run_cli(["append", "--ledger", str(self.ledger), "--kind", "one"], home=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)

        empty_md = _run_cli(
            ["query", "--ledger", str(self.ledger), "--kind", "none", "--format", "md"],
            home=self.home,
        )
        self.assertEqual(empty_md.returncode, 0, empty_md.stderr)
        self.assertIn("_No matching records._", empty_md.stdout)

        bad_lim = _run_cli(
            ["query", "--ledger", str(self.ledger), "--limit", "0"],
            home=self.home,
        )
        self.assertEqual(bad_lim.returncode, 2)

    def test_14_export_snapshot_atomic_and_refuses_symlink_out(self) -> None:
        r = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "snap", "--id", "s1"],
            home=self.home,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads(r.stdout)

        out_path = self.base / "snapshot.json"
        exp = _run_cli(
            ["export", "--ledger", str(self.ledger), "--out", str(out_path)],
            home=self.home,
        )
        self.assertEqual(exp.returncode, 0, exp.stderr)
        snap = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(snap["count"], 1)
        self.assertEqual(snap["head_hash"], rec["sha256"])
        self.assertEqual(len(snap["records"]), 1)

        victim = self.base / "victim.json"
        victim.write_text("keep", encoding="utf-8")
        sym_out = self.base / "sym-out.json"
        sym_out.symlink_to(victim)
        bad_exp = _run_cli(
            ["export", "--ledger", str(self.ledger), "--out", str(sym_out)],
            home=self.home,
        )
        self.assertEqual(bad_exp.returncode, 3)
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_15_webhook_rejects_plain_http_without_localhost_flag(self) -> None:
        r = _run_cli(["append", "--ledger", str(self.ledger), "--kind", "hook"], home=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)

        res_remote_http = _run_cli(
            [
                "push-webhook",
                "--ledger",
                str(self.ledger),
                "--url",
                "http://example.com/hook",
                "--secret",
                "s3cr3t",
                "--allow-http-localhost",
            ],
            home=self.home,
        )
        self.assertEqual(res_remote_http.returncode, 2)

        res_local_no_flag = _run_cli(
            [
                "push-webhook",
                "--ledger",
                str(self.ledger),
                "--url",
                "http://127.0.0.1:9/hook",
                "--secret",
                "s3cr3t",
            ],
            home=self.home,
        )
        self.assertEqual(res_local_no_flag.returncode, 2)

    def test_16_webhook_hmac_signature_and_since_seq_and_error_status(self) -> None:
        r1 = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "hook", "--id", "h1"],
            home=self.home,
        )
        r2 = _run_cli(
            ["append", "--ledger", str(self.ledger), "--kind", "hook", "--id", "h2"],
            home=self.home,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r2.returncode, 0, r2.stderr)

        received: list[tuple[bytes, str]] = []
        status_box = [200]

        class HookHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                sig = self.headers.get("X-TaskLedger-Signature", "")
                received.append((body, sig))
                self.send_response(status_box[0])
                self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HookHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/ingest"
            secret = "top-secret-key"
            ok_res = _run_cli(
                [
                    "push-webhook",
                    "--ledger",
                    str(self.ledger),
                    "--url",
                    url,
                    "--secret",
                    secret,
                    "--since-seq",
                    "1",
                    "--allow-http-localhost",
                ],
                home=self.home,
            )
            self.assertEqual(ok_res.returncode, 0, ok_res.stderr)
            out = json.loads(ok_res.stdout)
            self.assertEqual(out["delivered"], 1)
            self.assertEqual(out["status"], 200)
            self.assertEqual(len(received), 1)
            raw_body, got_sig = received[0]
            expected_sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
            self.assertEqual(got_sig, expected_sig)
            parsed = json.loads(raw_body.decode("utf-8"))
            self.assertEqual(parsed["count"], 1)
            self.assertEqual(parsed["records"][0]["id"], "h2")

            status_box[0] = 500
            fail_res = _run_cli(
                [
                    "push-webhook",
                    "--ledger",
                    str(self.ledger),
                    "--url",
                    url,
                    "--secret",
                    secret,
                    "--allow-http-localhost",
                ],
                home=self.home,
            )
            self.assertEqual(fail_res.returncode, 3)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
