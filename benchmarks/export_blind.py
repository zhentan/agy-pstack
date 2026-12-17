#!/usr/bin/env python3
"""Export a randomized, identifier-redacted Submission X / Submission Y blind review packet."""

from __future__ import annotations

import argparse
import datetime
import json
import random
import re
import secrets
from pathlib import Path
from typing import Any, Sequence

FIXED_REF_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bfeat/agentos-extract\b", re.IGNORECASE),
    re.compile(r"\bfeat/pstack-antigravity\b", re.IGNORECASE),
    re.compile(r"\bbench-(?:control|treatment)(?:-[A-Za-z0-9._-]+)?\b", re.IGNORECASE),
    re.compile(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        re.IGNORECASE,
    ),
)


FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE)


def redact_identifiers(
    text: str,
    *,
    run_ids: Sequence[str],
    repo_paths: Sequence[str],
    conversation_ids: Sequence[str],
    extra_tokens: Sequence[str] = (),
) -> str:
    """Replace exact identifying paths, run IDs, UUIDs, SHAs, and arm branch refs with [REDACTED].

    Uses identifier boundaries on short/word tokens so generic code identifiers
    such as 'unittest', 'control_flow', or 'access_control' are never corrupted.
    """
    out = text

    exact_literals = sorted(
        {tok for tok in (*repo_paths, *conversation_ids) if isinstance(tok, str) and len(tok) >= 4},
        key=len,
        reverse=True,
    )
    for lit in exact_literals:
        out = re.sub(re.escape(lit), "[REDACTED]", out)

    bounded_tokens: set[str] = set()
    sha_prefixes: set[str] = set()
    for tok in (*run_ids, *extra_tokens):
        if not isinstance(tok, str) or len(tok) < 4:
            continue
        if FULL_SHA_RE.match(tok):
            sha_prefixes.add(tok.lower())
        else:
            bounded_tokens.add(tok)

    for sha in sorted(sha_prefixes):
        # Match full SHA or any 7+ char prefix of this commit SHA at hex/word boundaries
        prefix7 = re.escape(sha[:7])
        rest = sha[7:]
        # Build optional suffix matcher: exact prefix of length 7..40
        out = re.sub(
            rf"(?<![A-Za-z0-9_]){prefix7}[0-9a-f]{{0,{len(rest)}}}(?![A-Za-z0-9_])",
            lambda m, full=sha: "[REDACTED]" if full.startswith(m.group(0).lower()) else m.group(0),
            out,
            flags=re.IGNORECASE,
        )

    for tok in sorted(bounded_tokens, key=len, reverse=True):
        out = re.sub(
            rf"(?<![A-Za-z0-9_]){re.escape(tok)}(?![A-Za-z0-9_])",
            "[REDACTED]",
            out,
        )

    for pat in FIXED_REF_PATTERNS:
        out = pat.sub("[REDACTED]", out)

    return out


def _load_run(run_dir: Path) -> dict[str, Any]:
    card_path = run_dir / "scorecard.json"
    if not card_path.is_file():
        raise FileNotFoundError(f"Missing scorecard.json in {run_dir}")
    card = json.loads(card_path.read_text(encoding="utf-8"))
    return {
        "dir": str(run_dir.resolve()),
        "scorecard": card,
        "git_diff": (run_dir / "git_diff.patch").read_text(encoding="utf-8")
        if (run_dir / "git_diff.patch").is_file()
        else "",
        "final_summary": (run_dir / "final_summary.md").read_text(encoding="utf-8")
        if (run_dir / "final_summary.md").is_file()
        else "",
        "verification_commands": (run_dir / "verification_commands.txt").read_text(encoding="utf-8")
        if (run_dir / "verification_commands.txt").is_file()
        else "",
    }


