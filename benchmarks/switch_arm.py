#!/usr/bin/env python3
"""Switch installed pstack plugin cleanly between Control, Treatment, or ablation git refs."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.lib.common import hash_directory_tree, measure_plugin_tree

ARM_DEFAULT_REFS: dict[str, str] = {
    "control": "feat/pstack-antigravity",
    "treatment": "feat/agentos-extract",
}

DEFAULT_INSTALL_DIR = Path.home() / ".gemini" / "config" / "plugins" / "pstack"
DEFAULT_MANIFEST_PATH = REPO_ROOT / "benchmarks" / "results" / "active-arm.json"


def _paths_overlap(a: Path, b: Path) -> bool:
    ra = a.resolve(strict=False)
    rb = b.resolve(strict=False)
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


def _git_output(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".arm-manifest-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def switch_arm(
    arm: str,
    *,
    ref: str | None = None,
    repo_root: Path = REPO_ROOT,
    install_dir: Path = DEFAULT_INSTALL_DIR,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    source: Path | None = None,
    validate: bool = True,
    agy_bin: str | None = None,
) -> dict[str, Any]:
    """Build and install `ref` from a temporary detached worktree and record active-arm manifest."""
    if arm == "custom":
        if not ref:
            raise ValueError("--ref is required when --arm custom")
        target_ref = ref
    elif arm in ARM_DEFAULT_REFS:
        target_ref = ref or ARM_DEFAULT_REFS[arm]
    else:
        raise ValueError(f"Unknown arm {arm!r}; expected one of control, treatment, custom")

    if _paths_overlap(install_dir, repo_root):
        raise ValueError(f"Refusing install_dir overlapping repo_root: {install_dir}")
    if _paths_overlap(manifest_path, install_dir):
        raise ValueError(f"Refusing manifest_path inside install_dir: {manifest_path}")

    git_sha = _git_output(repo_root, "rev-parse", "--verify", f"{target_ref}^{{commit}}")

    with tempfile.TemporaryDirectory(prefix="pstack-arm-switch-") as tmp:
        tmp_path = Path(tmp)
        worktree_dir = tmp_path / "wt"
        dist_dir = tmp_path / "dist"
        worktree_added = False
        try:
            _git_output(repo_root, "worktree", "add", "--detach", str(worktree_dir), git_sha)
            worktree_added = True

            builder = worktree_dir / "scripts" / "build-pstack.py"
            if not builder.is_file():
                raise RuntimeError(f"Ref {target_ref} ({git_sha}) missing scripts/build-pstack.py")

            cmd = [
                sys.executable,
                str(builder),
                "--out",
                str(dist_dir),
                "--install",
                "--install-dir",
                str(install_dir),
            ]
            if source is not None:
                cmd.extend(["--source", str(source)])
            if not validate:
                cmd.append("--no-validate")
            if agy_bin is not None:
                cmd.extend(["--agy-bin", agy_bin])

            proc = subprocess.run(cmd, cwd=str(worktree_dir), capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip()
                raise RuntimeError(
                    f"build-pstack.py failed for {arm} ({target_ref} @ {git_sha[:7]}): {detail}"
                )
        finally:
            if worktree_added:
                subprocess.run(
                    ["git", "-C", str(repo_root), "worktree", "remove", "--force", str(worktree_dir)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                subprocess.run(
                    ["git", "-C", str(repo_root), "worktree", "prune"],
                    capture_output=True,
                    text=True,
                    check=False,
                )

    tree_metrics = measure_plugin_tree(install_dir)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "switched_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "arm": arm,
        "git_ref": target_ref,
        "git_sha": git_sha,
        "install_dir": str(install_dir.resolve()),
        **tree_metrics,
    }
    _atomic_write_json(manifest_path, manifest)
    return manifest


def verify_active_arm(
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    install_dir: Path | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Verify the installed plugin directory matches the recorded active-arm manifest."""
    if not manifest_path.is_file():
        return False, {"error": f"Manifest not found: {manifest_path}", "drift_detected": True}

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, {"error": f"Invalid manifest: {exc}", "drift_detected": True}

    if not isinstance(manifest, dict):
        return False, {"error": "Invalid manifest: expected JSON object", "drift_detected": True}

    raw_install_dir = manifest.get("install_dir")
    if install_dir is not None:
        target_dir: Path | None = install_dir
    elif isinstance(raw_install_dir, str) and raw_install_dir.strip():
        target_dir = Path(raw_install_dir)
    else:
        target_dir = None

    expected_sha = manifest.get("installed_sha256")
    if not expected_sha or target_dir is None or not target_dir.is_dir():
        return False, {
            **manifest,
            "current_sha256": None,
            "drift_detected": True,
            "error": f"Install dir missing or manifest incomplete: {target_dir}",
        }

    try:
        current_sha = hash_directory_tree(target_dir)
    except (OSError, ValueError) as exc:
        return False, {
            **manifest,
            "current_sha256": None,
            "drift_detected": True,
            "error": str(exc),
        }

    drift = current_sha != expected_sha
    return (not drift), {
        **manifest,
        "current_sha256": current_sha,
        "drift_detected": drift,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install Control, Treatment, or custom ablation pstack arm from a detached worktree."
    )
    parser.add_argument("--arm", choices=["control", "treatment", "custom"], default=None)
    parser.add_argument("--ref", default=None, help="Git ref/SHA override (required for --arm custom).")
    parser.add_argument("--status", action="store_true", help="Verify installed plugin matches active-arm.json.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--install-dir", type=Path, default=None)
    parser.add_argument("--manifest-out", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--source", type=Path, default=None, help="Upstream pstack source override.")
    parser.add_argument("--no-validate", action="store_true", help="Skip agy plugin validate --strict.")
    parser.add_argument("--agy-bin", default=None, help="Path to agy binary.")
    args = parser.parse_args(argv)

    if args.status:
        ok, info = verify_active_arm(args.manifest_out, install_dir=args.install_dir)
        print(json.dumps(info, indent=2, sort_keys=True))
        return 0 if ok else 1

    if not args.arm:
        parser.error("Provide either --arm {control,treatment,custom} or --status")

    manifest = switch_arm(
        args.arm,
        ref=args.ref,
        repo_root=args.repo_root,
        install_dir=args.install_dir or DEFAULT_INSTALL_DIR,
        manifest_path=args.manifest_out,
        source=args.source,
        validate=not args.no_validate,
        agy_bin=args.agy_bin,
    )
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
