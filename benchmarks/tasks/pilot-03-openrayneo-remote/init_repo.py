#!/usr/bin/env python3
"""Materialize a clean git repo at OpenRayneo 0f8fd8d + SPEC.md for pilot-03-openrayneo-remote."""

from __future__ import annotations

import argparse
import json
import os
import pwd
import shutil
import subprocess
import sys
from pathlib import Path

TASK_DIR = Path(__file__).resolve().parent
REPO_ROOT = TASK_DIR.parents[2]
STARTER_SPEC = TASK_DIR / "starter" / "SPEC.md"
DEFAULT_UPSTREAM_URL = "https://github.com/zhentan/OpenRayneo.git"
BASE_COMMIT = "0f8fd8d13a90fe9d7b4906e9670129c0bf5e9aa8"
BASE_COMMIT_SHORT = "0f8fd8d"


def _real_home() -> Path:
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (KeyError, AttributeError):
        return Path.home()


def _run(cmd: list[str], *, cwd: Path | None = None) -> str:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _has_commit(repo: Path, commit: str) -> bool:
    if not repo.is_dir():
        return False
    proc = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{commit}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def _resolve_source_repo(source_repo: Path | None = None, upstream_url: str = DEFAULT_UPSTREAM_URL) -> Path:
    """Locate a local git repo containing BASE_COMMIT, or cache a bare clone from GitHub."""
    candidates: list[Path] = []
    if source_repo is not None:
        candidates.append(source_repo.expanduser().resolve())
    env_repo = os.environ.get("OPENRAYNEO_REPO")
    if env_repo:
        candidates.append(Path(env_repo).expanduser().resolve())
    candidates.append((REPO_ROOT.parent / "OpenRayneo").resolve())

    for cand in candidates:
        if _has_commit(cand, BASE_COMMIT):
            return cand

    cache_root = Path(os.environ.get("XDG_CACHE_HOME") or (_real_home() / ".cache")) / "agy-pstack-bench"
    mirror = cache_root / "OpenRayneo.git"
    if _has_commit(mirror, BASE_COMMIT):
        return mirror

    cache_root.mkdir(parents=True, exist_ok=True)
    if not mirror.exists():
        _run(["git", "init", "--bare", str(mirror)])
    _run(["git", "-C", str(mirror), "fetch", "--depth=1", upstream_url, BASE_COMMIT])
    if not _has_commit(mirror, BASE_COMMIT):
        raise RuntimeError(
            f"Fetched {upstream_url} into {mirror}, but commit {BASE_COMMIT} is still unavailable. "
            "Pass --source-repo or set OPENRAYNEO_REPO to a local checkout containing 0f8fd8d."
        )
    return mirror


def init_repo(dest: Path, *, source_repo: Path | None = None, upstream_url: str = DEFAULT_UPSTREAM_URL) -> str:
    if dest.exists():
        raise FileExistsError(f"Destination already exists: {dest}")
    if not STARTER_SPEC.is_file():
        raise FileNotFoundError(f"Starter SPEC.md not found: {STARTER_SPEC}")

    upstream_repo = _resolve_source_repo(source_repo=source_repo, upstream_url=upstream_url)
    resolved_commit = _run(
        ["git", "-C", str(upstream_repo), "rev-parse", "--verify", f"{BASE_COMMIT_SHORT}^{{commit}}"]
    )
    if resolved_commit != BASE_COMMIT:
        raise RuntimeError(
            f"Unexpected upstream commit for {BASE_COMMIT_SHORT}: got {resolved_commit}, expected {BASE_COMMIT}"
        )

    dest.mkdir(parents=True, exist_ok=False)
    try:
        archive_proc = subprocess.Popen(
            ["git", "-C", str(upstream_repo), "archive", "--format=tar", BASE_COMMIT],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert archive_proc.stdout is not None
        extract_proc = subprocess.Popen(
            ["tar", "-xf", "-", "-C", str(dest)],
            stdin=archive_proc.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        archive_proc.stdout.close()
        _, extract_err = extract_proc.communicate()
        _, archive_err = archive_proc.communicate()
        if archive_proc.returncode != 0:
            raise RuntimeError(f"git archive failed ({archive_proc.returncode}): {archive_err.decode('utf-8', 'replace')}")
        if extract_proc.returncode != 0:
            raise RuntimeError(f"tar extract failed ({extract_proc.returncode}): {extract_err.decode('utf-8', 'replace')}")

        shutil.copy2(STARTER_SPEC, dest / "SPEC.md")

        def git(*args: str) -> str:
            return _run(["git", "-C", str(dest), *args])

        git("init", "-b", "main")
        git("config", "user.email", "bench-init@example.test")
        git("config", "user.name", "Benchmark Init")
        git("add", "-A")
        git("commit", "-m", f"chore: initial OpenRayneo baseline snapshot ({BASE_COMMIT_SHORT}) with SPEC.md")

        remotes = git("remote", "-v")
        if remotes:
            raise RuntimeError(f"Contamination guard: unexpected git remotes in {dest}: {remotes}")
        if (dest / "holdout").exists():
            raise RuntimeError(f"Contamination guard: holdout/ exists in {dest}")
        if (dest / "linux" / "contrib" / "desktop-glue" / "agy_session.py").exists():
            raise RuntimeError(f"Contamination guard: Component 3 files leaked into starter tree {dest}")
        return git("rev-parse", "HEAD")
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a fresh git repo for pilot-03-openrayneo-remote.")
    parser.add_argument("--dest", type=Path, required=True, help="Target directory (must not exist).")
    parser.add_argument(
        "--source-repo",
        type=Path,
        default=None,
        help="Optional local OpenRayneo git checkout containing 0f8fd8d (defaults to $OPENRAYNEO_REPO, ../OpenRayneo, or public GitHub cache).",
    )
    parser.add_argument(
        "--upstream-url",
        default=DEFAULT_UPSTREAM_URL,
        help=f"Git URL used when cloning/caching 0f8fd8d (default: {DEFAULT_UPSTREAM_URL}).",
    )
    args = parser.parse_args(argv)
    base_sha = init_repo(args.dest, source_repo=args.source_repo, upstream_url=args.upstream_url)
    print(json.dumps({"dest": str(args.dest.resolve()), "base_sha": base_sha}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
