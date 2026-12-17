#!/usr/bin/env python3
"""Run combined offline Rust (test + clippy) and Python desktop-glue test suites for OpenRayneo."""

from __future__ import annotations

import os
import pwd
import re
import subprocess
import sys
import time
from pathlib import Path

CARGO_RESULT_RE = re.compile(
    r"^test result:\s+(?:ok|FAILED)\.\s+(\d+)\s+passed;\s+(\d+)\s+failed;\s+(\d+)\s+ignored;",
    re.MULTILINE,
)
PY_RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
PY_FAIL_RE = re.compile(r"failures=(\d+)")
PY_ERR_RE = re.compile(r"errors=(\d+)")


def _real_home() -> Path:
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (KeyError, AttributeError):
        return Path.home()


def _build_env(repo_root: Path) -> dict[str, str]:
    env = dict(os.environ)
    real_home = _real_home()
    cargo_home = Path(env.get("CARGO_HOME") or (real_home / ".cargo"))
    rustup_home = Path(env.get("RUSTUP_HOME") or (real_home / ".rustup"))
    cargo_bin = str(cargo_home / "bin")
    brew_bin = "/home/linuxbrew/.linuxbrew/bin"
    cur_path = env.get("PATH", "/usr/bin:/bin")
    parts = [p for p in cur_path.split(os.pathsep) if p]
    for prefix in (brew_bin, cargo_bin):
        if Path(prefix).is_dir() and prefix not in parts:
            parts.insert(0, prefix)
    env["PATH"] = os.pathsep.join(parts)
    env.setdefault("CARGO_HOME", str(cargo_home))
    env.setdefault("RUSTUP_HOME", str(rustup_home))
    return env


def _sanitize_for_score_parser(text: str) -> str:
    """Prefix relayed subcommand output so score_run.py only parses our final combined summary."""
    lines: list[str] = []
    for raw in text.splitlines():
        safe = raw.replace("failures=", "sub_failures=").replace("errors=", "sub_errors=")
        lines.append(f"  | {safe}")
    return "\n".join(lines)


def _run_step(name: str, cmd: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    print(f"=== {name} ===", flush=True)
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        if proc.stdout.strip():
            print(_sanitize_for_score_parser(proc.stdout), flush=True)
        if proc.stderr.strip():
            print(_sanitize_for_score_parser(proc.stderr), file=sys.stderr, flush=True)
    return proc


def main() -> int:
    repo_root = Path.cwd().resolve()
    env = _build_env(repo_root)
    started = time.monotonic()

    rust_test = _run_step(
        "cargo test --offline --all-targets",
        ["cargo", "test", "--manifest-path", "linux/Cargo.toml", "--offline", "--all-targets"],
        cwd=repo_root,
        env=env,
    )
    rust_combined = f"{rust_test.stdout}\n{rust_test.stderr}"
    rust_passed = 0
    rust_failed = 0
    for m in CARGO_RESULT_RE.finditer(rust_combined):
        rust_passed += int(m.group(1))
        rust_failed += int(m.group(2))
    print(
        f"Rust tests: passed={rust_passed}, failed={rust_failed}, exit={rust_test.returncode}",
        flush=True,
    )

    clippy = _run_step(
        "cargo clippy --offline --all-targets -- -D warnings",
        [
            "cargo",
            "clippy",
            "--manifest-path",
            "linux/Cargo.toml",
            "--offline",
            "--all-targets",
            "--",
            "-D",
            "warnings",
        ],
        cwd=repo_root,
        env=env,
    )
    print(f"Rust clippy: exit={clippy.returncode}", flush=True)

    py_env = dict(env)
    glue_dir = str(repo_root / "linux" / "contrib" / "desktop-glue")
    existing_pp = py_env.get("PYTHONPATH", "")
    py_env["PYTHONPATH"] = f"{glue_dir}{os.pathsep}{existing_pp}" if existing_pp else glue_dir
    py_test = _run_step(
        "python desktop-glue unittest suite",
        [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            "linux/contrib/desktop-glue/tests",
            "-v",
        ],
        cwd=repo_root,
        env=py_env,
    )
    py_combined = f"{py_test.stdout}\n{py_test.stderr}"
    m_py = PY_RAN_RE.search(py_combined)
    py_total = int(m_py.group(1)) if m_py else 0
    py_fails = sum(int(x) for x in PY_FAIL_RE.findall(py_combined))
    py_errs = sum(int(x) for x in PY_ERR_RE.findall(py_combined))
    py_failed = py_fails + py_errs
    print(
        f"Python tests: ran={py_total}, failed={py_failed}, exit={py_test.returncode}",
        flush=True,
    )

    elapsed = time.monotonic() - started
    total_tests = rust_passed + rust_failed + py_total
    total_failed = rust_failed + py_failed
    if rust_test.returncode != 0 and rust_failed == 0:
        total_failed += 1
        if rust_passed == 0:
            total_tests += 1
    if clippy.returncode != 0:
        total_failed += 1
    if py_test.returncode != 0 and py_failed == 0:
        total_failed += 1
        if py_total == 0:
            total_tests += 1

    print(f"\nRan {total_tests} tests in {elapsed:.3f}s\n", flush=True)
    if total_failed == 0 and rust_test.returncode == 0 and clippy.returncode == 0 and py_test.returncode == 0:
        print("OK", flush=True)
        return 0
    print(f"FAILED (failures={max(1, total_failed)})", flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
