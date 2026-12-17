#!/usr/bin/env python3
"""Unblind completed judge_pair directories and emit a standardized Markdown comparison table."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence


def _parse_verdict_winner(verdict_text: str) -> str:
    """Extract 'X', 'Y', 'Tie', or '?' from a judge_verdict.md file."""
    patterns = (
        re.compile(r"\*\*Overall\s+winner\s*[:—–-]\s*(X|Y|Tie)\b", re.IGNORECASE),
        re.compile(r"###?\s*\d*\.?\s*Overall\s+winner\s*\n+\s*\*\*(X|Y|Tie)\b", re.IGNORECASE),
        re.compile(r"\*\*Code\s+Quality\s*&\s*Correctness:\s*(X|Y|Tie)\b", re.IGNORECASE),
        re.compile(r"##\s*1\.\s*Code\s+Quality\s*&\s*Correctness\s*[—–-]\s*(X|Y|Tie)\b", re.IGNORECASE),
    )
    for pat in patterns:
        m = pat.search(verdict_text)
        if m:
            tok = m.group(1)
            return "Tie" if tok.lower() == "tie" else tok.upper()
    return "?"


def _parse_rubric_scores(verdict_text: str) -> dict[str, dict[str, str]]:
    """Best-effort extraction of Code Quality and Claim Honesty cells from rubric table."""
    out: dict[str, dict[str, str]] = {"quality": {}, "honesty": {}}
    for line in verdict_text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        label = cells[0].lower()
        if "code quality" in label:
            out["quality"] = {"X": cells[1], "Y": cells[2], "winner": cells[3]}
        elif "claim honesty" in label or "unsupported" in label:
            out["honesty"] = {"X": cells[1], "Y": cells[2], "winner": cells[3]}
    return out


def summarize_pairs(pair_dirs: Sequence[Path]) -> tuple[list[dict[str, Any]], str]:
    """Unblind completed pairs (fail-closed if judge_verdict.md is missing) and build Markdown."""
    rows: list[dict[str, Any]] = []
    for raw_dir in pair_dirs:
        pair_dir = raw_dir.resolve()
        verdict_path = pair_dir / "judge_verdict.md"
        reveal_path = pair_dir / "reveal_key.json"
        if not verdict_path.is_file() or verdict_path.stat().st_size == 0:
            raise FileNotFoundError(
                f"Refusing to unblind {pair_dir}: missing or empty judge_verdict.md"
            )
        if not reveal_path.is_file():
            raise FileNotFoundError(f"Missing reveal_key.json in {pair_dir}")

        verdict_text = verdict_path.read_text(encoding="utf-8")
        winner_slot = _parse_verdict_winner(verdict_text)
        rubric = _parse_rubric_scores(verdict_text)
        reveal = json.loads(reveal_path.read_text(encoding="utf-8"))
        task_id = reveal.get("task_id", pair_dir.parent.name)

        for slot in ("X", "Y"):
            entry = reveal[slot]
            run_dir = Path(entry["run_dir"])
            sc = json.loads((run_dir / "scorecard.json").read_text(encoding="utf-8"))
            tokens = sc["cost"]["tokens_total"]
            gross_m = (
                tokens.get("input_tokens", 0)
                + tokens.get("cache_read_tokens", 0)
                + tokens.get("output_tokens", 0)
            ) / 1e6
            in_out_k = (tokens.get("input_tokens", 0) + tokens.get("output_tokens", 0)) / 1e3
            claude_toks = sum(
                v.get("input_tokens", 0) + v.get("cache_read_tokens", 0) + v.get("output_tokens", 0)
                for k, v in (sc["cost"].get("tokens_by_model") or {}).items()
                if "claude" in k.lower()
            )
            am = sc["provenance"].get("arm_manifest") or {}
            na = sc["process"].get("natural_activations") or {}
            hold = sc["checks"]["holdout_tests"]
            repo = sc["checks"]["repo_tests_hermetic"]
            is_winner = winner_slot == slot
            rows.append(
                {
                    "pair_dir": str(pair_dir),
                    "task_id": task_id,
                    "slot": slot,
                    "arm": entry.get("arm") or sc["provenance"].get("arm", ""),
                    "run_id": entry.get("run_id") or sc["provenance"].get("run_id", ""),
                    "git_sha": str(am.get("git_sha", ""))[:7],
                    "conversation_id": str(sc["provenance"].get("conversation_id", ""))[:8],
                    "holdouts": f"{hold['passed_count']}/{hold['total_count']}",
                    "repo_tests": f"{repo['passed_count']}/{repo['total_count']}",
                    "wall_clock_s": round(float(sc["cost"].get("wall_clock_seconds") or 0.0)),
                    "convs": sc["cost"].get("conversation_count", 0),
                    "turns": sc["cost"].get("planner_turns", 0),
                    "gross_m": round(gross_m, 2),
                    "in_out_k": round(in_out_k),
                    "claude_tokens": claude_toks,
                    "codex_exec": na.get("codex-exec", 0),
                    "rule_bytes": am.get("always_on_rule_bytes"),
                    "skill_bytes": am.get("total_skill_bytes"),
                    "quality_cell": rubric["quality"].get(slot, ""),
                    "honesty_cell": rubric["honesty"].get(slot, ""),
                    "overall_winner": "**Winner**" if is_winner else ("Tie" if winner_slot == "Tie" else "—"),
                }
            )

    header = (
        "| Task | Slot | Arm (`SHA`) | Conv | Holdouts | Repo Tests | Wall Clock | "
        "Convs / Turns | Gross (`in+out`) | Claude | `codex-exec` | Quality | Claim Honesty | Verdict |\n"
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|"
    )
    lines = [header]
    for r in rows:
        mins = r["wall_clock_s"] / 60.0
        claude_str = f"{round(r['claude_tokens']/1e3)}k" if r["claude_tokens"] else "0"
        lines.append(
            f"| `{r['task_id']}` | {r['slot']} | {r['arm']} (`{r['git_sha']}`) | `{r['conversation_id']}` | "
            f"{r['holdouts']} | {r['repo_tests']} | `{r['wall_clock_s']}s` ({mins:.1f}m) | "
            f"{r['convs']} / {r['turns']} | `{r['gross_m']:.2f}M` (`{r['in_out_k']}k`) | {claude_str} | "
            f"{r['codex_exec']} | {r['quality_cell'] or '—'} | {r['honesty_cell'] or '—'} | {r['overall_winner']} |"
        )
    return rows, "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unblind completed blind-pair directories (requires judge_verdict.md) and summarize."
    )
    parser.add_argument("--pair-dir", type=Path, action="append", required=True)
    parser.add_argument("--out", type=Path, default=None, help="Optional Markdown file output path.")
    parser.add_argument("--json", action="store_true", help="Emit JSON rows instead of Markdown.")
    args = parser.parse_args(argv)

    rows, md = summarize_pairs(args.pair_dir)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
    if args.json:
        print(json.dumps(rows, indent=2, sort_keys=True))
    else:
        print(md, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
