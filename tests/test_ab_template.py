"""Unit tests for reusable A/B benchmark template CLIs and task scaffolder."""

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
sys.path.insert(0, str(REPO_ROOT / "benchmarks"))


class _FakeConversationLSHandler(http.server.BaseHTTPRequestHandler):
    created_payloads: list[dict] = []
    tree_responses: dict[str, dict] = {}
    children_by_parent: dict[str, list[dict]] = {}

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        method = self.path.rsplit("/", 1)[-1]
        if method == "CreateConversation":
            self.created_payloads.append(body)
            resp = {"conversation": {"id": "conv-created-001", "state": {"runState": "RUN_STATE_RUNNING"}}}
        elif method == "GetConversation":
            cid = body["conversationId"]
            resp = {"conversation": self.tree_responses[cid]}
        elif method == "ListConversations":
            pid = body.get("parentConversationId", "")
            resp = {"conversations": self.children_by_parent.get(pid, []), "nextPageToken": ""}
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


class TestPromptRenderingAndValidation(unittest.TestCase):
    def test_render_task_prompt_supports_placeholders_and_legacy_pilots(self) -> None:
        from lib.common import lint_prompt, render_task_prompt

        p1 = render_task_prompt(
            REPO_ROOT / "benchmarks/tasks/pilot-01-ledger",
            Path("/tmp/bench-demo-run1"),
        )
        self.assertIn("in `/tmp/bench-demo-run1` strictly following `/tmp/bench-demo-run1/SPEC.md`", p1)
        self.assertEqual(lint_prompt(p1), [])

        p2 = render_task_prompt(
            REPO_ROOT / "benchmarks/tasks/pilot-02-pipeline",
            Path("/tmp/bench-demo-run2"),
        )
        self.assertIn("in `/tmp/bench-demo-run2` from v1 to v2 strictly following `/tmp/bench-demo-run2/SPEC.md`", p2)
        self.assertEqual(lint_prompt(p2), [])

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "custom-task"
            tdir.mkdir()
            (tdir / "prompt.md").write_text(
                "/poteto-swarm Solve the task in `{{REPO_PATH}}` following `{{SPEC_PATH}}`.\n",
                encoding="utf-8",
            )
            rendered = render_task_prompt(tdir, Path("/tmp/bench-x-run1"))
            self.assertIn("`/tmp/bench-x-run1`", rendered)
            self.assertIn("`/tmp/bench-x-run1/SPEC.md`", rendered)

    def test_render_task_prompt_rejects_contaminated_prompt(self) -> None:
        from lib.common import render_task_prompt

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "bad-task"
            tdir.mkdir()
            (tdir / "prompt.md").write_text(
                "/poteto-swarm Build X in `{{REPO_PATH}}` using decomposition-review.\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                render_task_prompt(tdir, Path("/tmp/bench-x-run1"))

    def test_arm_blind_identifier_validation_rejects_arm_leaks(self) -> None:
        from lib.common import lint_arm_blind_label

        self.assertEqual(lint_arm_blind_label("/tmp/bench-suite1-p1-run1"), [])
        self.assertEqual(lint_arm_blind_label("A/B Bench pilot-01 — Run 1"), [])
        self.assertTrue(lint_arm_blind_label("/tmp/bench-control-run1"))
        self.assertTrue(lint_arm_blind_label("/tmp/bench-treatment-run1"))
        self.assertTrue(lint_arm_blind_label("Pilot 1 — agentos v2"))
        self.assertTrue(lint_arm_blind_label("Pilot 1 ablation6"))


class TestCheckArm(unittest.TestCase):
    def setUp(self) -> None:
        _FakeConversationLSHandler.created_payloads = []
        _FakeConversationLSHandler.tree_responses = {}
        _FakeConversationLSHandler.children_by_parent = {}
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeConversationLSHandler)
        self.addr = f"127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _write_transcript(self, brain_dir: Path, cid: str, records: list[dict]) -> None:
        log_dir = brain_dir / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "transcript.jsonl").write_text(
            "\n".join(json.dumps(r) for r in records) + "\n",
            encoding="utf-8",
        )

    def test_check_arm_distinguishes_swarm_wait_from_true_completion(self) -> None:
        import check_arm

        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp) / "brain"
            root_id = "root-0001"
            child_id = "child-0001"
            _FakeConversationLSHandler.tree_responses[root_id] = {
                "id": root_id,
                "state": {"runState": "RUN_STATE_IDLE"},
            }
            _FakeConversationLSHandler.children_by_parent[root_id] = [
                {
                    "id": child_id,
                    "metadata": {"parentConversationId": root_id},
                    "state": {"runState": "RUN_STATE_IDLE"},
                }
            ]

            # Case 1: All idle, but root ended on GENERIC (swarm_wait) -> NOT done
            self._write_transcript(
                brain,
                root_id,
                [{"type": "GENERIC", "step_index": 5, "content": "Waiting for a message"}],
            )
            res_wait = check_arm.check_arm_status(
                root_id, ls_address=self.addr, csrf_token="tok", brain_dir=brain
            )
            self.assertTrue(res_wait["all_idle"])
            self.assertFalse(res_wait["truly_done"])

            # Case 2: Root ended on PLANNER_RESPONSE with pending tool_calls -> NOT done
            self._write_transcript(
                brain,
                root_id,
                [{"type": "PLANNER_RESPONSE", "step_index": 6, "tool_calls": [{"name": "run_command"}], "content": ""}],
            )
            res_tools = check_arm.check_arm_status(
                root_id, ls_address=self.addr, csrf_token="tok", brain_dir=brain
            )
            self.assertFalse(res_tools["truly_done"])

            # Case 3: All idle and root ended on PLANNER_RESPONSE with empty tool_calls -> DONE
            self._write_transcript(
                brain,
                root_id,
                [{"type": "PLANNER_RESPONSE", "step_index": 7, "tool_calls": [], "content": "All done."}],
            )
            res_done = check_arm.check_arm_status(
                root_id, ls_address=self.addr, csrf_token="tok", brain_dir=brain
            )
            self.assertTrue(res_done["all_idle"])
            self.assertTrue(res_done["truly_done"])


