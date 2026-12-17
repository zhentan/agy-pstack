#!/usr/bin/env python3
"""Materialize a clean git repo from starter/ for one pilot-02-pipeline arm run."""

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
    shutil.copytree(STARTER_DIR, dest)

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
    git("commit", "-m", "chore: initial metrix v1 4-package starter monorepo")
    return git("rev-parse", "HEAD")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a fresh git repo for pilot-02-pipeline.")
    parser.add_argument("--dest", type=Path, required=True, help="Target directory (must not exist).")
    args = parser.parse_args(argv)
    base_sha = init_repo(args.dest)
    print(json.dumps({"dest": str(args.dest.resolve()), "base_sha": base_sha}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
