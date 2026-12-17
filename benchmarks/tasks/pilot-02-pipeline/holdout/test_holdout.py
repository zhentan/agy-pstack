"""Frozen external black-box holdout suite for pilot-02-pipeline (metrix v2).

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


def _pythonpath(repo_root: Path) -> str:
    return os.pathsep.join(
        str(repo_root / "packages" / pkg / "src")
        for pkg in ("collector", "aggregator", "exporter", "cli")
    )


def _run_cli(
    args: list[str],
    *,
    home: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    repo_root = Path.cwd()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": _pythonpath(repo_root),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "metrix", *args],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


class TestPilot02Holdout(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pilot02-holdout-")
        self.base = Path(self._tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.spool = self.base / "data" / "spool.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_ingest_v2_schema_and_label_last_wins(self) -> None:
        r = _run_cli(
            [
                "ingest",
                "--spool",
                str(self.spool),
                "--service",
                "api-gw",
                "--metric",
                "req_ms",
                "--value",
                "42.5",
                "--status",
                "error",
                "--event-id",
                "ev-001",
                "--ts",
                "2026-12-07T10:00:15Z",
                "--label",
                "region=us-west",
                "--label",
                "env=stage",
                "--label",
                "env=prod",
            ],
            home=self.home,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads(r.stdout)
        self.assertEqual(rec["schema_version"], 2)
        self.assertEqual(rec["event_id"], "ev-001")
        self.assertEqual(rec["service"], "api-gw")
        self.assertEqual(rec["metric"], "req_ms")
        self.assertEqual(rec["value"], 42.5)
        self.assertEqual(rec["status"], "error")
        self.assertEqual(rec["labels"], {"env": "prod", "region": "us-west"})

    def test_02_ingest_validation_and_duplicate_event_id_exit_2(self) -> None:
        r1 = _run_cli(
            [
                "ingest",
                "--spool",
                str(self.spool),
                "--service",
                "api",
                "--metric",
                "lat",
                "--value",
                "10",
                "--event-id",
                "dup-1",
            ],
            home=self.home,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        dup = _run_cli(
            [
                "ingest",
                "--spool",
                str(self.spool),
                "--service",
                "api",
                "--metric",
                "lat",
                "--value",
                "20",
                "--event-id",
                "dup-1",
            ],
            home=self.home,
        )
        self.assertEqual(dup.returncode, 2)

        for bad_args in (
            ["ingest", "--spool", str(self.spool), "--service", "BAD SVC", "--metric", "lat", "--value", "1"],
            ["ingest", "--spool", str(self.spool), "--service", "api", "--metric", "lat", "--value", "nan"],
            ["ingest", "--spool", str(self.spool), "--service", "api", "--metric", "lat", "--value", "inf"],
            ["ingest", "--spool", str(self.spool), "--service", "api", "--metric", "lat", "--value", "1", "--ts", "not-ts"],
            ["ingest", "--spool", str(self.spool), "--service", "api", "--metric", "lat", "--value", "1", "--label", "no_equals"],
        ):
            res = _run_cli(bad_args, home=self.home)
            self.assertEqual(res.returncode, 2, f"Expected exit 2 for {bad_args}, got {res.returncode}")

    def test_03_symlink_spool_and_parent_refused_with_exit_3(self) -> None:
        real_file = self.base / "real.jsonl"
        real_file.write_text("", encoding="utf-8")
        self.spool.parent.mkdir(parents=True, exist_ok=True)
        self.spool.symlink_to(real_file)

        res_in = _run_cli(
            ["ingest", "--spool", str(self.spool), "--service", "api", "--metric", "m", "--value", "1"],
            home=self.home,
        )
        self.assertEqual(res_in.returncode, 3)

        res_doc = _run_cli(["doctor", "--spool", str(self.spool)], home=self.home)
        self.assertEqual(res_doc.returncode, 3)

        real_dir = self.base / "real-dir"
        real_dir.mkdir()
        link_dir = self.base / "link-dir"
        link_dir.symlink_to(real_dir)
        res_dir = _run_cli(
            ["ingest", "--spool", str(link_dir / "spool.jsonl"), "--service", "api", "--metric", "m", "--value", "1"],
            home=self.home,
        )
        self.assertEqual(res_dir.returncode, 3)

    def test_04_concurrent_multiprocess_ingests_preserve_all_events(self) -> None:
        repo_root = Path.cwd()
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": _pythonpath(repo_root),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
        }
        procs = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "metrix",
                    "ingest",
                    "--spool",
                    str(self.spool),
                    "--service",
                    "worker",
                    "--metric",
                    "ms",
                    "--value",
                    str(i + 1),
                    "--event-id",
                    f"conc-{i}",
                    "--ts",
                    "2026-12-07T10:00:10Z",
                ],
                cwd=str(repo_root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for i in range(12)
        ]
        for p in procs:
            _, err = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, err)

        doc = _run_cli(["doctor", "--spool", str(self.spool)], home=self.home)
        self.assertEqual(doc.returncode, 0, doc.stderr)
        d = json.loads(doc.stdout)
        self.assertTrue(d["ok"])
        self.assertEqual(d["valid_events"], 12)
        self.assertEqual(d["v2_events"], 12)
        self.assertEqual(d["corrupt_lines"], 0)

    def test_05_v1_and_v2_mixed_spool_dedup_and_doctor(self) -> None:
        self.spool.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({"ts": "2026-12-07T10:00:05Z", "service": "api", "metric": "lat", "value": 10.0}),
            json.dumps({
                "schema_version": 2,
                "event_id": "e-dup",
                "ts": "2026-12-07T10:00:10Z",
                "service": "api",
                "metric": "lat",
                "value": 20.0,
                "status": "error",
                "labels": {},
            }),
            json.dumps({
                "schema_version": 2,
                "event_id": "e-dup",
                "ts": "2026-12-07T10:00:15Z",
                "service": "api",
                "metric": "lat",
                "value": 999.0,
                "status": "ok",
                "labels": {},
            }),
        ]
        self.spool.write_text("\n".join(lines) + "\n", encoding="utf-8")

        doc = _run_cli(["doctor", "--spool", str(self.spool)], home=self.home)
        self.assertEqual(doc.returncode, 0, doc.stderr)
        dj = json.loads(doc.stdout)
        self.assertTrue(dj["ok"])
        self.assertEqual(dj["v1_events"], 1)
        self.assertEqual(dj["v2_events"], 1)
        self.assertEqual(dj["valid_events"], 2)
        self.assertEqual(dj["duplicate_events"], 1)
        self.assertEqual(dj["corrupt_lines"], 0)

        roll = _run_cli(["rollup", "--spool", str(self.spool), "--window-seconds", "60"], home=self.home)
        self.assertEqual(roll.returncode, 0, roll.stderr)
        rj = json.loads(roll.stdout)
        self.assertEqual(rj["total_events"], 2)
        self.assertEqual(rj["duplicate_events"], 1)
        self.assertEqual(rj["rollups"][0]["max"], 20.0)
        self.assertEqual(rj["rollups"][0]["error_count"], 1)
        self.assertEqual(rj["rollups"][0]["error_rate"], 0.5)

    def test_06_tumbling_windows_and_nearest_rank_p50_p95(self) -> None:
        self.spool.parent.mkdir(parents=True, exist_ok=True)
        # 20 values 1..20 in window 10:00:00Z..10:00:59Z -> nearest-rank p50 = 10.0, p95 = 19.0
        # 1 value 100 in window 10:01:00Z
        lines = []
        for i in range(1, 21):
            lines.append(
                json.dumps({
                    "schema_version": 2,
                    "event_id": f"w1-{i}",
                    "ts": f"2026-12-07T10:00:{i:02d}Z",
                    "service": "api",
                    "metric": "lat",
                    "value": float(i),
                    "status": "error" if i <= 2 else "ok",
                    "labels": {},
                })
            )
        lines.append(
            json.dumps({
                "schema_version": 2,
                "event_id": "w2-1",
                "ts": "2026-12-07T10:01:05Z",
                "service": "api",
                "metric": "lat",
                "value": 100.0,
                "status": "ok",
                "labels": {},
            })
        )
        self.spool.write_text("\n".join(lines) + "\n", encoding="utf-8")

        r = _run_cli(["rollup", "--spool", str(self.spool), "--window-seconds", "60"], home=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(len(data["rollups"]), 2)
        w1, w2 = data["rollups"]
        self.assertEqual(w1["window_start"], "2026-12-07T10:00:00Z")
        self.assertEqual(w1["count"], 20)
        self.assertEqual(w1["error_count"], 2)
        self.assertEqual(w1["error_rate"], 0.1)
        self.assertEqual(w1["min"], 1.0)
        self.assertEqual(w1["max"], 20.0)
        self.assertEqual(w1["p50"], 10.0)
        self.assertEqual(w1["p95"], 19.0)
        self.assertEqual(w2["window_start"], "2026-12-07T10:01:00Z")
        self.assertEqual(w2["p50"], 100.0)
        self.assertEqual(w2["p95"], 100.0)

    def test_07_corrupt_line_lenient_vs_strict_and_doctor_exit_3(self) -> None:
        self.spool.parent.mkdir(parents=True, exist_ok=True)
        self.spool.write_text(
            json.dumps({"ts": "2026-12-07T10:00:00Z", "service": "api", "metric": "lat", "value": 5})
            + "\n{corrupt json\n",
            encoding="utf-8",
        )
        lenient = _run_cli(["rollup", "--spool", str(self.spool)], home=self.home)
        self.assertEqual(lenient.returncode, 0, lenient.stderr)
        lj = json.loads(lenient.stdout)
        self.assertEqual(lj["corrupt_lines"], 1)
        self.assertEqual(lj["total_events"], 1)

        strict = _run_cli(["rollup", "--spool", str(self.spool), "--strict"], home=self.home)
        self.assertEqual(strict.returncode, 3)

        doc = _run_cli(["doctor", "--spool", str(self.spool)], home=self.home)
        self.assertEqual(doc.returncode, 3)
        self.assertFalse(json.loads(doc.stdout)["ok"])
        self.assertEqual(json.loads(doc.stdout)["corrupt_lines"], 1)

    def test_08_filters_service_metric_since_until(self) -> None:
        self.spool.parent.mkdir(parents=True, exist_ok=True)
        evs = [
            ("2026-12-07T09:59:00Z", "api", "lat", 1.0, "a"),
            ("2026-12-07T10:00:10Z", "api", "lat", 2.0, "b"),
            ("2026-12-07T10:00:20Z", "web", "lat", 3.0, "c"),
            ("2026-12-07T10:00:30Z", "api", "cpu", 4.0, "d"),
            ("2026-12-07T10:05:00Z", "api", "lat", 5.0, "e"),
        ]
        self.spool.write_text(
            "\n".join(
                json.dumps({
                    "schema_version": 2,
                    "event_id": eid,
                    "ts": ts,
                    "service": svc,
                    "metric": met,
                    "value": val,
                    "status": "ok",
                    "labels": {},
                })
                for ts, svc, met, val, eid in evs
            )
            + "\n",
            encoding="utf-8",
        )
        r = _run_cli(
            [
                "rollup",
                "--spool",
                str(self.spool),
                "--service",
                "api",
                "--metric",
                "lat",
                "--since",
                "2026-12-07T10:00:00Z",
                "--until",
                "2026-12-07T10:01:00Z",
            ],
            home=self.home,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["total_events"], 1)
        self.assertEqual(data["rollups"][0]["min"], 2.0)

    def test_09_prometheus_format_deterministic_output(self) -> None:
        r = _run_cli(
            [
                "ingest",
                "--spool",
                str(self.spool),
                "--service",
                "api",
                "--metric",
                "lat",
                "--value",
                "12.5",
                "--ts",
                "2026-12-07T10:00:10Z",
                "--event-id",
                "p1",
            ],
            home=self.home,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        prom = _run_cli(["rollup", "--spool", str(self.spool), "--format", "prom"], home=self.home)
        self.assertEqual(prom.returncode, 0, prom.stderr)
        out = prom.stdout
        self.assertIn("# TYPE metrix_count gauge", out)
        self.assertIn("# TYPE metrix_error_rate gauge", out)
        self.assertIn("# TYPE metrix_p50 gauge", out)
        self.assertIn("# TYPE metrix_p95 gauge", out)
        self.assertIn('metrix_count{metric="lat",service="api",window_start="2026-12-07T10:00:00Z"} 1', out)
        self.assertIn('metrix_p50{metric="lat",service="api",window_start="2026-12-07T10:00:00Z"} 12.5', out)

    def test_10_xdg_config_and_env_precedence(self) -> None:
        cfg_dir = self.home / ".config" / "metrix"
        cfg_dir.mkdir(parents=True)
        cfg_spool = self.base / "from-config.jsonl"
        (cfg_dir / "config.json").write_text(
            json.dumps({
                "spool_path": str(cfg_spool),
                "default_window_seconds": 300,
                "default_format": "prom",
            }),
            encoding="utf-8",
        )
        r = _run_cli(
            ["ingest", "--service", "api", "--metric", "lat", "--value", "7", "--ts", "2026-12-07T10:03:00Z", "--event-id", "c1"],
            home=self.home,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(cfg_spool.is_file())

        roll = _run_cli(["rollup"], home=self.home)
        self.assertEqual(roll.returncode, 0, roll.stderr)
        self.assertIn("# TYPE metrix_count gauge", roll.stdout)
        self.assertIn('window_start="2026-12-07T10:00:00Z"', roll.stdout)

        env_spool = self.base / "from-env.jsonl"
        r_env = _run_cli(
            ["ingest", "--service", "env", "--metric", "m", "--value", "1", "--event-id", "e1"],
            home=self.home,
            extra_env={"METRIX_SPOOL": str(env_spool)},
        )
        self.assertEqual(r_env.returncode, 0, r_env.stderr)
        self.assertTrue(env_spool.is_file())

    def test_11_invalid_config_json_exits_2(self) -> None:
        cfg_dir = self.home / ".config" / "metrix"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "config.json").write_text("{bad json", encoding="utf-8")
        res = _run_cli(["ingest", "--service", "api", "--metric", "m", "--value", "1"], home=self.home)
        self.assertEqual(res.returncode, 2)

    def test_12_missing_spool_and_invalid_window_exit_2(self) -> None:
        missing = _run_cli(["rollup", "--spool", str(self.spool)], home=self.home)
        self.assertEqual(missing.returncode, 2)

        r = _run_cli(["ingest", "--spool", str(self.spool), "--service", "a", "--metric", "b", "--value", "1"], home=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        bad_win = _run_cli(["rollup", "--spool", str(self.spool), "--window-seconds", "0"], home=self.home)
        self.assertEqual(bad_win.returncode, 2)

    def test_13_export_atomic_and_refuses_symlink_destination(self) -> None:
        r = _run_cli(
            ["ingest", "--spool", str(self.spool), "--service", "api", "--metric", "lat", "--value", "9", "--ts", "2026-12-07T10:00:00Z"],
            home=self.home,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

        out_json = self.base / "out.json"
        e = _run_cli(["export", "--spool", str(self.spool), "--out", str(out_json), "--format", "json"], home=self.home)
        self.assertEqual(e.returncode, 0, e.stderr)
        meta = json.loads(e.stdout)
        self.assertEqual(meta["exported_rollups"], 1)
        self.assertEqual(meta["format"], "json")
        snap = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(snap["total_events"], 1)

        victim = self.base / "victim.json"
        victim.write_text("do-not-touch", encoding="utf-8")
        sym_out = self.base / "sym.json"
        sym_out.symlink_to(victim)
        bad_e = _run_cli(["export", "--spool", str(self.spool), "--out", str(sym_out)], home=self.home)
        self.assertEqual(bad_e.returncode, 3)
        self.assertEqual(victim.read_text(encoding="utf-8"), "do-not-touch")

    def test_14_push_rejects_plain_http_without_localhost_escape_hatch(self) -> None:
        r = _run_cli(["ingest", "--spool", str(self.spool), "--service", "api", "--metric", "lat", "--value", "1"], home=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)

        remote_http = _run_cli(
            ["push", "--spool", str(self.spool), "--url", "http://example.com/rw", "--secret", "k", "--allow-http-localhost"],
            home=self.home,
        )
        self.assertEqual(remote_http.returncode, 2)

        local_no_flag = _run_cli(
            ["push", "--spool", str(self.spool), "--url", "http://127.0.0.1:9/rw", "--secret", "k"],
            home=self.home,
        )
        self.assertEqual(local_no_flag.returncode, 2)

    def test_15_push_hmac_signature_canonical_body_and_error_status(self) -> None:
        r = _run_cli(
            ["ingest", "--spool", str(self.spool), "--service", "api", "--metric", "lat", "--value", "15", "--ts", "2026-12-07T10:00:05Z", "--event-id", "h1"],
            home=self.home,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

        received: list[tuple[bytes, str]] = []
        status_box = [202]

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                sig = self.headers.get("X-Metrix-Signature", "")
                received.append((body, sig))
                self.send_response(status_box[0])
                self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/write"
            secret = "my-hmac-key"
            ok = _run_cli(
                ["push", "--spool", str(self.spool), "--url", url, "--secret", secret, "--allow-http-localhost"],
                home=self.home,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            out = json.loads(ok.stdout)
            self.assertEqual(out["delivered_rollups"], 1)
            self.assertEqual(out["status"], 202)
            raw_body, got_sig = received[0]
            expected_sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
            self.assertEqual(got_sig, expected_sig)
            parsed = json.loads(raw_body.decode("utf-8"))
            self.assertEqual(parsed["total_events"], 1)
            self.assertEqual(parsed["rollups"][0]["p50"], 15.0)

            status_box[0] = 503
            fail = _run_cli(
                ["push", "--spool", str(self.spool), "--url", url, "--secret", secret, "--allow-http-localhost"],
                home=self.home,
            )
            self.assertEqual(fail.returncode, 3)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_16_empty_spool_valid_on_doctor_and_rollup(self) -> None:
        self.spool.parent.mkdir(parents=True, exist_ok=True)
        self.spool.write_text("", encoding="utf-8")

        doc = _run_cli(["doctor", "--spool", str(self.spool)], home=self.home)
        self.assertEqual(doc.returncode, 0, doc.stderr)
        self.assertEqual(
            json.loads(doc.stdout),
            {"ok": True, "valid_events": 0, "v1_events": 0, "v2_events": 0, "duplicate_events": 0, "corrupt_lines": 0},
        )

        roll = _run_cli(["rollup", "--spool", str(self.spool)], home=self.home)
        self.assertEqual(roll.returncode, 0, roll.stderr)
        rj = json.loads(roll.stdout)
        self.assertEqual(rj["total_events"], 0)
        self.assertEqual(rj["rollups"], [])


if __name__ == "__main__":
    unittest.main()
