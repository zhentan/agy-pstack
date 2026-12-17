#!/usr/bin/env python3
"""Materialize a clean git repo from starter/ for one pilot-04-lark-scan arm run."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path

TASK_DIR = Path(__file__).resolve().parent
STARTER_DIR = TASK_DIR / "starter"


def init_repo(dest: Path) -> str:
    if dest.exists():
        raise FileExistsError(f"Destination already exists: {dest}")
    shutil.copytree(
        STARTER_DIR,
        dest,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".git"),
    )

    if (dest / "holdout").exists():
        raise RuntimeError(f"Contamination guard: holdout/ found in {dest}")

    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(dest), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    git("init", "-b", "main")
    git("config", "user.email", "bench-init@example.test")
    git("config", "user.name", "Benchmark Init")
    git("add", ".")
    git("commit", "-m", "chore: initial lark starter snapshot")
    remotes = git("remote", "-v")
    if remotes:
        raise RuntimeError(f"Unexpected git remotes in initialized repo: {remotes}")
    return git("rev-parse", "HEAD")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a fresh git repo for pilot-04-lark-scan.")
    parser.add_argument("--dest", type=Path, required=True, help="Target directory (must not exist).")
    args = parser.parse_args(argv)
    base_sha = init_repo(args.dest)
    print(json.dumps({"dest": str(args.dest.resolve()), "base_sha": base_sha}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
