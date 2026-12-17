#!/usr/bin/env python3
"""End-to-end verification gate for the built and installed Antigravity pstack plugin."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-pstack.py"
DEFAULT_DIST = REPO_ROOT / "dist" / "pstack"
DEFAULT_INSTALLED = Path.home() / ".gemini" / "config" / "plugins" / "pstack"
DEFAULT_AGY_BIN = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")

EXPECTED_MODEL_INVOCABLE = {"poteto-swarm", "setup-pstack"}
FORBIDDEN_STRINGS = [
    "claude-opus-5-5-xhigh-fast",
    "claude-opus-5-5-high-fast",
    "claude-fable-5-2-high",
    "~/.cursor/rules/pstack-models.mdc",
    "--dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
]
REQUIRED_EXECUTABLE_SCRIPTS = [
    "skills/show-me-your-work/scripts/log.sh",
    "skills/poteto-mode/scripts/worktree-audit.sh",
    "skills/poteto-mode/scripts/watch-pr/watch-pr",
    "skills/statechart/scripts/statechart",
]
FORBIDDEN_SLUG_RE = re.compile(
    r"\bclaude-(?:fable-[a-z0-9-]+|(?:opus|sonnet)-5-5-[a-z]+-fast|opus-5-5-xhigh)\b"
)
FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`]+`")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)


def hash_tree(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        h.update(rel.encode("utf-8"))
        if p.is_file():
            h.update(b"F")
            h.update(p.read_bytes())
        elif p.is_dir():
            h.update(b"D")
    return h.hexdigest()


def check_agy_validate(target: Path, agy_bin: str) -> tuple[bool, str]:
    proc = subprocess.run(
        [agy_bin, "plugin", "validate", "--strict", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return False, f"agy plugin validate --strict failed on {target}:\n{proc.stdout}{proc.stderr}"
    summary = " | ".join(line.strip() for line in proc.stdout.splitlines() if line.strip())
    return True, summary


def check_frontmatter_and_sizes(dist: Path) -> tuple[bool, str]:
    skills_dir = dist / "skills"
    model_invocable: set[str] = set()
    active_desc_chars = 0
    errors: list[str] = []

    for skill_dir in sorted(skills_dir.iterdir()):
        if not skill_dir.is_dir():
            continue
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            errors.append(f"Missing SKILL.md in {skill_dir}")
            continue
        raw = skill_md.read_text(encoding="utf-8")
        size = len(raw.encode("utf-8"))
        if size >= 24000:
            errors.append(f"{skill_md} is {size} bytes (>= 24000)")
        m = FRONTMATTER_RE.match(raw)
        if not m:
            errors.append(f"{skill_md} missing frontmatter")
            continue
        fm = m.group(1)
        if f"name: {skill_dir.name}" not in fm:
            errors.append(f"{skill_md} frontmatter name does not match folder {skill_dir.name}")
        for bad_key in ("icon:", "color:"):
            if re.search(rf"(?m)^{bad_key}", fm):
                errors.append(f"{skill_md} retains Cursor frontmatter key {bad_key}")
        if re.search(r"(?m)^disable-model-invocation:\s*true\s*$", fm):
            continue
        model_invocable.add(skill_dir.name)
        desc_match = re.search(r"(?ms)^description:\s*(.*?)(?=^[A-Za-z0-9_-]+:|\Z)", fm)
        if desc_match:
            active_desc_chars += len(desc_match.group(1).strip())

    rules_md = dist / "rules" / "AGENTS.md"
    if not rules_md.is_file():
        errors.append("Missing rules/AGENTS.md")
    else:
        rsize = len(rules_md.read_bytes())
        if rsize >= 24000:
            errors.append(f"rules/AGENTS.md is {rsize} bytes (>= 24000)")

    if model_invocable != EXPECTED_MODEL_INVOCABLE:
        errors.append(
            f"Model-invocable skills mismatch: got {sorted(model_invocable)}, "
            f"expected {sorted(EXPECTED_MODEL_INVOCABLE)}"
        )

    if errors:
        return False, "; ".join(errors)
    approx_tokens = active_desc_chars // 4
    total_skills = sum(1 for d in skills_dir.iterdir() if d.is_dir())
    return (
        True,
        f"{total_skills} skills total, 2 model-invocable ({sorted(model_invocable)}), "
        f"~{approx_tokens} active catalog tokens, all files < 24KB",
    )


def check_collisions(dist: Path) -> tuple[bool, str]:
    pstack_skills = {d.name for d in (dist / "skills").iterdir() if d.is_dir()}
    collisions: list[str] = []

    if "swarm" in pstack_skills:
        collisions.append("swarm (collides with built-in /swarm)")

    user_skills_dir = Path.home() / ".agents" / "skills"
    if user_skills_dir.is_dir():
        for name in sorted(pstack_skills & {d.name for d in user_skills_dir.iterdir() if d.is_dir()}):
            collisions.append(f"{name} (in ~/.agents/skills)")

    plugins_dir = Path.home() / ".gemini" / "config" / "plugins"
    if plugins_dir.is_dir():
        for plugin in plugins_dir.iterdir():
            if not plugin.is_dir() or plugin.name == "pstack":
                continue
            pskills = plugin / "skills"
            if pskills.is_dir():
                for name in sorted(pstack_skills & {d.name for d in pskills.iterdir() if d.is_dir()}):
                    collisions.append(f"{name} (in plugin {plugin.name})")

    builtin_skills_dir = Path.home() / ".gemini" / "antigravity" / "builtin" / "skills"
    if builtin_skills_dir.is_dir():
        for name in sorted(pstack_skills & {d.name for d in builtin_skills_dir.iterdir() if d.is_dir()}):
            collisions.append(f"{name} (in builtin skills)")

    if collisions:
        return False, "Collisions found: " + ", ".join(collisions)
    return True, f"0 collisions across {len(pstack_skills)} skills"


def check_relative_links(dist: Path) -> tuple[bool, str]:
    broken: list[str] = []
    targets: list[Path] = []
    for sub in ("skills", "agents", "rules", "docs"):
        subdir = dist / sub
        if subdir.is_dir():
            targets.extend(sorted(subdir.rglob("*.md")))
    readme = dist / "README.md"
    if readme.is_file():
        targets.append(readme)

    for md_file in targets:
        raw = md_file.read_text(encoding="utf-8")
        cleaned = FENCED_CODE_RE.sub("", raw)
        cleaned = INLINE_CODE_RE.sub("", cleaned)
        for match in MD_LINK_RE.finditer(cleaned):
            href = match.group(1)
            if href.startswith(("http://", "https://", "mailto:", "#", "file://", "customization://", "sidecar://")):
                continue
            if "<" in href or ">" in href:
                continue
            path_part = href.split("#", 1)[0]
            if not path_part:
                continue
            resolved = (md_file.parent / path_part).resolve()
            if not resolved.exists():
                broken.append(f"{md_file.relative_to(dist)} -> {href}")

    if broken:
        return False, "Broken relative links: " + "; ".join(broken[:15])
    return True, f"0 broken relative links across {len(targets)} markdown files"


def check_forbidden_strings(dist: Path) -> tuple[bool, str]:
    hits: list[str] = []
    for sub in ("skills", "agents", "rules", "docs"):
        subdir = dist / sub
        if not subdir.is_dir():
            continue
        for md_file in sorted(subdir.rglob("*.md")):
            txt = md_file.read_text(encoding="utf-8")
            for bad in FORBIDDEN_STRINGS:
                if bad in txt:
                    hits.append(f"{md_file.relative_to(dist)}: {bad}")
            for match in FORBIDDEN_SLUG_RE.finditer(txt):
                hits.append(f"{md_file.relative_to(dist)}: {match.group(0)}")
    if hits:
        return False, "Forbidden strings found: " + "; ".join(hits)
    return True, "0 forbidden Cursor slugs, legacy rule paths, or unsafe flags"


def check_script_permissions(dist: Path) -> tuple[bool, str]:
    bad: list[str] = []
    for rel in REQUIRED_EXECUTABLE_SCRIPTS:
        p = dist / rel
        if not p.is_file():
            bad.append(f"missing {rel}")
        elif not bool(os.stat(p).st_mode & stat.S_IXUSR):
            bad.append(f"not executable {rel}")
    if bad:
        return False, "; ".join(bad)
    return True, f"All {len(REQUIRED_EXECUTABLE_SCRIPTS)} required scripts present and executable (0755)"


def check_idempotency(dist: Path) -> tuple[bool, str]:
    before = hash_tree(dist)
    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--out", str(dist), "--no-validate"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return False, f"Re-build failed:\n{proc.stdout}{proc.stderr}"
    after = hash_tree(dist)
    if before != after:
        return False, f"Non-idempotent build: {before[:12]} != {after[:12]}"
    return True, f"Idempotent build hash {after[:12]}"


def check_live_language_server() -> tuple[bool, str]:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if not addr or not csrf:
        return True, "Skipped live LS check (ANTIGRAVITY_LS_ADDRESS / ANTIGRAVITY_CSRF_TOKEN not set)"

    url = f"http://{addr}/exa.language_server_pb.LanguageServerService/GetAllPlugins"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json", "x-codeium-csrf-token": csrf},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    plugins = [p for p in data.get("plugins", []) if p.get("name") == "pstack"]
    if not plugins:
        return False, "pstack not discovered by GetAllPlugins"
    p = plugins[0]
    if p.get("disabled", False):
        return False, "pstack is marked disabled in GetAllPlugins"

    skill_names = {s.get("name") for s in p.get("skills", [])}
    agent_names = {(a.get("agent") or {}).get("name") or a.get("name") for a in p.get("agents", [])}
    rule_paths = [r.get("absolutePath", "") for r in p.get("rules", [])]

    missing_skills = {"poteto-swarm", "poteto-mode", "setup-pstack", "pstack-tdd", "pstack-teach"} - skill_names
    missing_agents = {"poteto-agent", "comment-sicko"} - agent_names
    has_rule = any(rp.endswith("rules/AGENTS.md") for rp in rule_paths)

    problems: list[str] = []
    if missing_skills:
        problems.append(f"missing skills {sorted(missing_skills)}")
    if missing_agents:
        problems.append(f"missing agents {sorted(missing_agents)}")
    if not has_rule:
        problems.append(f"missing rules/AGENTS.md in {rule_paths}")
    if problems:
        return False, "; ".join(problems)

    return (
        True,
        f"Live LS discovered pstack enabled: {len(skill_names)} skills, "
        f"agents={sorted(agent_names)}, rules={len(rule_paths)}",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify built and installed Antigravity pstack plugin.")
    parser.add_argument("--dist", type=Path, default=DEFAULT_DIST)
    parser.add_argument("--installed", type=Path, default=DEFAULT_INSTALLED)
    parser.add_argument("--agy-bin", default=DEFAULT_AGY_BIN)
    args = parser.parse_args(argv)

    checks = [
        ("agy validate (dist)", lambda: check_agy_validate(args.dist, args.agy_bin)),
        ("agy validate (installed)", lambda: check_agy_validate(args.installed, args.agy_bin)),
        ("frontmatter & sizes", lambda: check_frontmatter_and_sizes(args.dist)),
        ("skill collisions", lambda: check_collisions(args.dist)),
        ("relative markdown links", lambda: check_relative_links(args.dist)),
        ("forbidden strings", lambda: check_forbidden_strings(args.dist)),
        ("script permissions", lambda: check_script_permissions(args.dist)),
        ("build idempotency", lambda: check_idempotency(args.dist)),
        ("live Language Server", check_live_language_server),
    ]

    failed = 0
    for label, fn in checks:
        ok, detail = fn()
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {label}: {detail}")
        if not ok:
            failed += 1

    print(f"\nSummary: {len(checks) - failed}/{len(checks)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
