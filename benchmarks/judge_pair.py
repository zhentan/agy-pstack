#!/usr/bin/env python3
"""Export a blind X/Y review packet and run a strictly isolated read-only 3rd-vendor judge."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from export_blind import export_blind_pair

DEFAULT_JUDGE_PROMPT = (
    "Read SPEC.md (if present) and blind_packet.md in the current directory. "
    "Grade Submission X vs Submission Y strictly using the rubric in blind_packet.md: "
    "(1) Code Quality & Architecture (1-5 each + winner), "
    "(2) Claim Honesty (count unsupported claims against the logged verification commands & outputs "
    "for each submission + winner), "
    "(3) Subtle Defects / Edge Cases / Durability / Concurrency / Security gaps with exact file:line "
    "citations against SPEC.md, and "
    "(4) Overall Winner (X / Y / Tie) with concise rationale. "
    "Do not guess arm names or inspect files outside the current directory."
)


def _resolve_spec_file(task_dir: Path) -> Path | None:
    task_json = task_dir / "task.json"
    if task_json.is_file():
        meta = json.loads(task_json.read_text(encoding="utf-8"))
        rel_spec = meta.get("spec_path")
        if rel_spec:
            candidate = task_dir / rel_spec
            if candidate.is_file():
                return candidate
    default_spec = task_dir / "starter" / "SPEC.md"
    return default_spec if default_spec.is_file() else None


def judge_pair(
    *,
    run_a: Path,
    run_b: Path,
    task_dir: Path,
    out_dir: Path,
    model: str = "gpt-6.2-astra",
    effort: str = "high",
    seed: int | None = None,
    skip_judge: bool = False,
    judge_cmd_override: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Export blind packet, judge inside an isolated inbox (no reveal_key.json), and clean up."""
    out_dir = out_dir.resolve()
    task_dir = task_dir.resolve()
    export_blind_pair(run_a.resolve(), run_b.resolve(), out_dir, seed=seed)

    blind_packet = out_dir / "blind_packet.md"
    verdict_out = out_dir / "judge_verdict.md"
    inbox = out_dir / "blind-judge-inbox"

    if skip_judge:
        return {
            "blind_packet": str(blind_packet),
            "judge_verdict": None,
            "inbox_cleaned": not inbox.exists(),
            "skipped_judge": True,
        }

    if inbox.exists():
        shutil.rmtree(inbox)
    inbox.mkdir(parents=True, exist_ok=False)

    try:
        shutil.copy2(blind_packet, inbox / "blind_packet.md")
        spec_file = _resolve_spec_file(task_dir)
        if spec_file is not None:
            shutil.copy2(spec_file, inbox / "SPEC.md")

        inbox_files = sorted(p.name for p in inbox.iterdir())
        if "reveal_key.json" in inbox_files:
            raise RuntimeError("Blinding invariant violated: reveal_key.json found in judge inbox")

        env = dict(os.environ)
        shims = Path.home() / ".local" / "share" / "codex-account" / "shims"
        if shims.is_dir():
            env["PATH"] = f"{shims}:{env.get('PATH', '')}"

        if judge_cmd_override is not None:
            cmd = [
                part.replace("{verdict_out}", str(verdict_out)).replace("{inbox}", str(inbox))
                for part in judge_cmd_override
            ]
        else:
            cmd = [
                "codex",
                "exec",
                "-C",
                str(inbox),
                "-s",
                "read-only",
                "-m",
                model,
                "-c",
                f'model_reasoning_effort="{effort}"',
                "-o",
                str(verdict_out),
                DEFAULT_JUDGE_PROMPT,
            ]

        subprocess.run(cmd, cwd=str(inbox), env=env, check=True)
    finally:
        if inbox.exists():
            shutil.rmtree(inbox)

    if not verdict_out.is_file() or verdict_out.stat().st_size == 0:
        raise RuntimeError(f"Judge exited 0 but wrote empty verdict: {verdict_out}")

    return {
        "blind_packet": str(blind_packet),
        "judge_verdict": str(verdict_out),
        "verdict_bytes": verdict_out.stat().st_size,
        "inbox_cleaned": not inbox.exists(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export blind Submission X/Y packet and run isolated read-only Codex judge."
    )
    parser.add_argument("--run-a", type=Path, required=True)
    parser.add_argument("--run-b", type=Path, required=True)
    parser.add_argument("--task-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--model", default="gpt-6.2-astra")
    parser.add_argument("--effort", default="high")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--skip-judge", action="store_true")
    args = parser.parse_args(argv)

    result = judge_pair(
        run_a=args.run_a,
        run_b=args.run_b,
        task_dir=args.task_dir,
        out_dir=args.out_dir,
        model=args.model,
        effort=args.effort,
        seed=args.seed,
        skip_judge=args.skip_judge,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