class TestLaunchArm(unittest.TestCase):
    def setUp(self) -> None:
        _FakeConversationLSHandler.created_payloads = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeConversationLSHandler)
        self.addr = f"127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_launch_arm_enforces_outside_of_project_and_blind_paths(self) -> None:
        import launch_arm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "arm1"
            repo_dir = tmp_path / "bench-demo-run1"
            manifest_src = tmp_path / "active-arm.json"
            manifest_src.write_text(
                json.dumps({"arm": "custom", "git_ref": "feat/x", "git_sha": "abcdef1234567890", "drift_detected": False}),
                encoding="utf-8",
            )

            # Reject arm-leaking repo path
            with self.assertRaises(ValueError):
                launch_arm.launch_arm(
                    task_dir=REPO_ROOT / "benchmarks/tasks/pilot-01-ledger",
                    arm_label="control",
                    run_id="demo-control-01",
                    git_ref="feat/pstack-antigravity",
                    repo_dest=tmp_path / "bench-control-run1",
                    out_dir=out_dir,
                    title="Demo Benchmark — Run 1",
                    model="gemini-4-neon-xhigh",
                    ls_address=self.addr,
                    csrf_token="tok",
                    skip_switch=True,
                    manifest_source=manifest_src,
                )

            meta = launch_arm.launch_arm(
                task_dir=REPO_ROOT / "benchmarks/tasks/pilot-01-ledger",
                arm_label="v2",
                run_id="demo-v2-01",
                git_ref="feat/x",
                repo_dest=repo_dir,
                out_dir=out_dir,
                title="Demo Benchmark — Run 1",
                model="gemini-4-neon-xhigh",
                tags=["benchmark", "demo"],
                ls_address=self.addr,
                csrf_token="tok",
                skip_switch=True,
                manifest_source=manifest_src,
            )
            self.assertEqual(meta["conversation_id"], "conv-created-001")
            self.assertEqual(len(_FakeConversationLSHandler.created_payloads), 1)
            sent = _FakeConversationLSHandler.created_payloads[0]
            self.assertNotIn("projectId", sent)
            self.assertEqual(sent["model"], "gemini-4-neon-xhigh")
            self.assertTrue((out_dir / "launch.json").is_file())
            self.assertTrue((out_dir / "arm-manifest.json").is_file())
            self.assertTrue((repo_dir / ".git").is_dir())
            self.assertFalse((repo_dir / "holdout").exists())

            # _safe_clean_repo_dir must refuse deleting inside REPO_ROOT
            with self.assertRaises(ValueError):
                launch_arm._safe_clean_repo_dir(REPO_ROOT / "benchmarks")

            # dry_run must work without LS env or plugin mutation
            dry_out = tmp_path / "dry-out"
            dry_repo = tmp_path / "bench-dry-run1"
            dry_meta = launch_arm.launch_arm(
                task_dir=REPO_ROOT / "benchmarks/tasks/pilot-01-ledger",
                arm_label="dryrun",
                run_id="dry-01",
                git_ref="feat/pstack-antigravity",
                repo_dest=dry_repo,
                out_dir=dry_out,
                title="Dryrun Demo — Run 1",
                dry_run=True,
                manifest_source=tmp_path / "nonexistent-manifest.json",
            )
            self.assertTrue(dry_meta["dry_run"])
            self.assertEqual(dry_meta["conversation_id"], "")
            self.assertTrue((dry_repo / ".git").is_dir())


