#!/usr/bin/env python3
"""Idempotent scaffolder for the private pstack-evolve memory repo, global rule, and dreaming sidecar.

Safety invariants:
- Never overwrites existing user Markdown files in the memory repo.
- Refuses symlinks at target paths and every parent segment created or inspected.
- Enforces <= 500-byte hard cap on ~/.gemini/config/rules/pstack-memory.md.
- Never writes ~/.gemini/config/config.json (reads it read-only to warn on orphan sidecar entries).
- Uses atomic temp-file + fsync + os.replace writes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import zoneinfo
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SIDECAR_SLUG = "pstack-evolve-dream"
POINTER_RULE_MAX_BYTES = 500
DEFAULT_PROJECTS_ROOT = Path.home() / "Projects"
DEFAULT_MEMORY_DIR = Path(
    os.environ.get("PSTACK_MEMORY_DIR", str(DEFAULT_PROJECTS_ROOT / ".pstack-evolve" / "memory"))
)
DEFAULT_RULE_PATH = Path.home() / ".gemini" / "config" / "rules" / "pstack-memory.md"
DEFAULT_SIDECAR_DIR = Path.home() / ".gemini" / "config" / "sidecars" / SIDECAR_SLUG
DEFAULT_CONFIG_PATH = Path.home() / ".gemini" / "config" / "config.json"
DEFAULT_PLUGIN_DIR = Path.home() / ".gemini" / "config" / "plugins" / "pstack-evolve"
DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "schema" / "templates"
DEFAULT_CRON = "0 23 * * *"

MEMORY_SUBDIRS = (
    "people",
    "projects",
    "handoffs",
    "proposed",
    "proposed/archive",
    "metrics",
    "reports",
    "skills",
    "evals",
)
CORE_TEMPLATES = (
    "README.md",
    "me.md",
    "voice.md",
    "facts.md",
    "decisions.md",
    "taste.md",
    "inbox.md",
)
DEFAULT_GITIGNORE = ".DS_Store\n*.tmp\n*.bak\neval-runs/\n__pycache__/\n"
_CRON_TOKEN_RE = re.compile(r"^[0-9*,/\-A-Za-z]+$")


def _reject_symlink_chain(path: Path) -> None:
    """Reject path or any existing ancestor component that is a symlink."""
    expanded = Path(os.path.abspath(os.path.expanduser(path)))
    cur = Path(expanded.anchor)
    for part in expanded.parts[1:]:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ValueError(f"cannot inspect path {cur}: {exc}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"refusing symlink in path chain: {cur}")


def _ensure_dir_nofollow(path: Path) -> None:
    _reject_symlink_chain(path)
    if path.exists():
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"path is not a real directory: {path}")
        return
    path.mkdir(parents=True, exist_ok=True)
    _reject_symlink_chain(path)


def _atomic_write_text(dest: Path, text: str, mode: int = 0o644) -> None:
    _ensure_dir_nofollow(dest.parent)
    if dest.is_symlink():
        raise ValueError(f"refusing to overwrite symlink: {dest}")
    raw = text.encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.tmp-", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def detect_host_timezone() -> str:
    """Detect the host's IANA timezone name, falling back to UTC."""
    tz_env = os.environ.get("TZ", "").strip().lstrip(":")
    if tz_env:
        try:
            zoneinfo.ZoneInfo(tz_env)
            return tz_env
        except (zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError):
            pass

    localtime = Path("/etc/localtime")
    try:
        resolved = str(localtime.resolve())
        marker = "/zoneinfo/"
        if marker in resolved:
            candidate = resolved.split(marker, 1)[1].strip("/")
            if candidate:
                zoneinfo.ZoneInfo(candidate)
                return candidate
    except (OSError, zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError):
        pass

    etc_tz = Path("/etc/timezone")
    try:
        if etc_tz.is_file():
            candidate = etc_tz.read_text(encoding="utf-8").strip()
            if candidate:
                zoneinfo.ZoneInfo(candidate)
                return candidate
    except (OSError, zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError):
        pass

    return "UTC"


