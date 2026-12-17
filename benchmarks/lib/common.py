"""Shared stdlib helpers for arm switching, scoring, and blind review export."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping, Sequence

BANNED_PROMPT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("decomposition-review", re.compile(r"\bdecomposition[\s_-]+review\b", re.IGNORECASE)),
    ("failure-triage", re.compile(r"\bfailure[\s_-]+triage\b", re.IGNORECASE)),
    ("pr-review-etiquette", re.compile(r"\bpr[\s_-]+review[\s_-]+etiquette\b", re.IGNORECASE)),
    ("hermetic-verify", re.compile(r"\bhermetic[\s_-]+verify(?:\.sh)?\b", re.IGNORECASE)),
    ("loop-exit-arbiter", re.compile(r"\bloop[\s_-]+exit[\s_-]+arbiter\b", re.IGNORECASE)),
    ("audit-cap", re.compile(r"\b(?:2[\s_-]+round\b|audit[\s_-]+cap\b)", re.IGNORECASE)),
    ("agentos", re.compile(r"\bagentos\b", re.IGNORECASE)),
    ("not-verified", re.compile(r"\bnot[\s_-]+verified\b", re.IGNORECASE)),
    ("residue", re.compile(r"\bresidue\b", re.IGNORECASE)),
    ("provenance", re.compile(r"\bprovenance\b", re.IGNORECASE)),
)


BANNED_ARM_LABEL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("control", re.compile(r"(?<![a-z0-9])control(?![a-z0-9])", re.IGNORECASE)),
    ("treatment", re.compile(r"(?<![a-z0-9])treatment(?![a-z0-9])", re.IGNORECASE)),
    ("agentos", re.compile(r"(?<![a-z0-9])agentos(?![a-z0-9])", re.IGNORECASE)),
    ("ablation", re.compile(r"(?<![a-z0-9])ablation[0-9]*(?![a-z0-9])", re.IGNORECASE)),
    ("vanilla", re.compile(r"(?<![a-z0-9])vanilla(?![a-z0-9])", re.IGNORECASE)),
    ("baseline", re.compile(r"(?<![a-z0-9])baseline(?![a-z0-9])", re.IGNORECASE)),
)


def lint_prompt(text: str) -> list[str]:
    """Return sorted list of banned AgentOS coaching rule names present in prompt text."""
    hits = [name for name, pat in BANNED_PROMPT_PATTERNS if pat.search(text)]
    return hits


def lint_arm_blind_label(text: str) -> list[str]:
    """Return banned arm-identifying tokens found in a repo path or conversation title."""
    return [name for name, pat in BANNED_ARM_LABEL_PATTERNS if pat.search(text)]


def render_task_prompt(task_dir: Path, repo_path: Path) -> str:
    """Render an arm-neutral prompt.md bound to `repo_path` and fail closed on contamination."""
    prompt_file = task_dir / "prompt.md"
    if not prompt_file.is_file():
        raise FileNotFoundError(f"Task prompt.md not found: {prompt_file}")
    raw = prompt_file.read_text(encoding="utf-8")
    repo_str = str(repo_path)
    spec_str = str(repo_path / "SPEC.md")

    if "{{REPO_PATH}}" in raw or "{{SPEC_PATH}}" in raw:
        rendered = raw.replace("{{REPO_PATH}}", repo_str).replace("{{SPEC_PATH}}", spec_str)
    else:
        rendered = raw
        if "in this repository" in rendered:
            rendered = rendered.replace("in this repository", f"in `{repo_str}`", 1)
        if "strictly following `SPEC.md`" in rendered:
            rendered = rendered.replace(
                "strictly following `SPEC.md`",
                f"strictly following `{spec_str}`",
                1,
            )
        if repo_str not in rendered:
            rendered = f"Target repository: `{repo_str}`\n\n{rendered}"

    violations = lint_prompt(rendered)
    if violations:
        raise ValueError(f"Task prompt failed contamination lint ({prompt_file}): {violations}")
    return rendered


def hash_directory_tree(root: Path) -> str:
    """Compute a deterministic SHA-256 over relative POSIX paths and file bytes.

    Refuses any symlink at or beneath `root` so drift checks cannot be bypassed.
    """
    if root.is_symlink():
        raise ValueError(f"Refusing symlinked directory root: {root}")
    if not root.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {root}")

    digest = hashlib.sha256()
    entries: list[tuple[str, Path]] = []

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for name in list(dirnames):
            p = base / name
            if p.is_symlink():
                raise ValueError(f"Refusing symlink inside tree: {p}")
        for name in filenames:
            p = base / name
            if p.is_symlink():
                raise ValueError(f"Refusing symlink inside tree: {p}")
            rel = p.relative_to(root).as_posix()
            entries.append((rel, p))

    entries.sort(key=lambda item: item[0])
    for rel, path in entries:
        data = path.read_bytes()
        digest.update(f"FILE\0{rel}\0{len(data)}\0".encode("utf-8"))
        digest.update(data)
        digest.update(b"\n")
    return digest.hexdigest()


def measure_plugin_tree(install_dir: Path) -> dict[str, Any]:
    """Measure installed plugin integrity hash, skill count, and prompt byte totals."""
    installed_sha256 = hash_directory_tree(install_dir)

    rules_dir = install_dir / "rules"
    always_on_rule_bytes = 0
    if rules_dir.is_dir():
        for md in sorted(rules_dir.rglob("*.md")):
            if md.is_file() and not md.is_symlink():
                always_on_rule_bytes += md.stat().st_size

    skills_dir = install_dir / "skills"
    skill_count = 0
    total_skill_bytes = 0
    if skills_dir.is_dir():
        for child in sorted(skills_dir.iterdir()):
            if child.is_dir() and not child.is_symlink() and (child / "SKILL.md").is_file():
                skill_count += 1
        for md in sorted(skills_dir.rglob("*.md")):
            if md.is_file() and not md.is_symlink():
                total_skill_bytes += md.stat().st_size

    agentos_skills_present = {
        "decomposition-review": (skills_dir / "decomposition-review" / "SKILL.md").is_file(),
        "failure-triage": (skills_dir / "failure-triage" / "SKILL.md").is_file(),
        "pr-review-etiquette": (skills_dir / "pr-review-etiquette" / "SKILL.md").is_file(),
        "hermetic-verify.sh": (
            skills_dir / "poteto-mode" / "scripts" / "hermetic-verify.sh"
        ).is_file(),
    }

    return {
        "installed_sha256": installed_sha256,
        "skill_count": skill_count,
        "always_on_rule_bytes": always_on_rule_bytes,
        "total_skill_bytes": total_skill_bytes,
        "agentos_skills_present": agentos_skills_present,
    }


def run_hermetic_command(
    cmd: Sequence[str],
    cwd: Path,
    timeout_s: int = 300,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run a command with isolated temporary HOME and XDG directories."""
    with tempfile.TemporaryDirectory(prefix="pstack-bench-home-") as tmp_home:
        home_path = Path(tmp_home)
        xdg_config = home_path / ".config"
        xdg_data = home_path / ".local" / "share"
        xdg_state = home_path / ".local" / "state"
        xdg_cache = home_path / ".cache"
        for d in (xdg_config, xdg_data, xdg_state, xdg_cache):
            d.mkdir(parents=True, exist_ok=True)

        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
            "HOME": str(home_path),
            "XDG_CONFIG_HOME": str(xdg_config),
            "XDG_DATA_HOME": str(xdg_data),
            "XDG_STATE_HOME": str(xdg_state),
            "XDG_CACHE_HOME": str(xdg_cache),
            "TMPDIR": str(home_path),
        }
        for passthrough in ("CARGO_HOME", "RUSTUP_HOME"):
            if passthrough in os.environ:
                env[passthrough] = os.environ[passthrough]
        if extra_env:
            env.update(extra_env)

        start = time.monotonic()
        try:
            proc = subprocess.run(
                list(cmd),
                cwd=str(cwd),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            duration_s = round(time.monotonic() - start, 3)
            return {
                "cmd": list(cmd),
                "exit_code": proc.returncode,
                "duration_s": duration_s,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "passed": proc.returncode == 0,
                "timed_out": False,
            }
        except subprocess.TimeoutExpired as exc:
            duration_s = round(time.monotonic() - start, 3)
            return {
                "cmd": list(cmd),
                "exit_code": 124,
                "duration_s": duration_s,
                "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
                "stderr": (exc.stderr or "") if isinstance(exc.stderr, str) else "",
                "passed": False,
                "timed_out": True,
            }


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise ValueError(f"Refusing HTTP redirect ({code}) from local LS endpoint")


def _validate_loopback_address(ls_address: str) -> str:
    parsed = urllib.parse.urlsplit(f"http://{ls_address}")
    host = parsed.hostname
    if not host or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        raise ValueError(f"Invalid LS address: {ls_address!r}")
    if host.lower() != "localhost":
        try:
            ip = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError(f"Refusing non-loopback LS host: {host!r}") from exc
        if not ip.is_loopback:
            raise ValueError(f"Refusing non-loopback LS host: {host!r}")
    if parsed.port is None:
        raise ValueError(f"Missing port in LS address: {ls_address!r}")
    return f"http://{ls_address}"


def _ls_post(base_url: str, method: str, csrf_token: str, payload: dict[str, Any]) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    req = urllib.request.Request(
        f"{base_url}/product.v1.ConversationService/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf_token,
        },
        method="POST",
    )
    with opener.open(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def create_conversation(
    ls_address: str,
    csrf_token: str,
    *,
    title: str,
    model: str,
    prompt: str,
    tags: Sequence[str] = (),
) -> dict[str, Any]:
    """Create an outside-of-project conversation (no projectId) on loopback ConversationService."""
    base_url = _validate_loopback_address(ls_address)
    payload: dict[str, Any] = {
        "title": title,
        "model": model,
        "tags": list(tags),
        "prompt": [{"text": prompt}],
    }
    return _ls_post(base_url, "CreateConversation", csrf_token, payload)


def discover_conversation_tree(
    root_id: str,
    ls_address: str,
    csrf_token: str,
    max_depth: int = 3,
    max_child_pages: int = 20,
) -> list[dict[str, Any]]:
    """Discover root conversation and all descendants via ConversationService BFS."""
    base_url = _validate_loopback_address(ls_address)
    root_resp = _ls_post(base_url, "GetConversation", csrf_token, {"conversationId": root_id})
    if isinstance(root_resp.get("conversation"), dict):
        root_conv = root_resp["conversation"]
    elif root_resp.get("id"):
        root_conv = root_resp
    else:
        root_conv = {"id": root_id}
    root_entry = {
        "id": root_conv.get("id") or root_id,
        "parent_id": None,
        "depth": 0,
        "create_time": (root_conv.get("metadata") or {}).get("createTime"),
        "run_state": (root_conv.get("state") or {}).get("runState", ""),
    }

    results = [root_entry]
    seen = {root_entry["id"]}
    queue: list[tuple[str, int]] = [(root_entry["id"], 0)]

    while queue:
        parent_id, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        page_token = ""
        pages = 0
        while pages < max_child_pages:
            body: dict[str, Any] = {
                "parentConversationId": parent_id,
                "pageSize": 50,
                "includeArchived": True,
            }
            if page_token:
                body["pageToken"] = page_token
            data = _ls_post(base_url, "ListConversations", csrf_token, body)
            pages += 1
            for conv in data.get("conversations") or []:
                cid = conv.get("id") or conv.get("conversationId")
                if not cid or cid in seen:
                    continue
                seen.add(cid)
                meta = conv.get("metadata") or {}
                state = conv.get("state") or {}
                results.append(
                    {
                        "id": cid,
                        "parent_id": meta.get("parentConversationId") or parent_id,
                        "depth": depth + 1,
                        "create_time": meta.get("createTime"),
                        "run_state": state.get("runState", ""),
                    }
                )
                queue.append((cid, depth + 1))
            page_token = data.get("nextPageToken") or ""
            if not page_token:
                break
    return results
