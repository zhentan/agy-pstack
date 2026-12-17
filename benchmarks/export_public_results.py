#!/usr/bin/env python3
"""Export a sanitized, path-scrubbed public benchmark results archive from local benchmarks/results/."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_RUNS: dict[str, dict[str, str]] = {
    "pilot-01-ledger": {
        "control": "benchmarks/results/ablation-01-ledger/control-02",
        "v1": "benchmarks/results/pilot-01-ledger/pilot01-treatment-01",
        "v2": "benchmarks/results/full3arm-v2/pilot-01-ledger/v2-01",
    },
    "pilot-02-pipeline": {
        "control": "benchmarks/results/ablation-02-pipeline/control-02",
        "v1": "benchmarks/results/pilot-02-pipeline/pilot02-treatment-01",
        "v2": "benchmarks/results/full3arm-v2/pilot-02-pipeline/v2-01",
    },
    "pilot-03-openrayneo-remote": {
        "control": "benchmarks/results/full3arm-v2/pilot-03-openrayneo-remote/control-01",
        "v1": "benchmarks/results/full3arm-v2/pilot-03-openrayneo-remote/v1-01",
        "v2": "benchmarks/results/full3arm-v2/pilot-03-openrayneo-remote/v2-01",
    },
    "pilot-04-lark-scan": {
        "control": "benchmarks/results/full3arm-v2/pilot-04-lark-scan/control-01",
        "v1": "benchmarks/results/full3arm-v2/pilot-04-lark-scan/v1-01",
        "v2": "benchmarks/results/full3arm-v2/pilot-04-lark-scan/v2-01",
    },
}

DEFAULT_PAIRS: list[tuple[str, str, str]] = [
    ("pilot-01-ledger", "v2-vs-control", "benchmarks/results/full3arm-v2/pilot-01-ledger/blind-v2-vs-control"),
    ("pilot-01-ledger", "v2-vs-v1", "benchmarks/results/full3arm-v2/pilot-01-ledger/blind-v2-vs-v1"),
    ("pilot-02-pipeline", "v2-vs-control", "benchmarks/results/full3arm-v2/pilot-02-pipeline/blind-v2-vs-control"),
    ("pilot-02-pipeline", "v2-vs-v1", "benchmarks/results/full3arm-v2/pilot-02-pipeline/blind-v2-vs-v1"),
    ("pilot-03-openrayneo-remote", "v2-vs-control", "benchmarks/results/full3arm-v2/pilot-03-openrayneo-remote/blind-v2-vs-control"),
    ("pilot-03-openrayneo-remote", "v2-vs-v1", "benchmarks/results/full3arm-v2/pilot-03-openrayneo-remote/blind-v2-vs-v1"),
    ("pilot-03-openrayneo-remote", "v1-vs-control", "benchmarks/results/full3arm-v2/pilot-03-openrayneo-remote/blind-v1-vs-control"),
    ("pilot-04-lark-scan", "v2-vs-control", "benchmarks/results/full3arm-v2/pilot-04-lark-scan/blind-v2-vs-control"),
    ("pilot-04-lark-scan", "v2-vs-v1", "benchmarks/results/full3arm-v2/pilot-04-lark-scan/blind-v2-vs-v1"),
    ("pilot-04-lark-scan", "v1-vs-control", "benchmarks/results/full3arm-v2/pilot-04-lark-scan/blind-v1-vs-control"),
]

_UV_PYTHON_RE = re.compile(r"/(?:home|Users)/[^/\s\"']+/.local/share/uv/python/[^/\s\"']+/bin/python3")
_USER_HOME_RE = re.compile(r"/(?:home|Users)/(?!linuxbrew(?:/|$|\s|\"|'))[^/\s\"']+")


def scrub_text(text: str, *, repo_root: Path = REPO_ROOT) -> str:
    """Replace host-specific paths and usernames with portable placeholders."""
    out = text
    out = out.replace(str(repo_root.resolve()), "<REPO_ROOT>")
    out = _UV_PYTHON_RE.sub("python3", out)
    out = re.sub(
        r"/(?:home|Users)/[^/\s\"']+/.gemini/config/plugins/pstack",
        "<PLUGIN_INSTALL_DIR>",
        out,
    )
    out = re.sub(
        r"/(?:home|Users)/[^/\s\"']+/.gemini/antigravity/brain",
        "<ANTIGRAVITY_BRAIN_DIR>",
        out,
    )
    out = _USER_HOME_RE.sub("<HOME>", out)
    return out


def scrub_json_obj(obj: Any, *, repo_root: Path = REPO_ROOT) -> Any:
    if isinstance(obj, str):
        return scrub_text(obj, repo_root=repo_root)
    if isinstance(obj, list):
        return [scrub_json_obj(item, repo_root=repo_root) for item in obj]
    if isinstance(obj, dict):
        return {k: scrub_json_obj(v, repo_root=repo_root) for k, v in obj.items()}
    return obj


def export_public_archive(
    *,
    out_dir: Path,
    repo_root: Path = REPO_ROOT,
    runs: dict[str, dict[str, str]] = DEFAULT_RUNS,
    pairs: list[tuple[str, str, str]] = DEFAULT_PAIRS,
    summary_src: Path | None = None,
    forensics_src: Path | None = None,
) -> dict[str, Any]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    exported_runs: list[dict[str, Any]] = []
    for task_id, arm_map in runs.items():
        for arm_name, rel_dir in arm_map.items():
            src_score = repo_root / rel_dir / "scorecard.json"
            if not src_score.is_file():
                raise FileNotFoundError(f"Missing scorecard.json: {src_score}")
            raw_sc = json.loads(src_score.read_text(encoding="utf-8"))
            clean_sc = scrub_json_obj(raw_sc, repo_root=repo_root)
            dest_score = out_dir / "runs" / task_id / arm_name / "scorecard.json"
            dest_score.parent.mkdir(parents=True, exist_ok=True)
            dest_score.write_text(json.dumps(clean_sc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            exported_runs.append(
                {
                    "task_id": task_id,
                    "arm": arm_name,
                    "git_sha": str(clean_sc["provenance"]["arm_manifest"]["git_sha"])[:7],
                    "conversation_id": clean_sc["provenance"]["conversation_id"],
                    "scorecard": str(dest_score.relative_to(out_dir)),
                }
            )

    exported_pairs: list[dict[str, Any]] = []
    for task_id, matchup, rel_dir in pairs:
        src_dir = repo_root / rel_dir
        src_verdict = src_dir / "judge_verdict.md"
        src_reveal = src_dir / "reveal_key.json"
        if not src_verdict.is_file() or src_verdict.stat().st_size == 0:
            raise FileNotFoundError(f"Missing or empty judge_verdict.md: {src_verdict}")
        if not src_reveal.is_file():
            raise FileNotFoundError(f"Missing reveal_key.json: {src_reveal}")

        dest_dir = out_dir / "pairs" / task_id / matchup
        dest_dir.mkdir(parents=True, exist_ok=True)
        clean_verdict = scrub_text(src_verdict.read_text(encoding="utf-8"), repo_root=repo_root)
        (dest_dir / "judge_verdict.md").write_text(clean_verdict, encoding="utf-8")

        raw_reveal = json.loads(src_reveal.read_text(encoding="utf-8"))
        clean_reveal = scrub_json_obj(raw_reveal, repo_root=repo_root)
        (dest_dir / "reveal_key.json").write_text(
            json.dumps(clean_reveal, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        exported_pairs.append(
            {
                "task_id": task_id,
                "matchup": matchup,
                "judge_verdict": str((dest_dir / "judge_verdict.md").relative_to(out_dir)),
                "reveal_key": str((dest_dir / "reveal_key.json").relative_to(out_dir)),
            }
        )

    if summary_src is not None and summary_src.is_file():
        clean_summary = scrub_text(summary_src.read_text(encoding="utf-8"), repo_root=repo_root)
        (out_dir / "summary.md").write_text(clean_summary, encoding="utf-8")

    if forensics_src is not None and forensics_src.is_file():
        clean_forensics = scrub_text(forensics_src.read_text(encoding="utf-8"), repo_root=repo_root)
        (out_dir / "forensics-p1-p2.md").write_text(clean_forensics, encoding="utf-8")

    manifest = {
        "schema_version": 1,
        "suite": "full3arm-v2",
        "benchmarked_tags": {
            "control": "bench/control-9723dc6",
            "v1": "bench/v1-526e143",
            "ablation6": "bench/ablation6-3bbf3bf",
            "v2": "bench/v2-29209db",
        },
        "judge_model": "gpt-6.2-astra",
        "judge_reasoning_effort": "high",
        "coordinator_model": "gemini-4-neon-xhigh",
        "runs": exported_runs,
        "pairs": exported_pairs,
    }
    (out_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export a sanitized public benchmark results archive.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "docs" / "results" / "full3arm-v2",
        help="Destination directory for sanitized results archive.",
    )
    args = parser.parse_args(argv)
    manifest = export_public_archive(
        out_dir=args.out_dir,
        repo_root=REPO_ROOT,
        summary_src=REPO_ROOT / "benchmarks/results/full3arm-v2/summary.md",
        forensics_src=REPO_ROOT / "benchmarks/results/forensics-p1-p2.md",
    )
    print(
        json.dumps(
            {
                "out_dir": str(args.out_dir.resolve()),
                "runs_exported": len(manifest["runs"]),
                "pairs_exported": len(manifest["pairs"]),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
