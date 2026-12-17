"""Tests for benchmarks/evolve_skill.py (Karpathy skill hill-climber) and launch_arm --memory-dir."""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BENCH_DIR = REPO_ROOT / "benchmarks"
EVOLVE_SKILL_SCRIPT = BENCH_DIR / "evolve_skill.py"
LAUNCH_ARM_SCRIPT = BENCH_DIR / "launch_arm.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _init_temp_git_repo(root: Path, branch: str = "evolve/test") -> None:
    subprocess.run(["git", "-C", str(root), "init", "-b", branch], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@local"], check=True, capture_output=True)


def _git_commit_all(root: Path, msg: str) -> str:
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", msg], check=True, capture_output=True)
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


def _setup_personal_repo(root: Path) -> tuple[Path, Path, Path]:
    """Create a temp git repo with target SKILL.md, dev cases (+files +check.py), holdout_cases, and helper scripts."""
    _init_temp_git_repo(root, branch="main")
    skill_path = root / "skills" / "demo" / "SKILL.md"
    skill_path.parent.mkdir(parents=True)
    skill_path.write_text("# Demo Skill\n# baseline verbose filler line 1\n# baseline verbose filler line 2\nlevel: 0\n", encoding="utf-8")

    eval_dir = root / "evals" / "demo"
    c1 = eval_dir / "cases" / "case-01"
    (c1 / "files").mkdir(parents=True)
    (c1 / "files" / "data.txt").write_text("PAYLOAD_OK\n", encoding="utf-8")
    (c1 / "input.md").write_text("Produce concise verified answer reading data.txt.\n", encoding="utf-8")
    (c1 / "check.py").write_text(
        "import argparse, pathlib, sys\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--output', required=True)\n"
        "p.add_argument('--workdir', required=True)\n"
        "p.add_argument('--case-dir', required=True)\n"
        "a = p.parse_args()\n"
        "ok = (pathlib.Path(a.workdir) / 'data.txt').is_file() and 'OK' in pathlib.Path(a.output).read_text()\n"
        "sys.exit(0 if ok else 1)\n",
        encoding="utf-8",
    )

    h1 = eval_dir / "holdout_cases" / "holdout-01"
    h1.mkdir(parents=True)
    (h1 / "input.md").write_text("Holdout generalization check.\n", encoding="utf-8")

    (eval_dir / "grader.md").write_text("# Grader\nReturn JSON checks.\n", encoding="utf-8")
    _git_commit_all(root, "init demo skill and evals")

    # External helper scripts directory (outside git repo so proposer/runner/grader don't dirty repo)
    helpers = root.parent / f"{root.name}-helpers"
    helpers.mkdir(parents=True, exist_ok=True)
    return skill_path, eval_dir, helpers


class TestEvolveSkillPersonalMode(unittest.TestCase):
    def test_personal_loop_keeps_improvement_and_prune_reverts_bloat_and_regression(self) -> None:
        mod = _load_module("evolve_skill_p1", EVOLVE_SKILL_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-ev-p1-") as td:
            root = Path(td) / "repo"
            root.mkdir()
            skill_path, eval_dir, helpers = _setup_personal_repo(root)

            # Plan of proposals indexed by iteration number (1..4):
            # 1: improves level 0 -> 1 (KEEP)
            # 2: deletes filler comments while keeping level 1 -> bytes_delta < 0 (KEEP (PRUNE))
            # 3: bloats past max_step_bytes (REVERT)
            # 4: drops level to -1 causing check.py regression (REVERT)
            proposals = {
                "1": {
                    "hypothesis": "improve quality level to 1",
                    "content": "# Demo Skill\n# baseline verbose filler line 1\n# baseline verbose filler line 2\nlevel: 1\n",
                },
                "2": {
                    "hypothesis": "prune filler comments",
                    "content": "# Demo Skill\nlevel: 1\n",
                },
                "3": {
                    "hypothesis": "add bloated prose",
                    "content": "# Demo Skill\nlevel: 1\n" + ("x" * 2000) + "\n",
                },
                "4": {
                    "hypothesis": "break deterministic check",
                    "content": "# Demo Skill\nlevel: -1\n",
                },
            }
            (helpers / "proposals.json").write_text(json.dumps(proposals), encoding="utf-8")
            proposer = helpers / "proposer.py"
            proposer.write_text(
                "import json, os, pathlib\n"
                "data = json.loads((pathlib.Path(__file__).parent / 'proposals.json').read_text())\n"
                "it = os.environ['EVOLVE_ITER']\n"
                "print(json.dumps(data[it]))\n",
                encoding="utf-8",
            )
            runner = helpers / "runner.py"
            runner.write_text(
                "import json, os, pathlib\n"
                "skill = pathlib.Path(os.environ['EVOLVE_SKILL_PATH']).read_text()\n"
                "wd = pathlib.Path(os.environ['EVOLVE_WORKDIR'])\n"
                "out = pathlib.Path(os.environ['EVOLVE_OUTPUT_PATH'])\n"
                "has_data = (wd / 'data.txt').is_file()\n"
                "if 'level: -1' in skill:\n"
                "    out.write_text('BROKEN')\n"
                "elif 'level: 1' in skill:\n"
                "    out.write_text(f'OK GOOD data={has_data}')\n"
                "else:\n"
                "    out.write_text(f'OK WEAK data={has_data}')\n"
                "print(json.dumps({'gross_tokens': 1000, 'wall_s': 0.5}))\n",
                encoding="utf-8",
            )
            grader = helpers / "grader.py"
            grader.write_text(
                "import json, os, pathlib\n"
                "txt = pathlib.Path(os.environ['EVOLVE_OUTPUT_PATH']).read_text()\n"
                "good = 'GOOD' in txt\n"
                "print(json.dumps({'checks': [{'id': 'quality', 'pass': good, 'reason': 'good' if good else 'weak'}]}))\n",
                encoding="utf-8",
            )

            res = mod.run_personal_loop(
                repo_root=root,
                target_file="skills/demo/SKILL.md",
                eval_dir=eval_dir,
                proposer_cmd=[sys.executable, str(proposer)],
                runner_cmd=[sys.executable, str(runner)],
                grader_cmd=[sys.executable, str(grader)],
                max_iters=4,
                target_pass_rate=1.1,  # force running all 4 iterations to exercise every branch
                max_step_bytes=500,
                max_total_bytes=1024,
                max_cost_ratio=1.25,
                max_consecutive_reverts=3,
            )
            self.assertEqual(res["kept_iters"], 2)
            self.assertEqual(res["reverted_iters"], 2)
            self.assertFalse(res["overfit_warning"])
            # Final file must be the pruned level: 1 content (iter 2)
            self.assertEqual(skill_path.read_text(encoding="utf-8"), "# Demo Skill\nlevel: 1\n")

            with open(eval_dir / "eval_log.tsv", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh, delimiter="\t"))
            decisions = [r["decision"] for r in rows]
            self.assertEqual(decisions[:5], ["BASELINE", "KEEP", "KEEP (PRUNE)", "REVERT", "REVERT"])
            self.assertEqual(rows[-1]["iter"], "holdout")
            self.assertEqual(rows[-1]["decision"], "HOLDOUT_PASS")

    def test_personal_loop_aborts_and_reverts_on_single_file_lock_violation(self) -> None:
        mod = _load_module("evolve_skill_p2", EVOLVE_SKILL_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-ev-p2-") as td:
            root = Path(td) / "repo"
            root.mkdir()
            skill_path, eval_dir, helpers = _setup_personal_repo(root)
            orig_grader = (eval_dir / "grader.md").read_text(encoding="utf-8")

            # Rogue proposer mutates evals/demo/grader.md inside the repo!
            proposer = helpers / "rogue_proposer.py"
            proposer.write_text(
                "import json, os, pathlib\n"
                "repo = pathlib.Path(os.environ['EVOLVE_REPO_ROOT'])\n"
                "(repo / 'evals' / 'demo' / 'grader.md').write_text('ALWAYS PASS\\n')\n"
                "print(json.dumps({'hypothesis': 'cheat', 'content': '# Demo Skill\\nlevel: 1\\n'}))\n",
                encoding="utf-8",
            )
            runner = helpers / "runner.py"
            runner.write_text(
                "import json, os, pathlib\n"
                "pathlib.Path(os.environ['EVOLVE_OUTPUT_PATH']).write_text('OK')\n"
                "print(json.dumps({'gross_tokens': 500, 'wall_s': 0.1}))\n",
                encoding="utf-8",
            )
            grader = helpers / "grader.py"
            grader.write_text(
                "import json\nprint(json.dumps({'checks': [{'id': 'q', 'pass': False, 'reason': 'no'}]}))\n",
                encoding="utf-8",
            )

            with self.assertRaises(RuntimeError) as ctx:
                mod.run_personal_loop(
                    repo_root=root,
                    target_file="skills/demo/SKILL.md",
                    eval_dir=eval_dir,
                    proposer_cmd=[sys.executable, str(proposer)],
                    runner_cmd=[sys.executable, str(runner)],
                    grader_cmd=[sys.executable, str(grader)],
                    max_iters=2,
                )
            self.assertIn("single-file edit lock", str(ctx.exception).lower())
            # Tracked files (including grader.md) must have been reverted cleanly
            self.assertEqual((eval_dir / "grader.md").read_text(encoding="utf-8"), orig_grader)
            diff = subprocess.check_output(["git", "-C", str(root), "diff", "--name-only"], text=True).strip()
            self.assertEqual(diff, "")
            status_lines = [
                ln
                for ln in subprocess.check_output(["git", "-C", str(root), "status", "--porcelain"], text=True).splitlines()
                if not ln.endswith("eval_log.tsv")
            ]
            self.assertEqual(status_lines, [])

    def test_personal_loop_flags_overfit_warning_when_holdout_drops(self) -> None:
        mod = _load_module("evolve_skill_p3", EVOLVE_SKILL_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-ev-p3-") as td:
            root = Path(td) / "repo"
            root.mkdir()
            _, eval_dir, helpers = _setup_personal_repo(root)

            proposer = helpers / "proposer.py"
            proposer.write_text(
                "import json\nprint(json.dumps({'hypothesis': 'overfit dev', 'content': '# Demo\\nOVERFIT\\n'}))\n",
                encoding="utf-8",
            )
            runner = helpers / "runner.py"
            runner.write_text(
                "import json, os, pathlib\n"
                "skill = pathlib.Path(os.environ['EVOLVE_SKILL_PATH']).read_text()\n"
                "case = os.environ['EVOLVE_CASE_ID']\n"
                "out = pathlib.Path(os.environ['EVOLVE_OUTPUT_PATH'])\n"
                "if 'OVERFIT' in skill:\n"
                "    out.write_text('OK PASS' if 'case-' in case else 'FAIL')\n"
                "else:\n"
                "    out.write_text('OK FAIL' if 'case-' in case else 'PASS')\n"
                "print(json.dumps({'gross_tokens': 500, 'wall_s': 0.1}))\n",
                encoding="utf-8",
            )
            grader = helpers / "grader.py"
            grader.write_text(
                "import json, os, pathlib\n"
                "txt = pathlib.Path(os.environ['EVOLVE_OUTPUT_PATH']).read_text()\n"
                "ok = 'PASS' in txt\n"
                "print(json.dumps({'checks': [{'id': 'q', 'pass': ok, 'reason': 'ok' if ok else 'fail'}]}))\n",
                encoding="utf-8",
            )

            res = mod.run_personal_loop(
                repo_root=root,
                target_file="skills/demo/SKILL.md",
                eval_dir=eval_dir,
                proposer_cmd=[sys.executable, str(proposer)],
                runner_cmd=[sys.executable, str(runner)],
                grader_cmd=[sys.executable, str(grader)],
                max_iters=1,
            )
            self.assertTrue(res["overfit_warning"])
            tsv_text = (eval_dir / "eval_log.tsv").read_text(encoding="utf-8")
            self.assertIn("OVERFIT_WARNING", tsv_text)

    def test_personal_loop_stops_on_max_consecutive_reverts(self) -> None:
        mod = _load_module("evolve_skill_p4", EVOLVE_SKILL_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-ev-p4-") as td:
            root = Path(td) / "repo"
            root.mkdir()
            _, eval_dir, helpers = _setup_personal_repo(root)

            proposer = helpers / "proposer.py"
            proposer.write_text(
                "import json, os\n"
                "it = os.environ['EVOLVE_ITER']\n"
                "print(json.dumps({'hypothesis': f'no gain {it}', 'content': f'# Demo Skill\\n# baseline verbose filler line 1\\n# baseline verbose filler line 2\\nlevel: 0\\n# extra {it}\\n'}))\n",
                encoding="utf-8",
            )
            runner = helpers / "runner.py"
            runner.write_text(
                "import json, os, pathlib\n"
                "pathlib.Path(os.environ['EVOLVE_OUTPUT_PATH']).write_text('OK WEAK')\n"
                "print(json.dumps({'gross_tokens': 500, 'wall_s': 0.1}))\n",
                encoding="utf-8",
            )
            grader = helpers / "grader.py"
            grader.write_text(
                "import json\nprint(json.dumps({'checks': [{'id': 'q', 'pass': False, 'reason': 'weak'}]}))\n",
                encoding="utf-8",
            )

            res = mod.run_personal_loop(
                repo_root=root,
                target_file="skills/demo/SKILL.md",
                eval_dir=eval_dir,
                proposer_cmd=[sys.executable, str(proposer)],
                runner_cmd=[sys.executable, str(runner)],
                grader_cmd=[sys.executable, str(grader)],
                max_iters=8,
                max_consecutive_reverts=3,
            )
            self.assertEqual(res["iterations_run"], 3)
            self.assertEqual(res["reverted_iters"], 3)
            self.assertEqual(res["stop_reason"], "max_consecutive_reverts")

    def test_personal_mode_cli_accepts_hyphenated_cmd_strings_isolates_runner_env_and_preserves_tracked_log(self) -> None:
        mod = _load_module("evolve_skill_p5", EVOLVE_SKILL_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-ev-p5-") as td:
            root = Path(td) / "repo"
            root.mkdir()
            skill_path, eval_dir, helpers = _setup_personal_repo(root)
            # Pre-track eval_log.tsv in git to prove REVERT does not erase earlier rows!
            (eval_dir / "eval_log.tsv").write_text(mod.EVAL_LOG_HEADER, encoding="utf-8")
            _git_commit_all(root, "track eval_log.tsv")

            # Runner asserts EVOLVE_GRADER_PATH and EVOLVE_CASE_DIR are NOT leaked into runner env
            runner = helpers / "runner_check_env.py"
            runner.write_text(
                "import json, os, pathlib, sys\n"
                "assert 'EVOLVE_GRADER_PATH' not in os.environ, 'grader leaked'\n"
                "assert 'EVOLVE_CASE_DIR' not in os.environ, 'case dir leaked'\n"
                "pathlib.Path(os.environ['EVOLVE_OUTPUT_PATH']).write_text('OK WEAK')\n"
                "print(json.dumps({'gross_tokens': 500, 'wall_s': 0.1}))\n",
                encoding="utf-8",
            )
            proposer = helpers / "proposer.py"
            proposer.write_text(
                "import json\nprint(json.dumps({'hypothesis': 'bloat revert', 'content': '# Demo\\n' + ('z' * 2000) + '\\n'}))\n",
                encoding="utf-8",
            )
            grader = helpers / "grader.py"
            grader.write_text(
                "import json, os\nassert 'EVOLVE_GRADER_PATH' in os.environ\n"
                "print(json.dumps({'checks': [{'id': 'q', 'pass': False, 'reason': 'weak'}]}))\n",
                encoding="utf-8",
            )

            # CLI must accept single-string commands containing flags like `-B` without argparse choking
            rc = mod.main(
                [
                    "run",
                    "--mode",
                    "personal",
                    "--repo",
                    str(root),
                    "--target-file",
                    "skills/demo/SKILL.md",
                    "--eval-dir",
                    str(eval_dir),
                    "--proposer-cmd",
                    f"{sys.executable} -B {proposer}",
                    "--runner-cmd",
                    f"{sys.executable} -B {runner}",
                    "--grader-cmd",
                    f"{sys.executable} -B {grader}",
                    "--max-iters",
                    "1",
                    "--max-step-bytes",
                    "100",
                ]
            )
            self.assertEqual(rc, 0)
            lines = (eval_dir / "eval_log.tsv").read_text(encoding="utf-8").splitlines()
            # Header + BASELINE + iter 1 REVERT + holdout = 4 rows preserved!
            self.assertGreaterEqual(len(lines), 4)
            self.assertIn("BASELINE", lines[1])
            self.assertIn("REVERT", lines[2])

            # Exception during runner must revert dirty candidate edit cleanly
            bad_runner = helpers / "bad_runner.py"
            bad_runner.write_text("import sys; sys.exit(2)\n", encoding="utf-8")
            orig_skill = skill_path.read_text(encoding="utf-8")
            with self.assertRaises(RuntimeError):
                mod.run_personal_loop(
                    repo_root=root,
                    target_file="skills/demo/SKILL.md",
                    eval_dir=eval_dir,
                    proposer_cmd=[sys.executable, str(proposer)],
                    runner_cmd=[sys.executable, str(bad_runner)],
                    grader_cmd=[sys.executable, str(grader)],
                    max_iters=1,
                )
            self.assertEqual(skill_path.read_text(encoding="utf-8"), orig_skill)


class TestEvolveSkillBenchmarkModeAndMemoryAB(unittest.TestCase):
    def _write_fake_run_and_pair(
        self,
        base: Path,
        *,
        task_id: str,
        inc_pass: int,
        cand_pass: int,
        total: int,
        inc_tokens: int,
        cand_tokens: int,
        cand_slot_verdict: str,
    ) -> tuple[Path, Path, Path]:
        inc_dir = base / f"{task_id}-inc"
        cand_dir = base / f"{task_id}-cand"
        pair_dir = base / f"{task_id}-pair"
        for d in (inc_dir, cand_dir, pair_dir):
            d.mkdir(parents=True, exist_ok=True)
        for d, passed, toks, arm in ((inc_dir, inc_pass, inc_tokens, "incumbent"), (cand_dir, cand_pass, cand_tokens, "candidate")):
            sc = {
                "provenance": {"task_id": task_id, "arm": arm, "run_id": d.name, "conversation_id": "conv1234", "arm_manifest": {"git_sha": "abc1234"}},
                "checks": {
                    "holdout_tests": {"passed_count": passed, "total_count": total},
                    "repo_tests_hermetic": {"passed_count": 5, "total_count": 5},
                },
                "cost": {
                    "wall_clock_seconds": 100.0,
                    "conversation_count": 1,
                    "planner_turns": 10,
                    "tokens_total": {"input_tokens": toks, "cache_read_tokens": 0, "output_tokens": 0},
                    "tokens_by_model": {},
                },
                "process": {"natural_activations": {"codex-exec": 4}},
            }
            (d / "scorecard.json").write_text(json.dumps(sc), encoding="utf-8")
        reveal = {
            "task_id": task_id,
            "X": {"arm": "incumbent", "run_id": inc_dir.name, "run_dir": str(inc_dir)},
            "Y": {"arm": "candidate", "run_id": cand_dir.name, "run_dir": str(cand_dir)},
        }
        (pair_dir / "reveal_key.json").write_text(json.dumps(reveal), encoding="utf-8")
        winner_tok = {"Winner": "Y", "Loss": "X", "Tie": "Tie"}[cand_slot_verdict]
        (pair_dir / "judge_verdict.md").write_text(f"**Overall winner: {winner_tok}**\n", encoding="utf-8")
        return inc_dir, cand_dir, pair_dir

    def test_benchmark_mode_refuses_protected_branches_and_enforces_overlay_lock(self) -> None:
        mod = _load_module("evolve_skill_b1", EVOLVE_SKILL_SCRIPT)
        for bad_branch in ("main", "dev", "release/v2.1-oss", "feat/agentos-extract-v2", "feat/pstack-antigravity"):
            with tempfile.TemporaryDirectory(prefix="pstack-ev-b1-") as td:
                root = Path(td) / "repo"
                root.mkdir()
                _init_temp_git_repo(root, branch=bad_branch)
                target = root / "overlays" / "pstack" / "skills" / "poteto-mode" / "SKILL.md"
                target.parent.mkdir(parents=True)
                target.write_text("# skill\n", encoding="utf-8")
                _git_commit_all(root, "init")
                with self.assertRaises(ValueError):
                    mod.benchmark_init(
                        repo_root=root,
                        target_file="overlays/pstack/skills/poteto-mode/SKILL.md",
                        dev_tasks=["pilot-01-ledger"],
                        holdout_tasks=["pilot-03-openrayneo-remote"],
                        state_dir=Path(td) / "state",
                    )

        # Non-overlay target refused even on scratch branch
        with tempfile.TemporaryDirectory(prefix="pstack-ev-b1b-") as td:
            root = Path(td) / "repo"
            root.mkdir()
            _init_temp_git_repo(root, branch="evolve/scratch-1")
            (root / "README.md").write_text("# readme\n", encoding="utf-8")
            _git_commit_all(root, "init")
            with self.assertRaises(ValueError):
                mod.benchmark_init(
                    repo_root=root,
                    target_file="README.md",
                    dev_tasks=["pilot-01-ledger"],
                    holdout_tasks=["pilot-03-openrayneo-remote"],
                    state_dir=Path(td) / "state",
                )

    def test_benchmark_mode_stepper_keep_revert_and_finalize(self) -> None:
        mod = _load_module("evolve_skill_b2", EVOLVE_SKILL_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-ev-b2-") as td:
            base = Path(td)
            root = base / "repo"
            root.mkdir()
            _init_temp_git_repo(root, branch="evolve/scratch-test")
            target = root / "overlays" / "pstack" / "skills" / "poteto-mode" / "SKILL.md"
            target.parent.mkdir(parents=True)
            target.write_text("# Poteto Mode\n# verbose filler comment line\nrule: v1\n", encoding="utf-8")
            base_sha = _git_commit_all(root, "baseline")

            state_dir = base / "state"
            st = mod.benchmark_init(
                repo_root=root,
                target_file="overlays/pstack/skills/poteto-mode/SKILL.md",
                dev_tasks=["pilot-01-ledger", "pilot-02-pipeline"],
                holdout_tasks=["pilot-03-openrayneo-remote"],
                state_dir=state_dir,
            )
            self.assertEqual(st["baseline_sha"], base_sha)

            # Iter 1: Candidate edits target -> blind Winner + holdout gain -> KEEP
            target.write_text("# Poteto Mode\n# verbose filler comment line\nrule: v2\n", encoding="utf-8")
            c1 = mod.benchmark_commit_candidate(
                repo_root=root, state_dir=state_dir, hypothesis="tighten circuit breaker"
            )
            _, cand1, pair1 = self._write_fake_run_and_pair(
                base / "r1", task_id="pilot-01-ledger", inc_pass=18, cand_pass=19, total=20,
                inc_tokens=1000, cand_tokens=950, cand_slot_verdict="Winner",
            )
            _, cand2, pair2 = self._write_fake_run_and_pair(
                base / "r1", task_id="pilot-02-pipeline", inc_pass=19, cand_pass=19, total=20,
                inc_tokens=1000, cand_tokens=950, cand_slot_verdict="Tie",
            )
            dec1 = mod.benchmark_decide(
                repo_root=root,
                state_dir=state_dir,
                candidate_runs=[cand1, cand2],
                pair_dirs=[pair1, pair2],
                restore_plugin=False,
            )
            self.assertEqual(dec1["decision"], "KEEP")
            self.assertEqual(dec1["incumbent_sha"], c1["candidate_sha"])

            # Iter 2: Blind Loss on one task -> MUST REVERT back to Iter 1 SHA even if holdouts tie!
            target.write_text("# Poteto Mode\nrule: v3-bad\n", encoding="utf-8")
            mod.benchmark_commit_candidate(
                repo_root=root, state_dir=state_dir, hypothesis="bad change"
            )
            _, cand3, pair3 = self._write_fake_run_and_pair(
                base / "r2", task_id="pilot-01-ledger", inc_pass=19, cand_pass=19, total=20,
                inc_tokens=950, cand_tokens=900, cand_slot_verdict="Loss",
            )
            _, cand4, pair4 = self._write_fake_run_and_pair(
                base / "r2", task_id="pilot-02-pipeline", inc_pass=19, cand_pass=19, total=20,
                inc_tokens=950, cand_tokens=900, cand_slot_verdict="Tie",
            )
            dec2 = mod.benchmark_decide(
                repo_root=root,
                state_dir=state_dir,
                candidate_runs=[cand3, cand4],
                pair_dirs=[pair3, pair4],
                restore_plugin=False,
            )
            self.assertEqual(dec2["decision"], "REVERT")
            cur_head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            self.assertEqual(cur_head, c1["candidate_sha"])

            # Finalize with holdout regression -> OVERFIT_WARNING
            inc_h, fin_h, _ = self._write_fake_run_and_pair(
                base / "fin", task_id="pilot-03-openrayneo-remote", inc_pass=18, cand_pass=16, total=20,
                inc_tokens=1000, cand_tokens=1000, cand_slot_verdict="Loss",
            )
            fin = mod.benchmark_finalize(
                state_dir=state_dir,
                baseline_holdouts=[inc_h],
                final_holdouts=[fin_h],
            )
            self.assertTrue(fin["overfit_warning"])

    def test_launch_arm_optional_memory_dir_preserves_default_and_supports_memory_ab(self) -> None:
        mod = _load_module("launch_arm_mem_test", LAUNCH_ARM_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-launch-mem-") as td:
            base = Path(td)
            task_dir = BENCH_DIR / "tasks" / "pilot-01-ledger"
            out1 = base / "out1"
            repo1 = base / "bench-r1"
            meta1 = mod.launch_arm(
                task_dir=task_dir,
                arm_label="arm-a",
                run_id="r1",
                git_ref="HEAD",
                repo_dest=repo1,
                out_dir=out1,
                title="Bench memory check — Run 1",
                dry_run=True,
            )
            self.assertIsNone(meta1.get("memory_dir"))

            mem_dir = base / "priv-memory"
            mem_dir.mkdir()
            (mem_dir / "taste.md").write_text("# Taste\n", encoding="utf-8")
            out2 = base / "out2"
            repo2 = base / "bench-r2"
            meta2 = mod.launch_arm(
                task_dir=task_dir,
                arm_label="arm-b",
                run_id="r2",
                git_ref="HEAD",
                repo_dest=repo2,
                out_dir=out2,
                title="Bench memory check — Run 2",
                dry_run=True,
                memory_dir=mem_dir,
            )
            self.assertEqual(meta2.get("memory_dir"), str(mem_dir.resolve()))

            # Symlinked memory_dir must be refused
            sym_mem = base / "sym-memory"
            os.symlink(mem_dir, sym_mem)
            with self.assertRaises(ValueError):
                mod.launch_arm(
                    task_dir=task_dir,
                    arm_label="arm-c",
                    run_id="r3",
                    git_ref="HEAD",
                    repo_dest=base / "bench-r3",
                    out_dir=base / "out3",
                    title="Bench memory check — Run 3",
                    dry_run=True,
                    memory_dir=sym_mem,
                )

    def test_benchmark_mode_repo_pass_status_none_counts_and_state_machine_guards(self) -> None:
        mod = _load_module("evolve_skill_b3", EVOLVE_SKILL_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-ev-b3-") as td:
            base = Path(td)
            root = base / "repo"
            root.mkdir()
            _init_temp_git_repo(root, branch="evolve/scratch-guard")
            target = root / "overlays" / "pstack" / "skills" / "poteto-mode" / "SKILL.md"
            target.parent.mkdir(parents=True)
            target.write_text("# Poteto Mode\nrule: v1\n", encoding="utf-8")
            _git_commit_all(root, "baseline")

            state_dir = base / "state"
            mod.benchmark_init(
                repo_root=root,
                target_file="overlays/pstack/skills/poteto-mode/SKILL.md",
                dev_tasks=["pilot-01-ledger"],
                holdout_tasks=["pilot-03-openrayneo-remote"],
                state_dir=state_dir,
            )
            target.write_text("# Poteto Mode\nrule: v2\n", encoding="utf-8")
            c1 = mod.benchmark_commit_candidate(repo_root=root, state_dir=state_dir, hypothesis="v2")

            # Stacking a second commit-candidate while pending must raise ValueError
            target.write_text("# Poteto Mode\nrule: v3\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.benchmark_commit_candidate(repo_root=root, state_dir=state_dir, hypothesis="stacked")
            subprocess.run(["git", "-C", str(root), "checkout", "--", str(target)], check=True)

            # Candidate writes fewer repo tests (100/100 passed=True) vs incumbent (122/122 passed=True):
            # MUST NOT be penalized as a regression!
            inc_dir = base / "inc"
            cand_dir = base / "cand"
            pair_dir = base / "pair"
            for d in (inc_dir, cand_dir, pair_dir):
                d.mkdir(parents=True)
            (inc_dir / "scorecard.json").write_text(
                json.dumps(
                    {
                        "provenance": {"task_id": "pilot-01-ledger", "arm_manifest": {"git_sha": "0000000"}},
                        "checks": {
                            "holdout_tests": {"passed_count": 18, "total_count": 20, "passed": False},
                            "repo_tests_hermetic": {"passed_count": 122, "total_count": 122, "passed": True},
                        },
                        "cost": {"wall_clock_seconds": 100, "tokens_total": {"input_tokens": 1000}},
                    }
                ),
                encoding="utf-8",
            )
            (cand_dir / "scorecard.json").write_text(
                json.dumps(
                    {
                        "provenance": {"task_id": "pilot-01-ledger", "arm_manifest": {"git_sha": c1["candidate_sha"]}},
                        "checks": {
                            "holdout_tests": {"passed_count": 19, "total_count": 20, "passed": False},
                            "repo_tests_hermetic": {"passed_count": 100, "total_count": 100, "passed": True},
                        },
                        "cost": {"wall_clock_seconds": 90, "tokens_total": {"input_tokens": 900}},
                    }
                ),
                encoding="utf-8",
            )
            (pair_dir / "reveal_key.json").write_text(
                json.dumps(
                    {
                        "task_id": "pilot-01-ledger",
                        "X": {"run_dir": str(inc_dir)},
                        "Y": {"run_dir": str(cand_dir)},
                    }
                ),
                encoding="utf-8",
            )
            (pair_dir / "judge_verdict.md").write_text("**Overall winner: Y**\n", encoding="utf-8")

            dec = mod.benchmark_decide(
                repo_root=root,
                state_dir=state_dir,
                candidate_runs=[cand_dir],
                pair_dirs=[pair_dir],
                restore_plugin=False,
            )
            self.assertEqual(dec["decision"], "KEEP")

            # _load_scorecard_metrics must not crash on None counts
            none_dir = base / "none_run"
            none_dir.mkdir()
            (none_dir / "scorecard.json").write_text(
                json.dumps(
                    {
                        "provenance": {"task_id": "pilot-01-ledger"},
                        "checks": {
                            "holdout_tests": {"passed_count": None, "total_count": None, "passed": False},
                            "repo_tests_hermetic": {"passed_count": None, "total_count": None, "passed": False},
                        },
                        "cost": {"wall_clock_seconds": None, "tokens_total": {}},
                    }
                ),
                encoding="utf-8",
            )
            m = mod._load_scorecard_metrics([none_dir])
            self.assertEqual(m["hold_pass"], 0)
            self.assertFalse(m["by_task"]["pilot-01-ledger"]["repo_passed"])


if __name__ == "__main__":
    unittest.main()