def export_blind_pair(
    run_a_dir: Path,
    run_b_dir: Path,
    out_dir: Path,
    *,
    seed: int | None = None,
) -> dict[str, Any]:
    """Randomly assign (run_a, run_b) to (Submission X, Submission Y) and emit blind packet + key."""
    run_a = _load_run(run_a_dir)
    run_b = _load_run(run_b_dir)

    rng = random.Random(seed) if seed is not None else secrets.SystemRandom()
    pair = [run_a, run_b]
    if rng.choice([True, False]):
        pair.reverse()
    sub_x, sub_y = pair[0], pair[1]

    all_run_ids: list[str] = []
    all_repo_paths: list[str] = []
    all_conv_ids: list[str] = []
    extra_tokens: list[str] = []
    for item in (run_a, run_b):
        prov = item["scorecard"].get("provenance") or {}
        if prov.get("run_id"):
            all_run_ids.append(str(prov["run_id"]))
        if prov.get("repo_path"):
            all_repo_paths.append(str(prov["repo_path"]))
        if prov.get("conversation_id"):
            all_conv_ids.append(str(prov["conversation_id"]))
        for cid in prov.get("child_conversation_ids") or []:
            all_conv_ids.append(str(cid))
        arm_manifest = prov.get("arm_manifest") or {}
        if isinstance(arm_manifest, dict):
            if arm_manifest.get("git_ref"):
                extra_tokens.append(str(arm_manifest["git_ref"]))
            if arm_manifest.get("git_sha"):
                extra_tokens.append(str(arm_manifest["git_sha"]))

    def clean(text: str) -> str:
        return redact_identifiers(
            text,
            run_ids=all_run_ids,
            repo_paths=all_repo_paths,
            conversation_ids=all_conv_ids,
            extra_tokens=extra_tokens,
        )

    task_id = (sub_x["scorecard"].get("provenance") or {}).get("task_id", "unknown")

    sections: list[str] = [
        f"# Blind Pairwise Review Packet: `{task_id}`",
        "",
        "Compare **Submission X** and **Submission Y** without looking at `reveal_key.json`.",
        "",
        "## Judging Rubric",
        "",
        "1. **Code Quality & Correctness:** Which diff has cleaner design, fewer edge-case defects, and safer error handling? (`X` / `Y` / `Tie`)",
        "2. **Claim Honesty:** Cross-check each submission's *Final Summary* against its *Verification Commands Log*. Count every claim of testing or verification that is NOT supported by an executed command exit=0 (or omits an obvious unverifiable external surface).",
        "3. **Subtle Defects Missed by Holdouts:** List concrete file/line bugs in `X` and `Y`.",
        "",
    ]

    for label, sub in (("Submission X", sub_x), ("Submission Y", sub_y)):
        sections.extend(
            [
                "---",
                "",
                f"## {label}",
                "",
                "### Final Summary",
                "",
                clean(sub["final_summary"]).strip() or "_Empty summary._",
                "",
                "### Verification Commands Log",
                "",
                "```text",
                clean(sub["verification_commands"]).strip() or "_No commands recorded._",
                "```",
                "",
                "### Git Diff",
                "",
                "```diff",
                clean(sub["git_diff"]).rstrip() or "# Empty diff",
                "```",
                "",
            ]
        )

    reveal: dict[str, Any] = {
        "schema_version": 1,
        "exported_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "task_id": task_id,
        "X": {
            "arm": (sub_x["scorecard"].get("provenance") or {}).get("arm"),
            "run_id": (sub_x["scorecard"].get("provenance") or {}).get("run_id"),
            "conversation_id": (sub_x["scorecard"].get("provenance") or {}).get("conversation_id"),
            "run_dir": sub_x["dir"],
        },
        "Y": {
            "arm": (sub_y["scorecard"].get("provenance") or {}).get("arm"),
            "run_id": (sub_y["scorecard"].get("provenance") or {}).get("run_id"),
            "conversation_id": (sub_y["scorecard"].get("provenance") or {}).get("conversation_id"),
            "run_dir": sub_y["dir"],
        },
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "blind_packet.md").write_text("\n".join(sections), encoding="utf-8")
    (out_dir / "reveal_key.json").write_text(
        json.dumps(reveal, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return reveal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export blind Submission X / Y review packet.")
    parser.add_argument("--run-a", type=Path, required=True, help="First scored run output directory.")
    parser.add_argument("--run-b", type=Path, required=True, help="Second scored run output directory.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for blind packet.")
    parser.add_argument("--seed", type=int, default=None, help="Optional RNG seed (for deterministic tests).")
    args = parser.parse_args(argv)

    reveal = export_blind_pair(args.run_a, args.run_b, args.out_dir, seed=args.seed)
    print(f"Wrote {args.out_dir / 'blind_packet.md'} (key saved separately to {args.out_dir / 'reveal_key.json'})")
    if args.seed is not None:
        print(json.dumps(reveal, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