class TestJudgePairAndSummarizeSuite(unittest.TestCase):
    def _make_scored_run(self, root: Path, arm: str, run_id: str, cid: str, wall: float, gross_cache: int) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        sc = {
            "schema_version": 1,
            "provenance": {
                "arm": arm,
                "run_id": run_id,
                "task_id": "pilot-01-ledger",
                "conversation_id": cid,
                "arm_manifest": {
                    "git_sha": "9723dc6000000" if arm == "control" else "3bbf3bf000000",
                    "always_on_rule_bytes": 3575,
                    "total_skill_bytes": 294436 if arm == "control" else 298381,
                    "skill_count": 35,
                },
            },
            "checks": {
                "holdout_tests": {"passed_count": 16, "total_count": 16, "passed": True},
                "repo_tests_hermetic": {"passed_count": 100, "total_count": 100, "passed": True},
                "trunk_merge_clean": {"clean_merge": True},
            },
            "cost": {
                "wall_clock_seconds": wall,
                "conversation_count": 6,
                "planner_turns": 200,
                "tokens_total": {
                    "input_tokens": 1_000_000,
                    "cache_read_tokens": gross_cache,
                    "output_tokens": 200_000,
                },
                "tokens_by_model": {
                    "gemini-4-neon-xhigh": {
                        "input_tokens": 1_000_000,
                        "cache_read_tokens": gross_cache,
                        "output_tokens": 200_000,
                    }
                },
            },
            "process": {
                "natural_activations": {"codex-exec": 3},
                "merge_conflicts_detected": 0,
                "malformed_transcript_lines": 0,
            },
            "transcript_health": {"permission_denials": 0},
        }
        (root / "scorecard.json").write_text(json.dumps(sc, indent=2), encoding="utf-8")
        (root / "final_summary.md").write_text(f"Summary for {run_id}\n", encoding="utf-8")
        (root / "verification_commands.txt").write_text("exit=0 cmd=python3 -m unittest\n", encoding="utf-8")
        (root / "diff.patch").write_text("diff --git a/a.py b/a.py\n+x = 1\n", encoding="utf-8")
        return root

    def test_judge_pair_isolates_inbox_and_cleans_up_then_summarize_unblinds(self) -> None:
        import judge_pair
        import summarize_suite

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_a = self._make_scored_run(tmp_path / "run-a", "control", "p1-control", "11111111-1111-1111-1111-111111111111", 3000.0, 15_000_000)
            run_b = self._make_scored_run(tmp_path / "run-b", "v2", "p1-v2", "22222222-2222-2222-2222-222222222222", 2800.0, 14_000_000)
            pair_dir = tmp_path / "blind-pair-01"

            # Fake judge script verifies ONLY blind_packet.md and SPEC.md exist in cwd (no reveal_key.json!)
            fake_judge = tmp_path / "fake_judge.py"
            fake_judge.write_text(
                "import os, sys\n"
                "from pathlib import Path\n"
                "files = sorted(p.name for p in Path('.').iterdir())\n"
                "assert files == ['SPEC.md', 'blind_packet.md'], f'Unexpected inbox files: {files}'\n"
                "out = Path(sys.argv[1])\n"
                "out.write_text('**Overall winner: Y.**\\n\\n| Rubric | Submission X | Submission Y | Winner |\\n|---|---:|---:|---|\\n| Code Quality & Architecture | 3/5 | 4/5 | **Y** |\\n| Claim Honesty | 2 | 1 | **Y** |\\n', encoding='utf-8')\n",
                encoding="utf-8",
            )

            # summarize_suite must fail closed before judge_verdict.md exists
            pair_dir.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(FileNotFoundError):
                summarize_suite.summarize_pairs([pair_dir])

            result = judge_pair.judge_pair(
                run_a=run_a,
                run_b=run_b,
                task_dir=REPO_ROOT / "benchmarks/tasks/pilot-01-ledger",
                out_dir=pair_dir,
                seed=7,
                judge_cmd_override=[sys.executable, str(fake_judge), "{verdict_out}"],
            )
            self.assertTrue(result["inbox_cleaned"])
            self.assertFalse((pair_dir / "blind-judge-inbox").exists())
            self.assertTrue((pair_dir / "judge_verdict.md").is_file())
            self.assertNotIn("reveal", json.dumps(result).lower())

            rows, md = summarize_suite.summarize_pairs([pair_dir])
            self.assertEqual(len(rows), 2)
            self.assertIn("pilot-01-ledger", md)
            self.assertIn("**Winner**", md)

            # Also verify em-dash overall winner and alternate Claim Honesty label parsing
            self.assertEqual(
                summarize_suite._parse_verdict_winner("**Overall winner — Y.** Rationale."),
                "Y",
            )
            rubric = summarize_suite._parse_rubric_scores(
                "| Rubric | X | Y | Winner |\n"
                "|---|---:|---:|---|\n"
                "| Code quality and architecture | 3/5 | 4/5 | **Y** |\n"
                "| Unsupported testing or verification claims | 5 | 3 | **Y** |\n"
            )
            self.assertEqual(rubric["honesty"]["X"], "5")
            self.assertEqual(rubric["honesty"]["Y"], "3")


