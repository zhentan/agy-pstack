#!/usr/bin/env python3
"""Scaffold a new arm-neutral benchmark task directory from benchmarks/tasks/_template."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from lib.common import lint_prompt, render_task_prompt

TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,48}$")

ARCHETYPE_GUIDANCE: dict[str, dict[str, str]] = {
    "greenfield": {
        "prompt_verb": "Implement the project",
        "scope_bullet": "Implement all modules, CLI entrypoints, and invariants specified in `SPEC.md` cleanly.",
        "spec_note": "Greenfield build from a minimal starter skeleton.",
    },
    "bugfix": {
        "prompt_verb": "Diagnose and fix the failing subsystems",
        "scope_bullet": "Identify root causes, fix every defective behavior specified in `SPEC.md`, and add regression tests without breaking existing passing contracts.",
        "spec_note": "Bug-fix / hardening task starting from a working repo with seeded subtle defects.",
    },
    "refactor": {
        "prompt_verb": "Upgrade and refactor the codebase",
        "scope_bullet": "Preserve backwards-compatibility requirements in `SPEC.md` while migrating all affected modules and cross-module interfaces cleanly.",
        "spec_note": "Multi-module upgrade / migration task with backwards-compatibility constraints.",
    },
    "repo-replay": {
        "prompt_verb": "Implement the requested feature/fix",
        "scope_bullet": "Follow the existing repository conventions, satisfy every contract in `SPEC.md`, and leave existing passing tests green.",
        "spec_note": "Real-repo replay: update init_repo.py to materialize a pinned upstream commit or tarball snapshot.",
    },
}


def scaffold_task(
    *,
    task_id: str,
    title: str,
    archetype: str = "greenfield",
    tasks_dir: Path | None = None,
    template_dir: Path | None = None,
    verify_init: bool = False,
) -> Path:
    """Create a validated, arm-neutral task directory under `tasks_dir/<task_id>`."""
    if not TASK_ID_RE.match(task_id):
        raise ValueError(
            f"Invalid task_id {task_id!r}: use 3-49 lowercase alphanumeric/hyphen chars (e.g. pilot-03-cache)."
        )
    if archetype not in ARCHETYPE_GUIDANCE:
        raise ValueError(f"Unsupported archetype {archetype!r}; choose from {sorted(ARCHETYPE_GUIDANCE)}")

    root = (tasks_dir or (BENCH_DIR / "tasks")).resolve()
    tmpl = (template_dir or (BENCH_DIR / "tasks" / "_template")).resolve()
    if not tmpl.is_dir():
        raise FileNotFoundError(f"Task template directory missing: {tmpl}")

    dest = root / task_id
    if dest.exists():
        raise FileExistsError(f"Task directory already exists: {dest}")

    shutil.copytree(tmpl, dest)

    guide = ARCHETYPE_GUIDANCE[archetype]
    replacements = {
        "__TASK_ID__": task_id,
        "__TITLE__": title,
        "__ARCHETYPE__": archetype,
        "__PROMPT_VERB__": guide["prompt_verb"],
        "__SCOPE_BULLET__": guide["scope_bullet"],
        "__SPEC_NOTE__": guide["spec_note"],
    }

    for path in sorted(dest.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for key, val in replacements.items():
            text = text.replace(key, val)
        path.write_text(text, encoding="utf-8")

    init_script = dest / "init_repo.py"
    init_script.chmod(init_script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # Fail closed if the rendered prompt has any AgentOS coaching leak
    rendered = render_task_prompt(dest, Path(f"/tmp/bench-{task_id}-run1"))
    violations = lint_prompt(rendered)
    if violations:
        shutil.rmtree(dest)
        raise ValueError(f"Scaffolded prompt failed lint_prompt: {violations}")

    if verify_init:
        with tempfile.TemporaryDirectory(prefix=f"verify-{task_id}-") as tmp:
            target = Path(tmp) / "repo"
            proc = subprocess.run(
                [sys.executable, str(init_script), "--dest", str(target)],
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(proc.stdout)
            if not data.get("base_sha") or (target / "holdout").exists():
                raise RuntimeError(f"init_repo.py smoke check failed: {data}")

    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scaffold a new arm-neutral pstack A/B benchmark task.")
    parser.add_argument("--id", required=True, dest="task_id", help="Slug, e.g. pilot-03-cache.")
    parser.add_argument("--title", required=True, help="Human-readable task title.")
    parser.add_argument(
        "--archetype",
        choices=sorted(ARCHETYPE_GUIDANCE),
        default="greenfield",
        help="Task shape preset.",
    )
    parser.add_argument("--tasks-dir", type=Path, default=None)
    parser.add_argument("--verify-init", action="store_true", help="Smoke-test init_repo.py in a tempdir.")
    args = parser.parse_args(argv)

    created = scaffold_task(
        task_id=args.task_id,
        title=args.title,
        archetype=args.archetype,
        tasks_dir=args.tasks_dir,
        verify_init=args.verify_init,
    )
    print(json.dumps({"task_dir": str(created), "task_id": args.task_id, "archetype": args.archetype}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