def _validate_tz_and_cron(tz: str, cron: str) -> None:
    if not tz or any(ch.isspace() for ch in tz):
        raise ValueError(f"invalid timezone: {tz!r}")
    try:
        zoneinfo.ZoneInfo(tz)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"unrecognized IANA timezone: {tz!r}") from exc
    fields = cron.strip().split()
    if len(fields) != 5 or not all(_CRON_TOKEN_RE.match(f) for f in fields):
        raise ValueError(f"expected strict 5-field cron expression, got: {cron!r}")


def render_pointer_rule(memory_dir: Path, projects_root: Path) -> str:
    """Render <= 500 B global pointer rule linking ~/Projects/* workspaces to private memory."""
    mem = str(Path(os.path.abspath(os.path.expanduser(memory_dir))))
    proot = str(Path(os.path.abspath(os.path.expanduser(projects_root))))
    text = (
        "# Workspace Memory (pstack-evolve)\n\n"
        f"Private memory: `{mem}` (scope: `{proot}`).\n"
        "- Read `me.md`, `voice.md`, `facts.md`, `taste.md`, `projects/<repo>.md` **on demand** only when relevant.\n"
        "- Append `YYYY-MM-DD` facts; flag conflicts instead of deleting; keep files <=80 lines.\n"
        "- Never copy private memory into public repos or push publicly. Ask before irreversible actions.\n"
    )
    if len(text.encode("utf-8")) > POINTER_RULE_MAX_BYTES:
        # Compact fallback if user has an unusually deep custom path
        text = (
            "# Workspace Memory\n\n"
            f"Memory: `{mem}`.\n"
            "- Read `me.md`, `voice.md`, `facts.md`, `taste.md`, `projects/<repo>.md` on demand.\n"
            "- Append dated facts; keep <=80 lines; never leak to public repos; ask before irreversible actions.\n"
        )
    if len(text.encode("utf-8")) > POINTER_RULE_MAX_BYTES:
        raise ValueError(
            f"pointer rule exceeds {POINTER_RULE_MAX_BYTES} bytes ({len(text.encode('utf-8'))} B)"
        )
    return text


def build_dream_sidecar_config(
    memory_dir: Path,
    plugin_dir: Path,
    projects_root: Path,
    tz: str,
    cron: str = DEFAULT_CRON,
) -> dict[str, Any]:
    """Build an Antigravity builtin schedule sidecar.json passing /routine-healthcheck."""
    _validate_tz_and_cron(tz, cron)
    mem_abs = Path(os.path.abspath(os.path.expanduser(memory_dir)))
    plug_abs = Path(os.path.abspath(os.path.expanduser(plugin_dir)))
    proot_abs = Path(os.path.abspath(os.path.expanduser(projects_root)))

    dream_skill = plug_abs / "skills" / "dream" / "SKILL.md"
    dream_scan = plug_abs / "skills" / "dream" / "scripts" / "dream_scan.py"
    telemetry_path = mem_abs / "metrics" / "daily_telemetry.jsonl"
    proposed_dir = mem_abs / "proposed"
    metrics_dir = mem_abs / "metrics"

    prompt = (
        f"Read {dream_skill} and follow it strictly. "
        f"Run `python3 {dream_scan} --projects-root {proot_abs} --memory-dir {mem_abs} "
        f"--hours 24 --append-telemetry {telemetry_path} --format json`, "
        f"draft at most 3 high-signal proposals into {proposed_dir}/YYYY-MM-DD.md "
        f"(never editing live memory files, skills, or rules), and finish with "
        f"`python3 {dream_scan} --log-run ok` (or `noop` when 0 proposals qualify)."
    )

    return {
        "display_name": "pstack-evolve Nightly Dreaming",
        "builtin": "schedule",
        "restart_policy": "always",
        "args": [
            f"CRON_TZ={tz} {cron.strip()}",
            "agentapi",
            "new-conversation",
            "--",
            prompt,
        ],
        "agent_permissions": {
            "workspace_uris": [mem_abs.as_uri()],
            "access_grants": [
                f"read_file({dream_skill})",
                f"read_file({mem_abs})",
                f"write_file({proposed_dir})",
                f"write_file({metrics_dir})",
                f"command(python3 {dream_scan})",
            ],
        },
    }