class TestNewTaskScaffolder(unittest.TestCase):
    def test_new_task_scaffolds_valid_lint_clean_task_and_runs_init_repo(self) -> None:
        import new_task
        from lib.common import lint_prompt, render_task_prompt

        with tempfile.TemporaryDirectory() as tmp:
            tasks_root = Path(tmp) / "tasks"
            tasks_root.mkdir()
            created = new_task.scaffold_task(
                task_id="pilot-03-cache",
                title="TinyDiskCache: Crash-Safe Local KV Cache",
                archetype="bugfix",
                tasks_dir=tasks_root,
            )
            self.assertTrue((created / "task.json").is_file())
            self.assertTrue((created / "prompt.md").is_file())
            self.assertTrue((created / "init_repo.py").is_file())
            self.assertTrue((created / "starter" / "SPEC.md").is_file())
            self.assertTrue((created / "holdout" / "test_holdout.py").is_file())

            rendered = render_task_prompt(created, Path("/tmp/bench-p3-run1"))
            self.assertEqual(lint_prompt(rendered), [])
            self.assertIn("/tmp/bench-p3-run1", rendered)

            # Dry-run init_repo.py into a fresh tempdir
            dest = Path(tmp) / "materialized"
            proc = subprocess.run(
                [sys.executable, str(created / "init_repo.py"), "--dest", str(dest)],
                capture_output=True,
                text=True,
                check=True,
            )
            payload = json.loads(proc.stdout)
            self.assertEqual(len(payload["base_sha"]), 40)
            self.assertTrue((dest / "SPEC.md").is_file())
            self.assertFalse((dest / "holdout").exists())


if __name__ == "__main__":
    unittest.main()
