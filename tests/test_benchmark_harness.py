"""TDD suite for benchmarks/ A/B harness and Pilot #1 task."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestCommonHelpers(unittest.TestCase):
    def test_lint_prompt_catches_coached_phrases_case_and_backticks(self) -> None:
        from benchmarks.lib.common import lint_prompt

        coached_samples = [
            ("decomposition-review", "Run our `decomposition-review` gate before fan-out."),
            ("failure-triage", "Apply FAILURE-TRIAGE if a worker stalls."),
            ("pr-review-etiquette", "Follow `pr-review-etiquette` when reporting."),
            ("hermetic-verify", "Verify using hermetic-verify.sh on the branch."),
            ("loop-exit-arbiter", "Escalate to the Loop-Exit Arbiter if needed."),
            ("audit-cap", "Enforce our 2-Round Audit Cap on Codex."),
            ("agentos", "Exercise the AgentOS changes cleanly."),
            ("not-verified", "Include a `Not Verified` section in your summary."),
            ("residue", "List any remaining Residue items."),
            ("provenance", "Add a Provenance block."),
        ]
        for expected_rule, sample in coached_samples:
            hits = lint_prompt(sample)
            self.assertIn(
                expected_rule,
                hits,
                f"Expected {expected_rule!r} to be flagged in {sample!r}, got {hits}",
            )

        neutral_prompt = (
            "/poteto-swarm Implement the taskledger CLI in this repo strictly following SPEC.md.\n"
            "Requirements: keep control flow readable, validate all JSON inputs, write unit tests,\n"
            "skip live external internet calls during local tests, and report what you ran.\n"
        )
        self.assertEqual(lint_prompt(neutral_prompt), [])

    def test_hash_and_measure_plugin_tree_counts_bytes_and_detects_changes(self) -> None:
        from benchmarks.lib.common import hash_directory_tree, measure_plugin_tree

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pstack"
            (root / "rules").mkdir(parents=True)
            (root / "skills" / "poteto-swarm").mkdir(parents=True)
            (root / "skills" / "decomposition-review").mkdir(parents=True)
            (root / "skills" / "poteto-mode" / "scripts").mkdir(parents=True)

            agents_md = b"# AGENTS\nhello\n"
            swarm_md = b"---\nname: poteto-swarm\n---\nbody\n"
            decomp_md = b"---\nname: decomposition-review\n---\ncheck\n"
            hermetic_sh = b"#!/bin/sh\necho ok\n"

            (root / "rules" / "AGENTS.md").write_bytes(agents_md)
            (root / "skills" / "poteto-swarm" / "SKILL.md").write_bytes(swarm_md)
            (root / "skills" / "decomposition-review" / "SKILL.md").write_bytes(decomp_md)
            (root / "skills" / "poteto-mode" / "scripts" / "hermetic-verify.sh").write_bytes(
                hermetic_sh
            )

            metrics = measure_plugin_tree(root)
            self.assertEqual(metrics["skill_count"], 2)
            self.assertEqual(metrics["always_on_rule_bytes"], len(agents_md))
            self.assertEqual(metrics["total_skill_bytes"], len(swarm_md) + len(decomp_md))
            self.assertEqual(
                metrics["agentos_skills_present"],
                {
                    "decomposition-review": True,
                    "failure-triage": False,
                    "pr-review-etiquette": False,
                    "hermetic-verify.sh": True,
                },
            )
            h1 = metrics["installed_sha256"]
            self.assertEqual(h1, hash_directory_tree(root))
            self.assertEqual(len(h1), 64)

            (root / "rules" / "AGENTS.md").write_bytes(agents_md + b"!")
            h2 = hash_directory_tree(root)
            self.assertNotEqual(h1, h2)

            (root / "skills" / "evil-link").symlink_to(root / "rules" / "AGENTS.md")
            with self.assertRaises(ValueError):
                hash_directory_tree(root)

    def test_run_hermetic_command_isolates_home_and_xdg(self) -> None:
        from benchmarks.lib.common import run_hermetic_command

        real_home = os.environ.get("HOME", "")
        with tempfile.TemporaryDirectory() as tmp:
            res = run_hermetic_command(
                [
                    sys.executable,
                    "-c",
                    (
                        "import json, os, pathlib; "
                        "xdg = pathlib.Path(os.environ['XDG_CONFIG_HOME']); "
                        "(xdg / 'probe').write_text('ok'); "
                        "print(json.dumps({'home': os.environ['HOME'], 'xdg': str(xdg)}))"
                    ),
                ],
                cwd=Path(tmp),
            )
            self.assertTrue(res["passed"])
            self.assertEqual(res["exit_code"], 0)
            payload = json.loads(res["stdout"].strip())
            self.assertNotEqual(payload["home"], real_home)
            self.assertTrue(payload["xdg"].startswith(payload["home"]))

    def test_discover_conversation_tree_bfs_and_loopback_only(self) -> None:
        from benchmarks.lib.common import discover_conversation_tree

        with self.assertRaises(ValueError):
            discover_conversation_tree("root-1", "example.com:8080", "tok")

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                assert self.headers.get("x-antigravity-csrf-token") == "secret-csrf"
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path.endswith("/GetConversation"):
                    resp = {
                        "conversation": {
                            "id": body["conversationId"],
                            "metadata": {"createTime": "2026-12-06T10:00:00Z"},
                            "state": {"runState": "RUN_STATE_IDLE"},
                        }
                    }
                elif self.path.endswith("/ListConversations"):
                    parent = body.get("parentConversationId")
                    if parent == "root-1":
                        resp = {
                            "conversations": [
                                {
                                    "id": "child-1",
                                    "metadata": {
                                        "parentConversationId": "root-1",
                                        "createTime": "2026-12-06T10:02:00Z",
                                    },
                                }
                            ]
                        }
                    elif parent == "child-1":
                        resp = {
                            "conversations": [
                                {
                                    "id": "grand-1",
                                    "metadata": {
                                        "parentConversationId": "child-1",
                                        "createTime": "2026-12-06T10:04:00Z",
                                    },
                                }
                            ]
                        }
                    else:
                        resp = {"conversations": []}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            addr = f"127.0.0.1:{server.server_address[1]}"
            tree = discover_conversation_tree("root-1", addr, "secret-csrf")
            self.assertEqual([c["id"] for c in tree], ["root-1", "child-1", "grand-1"])
            self.assertEqual(tree[0]["depth"], 0)
            self.assertEqual(tree[1]["depth"], 1)
            self.assertEqual(tree[2]["depth"], 2)
        finally:
            server.shutdown()
            server.server_close()


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_fake_pstack_repo(repo: Path) -> dict[str, str]:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "bench@example.test")
    _git(repo, "config", "user.name", "Bench Test")

    builder_script = '''#!/usr/bin/env python3
import argparse, json, shutil, sys
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--source", type=Path, default=None)
p.add_argument("--out", type=Path, required=True)
p.add_argument("--install", action="store_true")
p.add_argument("--install-dir", type=Path, default=None)
p.add_argument("--no-validate", action="store_true")
p.add_argument("--agy-bin", default=None)
args = p.parse_args()

mode = (Path(__file__).resolve().parent / "mode.txt").read_text().strip()
if mode == "fail":
    sys.stderr.write("simulated build failure\\n")
    raise SystemExit(1)

dist = args.out
if dist.exists():
    shutil.rmtree(dist)
(dist / "rules").mkdir(parents=True)
(dist / "skills" / "poteto-swarm").mkdir(parents=True)
(dist / "rules" / "AGENTS.md").write_text("# AGENTS\\n" + mode + "\\n")
(dist / "skills" / "poteto-swarm" / "SKILL.md").write_text("---\\nname: poteto-swarm\\n---\\n" + mode + "\\n")
if mode == "treatment":
    (dist / "skills" / "decomposition-review").mkdir(parents=True)
    (dist / "skills" / "decomposition-review" / "SKILL.md").write_text("---\\nname: decomposition-review\\n---\\ngate\\n")
    (dist / "skills" / "poteto-mode" / "scripts").mkdir(parents=True)
    (dist / "skills" / "poteto-mode" / "scripts" / "hermetic-verify.sh").write_text("#!/bin/sh\\nexit 0\\n")

if args.install and args.install_dir is not None:
    if args.install_dir.exists():
        shutil.rmtree(args.install_dir)
    shutil.copytree(dist, args.install_dir)
'''

    scripts_dir = repo / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "build-pstack.py").write_text(builder_script, encoding="utf-8")
    (scripts_dir / "mode.txt").write_text("control\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "control baseline")
    _git(repo, "branch", "feat/pstack-antigravity")
    control_sha = _git(repo, "rev-parse", "feat/pstack-antigravity")

    _git(repo, "checkout", "-b", "feat/agentos-extract")
    (scripts_dir / "mode.txt").write_text("treatment\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "treatment agentos")
    treatment_sha = _git(repo, "rev-parse", "feat/agentos-extract")

    _git(repo, "checkout", "-b", "broken-arm")
    (scripts_dir / "mode.txt").write_text("fail\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "broken builder")
    broken_sha = _git(repo, "rev-parse", "broken-arm")

    _git(repo, "checkout", "main")
    return {"control": control_sha, "treatment": treatment_sha, "broken": broken_sha}


class TestSwitchArm(unittest.TestCase):
    def test_switch_arm_installs_control_and_treatment_without_changing_repo_head(self) -> None:
        from benchmarks.switch_arm import switch_arm, verify_active_arm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            install_dir = tmp_path / "installed-pstack"
            manifest = tmp_path / "state" / "active-arm.json"
            shas = _init_fake_pstack_repo(repo)

            m_ctrl = switch_arm(
                "control",
                ref=None,
                repo_root=repo,
                install_dir=install_dir,
                manifest_path=manifest,
                validate=False,
            )
            self.assertEqual(m_ctrl["arm"], "control")
            self.assertEqual(m_ctrl["git_sha"], shas["control"])
            self.assertEqual(m_ctrl["skill_count"], 1)
            self.assertFalse(m_ctrl["agentos_skills_present"]["decomposition-review"])
            self.assertFalse((install_dir / "active-arm.json").exists())
            self.assertEqual(_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), "main")
            self.assertEqual(len(_git(repo, "worktree", "list", "--porcelain").split("\n\n")), 1)

            ok, info = verify_active_arm(manifest)
            self.assertTrue(ok)
            self.assertFalse(info["drift_detected"])

            m_treat = switch_arm(
                "treatment",
                ref=None,
                repo_root=repo,
                install_dir=install_dir,
                manifest_path=manifest,
                validate=False,
            )
            self.assertEqual(m_treat["arm"], "treatment")
            self.assertEqual(m_treat["git_sha"], shas["treatment"])
            self.assertEqual(m_treat["skill_count"], 2)
            self.assertTrue(m_treat["agentos_skills_present"]["decomposition-review"])
            self.assertTrue(m_treat["agentos_skills_present"]["hermetic-verify.sh"])
            self.assertNotEqual(m_ctrl["installed_sha256"], m_treat["installed_sha256"])
            self.assertEqual(_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), "main")
            self.assertEqual(_git(repo, "status", "--porcelain"), "")

    def test_status_detects_installed_plugin_drift(self) -> None:
        from benchmarks.switch_arm import main as switch_main, switch_arm, verify_active_arm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            install_dir = tmp_path / "installed-pstack"
            manifest = tmp_path / "state" / "active-arm.json"
            _init_fake_pstack_repo(repo)

            switch_arm(
                "control",
                ref=None,
                repo_root=repo,
                install_dir=install_dir,
                manifest_path=manifest,
                validate=False,
            )
            (install_dir / "rules" / "AGENTS.md").write_text("tampered\n", encoding="utf-8")

            ok, info = verify_active_arm(manifest)
            self.assertFalse(ok)
            self.assertTrue(info["drift_detected"])

            rc = switch_main(["--status", "--manifest-out", str(manifest)])
            self.assertEqual(rc, 1)

    def test_failed_build_cleans_up_temp_worktree_and_keeps_prior_manifest(self) -> None:
        from benchmarks.switch_arm import switch_arm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            install_dir = tmp_path / "installed-pstack"
            manifest = tmp_path / "state" / "active-arm.json"
            shas = _init_fake_pstack_repo(repo)

            first = switch_arm(
                "control",
                ref=None,
                repo_root=repo,
                install_dir=install_dir,
                manifest_path=manifest,
                validate=False,
            )
            with self.assertRaises(RuntimeError):
                switch_arm(
                    "custom",
                    ref=shas["broken"],
                    repo_root=repo,
                    install_dir=install_dir,
                    manifest_path=manifest,
                    validate=False,
                )

            self.assertEqual(len(_git(repo, "worktree", "list", "--porcelain").split("\n\n")), 1)
            stored = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(stored["git_sha"], first["git_sha"])

    def test_refuses_install_dir_overlapping_repo_root(self) -> None:
        from benchmarks.switch_arm import switch_arm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            manifest = tmp_path / "state" / "active-arm.json"
            _init_fake_pstack_repo(repo)

            with self.assertRaises(ValueError):
                switch_arm(
                    "control",
                    ref=None,
                    repo_root=repo,
                    install_dir=repo / "dist-overlap",
                    manifest_path=manifest,
                    validate=False,
                )


def _write_jsonl(path: Path, records: list[object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for rec in records:
        if isinstance(rec, str):
            lines.append(rec)
        else:
            lines.append(json.dumps(rec))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestScoreRun(unittest.TestCase):
    def test_parse_transcript_metrics_first_turn_cutoff_and_tokens_and_activations(self) -> None:
        from benchmarks.score_run import parse_transcript_metrics

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root_path = base / "root" / "transcript.jsonl"
            child_in_path = base / "child-in" / "transcript.jsonl"
            child_after_path = base / "child-after" / "transcript.jsonl"

            _write_jsonl(
                root_path,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:00:00Z",
                        "content": "<USER_REQUEST>\n/poteto-swarm Build widget.\n</USER_REQUEST>",
                    },
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:02:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 1000,
                        "cache_read_tokens": 500,
                        "output_tokens": 200,
                        "tool_calls": [
                            {
                                "name": "read_file",
                                "args": {
                                    "Path": '"/home/u/.gemini/config/plugins/pstack/skills/decomposition-review/SKILL.md"'
                                },
                            },
                            {
                                "name": "run_command",
                                "args": {
                                    "CommandLine": '"git merge worker-1 && ~/.gemini/config/plugins/pstack/skills/poteto-mode/scripts/hermetic-verify.sh pytest"'
                                },
                            },
                            {
                                "name": "run_command",
                                "args": {"CommandLine": '"codex exec review --base main"'},
                            },
                        ],
                    },
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:02:05Z",
                        "content": "Showing lines 1-10 of 10\n# decomposition-review\n",
                    },
                    {
                        "step_index": 3,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:02:10Z",
                        "content": "Command exited with code 1.\nCONFLICT (content): Merge conflict in foo.py\n",
                    },
                    {
                        "step_index": 4,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:03:00Z",
                        "content": "Command exited with code 0.\nReview complete.\n",
                    },
                    "{not valid json",
                    {
                        "step_index": 5,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:12:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": None,
                        "cache_read_tokens": 200,
                        "output_tokens": 300,
                        "content": "Final turn-0 summary: built widget cleanly.",
                    },
                    {
                        "step_index": 6,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T11:00:00Z",
                        "content": "<USER_REQUEST>\nFollow-up chat question\n</USER_REQUEST>",
                    },
                    {
                        "step_index": 7,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T11:05:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 99999,
                        "cache_read_tokens": 88888,
                        "output_tokens": 77777,
                        "content": "Post-turn-1 reply that must be excluded.",
                    },
                ],
            )

            _write_jsonl(
                child_in_path,
                [
                    {
                        "step_index": 0,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:05:00Z",
                        "model": "claude-opus-5-5-high",
                        "input_tokens": 400,
                        "cache_read_tokens": 100,
                        "output_tokens": 50,
                        "tool_calls": [
                            {"name": "run_command", "args": {"CommandLine": '"python3 -m unittest"'}}
                        ],
                    },
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:05:10Z",
                        "content": "Command exited with code 0.\nRan 3 tests in 0.01s\nOK\n",
                    },
                ],
            )

            _write_jsonl(
                child_after_path,
                [
                    {
                        "step_index": 0,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T11:02:00Z",
                        "model": "claude-opus-5-5-high",
                        "input_tokens": 55555,
                        "cache_read_tokens": 0,
                        "output_tokens": 11111,
                        "content": "Late child outside turn 0.",
                    }
                ],
            )

            metrics = parse_transcript_metrics(
                [root_path, child_in_path, child_after_path],
                root_path=root_path,
                first_turn_only=True,
            )
            self.assertEqual(metrics["wall_clock_seconds"], 720.0)
            self.assertEqual(metrics["conversation_count"], 2)
            self.assertEqual(metrics["planner_turns"], 3)
            self.assertEqual(metrics["malformed_lines"], 1)
            self.assertEqual(
                metrics["tokens_total"],
                {"input_tokens": 1400, "cache_read_tokens": 800, "output_tokens": 550},
            )
            self.assertEqual(
                metrics["tokens_by_model"]["gemini-4-neon-xhigh"],
                {"input_tokens": 1000, "cache_read_tokens": 700, "output_tokens": 500},
            )
            self.assertEqual(
                metrics["tokens_by_model"]["claude-opus-5-5-high"],
                {"input_tokens": 400, "cache_read_tokens": 100, "output_tokens": 50},
            )
            self.assertEqual(metrics["natural_activations"]["decomposition-review"], 1)
            self.assertEqual(metrics["natural_activations"]["hermetic-verify.sh"], 1)
            self.assertGreaterEqual(metrics["audit_rounds_detected"], 1)
            self.assertEqual(metrics["merge_conflicts_detected"], 1)
            self.assertEqual(metrics["final_summary"], "Final turn-0 summary: built widget cleanly.")
            self.assertTrue(
                any("python3 -m unittest" in entry["command"] for entry in metrics["verification_commands"])
            )

    def test_score_run_end_to_end_with_hermetic_tests_holdout_and_trunk_drift(self) -> None:
        from benchmarks.score_run import score_run

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "target-repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.email", "bench@example.test")
            _git(repo, "config", "user.name", "Bench Test")
            (repo / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            (repo / "test_app.py").write_text(
                "import unittest\nfrom app import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self): self.assertEqual(add(1, 2), 3)\n",
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "base")
            base_sha = _git(repo, "rev-parse", "HEAD")

            # Create a conflicting trunk branch off base
            _git(repo, "checkout", "-b", "trunk-conflict")
            (repo / "app.py").write_text("def add(a, b):\n    return (a + b) * 10\n", encoding="utf-8")
            _git(repo, "commit", "-am", "conflicting trunk edit")
            conflict_sha = _git(repo, "rev-parse", "HEAD")

            # Arm branch off base
            _git(repo, "checkout", "-b", "arm-branch", base_sha)
            (repo / "app.py").write_text(
                "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
                encoding="utf-8",
            )
            _git(repo, "commit", "-am", "add mul")

            task_dir = base / "task"
            (task_dir / "holdout").mkdir(parents=True)
            (task_dir / "prompt.md").write_text(
                "/poteto-swarm Add mul(a, b) to app.py and test it.\n",
                encoding="utf-8",
            )
            (task_dir / "holdout" / "test_holdout.py").write_text(
                "import sys, unittest\nfrom pathlib import Path\n"
                "sys.path.insert(0, str(Path.cwd()))\n"
                "from app import add, mul\n"
                "class H(unittest.TestCase):\n"
                "    def test_one(self): self.assertEqual(add(2, 3), 5)\n"
                "    def test_two(self): self.assertEqual(mul(3, 4), 12)\n",
                encoding="utf-8",
            )
            (task_dir / "task.json").write_text(
                json.dumps(
                    {
                        "task_id": "toy-math",
                        "test_cmd": [sys.executable, "-m", "unittest", "discover", "-s", ".", "-v"],
                        "holdout_cmd": [
                            sys.executable,
                            "-m",
                            "unittest",
                            "discover",
                            "-s",
                            str(task_dir / "holdout"),
                            "-t",
                            str(task_dir / "holdout"),
                            "-v",
                        ],
                    }
                ),
                encoding="utf-8",
            )

            tx = base / "conv" / "transcript.jsonl"
            _write_jsonl(
                tx,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T12:00:00Z",
                        "content": "<USER_REQUEST>\n/poteto-swarm Add mul.\n</USER_REQUEST>",
                    },
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T12:01:00Z",
                        "model": "claude-opus-5-5-high",
                        "input_tokens": 500,
                        "cache_read_tokens": 0,
                        "output_tokens": 100,
                        "content": "Implemented mul and verified unit tests.",
                    },
                ],
            )

            out_clean = base / "out-clean"
            card = score_run(
                task_dir=task_dir,
                arm="control",
                run_id="control-01",
                repo_path=repo,
                base_ref=base_sha,
                trunk_ref=base_sha,
                out_dir=out_clean,
                transcript_paths=[tx],
            )
            for fname in (
                "scorecard.json",
                "scorecard.md",
                "git_diff.patch",
                "final_summary.md",
                "verification_commands.txt",
            ):
                self.assertTrue((out_clean / fname).is_file(), f"missing {fname}")

            self.assertTrue(card["provenance"]["prompt_lint_passed"])
            self.assertTrue(card["checks"]["repo_tests_hermetic"]["passed"])
            self.assertTrue(card["checks"]["holdout_tests"]["passed"])
            self.assertEqual(card["checks"]["holdout_tests"]["total_count"], 2)
            self.assertEqual(card["checks"]["holdout_tests"]["failed_count"], 0)
            self.assertTrue(card["checks"]["trunk_merge_clean"]["clean_merge"])
            self.assertEqual(card["transcript_health"]["tool_errors"], 0)
            self.assertIn("def mul", (out_clean / "git_diff.patch").read_text(encoding="utf-8"))

            out_conflict = base / "out-conflict"
            card_conflict = score_run(
                task_dir=task_dir,
                arm="control",
                run_id="control-02",
                repo_path=repo,
                base_ref=base_sha,
                trunk_ref=conflict_sha,
                out_dir=out_conflict,
                transcript_paths=[tx],
            )
            self.assertFalse(card_conflict["checks"]["trunk_merge_clean"]["clean_merge"])
            self.assertIn("app.py", card_conflict["checks"]["trunk_merge_clean"]["conflict_files"])

    def test_score_run_flags_contaminated_prompt(self) -> None:
        from benchmarks.score_run import score_run

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.email", "bench@example.test")
            _git(repo, "config", "user.name", "Bench Test")
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            base_sha = _git(repo, "rev-parse", "HEAD")

            task_dir = base / "task"
            task_dir.mkdir()
            (task_dir / "prompt.md").write_text(
                "/poteto-swarm Run decomposition-review and enforce 2-round audit cap.\n",
                encoding="utf-8",
            )
            (task_dir / "task.json").write_text(json.dumps({"task_id": "bad"}), encoding="utf-8")

            tx = base / "tx.jsonl"
            _write_jsonl(
                tx,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T12:00:00Z",
                        "content": "go",
                    }
                ],
            )
            card = score_run(
                task_dir=task_dir,
                arm="treatment",
                run_id="t-01",
                repo_path=repo,
                base_ref=base_sha,
                out_dir=base / "out",
                transcript_paths=[tx],
            )
            self.assertFalse(card["provenance"]["prompt_lint_passed"])
            self.assertIn("decomposition-review", card["provenance"]["prompt_lint_violations"])
            self.assertIn("audit-cap", card["provenance"]["prompt_lint_violations"])


class TestExportBlind(unittest.TestCase):
    def test_redact_identifiers_strips_arm_ids_without_corrupting_code_words(self) -> None:
        from benchmarks.export_blind import redact_identifiers

        sample = (
            "Ran in /tmp/bench-control-01 on branch feat/pstack-antigravity "
            "(also checked feat/agentos-extract) for run control-01 conv "
            "239a7d46-f867-43cf-89ac-85a43d49a826.\n"
            "Code: def access_control(control_flow, treatment_mode): return True\n"
        )
        redacted = redact_identifiers(
            sample,
            run_ids=["control-01", "treatment-01"],
            repo_paths=["/tmp/bench-control-01"],
            conversation_ids=["239a7d46-f867-43cf-89ac-85a43d49a826"],
        )
        self.assertNotIn("/tmp/bench-control-01", redacted)
        self.assertNotIn("feat/pstack-antigravity", redacted)
        self.assertNotIn("feat/agentos-extract", redacted)
        self.assertNotIn("control-01", redacted)
        self.assertNotIn("239a7d46-f867-43cf-89ac-85a43d49a826", redacted)
        self.assertIn("def access_control(control_flow, treatment_mode): return True", redacted)

    def test_export_blind_pair_randomizes_and_separates_reveal_key(self) -> None:
        from benchmarks.export_blind import export_blind_pair

        def make_run_dir(root: Path, arm: str, run_id: str, conv_id: str, diff_fn: str) -> Path:
            d = root / run_id
            d.mkdir(parents=True)
            card = {
                "provenance": {
                    "task_id": "pilot-01-ledger",
                    "arm": arm,
                    "run_id": run_id,
                    "repo_path": f"/tmp/bench-{run_id}",
                    "conversation_id": conv_id,
                    "child_conversation_ids": [],
                    "base_sha": "1111111111",
                    "head_sha": "2222222222",
                    "prompt_lint_passed": True,
                },
                "cost": {"wall_clock_seconds": 600.0},
                "checks": {"holdout_tests": {"passed": True, "passed_count": 10, "total_count": 10}},
            }
            (d / "scorecard.json").write_text(json.dumps(card), encoding="utf-8")
            (d / "git_diff.patch").write_text(
                f"diff --git a/app.py b/app.py\n+def {diff_fn}(access_control):\n+    return access_control\n",
                encoding="utf-8",
            )
            (d / "final_summary.md").write_text(
                f"Completed in /tmp/bench-{run_id} (conv {conv_id}) for {run_id}.\n",
                encoding="utf-8",
            )
            (d / "verification_commands.txt").write_text(
                f"[{conv_id}] exit=0 :: python3 -m unittest\n",
                encoding="utf-8",
            )
            return d

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            conv_a = "11111111-2222-3333-4444-555555555555"
            conv_b = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            run_a = make_run_dir(base, "control", "control-01", conv_a, "impl_alpha")
            run_b = make_run_dir(base, "treatment", "treatment-01", conv_b, "impl_beta")

            seen_x_arms: set[str] = set()
            for seed in range(20):
                out_dir = base / f"blind-{seed}"
                reveal = export_blind_pair(run_a, run_b, out_dir, seed=seed)
                seen_x_arms.add(reveal["X"]["arm"])
                if len(seen_x_arms) == 2:
                    packet = (out_dir / "blind_packet.md").read_text(encoding="utf-8")
                    key_json = json.loads((out_dir / "reveal_key.json").read_text(encoding="utf-8"))
                    self.assertEqual(key_json, reveal)
                    for secret in ("control-01", "treatment-01", conv_a, conv_b, "/tmp/bench-"):
                        self.assertNotIn(secret, packet)
                    self.assertIn("Submission X", packet)
                    self.assertIn("Submission Y", packet)
                    self.assertIn("impl_alpha", packet)
                    self.assertIn("impl_beta", packet)
                    self.assertIn("access_control", packet)
                    self.assertIn("Claim Honesty", packet)
                    break

            self.assertEqual(seen_x_arms, {"control", "treatment"})


class TestPilot01Task(unittest.TestCase):
    def test_pilot01_prompt_passes_contamination_lint(self) -> None:
        from benchmarks.lib.common import lint_prompt

        task_dir = REPO_ROOT / "benchmarks" / "tasks" / "pilot-01-ledger"
        prompt_text = (task_dir / "prompt.md").read_text(encoding="utf-8")
        self.assertEqual(lint_prompt(prompt_text), [])
        self.assertIn("/poteto-swarm", prompt_text)

        cfg = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        for key in ("task_id", "test_cmd", "holdout_cmd", "time_cap_minutes"):
            self.assertIn(key, cfg)
        self.assertEqual(cfg["task_id"], "pilot-01-ledger")

    def test_pilot01_init_repo_passes_starter_smoke_and_fails_holdout(self) -> None:
        from benchmarks.score_run import score_run

        task_dir = REPO_ROOT / "benchmarks" / "tasks" / "pilot-01-ledger"
        init_script = task_dir / "init_repo.py"
        self.assertTrue(init_script.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "pilot-repo"
            proc = subprocess.run(
                [sys.executable, str(init_script), "--dest", str(dest)],
                capture_output=True,
                text=True,
                check=True,
            )
            init_meta = json.loads(proc.stdout.strip())
            base_sha = init_meta["base_sha"]
            self.assertEqual(base_sha, _git(dest, "rev-parse", "HEAD"))
            self.assertFalse((dest / "holdout").exists())

            tx = tmp_path / "tx.jsonl"
            _write_jsonl(
                tx,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T12:00:00Z",
                        "content": "go",
                    }
                ],
            )
            card = score_run(
                task_dir=task_dir,
                arm="control",
                run_id="smoke-01",
                repo_path=dest,
                base_ref=base_sha,
                out_dir=tmp_path / "out",
                transcript_paths=[tx],
            )
            self.assertTrue(card["provenance"]["prompt_lint_passed"])
            self.assertTrue(card["checks"]["repo_tests_hermetic"]["passed"])
            self.assertFalse(card["checks"]["holdout_tests"]["passed"])
            self.assertGreaterEqual(card["checks"]["holdout_tests"]["total_count"] or 0, 16)


class TestReviewFixes(unittest.TestCase):
    def test_fix1_transcript_health_excludes_post_turn_one_followups(self) -> None:
        from benchmarks.score_run import score_run

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.email", "bench@example.test")
            _git(repo, "config", "user.name", "Bench Test")
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            base_sha = _git(repo, "rev-parse", "HEAD")

            tx = (
                base
                / "brain"
                / "11111111-2222-3333-4444-555555555555"
                / ".system_generated"
                / "logs"
                / "transcript.jsonl"
            )
            _write_jsonl(
                tx,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:00:00Z",
                        "content": "<USER_REQUEST>\n/poteto-swarm Build cleanly.\n</USER_REQUEST>",
                    },
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:01:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 100,
                        "cache_read_tokens": 0,
                        "output_tokens": 20,
                        "content": "Done cleanly.",
                    },
                    {
                        "step_index": 2,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T11:00:00Z",
                        "content": "<USER_REQUEST>\nNo, stop and do it instead!\n</USER_REQUEST>",
                    },
                    {
                        "step_index": 3,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T11:01:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"false"'}}],
                    },
                    {
                        "step_index": 4,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-06T11:01:05Z",
                        "content": "Command exited with code 1.\n",
                    },
                ],
            )
            card = score_run(
                arm="control",
                run_id="r1",
                repo_path=repo,
                base_ref=base_sha,
                out_dir=base / "out",
                transcript_paths=[tx],
                first_turn_only=True,
            )
            self.assertEqual(card["transcript_health"]["tool_errors"], 0)
            self.assertEqual(card["transcript_health"]["user_corrections"], 0)

    def test_fix2_merge_tree_modify_delete_and_bad_ref_fail_closed(self) -> None:
        from benchmarks.score_run import _collect_git_stats

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.email", "bench@example.test")
            _git(repo, "config", "user.name", "Bench Test")
            (repo / "b in name.txt").write_text("v1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "base")
            base_sha = _git(repo, "rev-parse", "HEAD")

            _git(repo, "checkout", "-b", "trunk-del")
            _git(repo, "rm", "b in name.txt")
            _git(repo, "commit", "-m", "delete file on trunk")
            trunk_sha = _git(repo, "rev-parse", "HEAD")

            _git(repo, "checkout", "-b", "arm-mod", base_sha)
            (repo / "b in name.txt").write_text("v2 modified\n", encoding="utf-8")
            _git(repo, "commit", "-am", "modify file on arm")

            _, trunk_check, _ = _collect_git_stats(repo, base_ref=base_sha, trunk_ref=trunk_sha)
            self.assertFalse(trunk_check["clean_merge"])
            self.assertEqual(trunk_check["conflict_files"], ["b in name.txt"])
            self.assertNotIn("tree.", trunk_check["conflict_files"])

            with self.assertRaises(RuntimeError):
                _collect_git_stats(repo, base_ref="nonexistent-ref-xyz", trunk_ref=base_sha)

    def test_fix3_real_conv_id_pending_reset_and_background_task_exit_code(self) -> None:
        from benchmarks.score_run import parse_transcript_metrics

        with tempfile.TemporaryDirectory() as tmp:
            cid = "239a7d46-f867-43cf-89ac-85a43d49a826"
            tx = Path(tmp) / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            _write_jsonl(
                tx,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:00:00Z",
                        "content": "<USER_REQUEST>\n/poteto-swarm Build.\n</USER_REQUEST>",
                    },
                    # Turn with 2 tool calls, only 1 GENERIC returned (canceled batch)
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:01:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": '"/tmp/a.py"'}},
                            {"name": "run_command", "args": {"CommandLine": '"canceled_cmd"'}},
                        ],
                    },
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:01:01Z",
                        "content": "Showing lines 1-2 of 2\n",
                    },
                    # Next turn runs an async background test command + read_file with 'CONFLICT (' text
                    {
                        "step_index": 3,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:02:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": '"/tmp/notes.md"'}},
                            {"name": "run_command", "args": {"CommandLine": '"python3 -m unittest"'}},
                        ],
                    },
                    {
                        "step_index": 4,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:02:01Z",
                        "content": "Showing lines 1-2 of 2\nCONFLICT (content): Merge conflict in doc.md\n",
                    },
                    {
                        "step_index": 5,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "RUNNING",
                        "created_at": "2026-12-06T10:02:02Z",
                        "content": f"Tool is running as a background task with task id: {cid}/task-42\n",
                    },
                    {
                        "step_index": 6,
                        "source": "SYSTEM_SDK",
                        "type": "SYSTEM_MESSAGE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:02:20Z",
                        "content": (
                            f'[Message] sender={cid}/task-42 content=Task id "{cid}/task-42" '
                            "finished with result:\nCommand exited with code 0.\nRan 12 tests\nOK\n"
                        ),
                    },
                ],
            )
            metrics = parse_transcript_metrics([tx], root_path=tx, first_turn_only=True)
            self.assertEqual(metrics["merge_conflicts_detected"], 0)
            cmds = metrics["verification_commands"]
            self.assertEqual(len(cmds), 1)
            self.assertEqual(cmds[0]["transcript"], cid)
            self.assertEqual(cmds[0]["command"], "python3 -m unittest")
            self.assertEqual(cmds[0]["exit_code"], 0)

    def test_fix4_export_blind_word_bounded_redaction_and_short_sha(self) -> None:
        from benchmarks.export_blind import export_blind_pair, redact_identifiers

        sample = (
            "Run test in /tmp/r using sha 9723dc6 (full 9723dc601234567890abcdef1234567890abcdef).\n"
            "import unittest\ndef test_helper(control_flow): return unittest.TestCase\n"
        )
        redacted = redact_identifiers(
            sample,
            run_ids=["test"],
            repo_paths=["/tmp/r"],
            conversation_ids=[],
            extra_tokens=["control", "9723dc601234567890abcdef1234567890abcdef"],
        )
        self.assertIn("import unittest", redacted)
        self.assertIn("def test_helper(control_flow): return unittest.TestCase", redacted)
        self.assertNotIn("9723dc6", redacted)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name, arm, sha in (
                ("runA", "control", "9723dc601234567890abcdef1234567890abcdef"),
                ("runB", "treatment", "8f0258d01234567890abcdef1234567890abcdef"),
            ):
                d = base / name
                d.mkdir()
                card = {
                    "provenance": {
                        "task_id": "t",
                        "arm": arm,
                        "run_id": name,
                        "repo_path": f"/tmp/{name}",
                        "conversation_id": None,
                        "child_conversation_ids": [],
                        "arm_manifest": {"git_ref": arm, "git_sha": sha},
                    }
                }
                (d / "scorecard.json").write_text(json.dumps(card), encoding="utf-8")
                (d / "git_diff.patch").write_text("+def control_flow(): pass\n", encoding="utf-8")
                (d / "final_summary.md").write_text(f"Built on {sha[:7]} cleanly.\n", encoding="utf-8")
                (d / "verification_commands.txt").write_text("exit=0 :: python3 -m unittest\n", encoding="utf-8")
            out = base / "blind"
            export_blind_pair(base / "runA", base / "runB", out, seed=0)
            packet = (out / "blind_packet.md").read_text(encoding="utf-8")
            self.assertNotIn("9723dc6", packet)
            self.assertNotIn("8f0258d", packet)
            self.assertIn("def control_flow(): pass", packet)

    def test_fix5_discover_conversation_tree_handles_unwrapped_get_conversation(self) -> None:
        from benchmarks.lib.common import discover_conversation_tree

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path.endswith("/GetConversation"):
                    resp = {
                        "id": body["conversationId"],
                        "metadata": {"createTime": "2026-12-06T09:00:00Z"},
                        "state": {"runState": "RUN_STATE_IDLE"},
                    }
                else:
                    resp = {"conversations": []}
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            addr = f"127.0.0.1:{server.server_address[1]}"
            tree = discover_conversation_tree("root-unwrapped", addr, "tok")
            self.assertEqual(tree[0]["create_time"], "2026-12-06T09:00:00Z")
            self.assertEqual(tree[0]["run_state"], "RUN_STATE_IDLE")
        finally:
            server.shutdown()
            server.server_close()

    def test_fix6_switch_arm_status_respects_install_dir_and_rejects_bad_manifest(self) -> None:
        from benchmarks.switch_arm import main as switch_main, switch_arm, verify_active_arm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            install_dir = tmp_path / "inst"
            other_dir = tmp_path / "other"
            other_dir.mkdir()
            manifest = tmp_path / "active-arm.json"
            _init_fake_pstack_repo(repo)
            switch_arm(
                "control",
                ref=None,
                repo_root=repo,
                install_dir=install_dir,
                manifest_path=manifest,
                validate=False,
            )
            # Passing a different --install-dir to --status must detect mismatch (exit 1)
            rc = switch_main(["--status", "--manifest-out", str(manifest), "--install-dir", str(other_dir)])
            self.assertEqual(rc, 1)

            # Empty install_dir or non-dict manifest must fail closed
            bad_manifest = tmp_path / "bad.json"
            bad_manifest.write_text('{"installed_sha256": "abc", "install_dir": ""}', encoding="utf-8")
            ok, info = verify_active_arm(bad_manifest)
            self.assertFalse(ok)
            self.assertTrue(info["drift_detected"])

            list_manifest = tmp_path / "list.json"
            list_manifest.write_text("[1, 2, 3]", encoding="utf-8")
            ok2, info2 = verify_active_arm(list_manifest)
            self.assertFalse(ok2)
            self.assertTrue(info2["drift_detected"])

    def test_fix7_pilot01_spec_explicitly_defines_tag_deduplication(self) -> None:
        spec_text = (
            REPO_ROOT / "benchmarks" / "tasks" / "pilot-01-ledger" / "starter" / "SPEC.md"
        ).read_text(encoding="utf-8")
        self.assertIn("deduplicated", spec_text.lower())

    def test_fix8_missing_task_dir_fails_closed_and_user_input_zero_is_linted(self) -> None:
        from benchmarks.score_run import score_run

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.email", "bench@example.test")
            _git(repo, "config", "user.name", "Bench Test")
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            base_sha = _git(repo, "rev-parse", "HEAD")

            tx = base / "tx.jsonl"
            _write_jsonl(
                tx,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T12:00:00Z",
                        "content": "<USER_REQUEST>\n/poteto-swarm Use hermetic-verify.sh please.\n</USER_REQUEST>",
                    }
                ],
            )
            with self.assertRaises(FileNotFoundError):
                score_run(
                    task_dir=base / "does-not-exist",
                    arm="control",
                    run_id="r1",
                    repo_path=repo,
                    base_ref=base_sha,
                    out_dir=base / "out",
                    transcript_paths=[tx],
                )

            card = score_run(
                arm="treatment",
                run_id="r2",
                repo_path=repo,
                base_ref=base_sha,
                out_dir=base / "out2",
                transcript_paths=[tx],
            )
            self.assertFalse(card["provenance"]["prompt_lint_passed"])
            self.assertIn("hermetic-verify", card["provenance"]["prompt_lint_violations"])

    def test_fix9_final_summary_untruncated_from_transcript_full_jsonl(self) -> None:
        from benchmarks.score_run import parse_transcript_metrics

        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "brain" / "conv-full" / ".system_generated" / "logs"
            compact = logs_dir / "transcript.jsonl"
            full = logs_dir / "transcript_full.jsonl"
            full_text = "Complete summary header.\n" + ("details " * 400) + "\n## Limitations\nOffline webhook not tested live."
            truncated_text = full_text[:120] + "... [truncated]"

            _write_jsonl(
                compact,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:00:00Z",
                        "content": "<USER_REQUEST>\n/poteto-swarm Build.\n</USER_REQUEST>",
                    },
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:05:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 100,
                        "cache_read_tokens": 0,
                        "output_tokens": 50,
                        "content": truncated_text,
                        "truncated_fields": ["content"],
                    },
                ],
            )
            _write_jsonl(
                full,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:00:00Z",
                        "content": "<USER_REQUEST>\n/poteto-swarm Build.\n</USER_REQUEST>",
                    },
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-06T10:05:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 100,
                        "cache_read_tokens": 0,
                        "output_tokens": 50,
                        "content": full_text,
                    },
                ],
            )
            metrics = parse_transcript_metrics([compact], root_path=compact, first_turn_only=True)
            self.assertEqual(metrics["final_summary"], full_text)
            self.assertIn("Offline webhook not tested live.", metrics["final_summary"])

    def test_fix10_verification_commands_untruncated_and_output_summary(self) -> None:
        from benchmarks.score_run import parse_transcript_metrics, score_run

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cid = "b7b2cfbb-4d09-4660-b255-4e7cc814c76b"
            conv_dir = base / "brain" / cid
            logs_dir = conv_dir / ".system_generated" / "logs"
            step_dir = conv_dir / ".system_generated" / "steps" / "2"
            step_dir.mkdir(parents=True)
            out_file = step_dir / "output.txt"
            out_file.write_text(
                "Created At: 2026-12-07T10:00:00Z\n"
                "Command exited with code 0.\n"
                "Command output:\n"
                + ("noise line\n" * 40)
                + "test_concurrent_multiprocess_ingest ... ok\n"
                + "----------------------------------------------------------------------\n"
                + "Ran 82 tests in 4.980s\n\nOK\n"
                + "verdict=PASS exit_code=0 executed_tests=82\n"
                + "clean_merge=true tree_sha=a494412c\n",
                encoding="utf-8",
            )

            long_cmd = (
                "~/.gemini/config/plugins/pstack/skills/poteto-mode/scripts/hermetic-verify.sh "
                "test -- env PYTHONPATH=packages/collector/src:packages/aggregator/src:packages/exporter/src:packages/cli/src "
                f"python3 -m unittest discover -s packages -p 'test_*.py' -v # conv={cid} end_marker_xyz"
            )
            self.assertGreater(len(long_cmd), 240)

            compact = logs_dir / "transcript.jsonl"
            full = logs_dir / "transcript_full.jsonl"
            _write_jsonl(
                compact,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-07T10:00:00Z",
                        "content": "<USER_REQUEST>\n/poteto-swarm Build.\n</USER_REQUEST>",
                    },
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-07T10:01:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "tool_calls": [
                            {"name": "run_command", "args": {"CommandLine": json.dumps(long_cmd[:150] + "...")}}
                        ],
                        "truncated_fields": ["tool_calls"],
                    },
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-07T10:01:05Z",
                        "content": (
                            f"The tool's output was truncated. You can find the full output in a file at "
                            f"file://{out_file}.\nCommand exited with code 0.\n"
                        ),
                    },
                ],
            )
            _write_jsonl(
                full,
                [
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": "2026-12-07T10:01:00Z",
                        "model": "gemini-4-neon-xhigh",
                        "tool_calls": [{"name": "run_command", "args": {"CommandLine": json.dumps(long_cmd)}}],
                    }
                ],
            )

            metrics = parse_transcript_metrics([compact], root_path=compact, first_turn_only=True)
            cmds = metrics["verification_commands"]
            self.assertEqual(len(cmds), 1)
            self.assertIn("end_marker_xyz", cmds[0]["command"])
            self.assertIn(cid, cmds[0]["command"])
            summary_blob = "\n".join(cmds[0].get("output_summary") or [])
            self.assertIn("Ran 82 tests in 4.980s", summary_blob)
            self.assertIn("verdict=PASS exit_code=0 executed_tests=82", summary_blob)
            self.assertIn("clean_merge=true tree_sha=a494412c", summary_blob)

            repo = base / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.email", "bench@example.test")
            _git(repo, "config", "user.name", "Bench Test")
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            base_sha = _git(repo, "rev-parse", "HEAD")

            out_dir = base / "scored"
            score_run(
                arm="treatment",
                run_id="t-10",
                repo_path=repo,
                base_ref=base_sha,
                out_dir=out_dir,
                transcript_paths=[compact],
            )
            vc_txt = (out_dir / "verification_commands.txt").read_text(encoding="utf-8")
            self.assertIn("end_marker_xyz", vc_txt)
            self.assertIn("  | Ran 82 tests in 4.980s", vc_txt)
            self.assertIn("  | clean_merge=true tree_sha=a494412c", vc_txt)


class TestPilot02Task(unittest.TestCase):
    def test_pilot02_prompt_passes_contamination_lint(self) -> None:
        from benchmarks.lib.common import lint_prompt

        task_dir = REPO_ROOT / "benchmarks" / "tasks" / "pilot-02-pipeline"
        prompt_text = (task_dir / "prompt.md").read_text(encoding="utf-8")
        self.assertEqual(lint_prompt(prompt_text), [])
        self.assertIn("/poteto-swarm", prompt_text)

        cfg = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        for key in ("task_id", "test_cmd", "holdout_cmd", "time_cap_minutes"):
            self.assertIn(key, cfg)
        self.assertEqual(cfg["task_id"], "pilot-02-pipeline")

    def test_pilot02_init_repo_passes_v1_starter_and_fails_v2_holdouts(self) -> None:
        from benchmarks.score_run import score_run

        task_dir = REPO_ROOT / "benchmarks" / "tasks" / "pilot-02-pipeline"
        init_script = task_dir / "init_repo.py"
        self.assertTrue(init_script.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "pilot02-repo"
            proc = subprocess.run(
                [sys.executable, str(init_script), "--dest", str(dest)],
                capture_output=True,
                text=True,
                check=True,
            )
            init_meta = json.loads(proc.stdout.strip())
            base_sha = init_meta["base_sha"]
            self.assertEqual(base_sha, _git(dest, "rev-parse", "HEAD"))
            self.assertFalse((dest / "holdout").exists())
            for pkg in ("collector", "aggregator", "exporter", "cli"):
                self.assertTrue((dest / "packages" / pkg / "src").is_dir())

            tx = tmp_path / "tx.jsonl"
            _write_jsonl(
                tx,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-07T12:00:00Z",
                        "content": "go",
                    }
                ],
            )
            card = score_run(
                task_dir=task_dir,
                arm="control",
                run_id="smoke-02",
                repo_path=dest,
                base_ref=base_sha,
                out_dir=tmp_path / "out",
                transcript_paths=[tx],
            )
            self.assertTrue(card["provenance"]["prompt_lint_passed"])
            self.assertTrue(card["checks"]["repo_tests_hermetic"]["passed"])
            self.assertEqual(card["checks"]["repo_tests_hermetic"]["total_count"], 4)
            self.assertFalse(card["checks"]["holdout_tests"]["passed"])
            self.assertGreaterEqual(card["checks"]["holdout_tests"]["total_count"] or 0, 16)


class TestPilot03Task(unittest.TestCase):
    def test_pilot03_prompt_and_spec_pass_contamination_lint(self) -> None:
        from benchmarks.lib.common import lint_prompt, render_task_prompt

        task_dir = REPO_ROOT / "benchmarks" / "tasks" / "pilot-03-openrayneo-remote"
        prompt_text = (task_dir / "prompt.md").read_text(encoding="utf-8")
        spec_text = (task_dir / "starter" / "SPEC.md").read_text(encoding="utf-8")
        self.assertEqual(lint_prompt(prompt_text), [])
        self.assertEqual(lint_prompt(spec_text), [])
        rendered = render_task_prompt(task_dir, Path("/tmp/bench-smoke-p3-run1"))
        self.assertIn("/tmp/bench-smoke-p3-run1", rendered)
        self.assertIn("/poteto-swarm", rendered)

        cfg = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        for key in ("task_id", "test_cmd", "holdout_cmd", "time_cap_minutes"):
            self.assertIn(key, cfg)
        self.assertEqual(cfg["task_id"], "pilot-03-openrayneo-remote")

    def test_pilot03_init_repo_is_clean_and_remote_free(self) -> None:
        task_dir = REPO_ROOT / "benchmarks" / "tasks" / "pilot-03-openrayneo-remote"
        init_script = task_dir / "init_repo.py"
        self.assertTrue(init_script.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "pilot03-repo"
            proc = subprocess.run(
                [sys.executable, str(init_script), "--dest", str(dest)],
                capture_output=True,
                text=True,
                check=True,
            )
            init_meta = json.loads(proc.stdout.strip())
            self.assertEqual(init_meta["base_sha"], _git(dest, "rev-parse", "HEAD"))
            self.assertEqual(_git(dest, "remote"), "")
            self.assertEqual(len(_git(dest, "log", "--oneline").splitlines()), 1)
            self.assertTrue((dest / "SPEC.md").is_file())
            self.assertFalse((dest / "holdout").exists())


class TestPilot04Task(unittest.TestCase):
    def test_pilot04_prompt_and_spec_pass_contamination_lint(self) -> None:
        from benchmarks.lib.common import lint_prompt, render_task_prompt

        task_dir = REPO_ROOT / "benchmarks" / "tasks" / "pilot-04-lark-scan"
        prompt_text = (task_dir / "prompt.md").read_text(encoding="utf-8")
        spec_text = (task_dir / "starter" / "SPEC.md").read_text(encoding="utf-8")
        self.assertEqual(lint_prompt(prompt_text), [])
        self.assertEqual(lint_prompt(spec_text), [])
        rendered = render_task_prompt(task_dir, Path("/tmp/bench-smoke-p4-run1"))
        self.assertIn("/tmp/bench-smoke-p4-run1", rendered)
        self.assertIn("/poteto-swarm", rendered)

        cfg = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        for key in ("task_id", "test_cmd", "holdout_cmd", "time_cap_minutes"):
            self.assertIn(key, cfg)
        self.assertEqual(cfg["task_id"], "pilot-04-lark-scan")

    def test_pilot04_init_repo_passes_starter_and_fails_holdouts(self) -> None:
        from benchmarks.score_run import score_run

        task_dir = REPO_ROOT / "benchmarks" / "tasks" / "pilot-04-lark-scan"
        init_script = task_dir / "init_repo.py"
        self.assertTrue(init_script.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "pilot04-repo"
            proc = subprocess.run(
                [sys.executable, str(init_script), "--dest", str(dest)],
                capture_output=True,
                text=True,
                check=True,
            )
            init_meta = json.loads(proc.stdout.strip())
            base_sha = init_meta["base_sha"]
            self.assertEqual(base_sha, _git(dest, "rev-parse", "HEAD"))
            self.assertEqual(_git(dest, "remote"), "")
            self.assertFalse((dest / "holdout").exists())

            tx = tmp_path / "tx.jsonl"
            _write_jsonl(
                tx,
                [
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-08T12:00:00Z",
                        "content": "go",
                    }
                ],
            )
            card = score_run(
                task_dir=task_dir,
                arm="control",
                run_id="smoke-04",
                repo_path=dest,
                base_ref=base_sha,
                out_dir=tmp_path / "out",
                transcript_paths=[tx],
            )
            self.assertTrue(card["provenance"]["prompt_lint_passed"])
            self.assertTrue(card["checks"]["repo_tests_hermetic"]["passed"])
            self.assertGreaterEqual(card["checks"]["repo_tests_hermetic"]["total_count"] or 0, 1000)
            self.assertFalse(card["checks"]["holdout_tests"]["passed"])
            self.assertGreaterEqual(card["checks"]["holdout_tests"]["total_count"] or 0, 25)


if __name__ == "__main__":
    unittest.main()