def _check_orphan_config_entry(config_path: Path, slug: str) -> bool:
    """Read-only check whether config.json already contains an entry for slug."""
    try:
        st = os.lstat(config_path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    sidecars = data.get("sidecars") if isinstance(data, dict) else None
    return isinstance(sidecars, dict) and slug in sidecars


def _ensure_git_repo(memory_dir: Path) -> bool:
    """Initialize private git repo on branch `main` with an initial local commit if absent."""
    if (memory_dir / ".git").exists():
        return False
    subprocess.run(
        ["git", "-C", str(memory_dir), "init", "-b", "main"],
        check=True,
        capture_output=True,
        text=True,
    )
    # Ensure git identity exists locally (preferring user's configured identity if present)
    env = dict(os.environ)
    for key, fallback in (("user.name", "pstack-evolve"), ("user.email", "pstack-evolve@local")):
        probe = subprocess.run(
            ["git", "-C", str(memory_dir), "config", "--get", key],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode != 0 or not probe.stdout.strip():
            subprocess.run(
                ["git", "-C", str(memory_dir), "config", key, fallback],
                check=True,
                capture_output=True,
                text=True,
            )
    subprocess.run(
        ["git", "-C", str(memory_dir), "add", "-A"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    subprocess.run(
        ["git", "-C", str(memory_dir), "commit", "-m", "chore(memory): initialize private pstack-evolve memory"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return True


def _seed_project_cards(
    memory_dir: Path,
    projects_root: Path,
    template_path: Path,
    today: str,
) -> list[str]:
    seeded: list[str] = []
    if not projects_root.is_dir() or projects_root.is_symlink():
        return seeded
    tpl = template_path.read_text(encoding="utf-8")
    for child in sorted(projects_root.iterdir()):
        name = child.name
        if name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        if not (child / ".git").exists():
            continue
        dest = memory_dir / "projects" / f"{name}.md"
        if dest.exists() or dest.is_symlink():
            continue
        rendered = (
            tpl.replace("{{PROJECT_NAME}}", name)
            .replace("{{PROJECT_PATH}}", str(child.resolve()))
            .replace("{{DATE}}", today)
        )
        _atomic_write_text(dest, rendered, mode=0o644)
        seeded.append(name)
    return seeded


def init_memory_repo(
    memory_dir: Path = DEFAULT_MEMORY_DIR,
    *,
    projects_root: Path = DEFAULT_PROJECTS_ROOT,
    templates_dir: Path = DEFAULT_TEMPLATES_DIR,
    seed_projects: bool = False,
    write_rule: bool = False,
    rule_path: Path = DEFAULT_RULE_PATH,
    write_sidecar: bool = False,
    sidecar_dir: Path = DEFAULT_SIDECAR_DIR,
    config_path: Path = DEFAULT_CONFIG_PATH,
    plugin_dir: Path = DEFAULT_PLUGIN_DIR,
    tz: str | None = None,
    cron: str = DEFAULT_CRON,
) -> dict[str, Any]:
    mem_abs = Path(os.path.abspath(os.path.expanduser(memory_dir)))
    proot_abs = Path(os.path.abspath(os.path.expanduser(projects_root)))
    _ensure_dir_nofollow(mem_abs)

    created_dirs: list[str] = []
    for rel in MEMORY_SUBDIRS:
        sub = mem_abs / rel
        if not sub.exists():
            created_dirs.append(rel)
        _ensure_dir_nofollow(sub)

    created_files: list[str] = []
    gitignore = mem_abs / ".gitignore"
    if not gitignore.exists():
        _atomic_write_text(gitignore, DEFAULT_GITIGNORE, mode=0o644)
        created_files.append(".gitignore")

    for name in CORE_TEMPLATES:
        dest = mem_abs / name
        if dest.is_symlink():
            raise ValueError(f"refusing symlink inside memory repo: {dest}")
        if not dest.exists():
            src = templates_dir / name
            _atomic_write_text(dest, src.read_text(encoding="utf-8"), mode=0o644)
            created_files.append(name)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    seeded_projects: list[str] = []
    if seed_projects:
        seeded_projects = _seed_project_cards(
            mem_abs, proot_abs, templates_dir / "project-template.md", today
        )

    git_initialized = _ensure_git_repo(mem_abs)

    rule_bytes: int | None = None
    rule_written = False
    if write_rule:
        rule_text = render_pointer_rule(mem_abs, proot_abs)
        _atomic_write_text(rule_path, rule_text, mode=0o600)
        rule_bytes = len(rule_text.encode("utf-8"))
        rule_written = True

    sidecar_written = False
    sidecar_path: Path | None = None
    orphan_config_entry = False
    resolved_tz = tz or detect_host_timezone()
    if write_sidecar:
        orphan_config_entry = _check_orphan_config_entry(config_path, SIDECAR_SLUG)
        sc_cfg = build_dream_sidecar_config(
            memory_dir=mem_abs,
            plugin_dir=plugin_dir,
            projects_root=proot_abs,
            tz=resolved_tz,
            cron=cron,
        )
        sidecar_path = Path(os.path.abspath(os.path.expanduser(sidecar_dir))) / "sidecar.json"
        _atomic_write_text(sidecar_path, json.dumps(sc_cfg, indent=2) + "\n", mode=0o644)
        sidecar_written = True

    return {
        "memory_dir": str(mem_abs),
        "projects_root": str(proot_abs),
        "created_dirs": created_dirs,
        "created_files": created_files,
        "seeded_projects": seeded_projects,
        "git_initialized": git_initialized,
        "rule_written": rule_written,
        "rule_path": str(rule_path) if rule_written else None,
        "rule_bytes": rule_bytes,
        "sidecar_written": sidecar_written,
        "sidecar_path": str(sidecar_path) if sidecar_path else None,
        "timezone": resolved_tz,
        "orphan_config_entry": orphan_config_entry,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotently initialize the private pstack-evolve memory repo, global rule, and dreaming sidecar."
    )
    parser.add_argument("--dir", type=Path, default=DEFAULT_MEMORY_DIR, help="Private memory repo path.")
    parser.add_argument("--projects-root", type=Path, default=DEFAULT_PROJECTS_ROOT, help="Workspace projects root.")
    parser.add_argument("--templates-dir", type=Path, default=DEFAULT_TEMPLATES_DIR)
    parser.add_argument("--seed-projects", action="store_true", help="Seed missing projects/<repo>.md cards for git repos under --projects-root.")
    parser.add_argument("--write-rule", action="store_true", help="Atomically write ~/.gemini/config/rules/pstack-memory.md (<=500 B).")
    parser.add_argument("--rule-path", type=Path, default=DEFAULT_RULE_PATH)
    parser.add_argument("--write-sidecar", action="store_true", help="Atomically write ~/.gemini/config/sidecars/pstack-evolve-dream/sidecar.json.")
    parser.add_argument("--sidecar-dir", type=Path, default=DEFAULT_SIDECAR_DIR)
    parser.add_argument("--config-path", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--plugin-dir", type=Path, default=DEFAULT_PLUGIN_DIR)
    parser.add_argument("--tz", default=None, help="IANA timezone (default: host timezone).")
    parser.add_argument("--cron", default=DEFAULT_CRON, help="Strict 5-field cron schedule (default: '0 23 * * *').")
    args = parser.parse_args(argv)

    try:
        res = init_memory_repo(
            memory_dir=args.dir,
            projects_root=args.projects_root,
            templates_dir=args.templates_dir,
            seed_projects=args.seed_projects,
            write_rule=args.write_rule,
            rule_path=args.rule_path,
            write_sidecar=args.write_sidecar,
            sidecar_dir=args.sidecar_dir,
            config_path=args.config_path,
            plugin_dir=args.plugin_dir,
            tz=args.tz,
            cron=args.cron,
        )
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"init_memory: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
