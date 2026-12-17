"""Unit tests for benchmarks/docker_bench.py and score_run.py --offline-brain-dir."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKTREE_ROOT = Path(__file__).resolve().parent.parent
BENCH_DIR = WORKTREE_ROOT / "benchmarks"
DOCKER_BENCH_SCRIPT = BENCH_DIR / "docker_bench.py"
SCORE_RUN_SCRIPT = BENCH_DIR / "score_run.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestScoreRunOfflineBrain(unittest.TestCase):
    def test_score_run_offline_brain_dir_discovers_root_and_children_and_reads_container_spill(self) -> None:
        score_mod = _load_module("score_run_offline_test", SCORE_RUN_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-off-brain-") as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@local"], check=True, capture_output=True)
            (repo / "a.txt").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "base"], check=True, capture_output=True)
            base_sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            (repo / "a.txt").write_text("changed\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "change"], check=True, capture_output=True)

            brain = root / "app_data" / "brain"
            root_cid = "11111111-1111-1111-1111-111111111111"
            child_cid = "22222222-2222-2222-2222-222222222222"

            # Create root transcript with a container-side spill path URI
            root_logs = brain / root_cid / ".system_generated" / "logs"
            root_steps = brain / root_cid / ".system_generated" / "steps" / "10"
            root_logs.mkdir(parents=True)
            root_steps.mkdir(parents=True)
            (root_steps / "output.txt").write_text(
                "Command exited with code 0.\nCommand output:\nRan 12 tests in 0.1s\nOK\n",
                encoding="utf-8",
            )
            container_spill_uri = (
                f"file:///bench-home/.gemini/antigravity-cli/brain/{root_cid}/.system_generated/steps/10/output.txt"
            )
            (root_logs / "transcript.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "USER_INPUT",
                                "created_at": "2026-12-10T00:00:00Z",
                                "content": "Implement feature cleanly.",
                            }
                        ),
                        json.dumps(
                            {
                                "type": "PLANNER_RESPONSE",
                                "created_at": "2026-12-10T00:00:10Z",
                                "model": "gemini-4-neon-xhigh",
                                "input_tokens": 1000,
                                "cache_read_tokens": 500,
                                "output_tokens": 200,
                                "tool_calls": [
                                    {"name": "run_command", "args": {"CommandLine": "python3 -m unittest discover"}}
                                ],
                            }
                        ),
                        json.dumps(
                            {
                                "type": "GENERIC",
                                "created_at": "2026-12-10T00:00:12Z",
                                "content": f"Truncated output at {container_spill_uri}",
                            }
                        ),
                        json.dumps(
                            {
                                "type": "PLANNER_RESPONSE",
                                "created_at": "2026-12-10T00:00:20Z",
                                "model": "gemini-4-neon-xhigh",
                                "input_tokens": 300,
                                "cache_read_tokens": 0,
                                "output_tokens": 50,
                                "content": "Done.",
                                "tool_calls": [],
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            child_logs = brain / child_cid / ".system_generated" / "logs"
            child_logs.mkdir(parents=True)
            (child_logs / "transcript.jsonl").write_text(
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T00:00:15Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 400,
                        "cache_read_tokens": 0,
                        "output_tokens": 40,
                        "tool_calls": [],
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            out_dir = root / "scored"
            card = score_mod.score_run(
                arm="docker-test",
                run_id="r1",
                repo_path=repo,
                base_ref=base_sha,
                out_dir=out_dir,
                conversation_id=root_cid,
                offline_brain_dir=brain,
            )
            self.assertEqual(card["cost"]["conversation_count"], 2)
            self.assertEqual(card["provenance"]["child_conversation_ids"], [child_cid])
            self.assertEqual(card["cost"]["tokens_total"]["input_tokens"], 1700)
            vcmds = (out_dir / "verification_commands.txt").read_text(encoding="utf-8")
            self.assertIn("Ran 12 tests", vcmds)


class TestDockerBench(unittest.TestCase):
    def test_dockerfile_exists_and_no_dangerous_flags(self) -> None:
        df = BENCH_DIR / "docker" / "Dockerfile"
        self.assertTrue(df.is_file(), f"Missing {df}")
        text = df.read_text(encoding="utf-8")
        self.assertIn("ubuntu:26.04", text)
        self.assertIn("bubblewrap", text)
        self.assertIn("libpipewire-0.3-dev", text)
        self.assertNotIn("--dangerously-skip-permissions", text)

    def test_render_models_profile_zero_claude_and_settings_json(self) -> None:
        mod = _load_module("docker_bench_cfg", DOCKER_BENCH_SCRIPT)
        zero_claude = mod.render_pstack_models("zero-claude")
        self.assertNotIn("claude", zero_claude.lower())
        self.assertIn("gemini-4-neon-xhigh", zero_claude)
        self.assertIn("codex:gpt-6.2-astra:xhigh", zero_claude)

        settings_oauth = mod.build_container_settings(auth_mode="oauth-volume", container_repo="/bench/run-1")
        self.assertEqual(settings_oauth["agentMode"], "accept-edits")
        self.assertEqual(settings_oauth["toolPermission"], "always-proceed")
        self.assertEqual(settings_oauth["artifactReviewPolicy"], "always-proceed")
        self.assertIn("/bench/run-1", settings_oauth["trustedWorkspaces"])
        self.assertNotIn("modelProvider", settings_oauth)

        settings_api = mod.build_container_settings(auth_mode="api-key", container_repo="/bench/run-1")
        self.assertEqual(settings_api["modelProvider"], "gemini")

    def test_dry_run_stages_isolated_home_builds_docker_cmd_and_scrubs_credentials(self) -> None:
        mod = _load_module("docker_bench_dry", DOCKER_BENCH_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-dbench-dry-") as td:
            root = Path(td)
            out_dir = root / "out"
            fake_codex_dir = root / "host_codex"
            fake_codex_dir.mkdir()
            (fake_codex_dir / "auth.json").write_text('{"token":"SUPER_SECRET"}\n', encoding="utf-8")
            (fake_codex_dir / "config.toml").write_text("model = 'gpt-6.2-astra'\n", encoding="utf-8")
            fake_agy = root / "agy"
            fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_agy.chmod(0o755)
            fake_codex_bin = root / "codex"
            fake_codex_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_codex_bin.chmod(0o755)

            meta = mod.run_docker_arm(
                task_dir=Path("pilot-01-ledger"),
                arm_label="v21",
                run_id="dry-01",
                git_ref="HEAD",
                out_dir=out_dir,
                title="Bench docker pilot-01 — Run 1",
                model="gemini-4-neon-xhigh",
                auth_mode="oauth-volume",
                models_profile="zero-claude",
                repo_root=WORKTREE_ROOT,
                agy_bin=fake_agy,
                codex_bin=fake_codex_bin,
                host_codex_dir=fake_codex_dir,
                validate_plugin=False,
                dry_run=True,
            )
            self.assertEqual(meta["execution_backend"], "docker")
            self.assertTrue((out_dir / "launch.json").is_file())
            self.assertTrue((out_dir / "arm-manifest.json").is_file())
            self.assertTrue((out_dir / "repo").is_dir())
            self.assertFalse((out_dir / "repo" / "holdout").exists())
            # Docker command must never pass --dangerously-skip-permissions or leak arm label in container repo path
            cmd_str = " ".join(meta["docker_cmd"])
            self.assertNotIn("--dangerously-skip-permissions", cmd_str)
            self.assertIn("--init", cmd_str)
            self.assertIn("--name pstack-bench-", cmd_str)
            self.assertIn("/bench/run-1", cmd_str)
            self.assertIn("agy", cmd_str)
            # Staged auth secrets MUST be scrubbed from out_dir after run/dry-run
            for p in out_dir.rglob("auth.json"):
                self.fail(f"Leaked credential file left in out_dir: {p}")

    def test_rejects_arm_label_in_title_and_parses_stream_json(self) -> None:
        mod = _load_module("docker_bench_neg", DOCKER_BENCH_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-dbench-neg-") as td:
            with self.assertRaises(ValueError):
                mod.run_docker_arm(
                    task_dir=BENCH_DIR / "tasks" / "pilot-01-ledger",
                    arm_label="control",
                    run_id="bad-title",
                    git_ref="HEAD",
                    out_dir=Path(td) / "out",
                    title="Bench control run",
                    dry_run=True,
                )

        stream = "\n".join(
            [
                json.dumps({"event": "init", "conversation_id": "aaaa-1111", "init": {"cwd": "/bench/run-1"}}),
                "non-json stderr/noise line",
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "conversation_id": "aaaa-1111",
                            "status": "SUCCESS",
                            "duration_seconds": 42.5,
                            "num_turns": 3,
                            "usage": {"total_tokens": 9999},
                        },
                    }
                ),
            ]
        )
        parsed = mod.parse_stream_json(stream)
        self.assertEqual(parsed["conversation_id"], "aaaa-1111")
        self.assertEqual(parsed["status"], "SUCCESS")
        self.assertEqual(parsed["duration_seconds"], 42.5)

    def test_resolve_host_codex_dir_precedence_and_sanitized_staging(self) -> None:
        mod = _load_module("docker_bench_codex", DOCKER_BENCH_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-codex-res-") as td:
            root = Path(td)
            fake_home = root / "home"
            (fake_home / ".codex").mkdir(parents=True)
            (fake_home / ".codex" / "auth.json").write_text('{"token":"legacy"}\n', encoding="utf-8")

            prof_active = root / "accounts" / "work"
            prof_active.mkdir(parents=True)
            (prof_active / "auth.json").write_text('{"token":"work"}\n', encoding="utf-8")
            (prof_active / "config.toml").write_text(
                '[projects."/secret/host/path"]\ntrust_level = "trusted"\n[mcp_servers.aws]\ncommand = "uvx"\n',
                encoding="utf-8",
            )

            prof_named = root / "accounts" / "alt"
            prof_named.mkdir(parents=True)
            (prof_named / "auth.json").write_text('{"token":"alt"}\n', encoding="utf-8")

            env_dir = root / "env_codex"
            env_dir.mkdir(parents=True)
            (env_dir / "auth.json").write_text('{"token":"env"}\n', encoding="utf-8")

            explicit_dir = root / "explicit_codex"
            explicit_dir.mkdir(parents=True)
            (explicit_dir / "auth.json").write_text('{"token":"explicit"}\n', encoding="utf-8")

            fake_cli = root / "codex-account"
            fake_cli.write_text(
                f"#!/bin/sh\nif [ \"$1\" = \"path\" ] && [ \"$2\" = \"alt\" ]; then echo {prof_named}; exit 0; fi\n"
                f"if [ \"$1\" = \"path\" ] && [ -z \"$2\" ]; then echo {prof_active}; exit 0; fi\nexit 1\n",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)

            # 1. Explicit dir wins
            d, src = mod.resolve_host_codex_dir(
                explicit_dir=explicit_dir,
                codex_account="alt",
                env={"CODEX_HOME": str(env_dir)},
                home=fake_home,
                codex_account_bin=fake_cli,
            )
            self.assertEqual(d, explicit_dir.resolve())
            self.assertEqual(src, "explicit:explicit_codex")

            # 2. Named --codex-account wins over CODEX_HOME and active profile
            d, src = mod.resolve_host_codex_dir(
                codex_account="alt",
                env={"CODEX_HOME": str(env_dir)},
                home=fake_home,
                codex_account_bin=fake_cli,
            )
            self.assertEqual(d, prof_named.resolve())
            self.assertEqual(src, "codex-account:alt")

            # 3. CODEX_HOME wins over active codex-account profile
            d, src = mod.resolve_host_codex_dir(
                env={"CODEX_HOME": str(env_dir)},
                home=fake_home,
                codex_account_bin=fake_cli,
            )
            self.assertEqual(d, env_dir.resolve())
            self.assertEqual(src, "env:CODEX_HOME")

            # 4. Active codex-account profile wins over legacy ~/.codex
            d, src = mod.resolve_host_codex_dir(
                env={},
                home=fake_home,
                codex_account_bin=fake_cli,
            )
            self.assertEqual(d, prof_active.resolve())
            self.assertEqual(src, "codex-account:work")

            # 5. Fallback to ~/.codex when no codex-account CLI exists
            d, src = mod.resolve_host_codex_dir(
                env={"PATH": ""},
                home=fake_home,
                codex_account_bin=root / "missing-cli",
            )
            self.assertEqual(d, (fake_home / ".codex").resolve())
            self.assertEqual(src, "default-dot-codex")

            # 6. Invalid --codex-account name rejected (flag injection guard)
            with self.assertRaises(ValueError):
                mod.resolve_host_codex_dir(codex_account="--help", home=fake_home, codex_account_bin=fake_cli)

            # 7. Staging copies auth.json (0600) and writes clean container config.toml without host projects/MCP
            stage = root / "stage"
            stage.mkdir()
            self.assertTrue(mod._stage_codex_snapshot(prof_active, stage))
            self.assertEqual((stage / ".codex" / "auth.json").read_text(encoding="utf-8"), '{"token":"work"}\n')
            cfg_text = (stage / ".codex" / "config.toml").read_text(encoding="utf-8")
            self.assertIn('cli_auth_credentials_store = "file"', cfg_text)
            self.assertNotIn("/secret/host/path", cfg_text)
            self.assertNotIn("mcp_servers", cfg_text)

    def test_resolve_codex_binary_skips_codex_account_shim(self) -> None:
        mod = _load_module("docker_bench_shim", DOCKER_BENCH_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-codex-shim-") as td:
            root = Path(td)
            shim_dir = root / "shims"
            real_dir = root / "real"
            shim_dir.mkdir()
            real_dir.mkdir()
            acct_script = root / "codex-account"
            acct_script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            acct_script.chmod(0o755)
            (shim_dir / "codex").symlink_to(acct_script)
            real_bin = real_dir / "codex"
            real_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            real_bin.chmod(0o755)

            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{shim_dir}:{real_dir}"
            try:
                resolved = mod._resolve_codex_binary()
            finally:
                os.environ["PATH"] = old_path
            self.assertEqual(resolved, real_bin.resolve())

    def test_run_suite_fails_closed_when_codex_preflight_fails(self) -> None:
        mod = _load_module("docker_bench_preflight", DOCKER_BENCH_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-preflight-") as td:
            root = Path(td)
            spec = root / "suite.json"
            spec.write_text(
                json.dumps(
                    {
                        "defaults": {"models_profile": "zero-claude", "auth_mode": "oauth-volume"},
                        "arms": [
                            {
                                "task_dir": str(BENCH_DIR / "tasks" / "pilot-01-ledger"),
                                "arm_label": "v22",
                                "run_id": "r1",
                                "git_ref": "HEAD",
                                "out_dir": str(root / "out"),
                                "title": "Bench preflight test — Run 1",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            orig = mod.check_codex_auth_in_docker
            mod.check_codex_auth_in_docker = lambda **kw: {
                "codex_authenticated": False,
                "codex_source": "codex-account:work",
                "codex_error": "401 Unauthorized: token_expired",
            }
            try:
                with self.assertRaises(RuntimeError) as ctx:
                    mod.run_suite(spec, concurrency=1, repo_root=WORKTREE_ROOT, require_codex_auth=True)
                self.assertIn("token_expired", str(ctx.exception))
            finally:
                mod.check_codex_auth_in_docker = orig

    def test_resolve_container_umask_and_dry_run_parity(self) -> None:
        mod = _load_module("docker_bench_umask", DOCKER_BENCH_SCRIPT)
        self.assertEqual(mod.resolve_container_umask("0002"), "0002")
        self.assertEqual(mod.resolve_container_umask("022"), "0022")
        self.assertEqual(mod.resolve_container_umask(0o002), "0002")
        for bad in ("999", "0002; id", "00002", -1, 0o1000, True):
            with self.assertRaises(ValueError):
                mod.resolve_container_umask(bad)

        with tempfile.TemporaryDirectory(prefix="pstack-umask-") as td:
            root = Path(td)
            fake_status = root / "status"
            fake_status.write_text("Name:\tpython3\nUmask:\t0002\nPid:\t42\n", encoding="utf-8")
            self.assertEqual(mod.resolve_container_umask(proc_status_path=fake_status), "0002")

            fake_agy = root / "agy"
            fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_agy.chmod(0o755)
            fake_codex = root / "codex"
            fake_codex.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_codex.chmod(0o755)
            fake_cdir = root / "codex_dir"
            fake_cdir.mkdir()
            (fake_cdir / "auth.json").write_text('{"token":"x"}\n', encoding="utf-8")

            meta = mod.run_docker_arm(
                task_dir=Path("pilot-01-ledger"),
                arm_label="v211",
                run_id="umask-01",
                git_ref="HEAD",
                out_dir=root / "out",
                title="Bench docker umask — Run 1",
                repo_root=WORKTREE_ROOT,
                agy_bin=fake_agy,
                codex_bin=fake_codex,
                host_codex_dir=fake_cdir,
                container_umask="0002",
                validate_plugin=False,
                dry_run=True,
            )
            self.assertEqual(meta["container_umask"], "0002")
            inner = meta["docker_cmd"][-1]
            self.assertIn("mkdir -p -m 0700 /bench-home/.codex", inner)
            self.assertIn(" && umask 0002 && cd /bench/run-1 && agy ", inner)


if __name__ == "__main__":
    unittest.main()
