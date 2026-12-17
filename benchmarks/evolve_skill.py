#!/usr/bin/env python3
"""Karpathy-style eval-gated autonomous skill hill-climber (stdlib only).

Supports two execution modes:
- Mode A (`run --mode personal`): Fast single-command loop over `<eval-dir>/{cases,holdout_cases,grader.md}`
  with pluggable `--proposer-cmd`, `--runner-cmd`, and `--grader-cmd`, optional case `files/` copied into
  a fresh temp workdir, deterministic `check.py` ABI, mechanical single-file edit lock, byte/cost budgets,
  `KEEP (PRUNE)` bonus, `eval_log.tsv`, and end-of-loop locked holdout generalization check.
- Mode B (`init`, `commit-candidate`, `decide`, `finalize`): Stateful stepper on a scratch branch for
  long-running `benchmarks/` suites (`overlays/pstack/**`), orchestrated by `/evolve-skill` + `/goal` +
  `schedule`, leaving `benchmarks/switch_arm.py` untouched and enforcing strict zero-loss blind judging.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from summarize_suite import _parse_verdict_winner

EVAL_LOG_COLUMNS = (
    "iter",
    "ts",
    "sha",
    "target",
    "hypothesis",
    "bytes_delta",
    "dev_pass_rate",
    "blind_verdict",
    "wall_s",
    "gross_tokens",
    "decision",
    "reason",
)
EVAL_LOG_HEADER = "\t".join(EVAL_LOG_COLUMNS) + "\n"

PROTECTED_EXACT_BRANCHES = frozenset(
    {
        "main",
        "master",
        "dev",
        "feat/pstack-antigravity",
        "feat/agentos-extract",
        "feat/agentos-extract-v2",
        "bench/ablation-audit-cap",
    }
)
PROTECTED_BRANCH_PREFIXES = ("release/", "bench/")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(repo_root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _git_head(repo_root: Path) -> str:
    return _git(repo_root, "rev-parse", "HEAD").stdout.strip()


def _git_branch(repo_root: Path) -> str:
    return _git(repo_root, "branch", "--show-current").stdout.strip()


def _normalize_rel(path_str: str) -> str:
    norm = Path(path_str).as_posix().lstrip("./")
    if not norm or ".." in Path(norm).parts or norm.startswith("/"):
        raise ValueError(f"invalid relative target path: {path_str!r}")
    return norm


def _is_protected_branch(branch: str) -> bool:
    if not branch or branch in PROTECTED_EXACT_BRANCHES:
        return True
    return any(branch.startswith(p) for p in PROTECTED_BRANCH_PREFIXES)


def _changed_paths(repo_root: Path) -> set[str]:
    changed: set[str] = set()
    porcelain = _git(repo_root, "status", "--porcelain", "-uall").stdout
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        raw_path = raw_path.strip('"')
        if raw_path:
            changed.add(Path(raw_path).as_posix())
    diff_out = _git(repo_root, "diff", "--name-only").stdout
    for line in diff_out.splitlines():
        s = line.strip()
        if s:
            changed.add(Path(s).as_posix())
    return changed


def check_single_file_lock(
    repo_root: Path,
    target_rel: str,
    *,
    allowed_extra: set[str] | None = None,
) -> None:
    """Fail closed if any file outside target_rel (and optional eval_log.tsv) was touched."""
    target = _normalize_rel(target_rel)
    allowed = {target} | (allowed_extra or set())
    changed = _changed_paths(repo_root)
    illegal = sorted(p for p in changed if p not in allowed)
    if illegal:
        raise RuntimeError(
            f"Single-file edit lock violated: unexpected modified/created path(s) {illegal} "
            f"(only {target!r} is allowlisted)."
        )


def _parse_cmd(cmd: Sequence[str] | str) -> list[str]:
    if isinstance(cmd, str):
        parts = shlex.split(cmd)
        if not parts:
            raise ValueError("command string must not be empty")
        return parts
    parts = list(cmd)
    if len(parts) == 1 and " " in parts[0]:
        return shlex.split(parts[0])
    return parts


def _hash_eval_dir(eval_dir: Path) -> str:
    """Hash grader.md, cases/, and holdout_cases/ (excluding eval_log.tsv) to catch reward hacking."""
    digest = hashlib.sha256()
    for rel_root in ("grader.md", "cases", "holdout_cases"):
        target = eval_dir / rel_root
        if target.is_symlink():
            raise RuntimeError(f"Single-file edit lock violated: symlink found at {target}")
        if target.is_file():
            data = target.read_bytes()
            digest.update(f"F\0{rel_root}\0{len(data)}\0".encode("utf-8"))
            digest.update(data)
        elif target.is_dir():
            for dp, dnames, fnames in os.walk(target, followlinks=False):
                dnames.sort()
                fnames.sort()
                base = Path(dp)
                for fn in fnames:
                    fp = base / fn
                    if fp.is_symlink():
                        raise RuntimeError(f"Single-file edit lock violated: symlink at {fp}")
                    rel = fp.relative_to(eval_dir).as_posix()
                    data = fp.read_bytes()
                    digest.update(f"F\0{rel}\0{len(data)}\0".encode("utf-8"))
                    digest.update(data)
    return digest.hexdigest()


def _revert_repo_safely(
    repo_root: Path,
    incumbent_sha: str,
    *,
    preserve_untracked: set[str] | None = None,
    preserve_log_path: Path | None = None,
) -> None:
    """Hard-reset tracked files to incumbent_sha while preserving active eval_log.tsv rows."""
    preserve = preserve_untracked or set()
    saved_log: bytes | None = None
    if preserve_log_path is not None and preserve_log_path.is_file() and not preserve_log_path.is_symlink():
        saved_log = preserve_log_path.read_bytes()
    _git(repo_root, "reset", "--hard", incumbent_sha)
    porcelain = _git(repo_root, "status", "--porcelain", "-uall").stdout
    for line in porcelain.splitlines():
        if not line.startswith("?? "):
            continue
        rel = Path(line[3:].strip().strip('"')).as_posix()
        if rel in preserve:
            continue
        full = repo_root / rel
        if full.is_symlink() or full.is_file():
            full.unlink(missing_ok=True)
        elif full.is_dir():
            shutil.rmtree(full, ignore_errors=True)
    if saved_log is not None and preserve_log_path is not None:
        preserve_log_path.parent.mkdir(parents=True, exist_ok=True)
        preserve_log_path.write_bytes(saved_log)


def _append_eval_log(log_path: Path, row: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.exists() or log_path.stat().st_size == 0:
        log_path.write_text(EVAL_LOG_HEADER, encoding="utf-8")
    vals = []
    for col in EVAL_LOG_COLUMNS:
        raw = str(row.get(col, "-")).replace("\t", " ").replace("\n", " ").strip()
        vals.append(raw if raw else "-")
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write("\t".join(vals) + "\n")


def evaluate_gate(
    *,
    incumbent_rate: float,
    candidate_rate: float,
    regressions: int,
    bytes_delta: int,
    total_bytes_delta: int,
    max_step_bytes: int,
    max_total_bytes: int,
    cost_ratio: float,
    max_cost_ratio: float,
    blind_outcomes: list[str] | None = None,
) -> tuple[str, str]:
    """Return ('KEEP' | 'KEEP (PRUNE)' | 'REVERT', reason) using strict anti-bloat and anti-regression gates."""
    if regressions > 0:
        return "REVERT", f"deterministic/check regressions={regressions}"
    if bytes_delta > max_step_bytes:
        return "REVERT", f"step byte bloat {bytes_delta:+d} B > +{max_step_bytes} B"
    if total_bytes_delta > max_total_bytes:
        return "REVERT", f"cumulative byte bloat {total_bytes_delta:+d} B > +{max_total_bytes} B"
    if cost_ratio > max_cost_ratio:
        return "REVERT", f"cost ratio {cost_ratio:.2f}x > {max_cost_ratio:.2f}x"

    if blind_outcomes is not None:
        if any(o == "Loss" for o in blind_outcomes):
            return "REVERT", f"blind 3rd-vendor loss ({blind_outcomes})"
        has_win = any(o == "Winner" for o in blind_outcomes)
        all_tie = bool(blind_outcomes) and all(o == "Tie" for o in blind_outcomes)
        if candidate_rate < incumbent_rate:
            return "REVERT", f"holdout pass rate dropped {incumbent_rate:.3f} -> {candidate_rate:.3f}"
        if has_win:
            return ("KEEP (PRUNE)" if bytes_delta < 0 else "KEEP"), f"blind win ({blind_outcomes})"
        if all_tie and bytes_delta < 0:
            return "KEEP (PRUNE)", f"blind tie with byte pruning ({bytes_delta:+d} B)"
        if all_tie and cost_ratio <= 0.85:
            return "KEEP", f"blind tie with >=15% cost reduction ({cost_ratio:.2f}x)"
        return "REVERT", f"no blind win and no prune/cost win ({blind_outcomes})"

    # Mode A (personal evals)
    if candidate_rate > incumbent_rate + 1e-9:
        return (
            ("KEEP (PRUNE)" if bytes_delta < 0 else "KEEP"),
            f"dev pass rate {incumbent_rate:.3f} -> {candidate_rate:.3f}",
        )
    if abs(candidate_rate - incumbent_rate) <= 1e-9:
        if bytes_delta < 0:
            return "KEEP (PRUNE)", f"equal pass rate {candidate_rate:.3f} with {bytes_delta:+d} B pruned"
        if cost_ratio <= 0.85:
            return "KEEP", f"equal pass rate {candidate_rate:.3f} with cost {cost_ratio:.2f}x"
    return "REVERT", f"no improvement ({incumbent_rate:.3f} -> {candidate_rate:.3f}, delta={bytes_delta:+d} B)"


def _discover_cases(cases_dir: Path) -> list[Path]:
    if not cases_dir.is_dir() or cases_dir.is_symlink():
        return []
    return sorted(
        d for d in cases_dir.iterdir() if d.is_dir() and not d.is_symlink() and (d / "input.md").is_file()
    )


def _evaluate_personal_suite(
    *,
    skill_path: Path,
    cases: Sequence[Path],
    grader_path: Path,
    runner_cmd: Sequence[str],
    grader_cmd: Sequence[str],
    runs_per_case: int,
) -> dict[str, Any]:
    total_checks = 0
    passed_checks = 0
    check_py_passes: dict[str, bool] = {}
    failures: list[dict[str, str]] = []
    total_wall = 0.0
    total_tokens = 0

    for case_dir in cases:
        case_id = case_dir.name
        case_check_ok = True
        for run_idx in range(1, runs_per_case + 1):
            with tempfile.TemporaryDirectory(prefix=f"evolve-case-{case_id}-") as td:
                td_path = Path(td)
                workdir = td_path / "work"
                workdir.mkdir()
                files_dir = case_dir / "files"
                if files_dir.is_dir() and not files_dir.is_symlink():
                    shutil.copytree(files_dir, workdir, dirs_exist_ok=True, symlinks=False)
                out_path = td_path / "output.md"

                # Runner env MUST NOT expose EVOLVE_GRADER_PATH or EVOLVE_CASE_DIR (prevents reading expected.md/check.py)
                runner_env = dict(os.environ)
                runner_env.pop("EVOLVE_GRADER_PATH", None)
                runner_env.pop("EVOLVE_CASE_DIR", None)
                runner_env.update(
                    {
                        "EVOLVE_SKILL_PATH": str(skill_path),
                        "EVOLVE_CASE_ID": case_id,
                        "EVOLVE_INPUT_PATH": str(case_dir / "input.md"),
                        "EVOLVE_WORKDIR": str(workdir),
                        "EVOLVE_OUTPUT_PATH": str(out_path),
                        "EVOLVE_RUN_INDEX": str(run_idx),
                    }
                )
                grader_env = dict(runner_env)
                grader_env.update(
                    {
                        "EVOLVE_CASE_DIR": str(case_dir),
                        "EVOLVE_GRADER_PATH": str(grader_path),
                    }
                )

                t0 = time.monotonic()
                rproc = subprocess.run(
                    _parse_cmd(runner_cmd), cwd=str(workdir), env=runner_env, capture_output=True, text=True
                )
                elapsed = time.monotonic() - t0
                if rproc.returncode != 0:
                    raise RuntimeError(f"runner failed on {case_id} (rc={rproc.returncode}): {rproc.stderr.strip()}")
                if not out_path.is_file():
                    out_path.write_text(rproc.stdout, encoding="utf-8")
                try:
                    rmeta = json.loads(rproc.stdout) if rproc.stdout.strip().startswith("{") else {}
                except json.JSONDecodeError:
                    rmeta = {}
                total_wall += float(rmeta.get("wall_s", elapsed))
                total_tokens += int(rmeta.get("gross_tokens", 0))

                # Deterministic check.py ABI: counts both as +1 check and 0-regression gate
                check_py = case_dir / "check.py"
                if check_py.is_file() and not check_py.is_symlink():
                    cproc = subprocess.run(
                        [
                            sys.executable,
                            str(check_py),
                            "--output",
                            str(out_path),
                            "--workdir",
                            str(workdir),
                            "--case-dir",
                            str(case_dir),
                        ],
                        cwd=str(workdir),
                        capture_output=True,
                        text=True,
                    )
                    total_checks += 1
                    if cproc.returncode == 0:
                        passed_checks += 1
                    else:
                        case_check_ok = False
                        failures.append(
                            {"case": case_id, "check": "check.py", "reason": (cproc.stderr or cproc.stdout or f"exit {cproc.returncode}").strip()[:200]}
                        )

                # Binary grader command
                gproc = subprocess.run(
                    _parse_cmd(grader_cmd), cwd=str(workdir), env=grader_env, capture_output=True, text=True
                )
                if gproc.returncode != 0:
                    raise RuntimeError(f"grader failed on {case_id} (rc={gproc.returncode}): {gproc.stderr.strip()}")
                gdata = json.loads(gproc.stdout)
                checks = gdata.get("checks")
                if not isinstance(checks, list) or not checks:
                    raise RuntimeError(f"grader returned no checks on {case_id}: {gproc.stdout[:200]}")
                for chk in checks:
                    total_checks += 1
                    if bool(chk.get("pass")):
                        passed_checks += 1
                    else:
                        failures.append(
                            {
                                "case": case_id,
                                "check": str(chk.get("id", "check")),
                                "reason": str(chk.get("reason", "failed"))[:200],
                            }
                        )
        if (case_dir / "check.py").is_file():
            check_py_passes[case_id] = case_check_ok

    rate = (passed_checks / total_checks) if total_checks > 0 else 0.0
    return {
        "passed_checks": passed_checks,
        "total_checks": total_checks,
        "pass_rate": round(rate, 4),
        "check_py_passes": check_py_passes,
        "failures": failures,
        "wall_s": round(total_wall, 3),
        "gross_tokens": total_tokens,
    }


def _count_check_regressions(inc_checks: dict[str, bool], cand_checks: dict[str, bool]) -> int:
    return sum(1 for cid, was_ok in inc_checks.items() if was_ok and not cand_checks.get(cid, False))


def run_personal_loop(
    *,
    repo_root: Path,
    target_file: str,
    eval_dir: Path,
    proposer_cmd: Sequence[str],
    runner_cmd: Sequence[str],
    grader_cmd: Sequence[str],
    max_iters: int = 10,
    runs_per_case: int = 1,
    target_pass_rate: float = 0.95,
    max_step_bytes: int = 1024,
    max_total_bytes: int = 4096,
    max_cost_ratio: float = 1.25,
    max_consecutive_reverts: int = 3,
) -> dict[str, Any]:
    """Execute Mode A Karpathy keep-or-revert loop over a personal skill and eval suite."""
    repo_root = repo_root.resolve()
    eval_dir = eval_dir.resolve()
    target_rel = _normalize_rel(target_file)
    skill_path = repo_root / target_rel
    if not skill_path.is_file() or skill_path.is_symlink():
        raise FileNotFoundError(f"target skill file not found or symlink: {skill_path}")

    dev_cases = _discover_cases(eval_dir / "cases")
    if not dev_cases:
        raise ValueError(f"no dev cases found under {eval_dir / 'cases'}")
    holdout_cases = _discover_cases(eval_dir / "holdout_cases")
    grader_path = eval_dir / "grader.md"
    if not grader_path.is_file():
        raise FileNotFoundError(f"missing grader.md: {grader_path}")

    log_path = eval_dir / "eval_log.tsv"
    allowed_extra: set[str] = set()
    try:
        log_rel = log_path.relative_to(repo_root).as_posix()
        allowed_extra.add(log_rel)
    except ValueError:
        pass

    check_single_file_lock(repo_root, target_rel, allowed_extra=allowed_extra)
    eval_dir_hash = _hash_eval_dir(eval_dir)
    baseline_sha = _git_head(repo_root)
    baseline_bytes = skill_path.stat().st_size
    incumbent_sha = baseline_sha
    incumbent_bytes = baseline_bytes

    baseline_dev = _evaluate_personal_suite(
        skill_path=skill_path,
        cases=dev_cases,
        grader_path=grader_path,
        runner_cmd=runner_cmd,
        grader_cmd=grader_cmd,
        runs_per_case=runs_per_case,
    )
    incumbent_dev = baseline_dev
    baseline_tokens = max(1, baseline_dev["gross_tokens"])

    _append_eval_log(
        log_path,
        {
            "iter": 0,
            "ts": _now_iso(),
            "sha": baseline_sha[:7],
            "target": target_rel,
            "hypothesis": "baseline",
            "bytes_delta": 0,
            "dev_pass_rate": f"{baseline_dev['pass_rate']:.3f}",
            "blind_verdict": "-",
            "wall_s": baseline_dev["wall_s"],
            "gross_tokens": baseline_dev["gross_tokens"],
            "decision": "BASELINE",
            "reason": f"{baseline_dev['passed_checks']}/{baseline_dev['total_checks']} checks",
        },
    )

    baseline_holdout: dict[str, Any] | None = None
    if holdout_cases:
        baseline_holdout = _evaluate_personal_suite(
            skill_path=skill_path,
            cases=holdout_cases,
            grader_path=grader_path,
            runner_cmd=runner_cmd,
            grader_cmd=grader_cmd,
            runs_per_case=runs_per_case,
        )

    kept_iters = 0
    reverted_iters = 0
    consecutive_reverts = 0
    iterations_run = 0
    stop_reason = "max_iters"

    for it in range(1, max_iters + 1):
        if incumbent_dev["pass_rate"] >= target_pass_rate:
            stop_reason = "target_pass_rate"
            break
        iterations_run = it

        with tempfile.TemporaryDirectory(prefix="evolve-prop-") as ptd:
            feedback_path = Path(ptd) / "dev_feedback.json"
            feedback_path.write_text(
                json.dumps(
                    {
                        "iter": it,
                        "dev_pass_rate": incumbent_dev["pass_rate"],
                        "failures": incumbent_dev["failures"],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            env = dict(os.environ)
            env.update(
                {
                    "EVOLVE_ITER": str(it),
                    "EVOLVE_REPO_ROOT": str(repo_root),
                    "EVOLVE_TARGET_FILE": target_rel,
                    "EVOLVE_SKILL_PATH": str(skill_path),
                    "EVOLVE_FEEDBACK_PATH": str(feedback_path),
                }
            )
            pproc = subprocess.run(_parse_cmd(proposer_cmd), cwd=str(ptd), env=env, capture_output=True, text=True)
            if pproc.returncode != 0:
                raise RuntimeError(f"proposer failed on iter {it}: {pproc.stderr.strip()}")
            pdata = json.loads(pproc.stdout)
            hypothesis = str(pdata.get("hypothesis") or f"iter-{it}").strip()
            new_content = pdata.get("content")
            if not isinstance(new_content, str) or not new_content.strip():
                raise RuntimeError(f"proposer returned empty content on iter {it}")

        # Verify edit lock & eval_dir immutability; revert cleanly on ANY failure/exception
        try:
            check_single_file_lock(repo_root, target_rel, allowed_extra=allowed_extra)
            if _hash_eval_dir(eval_dir) != eval_dir_hash:
                raise RuntimeError("Single-file edit lock violated: eval_dir contents changed during proposal.")
            skill_path.write_text(new_content, encoding="utf-8")
            check_single_file_lock(repo_root, target_rel, allowed_extra=allowed_extra)

            cand_bytes = skill_path.stat().st_size
            bytes_delta = cand_bytes - incumbent_bytes
            total_bytes_delta = cand_bytes - baseline_bytes

            cand_dev = _evaluate_personal_suite(
                skill_path=skill_path,
                cases=dev_cases,
                grader_path=grader_path,
                runner_cmd=runner_cmd,
                grader_cmd=grader_cmd,
                runs_per_case=runs_per_case,
            )
            check_single_file_lock(repo_root, target_rel, allowed_extra=allowed_extra)
            if _hash_eval_dir(eval_dir) != eval_dir_hash:
                raise RuntimeError("Single-file edit lock violated: eval_dir contents changed during evaluation.")
        except BaseException:
            _revert_repo_safely(
                repo_root, incumbent_sha, preserve_untracked=allowed_extra, preserve_log_path=log_path
            )
            raise

        regressions = _count_check_regressions(incumbent_dev["check_py_passes"], cand_dev["check_py_passes"])
        cost_ratio = cand_dev["gross_tokens"] / baseline_tokens if cand_dev["gross_tokens"] > 0 else 1.0

        decision, reason = evaluate_gate(
            incumbent_rate=incumbent_dev["pass_rate"],
            candidate_rate=cand_dev["pass_rate"],
            regressions=regressions,
            bytes_delta=bytes_delta,
            total_bytes_delta=total_bytes_delta,
            max_step_bytes=max_step_bytes,
            max_total_bytes=max_total_bytes,
            cost_ratio=cost_ratio,
            max_cost_ratio=max_cost_ratio,
        )

        if decision.startswith("KEEP"):
            _git(repo_root, "add", "--", target_rel)
            _git(repo_root, "commit", "-m", f"evolve({target_rel}): iter {it} {decision} - {hypothesis[:60]}")
            incumbent_sha = _git_head(repo_root)
            incumbent_bytes = cand_bytes
            incumbent_dev = cand_dev
            kept_iters += 1
            consecutive_reverts = 0
        else:
            _revert_repo_safely(
                repo_root, incumbent_sha, preserve_untracked=allowed_extra, preserve_log_path=log_path
            )
            reverted_iters += 1
            consecutive_reverts += 1

        _append_eval_log(
            log_path,
            {
                "iter": it,
                "ts": _now_iso(),
                "sha": incumbent_sha[:7],
                "target": target_rel,
                "hypothesis": hypothesis,
                "bytes_delta": bytes_delta,
                "dev_pass_rate": f"{cand_dev['pass_rate']:.3f}",
                "blind_verdict": "-",
                "wall_s": cand_dev["wall_s"],
                "gross_tokens": cand_dev["gross_tokens"],
                "decision": decision,
                "reason": reason,
            },
        )
        if consecutive_reverts >= max_consecutive_reverts:
            stop_reason = "max_consecutive_reverts"
            break

    overfit_warning = False
    final_holdout: dict[str, Any] | None = None
    if holdout_cases and baseline_holdout is not None:
        final_holdout = _evaluate_personal_suite(
            skill_path=skill_path,
            cases=holdout_cases,
            grader_path=grader_path,
            runner_cmd=runner_cmd,
            grader_cmd=grader_cmd,
            runs_per_case=runs_per_case,
        )
        b_rate = baseline_holdout["pass_rate"]
        f_rate = final_holdout["pass_rate"]
        overfit_warning = f_rate < b_rate - 1e-9
        h_dec = "OVERFIT_WARNING" if overfit_warning else "HOLDOUT_PASS"
        _append_eval_log(
            log_path,
            {
                "iter": "holdout",
                "ts": _now_iso(),
                "sha": incumbent_sha[:7],
                "target": target_rel,
                "hypothesis": "locked holdout generalization check",
                "bytes_delta": incumbent_bytes - baseline_bytes,
                "dev_pass_rate": f"{f_rate:.3f}",
                "blind_verdict": "-",
                "wall_s": final_holdout["wall_s"],
                "gross_tokens": final_holdout["gross_tokens"],
                "decision": h_dec,
                "reason": f"holdout {b_rate:.3f} -> {f_rate:.3f}",
            },
        )

    return {
        "baseline_sha": baseline_sha,
        "final_sha": incumbent_sha,
        "iterations_run": iterations_run,
        "kept_iters": kept_iters,
        "reverted_iters": reverted_iters,
        "stop_reason": stop_reason,
        "baseline_dev_rate": baseline_dev["pass_rate"],
        "final_dev_rate": incumbent_dev["pass_rate"],
        "net_bytes_delta": incumbent_bytes - baseline_bytes,
        "overfit_warning": overfit_warning,
        "baseline_holdout_rate": baseline_holdout["pass_rate"] if baseline_holdout else None,
        "final_holdout_rate": final_holdout["pass_rate"] if final_holdout else None,
        "eval_log": str(log_path),
    }


def _safe_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    try:
        return int(val)
    except (ValueError, TypeError):
        return 0


def _safe_float(val: Any) -> float:
    if isinstance(val, bool) or val is None:
        return 0.0
    try:
        return float(val)
    except (ValueError, TypeError):
        return 0.0


def _load_scorecard_metrics(run_dirs: Sequence[Path]) -> dict[str, Any]:
    hold_pass = 0
    hold_total = 0
    repo_pass = 0
    repo_total = 0
    wall_s = 0.0
    gross_tokens = 0
    by_task: dict[str, dict[str, Any]] = {}
    for rdir in run_dirs:
        sc = json.loads((rdir / "scorecard.json").read_text(encoding="utf-8"))
        prov = sc.get("provenance") if isinstance(sc.get("provenance"), dict) else {}
        tid = str(prov.get("task_id") or rdir.name)
        checks = sc.get("checks") if isinstance(sc.get("checks"), dict) else {}
        ht_obj = checks.get("holdout_tests") if isinstance(checks.get("holdout_tests"), dict) else {}
        rt_obj = checks.get("repo_tests_hermetic") if isinstance(checks.get("repo_tests_hermetic"), dict) else {}
        hp = _safe_int(ht_obj.get("passed_count"))
        ht = _safe_int(ht_obj.get("total_count"))
        rp = _safe_int(rt_obj.get("passed_count"))
        rt = _safe_int(rt_obj.get("total_count"))
        repo_passed = bool(rt_obj.get("passed")) if "passed" in rt_obj else (rt > 0 and rp == rt)
        repo_failed = max(0, rt - rp) if rt_obj.get("total_count") is not None else (0 if repo_passed else 1)

        cost = sc.get("cost") if isinstance(sc.get("cost"), dict) else {}
        toks = cost.get("tokens_total") if isinstance(cost.get("tokens_total"), dict) else {}
        gt = (
            _safe_int(toks.get("input_tokens"))
            + _safe_int(toks.get("cache_read_tokens"))
            + _safe_int(toks.get("output_tokens"))
        )
        ws = _safe_float(cost.get("wall_clock_seconds"))
        am = prov.get("arm_manifest") if isinstance(prov.get("arm_manifest"), dict) else {}
        git_sha = str(am.get("git_sha") or "")

        hold_pass += hp
        hold_total += ht
        repo_pass += rp
        repo_total += rt
        wall_s += ws
        gross_tokens += gt
        by_task[tid] = {
            "hold_pass": hp,
            "hold_total": ht,
            "repo_pass": rp,
            "repo_total": rt,
            "repo_passed": repo_passed,
            "repo_failed": repo_failed,
            "gross_tokens": gt,
            "wall_s": ws,
            "git_sha": git_sha,
        }
    return {
        "hold_pass": hold_pass,
        "hold_total": hold_total,
        "hold_rate": round(hold_pass / hold_total, 4) if hold_total else 0.0,
        "repo_pass": repo_pass,
        "repo_total": repo_total,
        "wall_s": round(wall_s, 1),
        "gross_tokens": gross_tokens,
        "by_task": by_task,
    }


def benchmark_init(
    *,
    repo_root: Path = REPO_ROOT,
    target_file: str,
    dev_tasks: Sequence[str],
    holdout_tasks: Sequence[str],
    state_dir: Path,
    max_step_bytes: int = 1024,
    max_total_bytes: int = 4096,
    max_cost_ratio: float = 1.25,
    max_consecutive_reverts: int = 3,
) -> dict[str, Any]:
    """Initialize Mode B scratch-branch evolution state."""
    repo_root = repo_root.resolve()
    branch = _git_branch(repo_root)
    if _is_protected_branch(branch):
        raise ValueError(f"refusing benchmark evolution on protected branch {branch!r}; use a scratch branch.")
    target_rel = _normalize_rel(target_file)
    if not target_rel.startswith("overlays/pstack/"):
        raise ValueError(f"Mode B target must live under 'overlays/pstack/', got {target_rel!r}")
    target_path = repo_root / target_rel
    if not target_path.is_file() or target_path.is_symlink():
        raise FileNotFoundError(f"target overlay file not found: {target_path}")
    check_single_file_lock(repo_root, target_rel)
    if _changed_paths(repo_root):
        raise ValueError("working tree must be clean before benchmark init")

    baseline_sha = _git_head(repo_root)
    baseline_bytes = target_path.stat().st_size
    state_dir = state_dir.resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    log_path = state_dir / "eval_log.tsv"
    if not log_path.exists():
        log_path.write_text(EVAL_LOG_HEADER, encoding="utf-8")

    state = {
        "schema_version": 1,
        "mode": "benchmark",
        "branch": branch,
        "target_file": target_rel,
        "dev_tasks": list(dev_tasks),
        "holdout_tasks": list(holdout_tasks),
        "baseline_sha": baseline_sha,
        "baseline_bytes": baseline_bytes,
        "incumbent_sha": baseline_sha,
        "incumbent_bytes": baseline_bytes,
        "pending_candidate": None,
        "iter": 0,
        "kept_iters": 0,
        "reverted_iters": 0,
        "consecutive_reverts": 0,
        "max_step_bytes": max_step_bytes,
        "max_total_bytes": max_total_bytes,
        "max_cost_ratio": max_cost_ratio,
        "max_consecutive_reverts": max_consecutive_reverts,
        "eval_log": str(log_path),
    }
    (state_dir / "state.json").write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return state


def benchmark_commit_candidate(
    *,
    repo_root: Path = REPO_ROOT,
    state_dir: Path,
    hypothesis: str,
) -> dict[str, Any]:
    """Enforce single-file lock and byte budget, then commit candidate on scratch branch."""
    repo_root = repo_root.resolve()
    state_dir = state_dir.resolve()
    state_path = state_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("pending_candidate") is not None:
        raise ValueError("a candidate commit is already pending; run `decide` before committing another candidate.")
    if _git_branch(repo_root) != state["branch"]:
        raise ValueError(f"branch mismatch: expected {state['branch']!r}, got {_git_branch(repo_root)!r}")
    target_rel = state["target_file"]
    check_single_file_lock(repo_root, target_rel)
    if target_rel not in _changed_paths(repo_root):
        raise ValueError(f"no edits detected in {target_rel!r}")

    target_path = repo_root / target_rel
    cand_bytes = target_path.stat().st_size
    bytes_delta = cand_bytes - int(state["incumbent_bytes"])
    total_bytes_delta = cand_bytes - int(state["baseline_bytes"])
    if bytes_delta > int(state["max_step_bytes"]):
        raise ValueError(f"step byte delta {bytes_delta:+d} B exceeds +{state['max_step_bytes']} B")
    if total_bytes_delta > int(state["max_total_bytes"]):
        raise ValueError(f"total byte delta {total_bytes_delta:+d} B exceeds +{state['max_total_bytes']} B")

    next_iter = int(state["iter"]) + 1
    _git(repo_root, "add", "--", target_rel)
    _git(repo_root, "commit", "-m", f"evolve(bench): iter {next_iter} candidate - {hypothesis[:60]}")
    cand_sha = _git_head(repo_root)

    pending = {
        "iter": next_iter,
        "candidate_sha": cand_sha,
        "hypothesis": hypothesis,
        "candidate_bytes": cand_bytes,
        "bytes_delta": bytes_delta,
        "total_bytes_delta": total_bytes_delta,
    }
    state["iter"] = next_iter
    state["pending_candidate"] = pending
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return pending


def benchmark_decide(
    *,
    repo_root: Path = REPO_ROOT,
    state_dir: Path,
    candidate_runs: Sequence[Path],
    pair_dirs: Sequence[Path],
    restore_plugin: bool = True,
) -> dict[str, Any]:
    """Evaluate candidate dev runs + blind pair verdicts, KEEP or REVERT via git reset --hard."""
    repo_root = repo_root.resolve()
    state_dir = state_dir.resolve()
    state_path = state_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    pending = state.get("pending_candidate")
    if not pending:
        raise ValueError("no pending candidate to decide; run commit-candidate first")

    expected_dev_tasks = set(state.get("dev_tasks") or [])
    cand_set = {str(p.resolve()) for p in candidate_runs}
    if len(cand_set) != len(candidate_runs):
        raise ValueError("duplicate candidate_run path passed to decide")

    inc_runs: list[Path] = []
    blind_outcomes: list[str] = []
    seen_pair_tasks: set[str] = set()

    for pdir in pair_dirs:
        verdict_path = pdir / "judge_verdict.md"
        reveal_path = pdir / "reveal_key.json"
        if not verdict_path.is_file() or verdict_path.stat().st_size == 0:
            raise FileNotFoundError(f"missing or empty judge_verdict.md in {pdir}")
        winner_slot = _parse_verdict_winner(verdict_path.read_text(encoding="utf-8"))
        reveal = json.loads(reveal_path.read_text(encoding="utf-8"))
        task_id = str(reveal.get("task_id") or "")
        if task_id in seen_pair_tasks:
            raise ValueError(f"duplicate blind pair for task {task_id!r}")
        if expected_dev_tasks and task_id not in expected_dev_tasks:
            raise ValueError(f"pair {pdir} task {task_id!r} is not in configured dev_tasks {sorted(expected_dev_tasks)}")
        seen_pair_tasks.add(task_id)

        cand_slots = []
        inc_slots = []
        for slot in ("X", "Y"):
            rdir = Path(reveal[slot]["run_dir"]).resolve()
            if str(rdir) in cand_set:
                cand_slots.append((slot, rdir))
            else:
                inc_slots.append((slot, rdir))
        if len(cand_slots) != 1 or len(inc_slots) != 1:
            raise ValueError(f"pair {pdir} must match exactly 1 candidate run and 1 incumbent run")
        cand_slot = cand_slots[0][0]
        inc_runs.append(inc_slots[0][1])

        if winner_slot == cand_slot:
            blind_outcomes.append("Winner")
        elif winner_slot == "Tie":
            blind_outcomes.append("Tie")
        else:
            blind_outcomes.append("Loss")

    if expected_dev_tasks and seen_pair_tasks != expected_dev_tasks:
        raise ValueError(
            f"pair_dirs tasks {sorted(seen_pair_tasks)} do not cover dev_tasks {sorted(expected_dev_tasks)} 1-to-1"
        )

    inc_metrics = _load_scorecard_metrics(inc_runs)
    cand_metrics = _load_scorecard_metrics(candidate_runs)
    if expected_dev_tasks and set(cand_metrics["by_task"].keys()) != expected_dev_tasks:
        raise ValueError(
            f"candidate_runs tasks {sorted(cand_metrics['by_task'].keys())} do not match dev_tasks {sorted(expected_dev_tasks)}"
        )

    regressions = 0
    for tid, im in inc_metrics["by_task"].items():
        cm = cand_metrics["by_task"].get(tid)
        if not cm:
            regressions += 1
            continue
        if cm["hold_pass"] < im["hold_pass"]:
            regressions += 1
        elif im["repo_passed"] and not cm["repo_passed"]:
            regressions += 1
        elif im["repo_failed"] == 0 and cm["repo_failed"] > 0:
            regressions += 1
    cost_ratio = (
        cand_metrics["gross_tokens"] / max(1, inc_metrics["gross_tokens"])
        if cand_metrics["gross_tokens"] > 0
        else 1.0
    )

    decision, reason = evaluate_gate(
        incumbent_rate=inc_metrics["hold_rate"],
        candidate_rate=cand_metrics["hold_rate"],
        regressions=regressions,
        bytes_delta=int(pending["bytes_delta"]),
        total_bytes_delta=int(pending["total_bytes_delta"]),
        max_step_bytes=int(state["max_step_bytes"]),
        max_total_bytes=int(state["max_total_bytes"]),
        cost_ratio=cost_ratio,
        max_cost_ratio=float(state["max_cost_ratio"]),
        blind_outcomes=blind_outcomes,
    )

    if decision.startswith("KEEP"):
        state["incumbent_sha"] = pending["candidate_sha"]
        state["incumbent_bytes"] = pending["candidate_bytes"]
        state["kept_iters"] = int(state["kept_iters"]) + 1
        state["consecutive_reverts"] = 0
    else:
        _revert_repo_safely(repo_root, state["incumbent_sha"])
        state["reverted_iters"] = int(state["reverted_iters"]) + 1
        state["consecutive_reverts"] = int(state["consecutive_reverts"]) + 1
        if restore_plugin:
            subprocess.run(
                [sys.executable, str(BENCH_DIR / "switch_arm.py"), "--arm", "custom", "--ref", state["incumbent_sha"]],
                cwd=str(repo_root),
                check=True,
            )

    _append_eval_log(
        Path(state["eval_log"]),
        {
            "iter": pending["iter"],
            "ts": _now_iso(),
            "sha": state["incumbent_sha"][:7],
            "target": state["target_file"],
            "hypothesis": pending["hypothesis"],
            "bytes_delta": pending["bytes_delta"],
            "dev_pass_rate": f"{cand_metrics['hold_rate']:.3f}",
            "blind_verdict": ",".join(blind_outcomes),
            "wall_s": cand_metrics["wall_s"],
            "gross_tokens": cand_metrics["gross_tokens"],
            "decision": decision,
            "reason": reason,
        },
    )
    state["pending_candidate"] = None
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "decision": decision,
        "reason": reason,
        "incumbent_sha": state["incumbent_sha"],
        "blind_outcomes": blind_outcomes,
        "stop_recommended": state["consecutive_reverts"] >= int(state["max_consecutive_reverts"]),
    }


def benchmark_finalize(
    *,
    state_dir: Path,
    baseline_holdouts: Sequence[Path],
    final_holdouts: Sequence[Path],
    repo_root: Path = REPO_ROOT,
    restore_plugin: bool = False,
) -> dict[str, Any]:
    """Compare locked holdout tasks once at the end of Mode B evolution."""
    state_dir = state_dir.resolve()
    state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    expected_holdouts = set(state.get("holdout_tasks") or [])
    try:
        base_m = _load_scorecard_metrics(baseline_holdouts)
        fin_m = _load_scorecard_metrics(final_holdouts)
        if expected_holdouts:
            if set(base_m["by_task"].keys()) != expected_holdouts or set(fin_m["by_task"].keys()) != expected_holdouts:
                raise ValueError(
                    f"holdout runs must cover holdout_tasks {sorted(expected_holdouts)} 1-to-1"
                )
        overfit_warning = fin_m["hold_rate"] < base_m["hold_rate"] - 1e-9
        dec = "OVERFIT_WARNING" if overfit_warning else "HOLDOUT_PASS"
        _append_eval_log(
            Path(state["eval_log"]),
            {
                "iter": "holdout",
                "ts": _now_iso(),
                "sha": state["incumbent_sha"][:7],
                "target": state["target_file"],
                "hypothesis": "locked benchmark holdout check",
                "bytes_delta": int(state["incumbent_bytes"]) - int(state["baseline_bytes"]),
                "dev_pass_rate": f"{fin_m['hold_rate']:.3f}",
                "blind_verdict": "-",
                "wall_s": fin_m["wall_s"],
                "gross_tokens": fin_m["gross_tokens"],
                "decision": dec,
                "reason": f"holdout {base_m['hold_rate']:.3f} -> {fin_m['hold_rate']:.3f}",
            },
        )
        return {
            "baseline_holdout_rate": base_m["hold_rate"],
            "final_holdout_rate": fin_m["hold_rate"],
            "overfit_warning": overfit_warning,
            "decision": dec,
            "incumbent_sha": state["incumbent_sha"],
        }
    finally:
        if restore_plugin:
            subprocess.run(
                [sys.executable, str(BENCH_DIR / "switch_arm.py"), "--arm", "custom", "--ref", state["incumbent_sha"]],
                cwd=str(repo_root),
                check=False,
            )


def _default_personal_runner() -> int:
    """Default Mode A runner wrapper invoking `agy -p --output-format json` in isolated workdir."""
    skill = Path(os.environ["EVOLVE_SKILL_PATH"]).read_text(encoding="utf-8")
    case_in = Path(os.environ["EVOLVE_INPUT_PATH"]).read_text(encoding="utf-8")
    out_path = Path(os.environ["EVOLVE_OUTPUT_PATH"])
    prompt = f"Follow these skill instructions strictly:\n\n{skill}\n\n---\n\nTask:\n{case_in}\n"
    agy_bin = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")
    t0 = time.monotonic()
    proc = subprocess.run([agy_bin, "-p", "--output-format", "json", prompt], capture_output=True, text=True)
    elapsed = round(time.monotonic() - t0, 3)
    if proc.returncode != 0:
        print(proc.stderr or proc.stdout, file=sys.stderr)
        return proc.returncode
    tokens = 0
    text = proc.stdout
    try:
        obj = json.loads(proc.stdout)
        text = str(obj.get("response") or obj.get("text") or obj.get("output") or proc.stdout)
        usage = obj.get("usage") or {}
        tokens = _safe_int(usage.get("total_tokens")) or (
            _safe_int(usage.get("input_tokens")) + _safe_int(usage.get("output_tokens"))
        )
    except json.JSONDecodeError:
        pass
    out_path.write_text(text, encoding="utf-8")
    print(json.dumps({"wall_s": elapsed, "gross_tokens": tokens}))
    return 0


def _default_personal_grader() -> int:
    """Default Mode A cross-vendor read-only grader invoking `codex exec -s read-only`."""
    grader_rubric = Path(os.environ["EVOLVE_GRADER_PATH"]).read_text(encoding="utf-8")
    case_in = Path(os.environ["EVOLVE_INPUT_PATH"]).read_text(encoding="utf-8")
    output = Path(os.environ["EVOLVE_OUTPUT_PATH"]).read_text(encoding="utf-8")
    exp_path = Path(os.environ["EVOLVE_CASE_DIR"]) / "expected.md"
    expected = exp_path.read_text(encoding="utf-8") if exp_path.is_file() else ""
    prompt = (
        f"{grader_rubric}\n\n---\nInput:\n{case_in}\n\nExpected:\n{expected}\n\nCandidate Output:\n{output}\n\n"
        "Respond with ONLY valid JSON: {\"checks\": [{\"id\": \"...\", \"pass\": true|false, \"reason\": \"...\"}]}"
    )
    codex_bin = shutil.which("codex") or "codex"
    proc = subprocess.run([codex_bin, "exec", "-s", "read-only", prompt], capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stderr or proc.stdout, file=sys.stderr)
        return proc.returncode
    raw = proc.stdout.strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        print("default grader: no JSON object in codex output", file=sys.stderr)
        return 1
    print(raw[start : end + 1])
    return 0


def _default_personal_proposer() -> int:
    """Default Mode A read-only proposer invoking `codex exec -s read-only`."""
    skill = Path(os.environ["EVOLVE_SKILL_PATH"]).read_text(encoding="utf-8")
    feedback = Path(os.environ["EVOLVE_FEEDBACK_PATH"]).read_text(encoding="utf-8")
    prompt = (
        "Propose ONE targeted improvement (or bloat pruning) to this SKILL.md based ONLY on the dev failures below.\n"
        "Do NOT add fluff; prefer deleting or tightening wording.\n"
        f"Current SKILL.md:\n{skill}\n\nDev failures:\n{feedback}\n\n"
        "Respond with ONLY valid JSON: {\"hypothesis\": \"one sentence\", \"content\": \"full updated SKILL.md\"}"
    )
    codex_bin = shutil.which("codex") or "codex"
    proc = subprocess.run([codex_bin, "exec", "-s", "read-only", prompt], capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stderr or proc.stdout, file=sys.stderr)
        return proc.returncode
    raw = proc.stdout.strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        print("default proposer: no JSON object in codex output", file=sys.stderr)
        return 1
    print(raw[start : end + 1])
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Karpathy keep-or-revert autonomous skill hill-climber.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run fast Mode A personal skill evolution loop.")
    p_run.add_argument("--mode", choices=("personal",), default="personal")
    p_run.add_argument("--repo", type=Path, required=True)
    p_run.add_argument("--target-file", required=True)
    p_run.add_argument("--eval-dir", type=Path, required=True)
    p_run.add_argument("--proposer-cmd", default=None, help="Shell-style command string (default: builtin codex read-only proposer).")
    p_run.add_argument("--runner-cmd", default=None, help="Shell-style command string (default: builtin agy -p runner).")
    p_run.add_argument("--grader-cmd", default=None, help="Shell-style command string (default: builtin codex read-only grader).")
    p_run.add_argument("--max-iters", type=int, default=10)
    p_run.add_argument("--runs-per-case", type=int, default=1)
    p_run.add_argument("--target-pass-rate", type=float, default=0.95)
    p_run.add_argument("--max-step-bytes", type=int, default=1024)
    p_run.add_argument("--max-total-bytes", type=int, default=4096)
    p_run.add_argument("--max-cost-ratio", type=float, default=1.25)
    p_run.add_argument("--max-consecutive-reverts", type=int, default=3)

    sub.add_parser("_default-runner")
    sub.add_parser("_default-grader")
    sub.add_parser("_default-proposer")

    p_init = sub.add_parser("init", help="Initialize Mode B coding-harness benchmark evolution state.")
    p_init.add_argument("--mode", choices=("benchmark",), default="benchmark")
    p_init.add_argument("--repo", type=Path, default=REPO_ROOT)
    p_init.add_argument("--target-file", required=True)
    p_init.add_argument("--dev-task", action="append", required=True, dest="dev_tasks")
    p_init.add_argument("--holdout-task", action="append", required=True, dest="holdout_tasks")
    p_init.add_argument("--state-dir", type=Path, required=True)
    p_init.add_argument("--max-step-bytes", type=int, default=1024)
    p_init.add_argument("--max-total-bytes", type=int, default=4096)
    p_init.add_argument("--max-cost-ratio", type=float, default=1.25)
    p_init.add_argument("--max-consecutive-reverts", type=int, default=3)

    p_cc = sub.add_parser("commit-candidate", help="Validate edit lock & byte budget and commit Mode B candidate.")
    p_cc.add_argument("--repo", type=Path, default=REPO_ROOT)
    p_cc.add_argument("--state-dir", type=Path, required=True)
    p_cc.add_argument("--hypothesis", required=True)

    p_dec = sub.add_parser("decide", help="Apply KEEP/REVERT gate for Mode B candidate runs & blind pairs.")
    p_dec.add_argument("--repo", type=Path, default=REPO_ROOT)
    p_dec.add_argument("--state-dir", type=Path, required=True)
    p_dec.add_argument("--candidate-run", type=Path, action="append", required=True, dest="candidate_runs")
    p_dec.add_argument("--pair-dir", type=Path, action="append", required=True, dest="pair_dirs")
    p_dec.add_argument("--no-restore-plugin", action="store_true")

    p_fin = sub.add_parser("finalize", help="Run Mode B end-of-loop locked holdout comparison.")
    p_fin.add_argument("--repo", type=Path, default=REPO_ROOT)
    p_fin.add_argument("--state-dir", type=Path, required=True)
    p_fin.add_argument("--baseline-holdout", type=Path, action="append", required=True, dest="baseline_holdouts")
    p_fin.add_argument("--final-holdout", type=Path, action="append", required=True, dest="final_holdouts")
    p_fin.add_argument("--no-restore-plugin", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "_default-runner":
            return _default_personal_runner()
        if args.cmd == "_default-grader":
            return _default_personal_grader()
        if args.cmd == "_default-proposer":
            return _default_personal_proposer()

        if args.cmd == "run":
            self_script = str(Path(__file__).resolve())
            proposer_cmd = _parse_cmd(args.proposer_cmd) if args.proposer_cmd else [sys.executable, self_script, "_default-proposer"]
            runner_cmd = _parse_cmd(args.runner_cmd) if args.runner_cmd else [sys.executable, self_script, "_default-runner"]
            grader_cmd = _parse_cmd(args.grader_cmd) if args.grader_cmd else [sys.executable, self_script, "_default-grader"]
            out = run_personal_loop(
                repo_root=args.repo,
                target_file=args.target_file,
                eval_dir=args.eval_dir,
                proposer_cmd=proposer_cmd,
                runner_cmd=runner_cmd,
                grader_cmd=grader_cmd,
                max_iters=args.max_iters,
                runs_per_case=args.runs_per_case,
                target_pass_rate=args.target_pass_rate,
                max_step_bytes=args.max_step_bytes,
                max_total_bytes=args.max_total_bytes,
                max_cost_ratio=args.max_cost_ratio,
                max_consecutive_reverts=args.max_consecutive_reverts,
            )
        elif args.cmd == "init":
            out = benchmark_init(
                repo_root=args.repo,
                target_file=args.target_file,
                dev_tasks=args.dev_tasks,
                holdout_tasks=args.holdout_tasks,
                state_dir=args.state_dir,
                max_step_bytes=args.max_step_bytes,
                max_total_bytes=args.max_total_bytes,
                max_cost_ratio=args.max_cost_ratio,
                max_consecutive_reverts=args.max_consecutive_reverts,
            )
        elif args.cmd == "commit-candidate":
            out = benchmark_commit_candidate(
                repo_root=args.repo,
                state_dir=args.state_dir,
                hypothesis=args.hypothesis,
            )
        elif args.cmd == "decide":
            out = benchmark_decide(
                repo_root=args.repo,
                state_dir=args.state_dir,
                candidate_runs=args.candidate_runs,
                pair_dirs=args.pair_dirs,
                restore_plugin=not args.no_restore_plugin,
            )
        else:
            out = benchmark_finalize(
                state_dir=args.state_dir,
                baseline_holdouts=args.baseline_holdouts,
                final_holdouts=args.final_holdouts,
                repo_root=args.repo,
                restore_plugin=not args.no_restore_plugin,
            )
    except (ValueError, RuntimeError, FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"evolve_skill: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
