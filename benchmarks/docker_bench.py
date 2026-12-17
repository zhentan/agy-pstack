#!/usr/bin/env python3
"""Run isolated, parallelizable pstack benchmarks inside disposable Docker containers.

Zero host mutation:
- Never modifies host ~/.gemini/config/plugins/pstack/ or ~/.gemini/config/rules/pstack-models.md.
- Never mounts task holdout/ directories or private workspace memory (unless --memory-dir is passed).
- Supports personal subscriptions (zero API keys) via `--auth-mode oauth-volume` (default:
  one-time `auth-init` into Docker volume `agy-bench-auth`, using Antigravity's native container
  file-based token storage + read-only Codex snapshot), plus `--auth-mode api-key` for CI/OSS.
- Exports container brain/ transcripts into `<out-dir>/app_data/brain/` and scrubs all temporary
  auth files in `finally:` so credentials never remain on disk under benchmarks/results/.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from benchmarks.lib.common import lint_arm_blind_label, lint_prompt, render_task_prompt
from benchmarks.score_run import score_run
from benchmarks.switch_arm import switch_arm

DEFAULT_IMAGE = "agy-pstack-bench:latest"
DEFAULT_AUTH_VOLUME = "agy-bench-auth"
DOCKERFILE_DIR = BENCH_DIR / "docker"

ZERO_CLAUDE_MODELS_MD = """---
trigger: always_on
description: pstack per-role model choices for Antigravity (symmetric Gemini + Codex benchmark profile)
---
# Symmetric Gemini + Codex benchmark model configuration.
# defaults: agy-1
# budget: large (unlimited)
feature, refactoring: gemini-4-neon-xhigh
bug-fix: gemini-4-neon-xhigh
perf-issue: gemini-4-neon-xhigh
hillclimb: gemini-4-neon-xhigh
judgment and prose: gemini-4-neon-xhigh
swarm workers: gemini-4-neon-xhigh
arena runners: gemini-4-neon-xhigh, codex:gpt-6.2-astra:xhigh
arena cross-judge pool: gemini-4-neon-xhigh, codex:gpt-6.2-astra:xhigh
interrogate reviewers: gemini-4-neon-xhigh, codex:gpt-6.2-astra:xhigh
loop-exit arbiter: gemini-4-neon-xhigh
"""

THREE_VENDOR_MODELS_MD = """---
trigger: always_on
description: pstack per-role model choices for Antigravity (3-vendor benchmark profile)
---
# 3-vendor benchmark model configuration (Claude + Gemini + Codex).
# defaults: agy-1
# budget: large (unlimited)
feature, refactoring: claude-opus-5-5-high
bug-fix: claude-opus-5-5-high
perf-issue: claude-opus-5-5-high
hillclimb: claude-opus-5-5-high
judgment and prose: claude-opus-5-5-high
swarm workers: claude-opus-5-5-high
arena runners: claude-opus-5-5-high, gemini-4-neon-xhigh, codex:gpt-6.2-astra:xhigh
arena cross-judge pool: claude-opus-5-5-high, gemini-4-neon-xhigh, codex:gpt-6.2-astra:xhigh
interrogate reviewers: claude-opus-5-5-high, gemini-4-neon-xhigh, codex:gpt-6.2-astra:xhigh
loop-exit arbiter: gemini-4-neon-xhigh
"""


def render_pstack_models(profile: str, *, host_models_path: Path | None = None) -> str:
    if profile == "zero-claude":
        return ZERO_CLAUDE_MODELS_MD
    if profile == "3-vendor":
        return THREE_VENDOR_MODELS_MD
    if profile == "host":
        src = host_models_path or (Path.home() / ".gemini" / "config" / "rules" / "pstack-models.md")
        if not src.is_file():
            raise FileNotFoundError(f"Host pstack-models.md not found: {src}")
        return src.read_text(encoding="utf-8")
    raise ValueError(f"Unknown models profile {profile!r}; expected zero-claude, 3-vendor, or host")


def build_container_settings(*, auth_mode: str, container_repo: str) -> dict[str, Any]:
    """Generate Antigravity CLI settings.json for a disposable benchmark container."""
    cfg: dict[str, Any] = {
        "agentMode": "accept-edits",
        "toolPermission": "always-proceed",
        "artifactReviewPolicy": "always-proceed",
        "trustedWorkspaces": [container_repo],
        "permissions": {
            "deny": [
                "write_file(/usr/local/bin/agy)",
                "write_file(/usr/local/bin/codex)",
                "command(git push)",
            ]
        },
    }
    if auth_mode == "api-key":
        cfg["modelProvider"] = "gemini"
    return cfg


def parse_stream_json(text: str) -> dict[str, Any]:
    """Extract conversation_id, terminal status, duration_seconds, and usage from agy stream-json output."""
    cid = ""
    status = "UNKNOWN"
    duration_s: float | None = None
    num_turns: int | None = None
    usage: dict[str, Any] = {}
    error = ""
    for raw in text.splitlines():
        s = raw.strip()
        if not s or not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("conversation_id") and not cid:
            cid = str(obj["conversation_id"])
        ev = obj.get("event")
        if ev == "result" and isinstance(obj.get("result"), dict):
            res = obj["result"]
            cid = str(res.get("conversation_id") or cid)
            status = str(res.get("status") or status)
            if res.get("duration_seconds") is not None:
                duration_s = float(res["duration_seconds"])
            if res.get("num_turns") is not None:
                num_turns = int(res["num_turns"])
            if isinstance(res.get("usage"), dict):
                usage = res["usage"]
            if res.get("error"):
                error = str(res["error"])
        elif "status" in obj and "response" in obj and ev is None:
            # Also tolerate single-object --output-format json
            cid = str(obj.get("conversation_id") or cid)
            status = str(obj.get("status") or status)
            if obj.get("duration_seconds") is not None:
                duration_s = float(obj["duration_seconds"])
            if obj.get("num_turns") is not None:
                num_turns = int(obj["num_turns"])
            if isinstance(obj.get("usage"), dict):
                usage = obj["usage"]
            if obj.get("error"):
                error = str(obj["error"])
    return {
        "conversation_id": cid,
        "status": status,
        "duration_seconds": duration_s,
        "num_turns": num_turns,
        "usage": usage,
        "error": error,
    }


CONTAINER_CODEX_CONFIG_TOML = """cli_auth_credentials_store = "file"
forced_login_method = "chatgpt"
model = "gpt-6.2-astra"
model_reasoning_effort = "xhigh"
"""

CODEX_ACCOUNT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$", re.ASCII)
UMASK_RE = re.compile(r"^[0-7]{3,4}$", re.ASCII)
_PROC_UMASK_RE = re.compile(r"^Umask:\s*([0-7]{3,4})\s*$", re.MULTILINE)
_UMASK_LOCK = threading.Lock()


def resolve_container_umask(
    explicit: str | int | None = None,
    *,
    proc_status_path: Path | None = None,
) -> str:
    """Return a validated 4-digit octal umask string, defaulting to the host process umask."""
    if explicit is not None:
        if isinstance(explicit, bool):
            raise ValueError(f"Invalid container_umask: {explicit!r}")
        if isinstance(explicit, int):
            if not (0 <= explicit <= 0o777):
                raise ValueError(f"Invalid container_umask integer: {explicit!r}")
            return f"{explicit:04o}"
        raw = str(explicit).strip()
        if not UMASK_RE.fullmatch(raw):
            raise ValueError(f"Invalid container_umask {explicit!r}; expected 3-4 octal digits (e.g. '0002')")
        val = int(raw, 8)
        if not (0 <= val <= 0o777):
            raise ValueError(f"Invalid container_umask octal range: {explicit!r}")
        return f"{val:04o}"

    status_path = proc_status_path or Path("/proc/self/status")
    try:
        m = _PROC_UMASK_RE.search(status_path.read_text(encoding="utf-8", errors="ignore"))
        if m:
            return f"{int(m.group(1), 8):04o}"
    except OSError:
        pass

    with _UMASK_LOCK:
        cur = os.umask(0o002)
        os.umask(cur)
    return f"{cur:04o}"


def _resolve_binary(explicit: Path | None, name: str, fallbacks: Sequence[Path]) -> Path:
    if explicit is not None:
        p = explicit.expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Missing binary for {name}: {explicit}")
        return p
    found = shutil.which(name)
    if found:
        return Path(found).resolve()
    for fb in fallbacks:
        if fb.is_file():
            return fb.resolve()
    raise FileNotFoundError(f"Could not locate {name!r} binary on host")


def _resolve_codex_binary(explicit: Path | None = None) -> Path | None:
    """Resolve the real Codex CLI binary, skipping codex-account PATH shims."""
    if explicit is not None:
        p = explicit.expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Missing binary for codex: {explicit}")
        return p
    candidates: list[Path] = []
    for directory in os.get_exec_path():
        found = shutil.which("codex", path=directory or ".")
        if found:
            candidates.append(Path(found))
    candidates.extend(
        [
            Path("/home/linuxbrew/.linuxbrew/bin/codex"),
            Path.home() / ".local" / "bin" / "codex",
        ]
    )
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if not resolved.is_file() or resolved.name == "codex-account":
            continue
        return resolved
    return None


def resolve_host_codex_dir(
    *,
    explicit_dir: Path | None = None,
    codex_account: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    codex_account_bin: Path | None = None,
) -> tuple[Path | None, str]:
    """Resolve host Codex credentials dir (read-only): explicit -> --codex-account -> CODEX_HOME -> codex-account active -> ~/.codex."""
    active_env = os.environ if env is None else env
    home_dir = (home or Path.home()).expanduser()

    if explicit_dir is not None:
        p = Path(explicit_dir).expanduser()
        if p.is_symlink() or not p.is_dir():
            raise ValueError(f"Invalid or symlinked --codex-dir: {explicit_dir}")
        return p.resolve(), f"explicit:{p.name}"

    def _find_codex_account_cli() -> Path | None:
        if codex_account_bin is not None:
            p = Path(codex_account_bin).expanduser()
            return p.resolve() if p.is_file() else None
        found = shutil.which("codex-account", path=active_env.get("PATH"))
        if found:
            return Path(found).resolve()
        fb = home_dir / ".local" / "bin" / "codex-account"
        return fb.resolve() if fb.is_file() else None

    if codex_account is not None:
        if not CODEX_ACCOUNT_NAME_RE.fullmatch(codex_account):
            raise ValueError(f"Invalid --codex-account profile name: {codex_account!r}")
        cli = _find_codex_account_cli()
        if cli is None:
            raise FileNotFoundError(
                f"codex-account CLI not found while resolving --codex-account {codex_account!r}"
            )
        proc = subprocess.run(
            [str(cli), "path", codex_account],
            env=dict(active_env, HOME=str(home_dir)),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"codex-account path {codex_account!r} failed: {(proc.stderr or proc.stdout).strip()}"
            )
        p = Path(proc.stdout.strip())
        if p.is_symlink() or not p.is_dir():
            raise ValueError(f"codex-account returned invalid profile dir: {p}")
        return p.resolve(), f"codex-account:{codex_account}"

    codex_home_raw = active_env.get("CODEX_HOME", "").strip()
    if codex_home_raw:
        p = Path(codex_home_raw).expanduser()
        if not p.is_symlink() and p.is_dir() and (p / "auth.json").is_file() and not (p / "auth.json").is_symlink():
            return p.resolve(), "env:CODEX_HOME"

    cli = _find_codex_account_cli()
    if cli is not None:
        proc = subprocess.run(
            [str(cli), "path"],
            env=dict(active_env, HOME=str(home_dir)),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            p = Path(proc.stdout.strip())
            auth_p = p / "auth.json"
            if not p.is_symlink() and p.is_dir() and auth_p.is_file() and not auth_p.is_symlink():
                return p.resolve(), f"codex-account:{p.name}"

    default_dir = home_dir / ".codex"
    default_auth = default_dir / "auth.json"
    if (
        not default_dir.is_symlink()
        and default_dir.is_dir()
        and default_auth.is_file()
        and not default_auth.is_symlink()
    ):
        return default_dir.resolve(), "default-dot-codex"
    return None, "none"


def _stage_codex_snapshot(host_codex_dir: Path | None, container_home: Path) -> bool:
    """Copy a minimal isolated Codex auth.json + clean container config.toml into container_home/.codex (read-only on host)."""
    if host_codex_dir is None or not host_codex_dir.is_dir() or host_codex_dir.is_symlink():
        return False
    auth_src = host_codex_dir / "auth.json"
    if not auth_src.is_file() or auth_src.is_symlink():
        return False
    dst = container_home / ".codex"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(auth_src, dst / "auth.json")
    os.chmod(dst / "auth.json", 0o600)
    cfg_dst = dst / "config.toml"
    cfg_dst.write_text(CONTAINER_CODEX_CONFIG_TOML, encoding="utf-8")
    os.chmod(cfg_dst, 0o600)
    return True


def check_codex_auth_in_docker(
    *,
    image: str = DEFAULT_IMAGE,
    codex_bin: Path | None = None,
    host_codex_dir: Path | None = None,
    codex_account: str | None = None,
    timeout_s: int = 90,
) -> dict[str, Any]:
    """Verify staged Codex credentials work live inside a disposable Docker container (never mutates host)."""
    resolved_codex = _resolve_codex_binary(codex_bin)
    resolved_dir, source = resolve_host_codex_dir(
        explicit_dir=host_codex_dir,
        codex_account=codex_account,
    )
    if resolved_codex is None:
        return {
            "codex_authenticated": False,
            "codex_source": source,
            "codex_error": "codex CLI binary not found on host",
        }
    stage_root = Path(tempfile.mkdtemp(prefix="pstack-codex-check-"))
    try:
        if not _stage_codex_snapshot(resolved_dir, stage_root):
            return {
                "codex_authenticated": False,
                "codex_source": source,
                "codex_error": f"missing auth.json in resolved Codex dir ({source})",
            }
        uid, gid = os.getuid(), os.getgid()
        cmd = [
            "docker",
            "run",
            "--rm",
            "--init",
            "--user",
            f"{uid}:{gid}",
            "-e",
            "HOME=/bench-home",
            "-v",
            f"{stage_root}:/bench-stage:ro",
            "-v",
            f"{resolved_codex}:/usr/local/bin/codex:ro",
            image,
            (
                "mkdir -p /bench-home/.codex && "
                "cp -a /bench-stage/.codex/. /bench-home/.codex/ && "
                "codex exec --skip-git-repo-check -C /tmp -s read-only -m gpt-6.2-astra "
                '-c model_reasoning_effort="low" -o /tmp/codex-preflight.txt '
                '"Reply with only OK"'
            ),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
        except subprocess.TimeoutExpired:
            return {
                "codex_authenticated": False,
                "codex_source": source,
                "codex_error": f"codex preflight timed out after {timeout_s}s",
            }
        combined = f"{proc.stdout}\n{proc.stderr}"
        has_auth_err = "401 Unauthorized" in combined or "token_expired" in combined
        ok = proc.returncode == 0 and not has_auth_err
        err_msg = ""
        if not ok:
            raw_err = (proc.stderr or proc.stdout).strip()
            err_msg = raw_err[-300:] if raw_err else f"exit code {proc.returncode}"
        return {
            "codex_authenticated": ok,
            "codex_source": source,
            "codex_error": err_msg,
        }
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)


def build_image(image: str = DEFAULT_IMAGE, dockerfile_dir: Path = DOCKERFILE_DIR) -> None:
    subprocess.run(["docker", "build", "-t", image, str(dockerfile_dir)], check=True)


def auth_init(
    *,
    image: str = DEFAULT_IMAGE,
    auth_volume: str = DEFAULT_AUTH_VOLUME,
    agy_bin: Path | None = None,
) -> int:
    """Launch a one-time interactive SSH-OAuth sign-in inside a persistent Docker volume."""
    resolved_agy = _resolve_binary(agy_bin, "agy", [Path.home() / ".local" / "bin" / "agy"])
    uid, gid = os.getuid(), os.getgid()
    # Ensure volume root is writable by host uid:gid before running non-root agy
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{auth_volume}:/bench-home",
            image,
            f"chown -R {uid}:{gid} /bench-home",
        ],
        check=True,
    )
    cmd = [
        "docker",
        "run",
        "-it",
        "--rm",
        "--user",
        f"{uid}:{gid}",
        "-e",
        "HOME=/bench-home",
        "-e",
        "SSH_CONNECTION=1 1 1 1",
        "-v",
        f"{auth_volume}:/bench-home",
        "-v",
        f"{resolved_agy}:/usr/local/bin/agy:ro",
        image,
        "agy",
    ]
    proc = subprocess.run(cmd)
    return proc.returncode


def auth_status(
    *,
    image: str = DEFAULT_IMAGE,
    auth_volume: str = DEFAULT_AUTH_VOLUME,
    agy_bin: Path | None = None,
    codex_bin: Path | None = None,
    host_codex_dir: Path | None = None,
    codex_account: str | None = None,
    check_codex: bool = True,
) -> dict[str, Any]:
    """Verify whether the persistent Docker auth volume (and optional Codex snapshot) are signed in."""
    resolved_agy = _resolve_binary(agy_bin, "agy", [Path.home() / ".local" / "bin" / "agy"])
    uid, gid = os.getuid(), os.getgid()
    cmd = [
        "docker",
        "run",
        "--rm",
        "--user",
        f"{uid}:{gid}",
        "-e",
        "HOME=/bench-home",
        "-v",
        f"{auth_volume}:/bench-home:ro",
        "-v",
        f"{resolved_agy}:/usr/local/bin/agy:ro",
        image,
        # Copy read-only volume to writable /tmp/check-home so status never mutates auth_volume
        "cp -a /bench-home /tmp/check-home && HOME=/tmp/check-home agy models",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    models = [ln.split("\t", 1)[0].strip() for ln in proc.stdout.splitlines() if "\t" in ln]
    out: dict[str, Any] = {
        "authenticated": proc.returncode == 0 and len(models) > 0,
        "auth_volume": auth_volume,
        "model_count": len(models),
        "sample_models": models[:8],
        "stderr": proc.stderr.strip()[:300] if proc.returncode != 0 else "",
    }
    if check_codex:
        out.update(
            check_codex_auth_in_docker(
                image=image,
                codex_bin=codex_bin,
                host_codex_dir=host_codex_dir,
                codex_account=codex_account,
            )
        )
    return out


def run_docker_arm(
    *,
    task_dir: Path,
    arm_label: str,
    run_id: str,
    git_ref: str,
    out_dir: Path,
    title: str,
    model: str = "gemini-4-neon-xhigh",
    image: str = DEFAULT_IMAGE,
    auth_mode: str = "oauth-volume",
    auth_volume: str = DEFAULT_AUTH_VOLUME,
    env_file: Path | None = None,
    models_profile: str = "zero-claude",
    models_file: Path | None = None,
    memory_dir: Path | None = None,
    container_run_slot: int = 1,
    timeout_s: int = 10800,
    score: bool = False,
    repo_root: Path = REPO_ROOT,
    agy_bin: Path | None = None,
    codex_bin: Path | None = None,
    host_codex_dir: Path | None = None,
    codex_account: str | None = None,
    require_codex_auth: bool = False,
    container_umask: str | int | None = None,
    validate_plugin: bool = True,
    dry_run: bool = False,
    allow_labeled_title: bool = False,
) -> dict[str, Any]:
    """Run one completely isolated benchmark arm inside a disposable Docker container."""
    repo_root = repo_root.resolve()
    raw_task_dir = Path(task_dir)
    if not raw_task_dir.is_dir():
        candidate_task = repo_root / "benchmarks" / "tasks" / raw_task_dir.name
        if candidate_task.is_dir() and len(raw_task_dir.parts) == 1:
            raw_task_dir = candidate_task
    task_dir = raw_task_dir.resolve()
    out_dir = out_dir.resolve()

    if not allow_labeled_title:
        title_hits = lint_arm_blind_label(title)
        if title_hits:
            raise ValueError(
                f"Title leaks arm identity ({title_hits}): {title!r}. Use an arm-blind title."
            )
    if auth_mode not in ("oauth-volume", "api-key"):
        raise ValueError(f"Unsupported auth_mode {auth_mode!r}; expected oauth-volume or api-key")
    resolved_umask = resolve_container_umask(container_umask)

    init_script = task_dir / "init_repo.py"
    if not init_script.is_file():
        raise FileNotFoundError(f"Missing task init_repo.py: {init_script}")
    task_meta = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    task_id = str(task_meta.get("task_id") or task_dir.name)

    container_repo = f"/bench/run-{container_run_slot}"
    prompt = render_task_prompt(task_dir, Path(container_repo))

    resolved_memory_dir: str | None = None
    if memory_dir is not None:
        raw_mem = Path(os.path.expanduser(str(memory_dir)))
        if raw_mem.is_symlink() or not raw_mem.is_dir():
            raise ValueError(f"Invalid or symlinked --memory-dir: {memory_dir}")
        resolved_memory_dir = str(raw_mem.resolve())
        prompt = (
            f"{prompt.rstrip()}\n\n"
            f"Optional reference notes are available in `/bench/memory` "
            f"(read only relevant files on demand; do not copy them into `{container_repo}`).\n"
        )
        violations = lint_prompt(prompt)
        if violations:
            raise ValueError(f"Prompt with memory pointer failed lint: {violations}")

    resolved_agy = _resolve_binary(agy_bin, "agy", [Path.home() / ".local" / "bin" / "agy"])
    resolved_codex = _resolve_codex_binary(codex_bin)
    resolved_codex_dir, codex_source = resolve_host_codex_dir(
        explicit_dir=host_codex_dir,
        codex_account=codex_account,
    )
    if require_codex_auth and not dry_run:
        codex_check = check_codex_auth_in_docker(
            image=image,
            codex_bin=resolved_codex,
            host_codex_dir=resolved_codex_dir,
            codex_account=None,
        )
        if not codex_check["codex_authenticated"]:
            raise RuntimeError(
                f"Codex preflight failed ({codex_check['codex_source']}): {codex_check['codex_error']}"
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    host_repo_dir = out_dir / "repo"
    if host_repo_dir.exists():
        shutil.rmtree(host_repo_dir)
    init_proc = subprocess.run(
        [sys.executable, str(init_script), "--dest", str(host_repo_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    base_sha = json.loads(init_proc.stdout)["base_sha"]
    if (host_repo_dir / "holdout").exists():
        raise RuntimeError(f"Contamination guard: holdout/ found inside materialized repo {host_repo_dir}")

    # Stage plugin/rules/settings/codex in a read-only mount (/bench-stage) and give the container a fresh
    # writable /bench-home dir on host tmp so brain/ starts empty and credentials are wiped in finally:.
    stage_root = Path(tempfile.mkdtemp(prefix="pstack-docker-stage-"))
    container_home = Path(tempfile.mkdtemp(prefix="pstack-docker-home-"))
    manifest_path = out_dir / "arm-manifest.json"
    app_data_brain = out_dir / "app_data" / "brain"

    try:
        plugin_install_dir = stage_root / ".gemini" / "config" / "plugins" / "pstack"
        manifest = switch_arm(
            "custom",
            ref=git_ref,
            repo_root=repo_root,
            install_dir=plugin_install_dir,
            manifest_path=manifest_path,
            validate=validate_plugin,
            agy_bin=str(resolved_agy),
        )

        rules_dir = stage_root / ".gemini" / "config" / "rules"
        rules_dir.mkdir(parents=True, exist_ok=True)
        if models_file is not None:
            models_text = Path(models_file).expanduser().read_text(encoding="utf-8")
        else:
            models_text = render_pstack_models(models_profile)
        (rules_dir / "pstack-models.md").write_text(models_text, encoding="utf-8")

        cli_dir = stage_root / ".gemini" / "antigravity-cli"
        cli_dir.mkdir(parents=True, exist_ok=True)
        settings = build_container_settings(auth_mode=auth_mode, container_repo=container_repo)
        (cli_dir / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")

        prompt_host = stage_root / "prompt.md"
        prompt_host.write_text(prompt, encoding="utf-8")

        _stage_codex_snapshot(resolved_codex_dir, stage_root)

        uid, gid = os.getuid(), os.getgid()
        safe_slug = re.sub(r"[^a-zA-Z0-9_.-]+", "-", f"{task_id}-{run_id}").strip("-")[:44]
        container_name = f"pstack-bench-{safe_slug}-s{container_run_slot}-{os.getpid()}"
        docker_cmd: list[str] = [
            "docker",
            "run",
            "--rm",
            "--init",
            "--name",
            container_name,
            "--user",
            f"{uid}:{gid}",
            "-e",
            "HOME=/bench-home",
            "-e",
            "PATH=/usr/local/bin:/usr/local/cargo/bin:/usr/bin:/bin",
            "-e",
            "CARGO_TARGET_DIR=/tmp/cargo-target",
            "-v",
            f"{container_home}:/bench-home",
            "-v",
            f"{stage_root}:/bench-stage:ro",
            "-v",
            f"{host_repo_dir}:{container_repo}",
            "-v",
            f"{resolved_agy}:/usr/local/bin/agy:ro",
        ]
        if resolved_codex is not None:
            docker_cmd.extend(["-v", f"{resolved_codex}:/usr/local/bin/codex:ro"])
        if resolved_memory_dir is not None:
            docker_cmd.extend(["-v", f"{resolved_memory_dir}:/bench/memory:ro"])

        # Optional host Rust/Cargo toolchain read-only mounts so Rust tasks (pilot-03) compile offline cleanly
        host_cargo = Path.home() / ".cargo"
        host_rustup = Path.home() / ".rustup"
        if host_cargo.is_dir() and host_rustup.is_dir():
            docker_cmd.extend(
                [
                    "-v",
                    f"{host_cargo}:/usr/local/cargo:ro",
                    "-v",
                    f"{host_rustup}:/usr/local/rustup:ro",
                    "-e",
                    "CARGO_HOME=/usr/local/cargo",
                    "-e",
                    "RUSTUP_HOME=/usr/local/rustup",
                ]
            )

        if auth_mode == "oauth-volume":
            docker_cmd.extend(["-v", f"{auth_volume}:/auth-src:ro"])
        elif auth_mode == "api-key":
            if env_file is not None:
                docker_cmd.extend(["--env-file", str(env_file.expanduser().resolve())])
            else:
                for key in ("GEMINI_API_KEY", "OPENAI_API_KEY"):
                    if os.environ.get(key):
                        docker_cmd.extend(["-e", key])

        pre_steps = []
        if auth_mode == "oauth-volume":
            # Seed file-based Antigravity auth state from /auth-src while keeping brain/plugins/rules clean
            pre_steps.append(
                "cp -a /auth-src/. /bench-home/ 2>/dev/null || true; "
                "rm -rf /bench-home/.gemini/antigravity-cli/brain /bench-home/.gemini/antigravity-cli/conversations "
                "/bench-home/.gemini/antigravity-cli/log /bench-home/.gemini/config/plugins /bench-home/.gemini/config/rules"
            )
        pre_steps.append(
            "mkdir -p /bench-home/.gemini/config/plugins /bench-home/.gemini/config/rules /bench-home/.gemini/antigravity-cli && "
            "cp -a /bench-stage/.gemini/config/plugins/pstack /bench-home/.gemini/config/plugins/pstack && "
            "cp -a /bench-stage/.gemini/config/rules/pstack-models.md /bench-home/.gemini/config/rules/pstack-models.md && "
            "cp -a /bench-stage/.gemini/antigravity-cli/settings.json /bench-home/.gemini/antigravity-cli/settings.json && "
            "(if [ -d /bench-stage/.codex ]; then mkdir -p -m 0700 /bench-home/.codex && cp -a /bench-stage/.codex/. /bench-home/.codex/; fi)"
        )
        inner_shell = (
            " && ".join(pre_steps)
            + f" && umask {resolved_umask} && cd {shlex.quote(container_repo)} && "
            f"agy --model {shlex.quote(model)} --output-format stream-json "
            f"--print-timeout {int(timeout_s)}s "
            f"-p \"$(cat /bench-stage/prompt.md)\""
        )
        docker_cmd.extend([image, inner_shell])

        stream_path = out_dir / "stream.jsonl"
        stderr_path = out_dir / "container.stderr.log"
        stream_summary: dict[str, Any] = {
            "conversation_id": "",
            "status": "DRY_RUN" if dry_run else "UNKNOWN",
            "duration_seconds": None,
            "num_turns": None,
            "usage": {},
            "error": "",
        }
        exit_code = 0

        if not dry_run:
            timed_out = False
            with open(stream_path, "w", encoding="utf-8") as fout, open(stderr_path, "w", encoding="utf-8") as ferr:
                try:
                    proc = subprocess.run(
                        docker_cmd,
                        stdout=fout,
                        stderr=ferr,
                        timeout=timeout_s + 120,
                        check=False,
                    )
                    exit_code = proc.returncode
                except subprocess.TimeoutExpired:
                    timed_out = True
                    exit_code = 124
                    subprocess.run(
                        ["docker", "rm", "-f", container_name],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
            stream_summary = parse_stream_json(stream_path.read_text(encoding="utf-8", errors="replace"))
            if timed_out:
                stream_summary["status"] = "TIMEOUT"

            # Export container brain transcripts cleanly before deleting container_home
            src_brain = container_home / ".gemini" / "antigravity-cli" / "brain"
            if app_data_brain.exists():
                shutil.rmtree(app_data_brain)
            if src_brain.is_dir():
                app_data_brain.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src_brain, app_data_brain, symlinks=False, ignore_dangling_symlinks=True)

        meta: dict[str, Any] = {
            "schema_version": 1,
            "execution_backend": "docker",
            "docker_image": image,
            "auth_mode": auth_mode,
            "codex_source": codex_source,
            "container_umask": resolved_umask,
            "models_profile": models_profile,
            "task_id": task_id,
            "task_dir": str(task_dir),
            "arm": arm_label,
            "run_id": run_id,
            "git_ref": git_ref,
            "git_sha": manifest.get("git_sha", ""),
            "repo": str(host_repo_dir),
            "container_repo": container_repo,
            "base_sha": base_sha,
            "conversation_id": stream_summary["conversation_id"],
            "offline_brain_dir": str(app_data_brain),
            "title": title,
            "model": model,
            "arm_manifest": str(manifest_path),
            "memory_dir": resolved_memory_dir,
            "dry_run": dry_run,
            "docker_exit_code": exit_code,
            "stream_status": stream_summary["status"],
            "duration_seconds": stream_summary["duration_seconds"],
            "launched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "docker_cmd": docker_cmd,
        }
        (out_dir / "launch.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        if score and not dry_run:
            score_run(
                arm=arm_label,
                run_id=run_id,
                repo_path=host_repo_dir,
                base_ref=base_sha,
                out_dir=out_dir,
                task_dir=task_dir,
                conversation_id=stream_summary["conversation_id"] or None,
                offline_brain_dir=app_data_brain if app_data_brain.is_dir() else None,
                arm_manifest_path=manifest_path,
            )
        return meta
    finally:
        # Always wipe temporary staging & container_home dirs containing auth files
        shutil.rmtree(stage_root, ignore_errors=True)
        shutil.rmtree(container_home, ignore_errors=True)


def run_suite(
    spec_path: Path,
    *,
    concurrency: int = 2,
    repo_root: Path = REPO_ROOT,
    codex_account: str | None = None,
    host_codex_dir: Path | None = None,
    require_codex_auth: bool = True,
    container_umask: str | int | None = None,
) -> list[dict[str, Any]]:
    """Run multiple independent Docker benchmark arms in parallel."""
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    arms = spec.get("arms")
    if not isinstance(arms, list) or not arms:
        raise ValueError(f"Suite spec {spec_path} must contain a non-empty 'arms' list")
    defaults = spec.get("defaults") or {}
    results: list[dict[str, Any]] = []

    if require_codex_auth:
        checked_keys: set[tuple[str, str | None, str | None]] = set()
        for item in arms:
            merged = {**defaults, **item}
            if bool(merged.get("dry_run", False)):
                continue
            profile = str(merged.get("models_profile", "zero-claude"))
            if merged.get("auth_mode", "oauth-volume") != "oauth-volume":
                continue
            models_txt = (
                Path(merged["models_file"]).expanduser().read_text(encoding="utf-8")
                if merged.get("models_file")
                else render_pstack_models(profile)
            )
            if "codex:" not in models_txt:
                continue
            arm_img = str(merged.get("image", DEFAULT_IMAGE))
            arm_acct = codex_account or merged.get("codex_account")
            arm_cdir_raw = host_codex_dir or (Path(merged["codex_dir"]) if merged.get("codex_dir") else None)
            key = (arm_img, str(arm_acct) if arm_acct else None, str(arm_cdir_raw) if arm_cdir_raw else None)
            if key in checked_keys:
                continue
            checked_keys.add(key)
            preflight = check_codex_auth_in_docker(
                image=arm_img,
                host_codex_dir=arm_cdir_raw,
                codex_account=str(arm_acct) if arm_acct else None,
            )
            if not preflight["codex_authenticated"]:
                raise RuntimeError(
                    f"Codex auth preflight failed before launching suite ({preflight['codex_source']}): "
                    f"{preflight['codex_error']}. Refresh your codex-account profile or pass --skip-codex-preflight."
                )

    def _run_one(idx: int, item: dict[str, Any]) -> dict[str, Any]:
        merged = {**defaults, **item}
        arm_acct = codex_account or merged.get("codex_account")
        arm_cdir = host_codex_dir or (Path(merged["codex_dir"]) if merged.get("codex_dir") else None)
        return run_docker_arm(
            task_dir=Path(merged["task_dir"]),
            arm_label=str(merged["arm_label"]),
            run_id=str(merged["run_id"]),
            git_ref=str(merged["git_ref"]),
            out_dir=Path(merged["out_dir"]),
            title=str(merged.get("title") or f"Bench docker {Path(merged['task_dir']).name} — Run {idx}"),
            model=str(merged.get("model", "gemini-4-neon-xhigh")),
            image=str(merged.get("image", DEFAULT_IMAGE)),
            auth_mode=str(merged.get("auth_mode", "oauth-volume")),
            models_profile=str(merged.get("models_profile", "zero-claude")),
            memory_dir=Path(merged["memory_dir"]) if merged.get("memory_dir") else None,
            container_run_slot=idx,
            timeout_s=int(merged.get("timeout_s", 10800)),
            score=bool(merged.get("score", True)),
            repo_root=repo_root,
            host_codex_dir=arm_cdir,
            codex_account=str(arm_acct) if arm_acct else None,
            require_codex_auth=False,
            container_umask=container_umask if container_umask is not None else merged.get("container_umask"),
            dry_run=bool(merged.get("dry_run", False)),
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futs = [pool.submit(_run_one, idx, item) for idx, item in enumerate(arms, start=1)]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
    results.sort(key=lambda r: r["run_id"])
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dockerized isolated pstack benchmark runner.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Build the agy-pstack-bench Docker image.")
    p_build.add_argument("--image", default=DEFAULT_IMAGE)

    p_auth = sub.add_parser("auth-init", help="One-time interactive Antigravity OAuth login into a Docker volume.")
    p_auth.add_argument("--image", default=DEFAULT_IMAGE)
    p_auth.add_argument("--auth-volume", default=DEFAULT_AUTH_VOLUME)
    p_auth.add_argument("--agy-bin", type=Path, default=None)

    p_astat = sub.add_parser("auth-status", help="Check whether Docker Antigravity and Codex auth are signed in.")
    p_astat.add_argument("--image", default=DEFAULT_IMAGE)
    p_astat.add_argument("--auth-volume", default=DEFAULT_AUTH_VOLUME)
    p_astat.add_argument("--agy-bin", type=Path, default=None)
    p_astat.add_argument("--codex-account", default=None, help="Named codex-account profile to check.")
    p_astat.add_argument("--codex-dir", type=Path, default=None, help="Explicit host Codex config/auth dir.")
    p_astat.add_argument("--skip-codex", action="store_true", help="Skip live Codex container preflight check.")
    p_astat.add_argument("--require-codex", action="store_true", help="Exit non-zero if Codex auth preflight fails.")

    p_run = sub.add_parser("run", help="Run a single isolated benchmark arm inside Docker.")
    p_run.add_argument("--task-dir", "--task", dest="task_dir", type=Path, required=True)
    p_run.add_argument("--arm-label", required=True)
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument("--ref", required=True)
    p_run.add_argument("--out-dir", type=Path, required=True)
    p_run.add_argument("--title", required=True)
    p_run.add_argument("--model", default="gemini-4-neon-xhigh")
    p_run.add_argument("--image", default=DEFAULT_IMAGE)
    p_run.add_argument("--auth-mode", choices=("oauth-volume", "api-key"), default="oauth-volume")
    p_run.add_argument("--auth-volume", default=DEFAULT_AUTH_VOLUME)
    p_run.add_argument("--env-file", type=Path, default=None)
    p_run.add_argument("--models-profile", choices=("zero-claude", "3-vendor", "host"), default="zero-claude")
    p_run.add_argument("--models-file", type=Path, default=None)
    p_run.add_argument("--memory-dir", type=Path, default=None)
    p_run.add_argument("--codex-account", default=None, help="Named codex-account profile to stage (default: active profile).")
    p_run.add_argument("--codex-dir", type=Path, default=None, help="Explicit host Codex config/auth dir to stage.")
    p_run.add_argument("--skip-codex-preflight", action="store_true", help="Skip pre-run live Codex auth check.")
    p_run.add_argument(
        "--umask",
        dest="container_umask",
        default=None,
        help="Container umask (3-4 octal digits; default matches host umask, e.g. 0002).",
    )
    p_run.add_argument("--slot", type=int, default=1)
    p_run.add_argument("--timeout-s", type=int, default=10800)
    p_run.add_argument("--score", action="store_true", help="Automatically run score_run.py after container exits.")
    p_run.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    p_run.add_argument("--dry-run", action="store_true")

    p_suite = sub.add_parser("run-suite", help="Run multiple independent Docker arms in parallel.")
    p_suite.add_argument("--spec", type=Path, required=True)
    p_suite.add_argument("--concurrency", type=int, default=2)
    p_suite.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    p_suite.add_argument("--codex-account", default=None, help="Override codex-account profile for all arms.")
    p_suite.add_argument("--codex-dir", type=Path, default=None, help="Override host Codex dir for all arms.")
    p_suite.add_argument("--skip-codex-preflight", action="store_true", help="Skip pre-suite live Codex auth check.")
    p_suite.add_argument(
        "--umask",
        dest="container_umask",
        default=None,
        help="Override container umask for all arms (default matches host umask).",
    )

    args = parser.parse_args(argv)
    try:
        if args.cmd == "build":
            build_image(image=args.image)
            print(json.dumps({"image": args.image, "status": "built"}))
            return 0
        if args.cmd == "auth-init":
            return auth_init(image=args.image, auth_volume=args.auth_volume, agy_bin=args.agy_bin)
        if args.cmd == "auth-status":
            st = auth_status(
                image=args.image,
                auth_volume=args.auth_volume,
                agy_bin=args.agy_bin,
                host_codex_dir=args.codex_dir,
                codex_account=args.codex_account,
                check_codex=not args.skip_codex,
            )
            print(json.dumps(st, indent=2, sort_keys=True))
            ok = bool(st["authenticated"]) and (
                not args.require_codex or bool(st.get("codex_authenticated", False))
            )
            return 0 if ok else 1
        if args.cmd == "run":
            meta = run_docker_arm(
                task_dir=args.task_dir,
                arm_label=args.arm_label,
                run_id=args.run_id,
                git_ref=args.ref,
                out_dir=args.out_dir,
                title=args.title,
                model=args.model,
                image=args.image,
                auth_mode=args.auth_mode,
                auth_volume=args.auth_volume,
                env_file=args.env_file,
                models_profile=args.models_profile,
                models_file=args.models_file,
                memory_dir=args.memory_dir,
                container_run_slot=args.slot,
                timeout_s=args.timeout_s,
                score=args.score,
                repo_root=args.repo_root,
                host_codex_dir=args.codex_dir,
                codex_account=args.codex_account,
                require_codex_auth=(
                    not args.skip_codex_preflight
                    and args.auth_mode == "oauth-volume"
                    and args.models_profile in ("zero-claude", "3-vendor")
                ),
                container_umask=args.container_umask,
                dry_run=args.dry_run,
            )
            print(json.dumps(meta, indent=2, sort_keys=True))
            return 0 if meta.get("docker_exit_code", 0) == 0 else 1
        if args.cmd == "run-suite":
            res = run_suite(
                args.spec,
                concurrency=args.concurrency,
                repo_root=args.repo_root,
                codex_account=args.codex_account,
                host_codex_dir=args.codex_dir,
                require_codex_auth=not args.skip_codex_preflight,
                container_umask=args.container_umask,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0 if all(r.get("docker_exit_code", 0) == 0 for r in res) else 1
    except (ValueError, RuntimeError, FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"docker_bench: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
