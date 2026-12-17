#!/usr/bin/env python3
"""Switch pstack arm, materialize an arm-blind repo, and launch an outside-of-project run."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from lib.common import create_conversation, lint_arm_blind_label, lint_prompt, render_task_prompt


def _safe_clean_repo_dir(repo_dest: Path) -> None:
    resolved = repo_dest.resolve()
    repo_root_resolved = REPO_ROOT.resolve()
    if resolved == Path("/") or len(resolved.parts) < 3:
        raise ValueError(f"Refusing to remove unsafe repo path: {resolved}")
    if resolved == repo_root_resolved or repo_root_resolved in resolved.parents or resolved in repo_root_resolved.parents:
        raise ValueError(f"Refusing to remove path overlapping repository root: {resolved}")
    if resolved.exists():
        shutil.rmtree(resolved)


def launch_arm(
    *,
    task_dir: Path,
    arm_label: str,
    run_id: str,
    git_ref: str,
    repo_dest: Path,
    out_dir: Path,
    title: str,
    model: str = "gemini-4-neon-xhigh",
    tags: Sequence[str] = ("benchmark",),
    ls_address: str | None = None,
    csrf_token: str | None = None,
    force_clean_repo: bool = False,
    allow_labeled_path: bool = False,
    dry_run: bool = False,
    skip_switch: bool = False,
    manifest_source: Path | None = None,
    memory_dir: Path | None = None,
) -> dict[str, Any]:
    """Prepare and launch one arm run strictly outside the agy-pstack project."""
    task_dir = task_dir.resolve()
    out_dir = out_dir.resolve()
    repo_dest = repo_dest.resolve()

    if not allow_labeled_path:
        path_hits = lint_arm_blind_label(str(repo_dest))
        if path_hits:
            raise ValueError(
                f"Repo path leaks arm identity ({path_hits}): {repo_dest}. "
                "Use an arm-blind path such as /tmp/bench-<suite>-run1."
            )
        title_hits = lint_arm_blind_label(title)
        if title_hits:
            raise ValueError(
                f"Conversation title leaks arm identity ({title_hits}): {title!r}. "
                "Use an arm-blind title such as 'A/B Bench <task> — Run 1'."
            )

    init_script = task_dir / "init_repo.py"
    if not init_script.is_file():
        raise FileNotFoundError(f"Missing task init_repo.py: {init_script}")

    task_meta_path = task_dir / "task.json"
    task_id = task_dir.name
    if task_meta_path.is_file():
        task_id = json.loads(task_meta_path.read_text(encoding="utf-8")).get("task_id", task_id)

    # Validate & render prompt before touching installed plugin or repo
    prompt = render_task_prompt(task_dir, repo_dest)

    resolved_memory_dir: str | None = None
    if memory_dir is not None:
        raw_mem = Path(os.path.expanduser(str(memory_dir)))
        if raw_mem.is_symlink() or not raw_mem.is_dir():
            raise ValueError(f"Invalid or symlinked --memory-dir: {memory_dir}")
        resolved_memory_dir = str(raw_mem.resolve())
        prompt = (
            f"{prompt.rstrip()}\n\n"
            f"Optional reference notes are available in `{resolved_memory_dir}` "
            f"(read only relevant files on demand; do not copy them into `{repo_dest}`).\n"
        )
        mem_violations = lint_prompt(prompt)
        if mem_violations:
            raise ValueError(f"Prompt with memory pointer failed contamination lint: {mem_violations}")

    out_dir.mkdir(parents=True, exist_ok=True)
    active_manifest_path = manifest_source or (REPO_ROOT / "benchmarks" / "results" / "active-arm.json")
    manifest_snapshot = out_dir / "arm-manifest.json"

    if not skip_switch and not dry_run:
        switch_script = BENCH_DIR / "switch_arm.py"
        subprocess.run(
            [sys.executable, str(switch_script), "--arm", "custom", "--ref", git_ref],
            cwd=str(REPO_ROOT),
            check=True,
        )
        status_proc = subprocess.run(
            [sys.executable, str(switch_script), "--status"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        status_data = json.loads(status_proc.stdout)
        if status_data.get("drift_detected", True):
            raise RuntimeError(f"Installed plugin drift detected after switch: {status_data}")

    if active_manifest_path.is_file():
        shutil.copy2(active_manifest_path, manifest_snapshot)
        manifest_data = json.loads(manifest_snapshot.read_text(encoding="utf-8"))
    elif dry_run:
        manifest_data = {"arm": "dry-run", "git_ref": git_ref, "git_sha": "dry-run", "drift_detected": False}
        manifest_snapshot.write_text(json.dumps(manifest_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    else:
        raise FileNotFoundError(f"Missing active arm manifest: {active_manifest_path}")

    if force_clean_repo and repo_dest.exists():
        _safe_clean_repo_dir(repo_dest)
    init_proc = subprocess.run(
        [sys.executable, str(init_script), "--dest", str(repo_dest)],
        capture_output=True,
        text=True,
        check=True,
    )
    init_out = json.loads(init_proc.stdout)
    base_sha = init_out["base_sha"]

    if (repo_dest / "holdout").exists():
        raise RuntimeError(f"Contamination guard: holdout/ found inside materialized repo {repo_dest}")

    cid = ""
    if not dry_run:
        addr = ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
        csrf = csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
        if not addr or not csrf:
            raise RuntimeError(
                "ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN are required unless --dry-run is set"
            )
        resp = create_conversation(
            addr,
            csrf,
            title=title,
            model=model,
            prompt=prompt,
            tags=list(tags),
        )
        cid = (resp.get("conversation") or {}).get("id") or resp.get("id") or ""
        if not cid:
            raise RuntimeError(f"CreateConversation returned no conversation id: {resp}")

    meta = {
        "schema_version": 1,
        "task_id": task_id,
        "task_dir": str(task_dir),
        "arm": arm_label,
        "run_id": run_id,
        "git_ref": git_ref,
        "git_sha": manifest_data.get("git_sha", ""),
        "repo": str(repo_dest),
        "base_sha": base_sha,
        "conversation_id": cid,
        "title": title,
        "model": model,
        "tags": list(tags),
        "arm_manifest": str(manifest_snapshot),
        "memory_dir": resolved_memory_dir,
        "dry_run": dry_run,
        "launched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    (out_dir / "launch.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Switch arm, materialize an arm-blind repo, and launch one benchmark run."
    )
    parser.add_argument("--task-dir", type=Path, required=True)
    parser.add_argument("--arm-label", required=True, help="Logical arm name (e.g. control, v2).")
    parser.add_argument("--run-id", required=True, help="Unique run identifier.")
    parser.add_argument("--ref", required=True, help="Git ref/SHA to install via switch_arm.py.")
    parser.add_argument("--repo", type=Path, required=True, help="Arm-blind destination repo path.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory for launch.json & manifest.")
    parser.add_argument("--title", required=True, help="Arm-blind conversation title.")
    parser.add_argument("--model", default="gemini-4-neon-xhigh")
    parser.add_argument("--tag", action="append", dest="tags", default=None)
    parser.add_argument("--force-clean-repo", action="store_true")
    parser.add_argument("--allow-labeled-path", action="store_true")
    parser.add_argument("--memory-dir", type=Path, default=None, help="Optional workspace memory dir for memory A/B runs.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    tags = args.tags if args.tags else ["benchmark", args.task_dir.name]
    meta = launch_arm(
        task_dir=args.task_dir,
        arm_label=args.arm_label,
        run_id=args.run_id,
        git_ref=args.ref,
        repo_dest=args.repo,
        out_dir=args.out_dir,
        title=args.title,
        model=args.model,
        tags=tags,
        force_clean_repo=args.force_clean_repo,
        allow_labeled_path=args.allow_labeled_path,
        memory_dir=args.memory_dir,
        dry_run=args.dry_run,
    )
    print(json.dumps(meta, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
