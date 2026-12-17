#!/usr/bin/env python3
"""Build and optionally install the Antigravity-native pstack plugin."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_CACHE_ROOT = Path.home() / ".cursor" / "plugins" / "cache" / "cursor-public" / "pstack"
DEFAULT_INSTALL_DIR = Path.home() / ".gemini" / "config" / "plugins" / "pstack"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIST_ROOT = REPO_ROOT / "dist" / "pstack"
DEFAULT_OVERLAY_ROOT = REPO_ROOT / "overlays" / "pstack"
DEFAULT_AGY_BIN = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")

EXCLUDED_TOP_LEVEL = {
    ".cursor-plugin",
    ".cache-complete",
    ".gitignore",
    "agents",
    "automations",
    "README.md",
}
EXCLUDED_SKILLS = {"make-bot-ui", "swarm"}
SKILL_RENAMES = {"tdd": "pstack-tdd", "teach": "pstack-teach"}
STRIPPED_FRONTMATTER_KEYS = {"icon", "color"}
EXECUTABLE_SCRIPT_NAMES = {"watch-pr", "statechart"}

FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)
POTETO_SUBAGENT_MODEL_BLOCK_RE = re.compile(
    r"\*\*Defaults for every `Task` call\.\*\*.*?\*\*Match the model to the job\.\*\*[^\n]*",
    re.DOTALL,
)

ANTIGRAVITY_SUBAGENT_MODEL_BLOCK = (
    "**Defaults for every delegated call.** Follow `rules/AGENTS.md` and "
    "`~/.gemini/config/rules/pstack-models.md` (written by `/setup-pstack`). "
    "Inside a native `swarm` (or nested headless `agy -p` panel), pass concrete validated "
    "model slugs per role (such as `claude-opus-5-5-high`, `claude-sonnet-5-5-high`, or "
    "`gemini-4-neon-xhigh`, hot-swapping via `swarm(action=\"model\")` on quota exhaustion). "
    "For single-delegate `invoke_subagent` calls outside a swarm, map the role to an "
    "Antigravity tier (`inherit`, `pro`, `flash`, `flash_lite`) rather than converting an "
    "ordinary chat into a swarm. Pass file pointers, not inlined blobs, and never pass "
    "unvalidated Cursor slugs."
)


@dataclasses.dataclass
class BuildReport:
    source: Path
    upstream_version: str
    built_version: str
    dist_root: Path
    skills_count: int
    principles_count: int
    warnings: list[str]


def parse_semver(version: str) -> tuple[int, ...]:
    match = re.match(r"^\s*v?(\d+(?:\.\d+)*)", version)
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(1).split("."))


def _read_plugin_version(plugin_dir: Path) -> str:
    manifest_path = plugin_dir / "plugin.json"
    if not manifest_path.is_file() or not (plugin_dir / "skills").is_dir():
        raise FileNotFoundError(f"Invalid upstream pstack directory: {plugin_dir}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    version = str(data.get("version", "")).strip()
    if not version:
        raise ValueError(f"Missing version in {manifest_path}")
    return version


def discover_upstream_source(cache_root: Path = DEFAULT_CACHE_ROOT) -> Path:
    if not cache_root.is_dir():
        raise FileNotFoundError(f"Upstream cache directory does not exist: {cache_root}")

    candidates: list[tuple[tuple[int, ...], str, Path]] = []
    for entry in sorted(cache_root.iterdir()):
        if not entry.is_dir():
            continue
        try:
            version = _read_plugin_version(entry)
        except (FileNotFoundError, ValueError, json.JSONDecodeError):
            continue
        candidates.append((parse_semver(version), entry.name, entry))

    if not candidates:
        raise FileNotFoundError(f"No valid upstream pstack plugin found under: {cache_root}")

    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


def _split_frontmatter(text: str) -> tuple[str | None, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None, text
    return match.group(1), text[match.end() :]


def normalize_skill_frontmatter(text: str, expected_name: str) -> str:
    fm_block, body = _split_frontmatter(text)
    if fm_block is None:
        return f"---\nname: {expected_name}\n---\n{body}"

    lines = fm_block.splitlines()
    out_lines: list[str] = []
    saw_name = False
    skipping_indented = False

    for line in lines:
        if skipping_indented:
            if line.startswith((" ", "\t")) or not line.strip():
                continue
            skipping_indented = False

        key_match = re.match(r"^([A-Za-z0-9_-]+)\s*:(.*)$", line)
        if key_match:
            key = key_match.group(1)
            if key in STRIPPED_FRONTMATTER_KEYS:
                skipping_indented = True
                continue
            if key == "name":
                out_lines.append(f"name: {expected_name}")
                saw_name = True
                continue
        out_lines.append(line)

    if not saw_name:
        out_lines.insert(0, f"name: {expected_name}")

    fm_text = "\n".join(out_lines)
    return f"---\n{fm_text}\n---\n{body}"


def _rewrite_link_targets_for_renamed_skills(text: str) -> str:
    replacements = [
        ("../tdd/SKILL.md", "../pstack-tdd/SKILL.md"),
        ("../tdd/", "../pstack-tdd/"),
        ("../teach/SKILL.md", "../pstack-teach/SKILL.md"),
        ("../teach/", "../pstack-teach/"),
        ("../swarm/SKILL.md", "../poteto-swarm/SKILL.md"),
        ("../swarm/", "../poteto-swarm/"),
    ]
    for old, new in replacements:
        text = text.replace(old, new)
    return text


def fold_principles(skills_dir: Path, principles_out: Path) -> list[str]:
    principles_out.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []

    for skill_dir in sorted(skills_dir.glob("principle-*")):
        if not skill_dir.is_dir():
            continue
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file():
            continue

        raw = skill_file.read_text(encoding="utf-8")
        _, body = _split_frontmatter(raw)
        body = body.lstrip("\r\n")

        def _shift_sibling_link(match: re.Match[str]) -> str:
            target = match.group(1)
            if target.startswith("principle-"):
                slug = target.split("/", 1)[0]
                return f"](./{slug}.md)"
            for old_name, new_name in SKILL_RENAMES.items():
                if target == f"{old_name}/SKILL.md" or target.startswith(f"{old_name}/"):
                    target = new_name + target[len(old_name) :]
            if target == "swarm/SKILL.md" or target.startswith("swarm/"):
                target = "poteto-swarm" + target[len("swarm") :]
            return f"](../../../{target})"

        body = re.sub(r"\]\(\.\./([^)\s]+)\)", _shift_sibling_link, body)
        dest = principles_out / f"{skill_dir.name}.md"
        dest.write_text(body, encoding="utf-8")
        moved.append(skill_dir.name)
        shutil.rmtree(skill_dir)

    return moved


def _rewrite_principle_links_for_file(text: str, rel_to_skills: Path) -> str:
    depth = len(rel_to_skills.parent.parts)
    if rel_to_skills.parts[:1] == ("poteto-mode",) and depth == 1:
        prefix = "references/principles"
    elif rel_to_skills.parts[:2] == ("poteto-mode", "playbooks"):
        prefix = "../references/principles"
    else:
        up = "../" * depth
        prefix = f"{up}poteto-mode/references/principles"

    text = re.sub(
        r"\]\(\.\./(principle-[a-z0-9-]+)/SKILL\.md\)",
        lambda m: f"]({prefix}/{m.group(1)}.md)",
        text,
    )
    text = re.sub(
        r"\]\(\./skills/(principle-[a-z0-9-]+)/SKILL\.md\)",
        lambda m: f"]({prefix}/{m.group(1)}.md)",
        text,
    )
    return text


def _normalize_cursor_model_slugs(text: str) -> str:
    text = re.sub(
        r"\(default `(?:claude-opus-5-5-xhigh-fast|claude-opus-5-5-high-fast|claude-opus-5-5-medium-fast|claude-fable-[a-z0-9-]+)`\)",
        "(see `~/.gemini/config/rules/pstack-models.md` and `rules/AGENTS.md`)",
        text,
    )
    text = re.sub(r"\bclaude-opus-5-5-xhigh(?:-fast)?\b", "claude-opus-5-5-high", text)
    text = re.sub(r"\bclaude-(opus|sonnet)-5-5-(high|medium|low)-fast\b", r"claude-\1-5-5-\2", text)
    text = re.sub(r"\bclaude-fable-[a-z0-9-]+\b", "claude-opus-5-5-high", text)
    return text


def rewrite_markdown_references(dist_root: Path) -> list[str]:
    warnings: list[str] = []
    skills_dir = dist_root / "skills"
    if skills_dir.is_dir():
        for md_path in sorted(skills_dir.rglob("*.md")):
            rel_to_skills = md_path.relative_to(skills_dir)
            text = md_path.read_text(encoding="utf-8")
            updated = _rewrite_link_targets_for_renamed_skills(text)
            updated = _rewrite_principle_links_for_file(updated, rel_to_skills)
            updated = updated.replace(
                "~/.cursor/rules/pstack-models.mdc",
                "~/.gemini/config/rules/pstack-models.md",
            )

            if rel_to_skills == Path("poteto-help/SKILL.md"):
                updated = re.sub(r"(?m)^[^\n]*make-bot-ui[^\n]*\r?\n?", "", updated)
                updated = updated.replace("../../docs/harness/claude-code.md", "../../rules/AGENTS.md")
                updated = updated.replace("[Claude Code adapter]", "[Antigravity harness adapter]")
                updated = updated.replace("`/teach`", "`/pstack-teach`")
                updated = updated.replace("`/swarm`", "`/poteto-swarm`")
                updated = updated.replace("`/tdd`", "`/pstack-tdd`")
                updated = updated.replace(
                    "Typing `/principle-<name>` still loads one on demand.",
                    "Leaf principle files live at `skills/poteto-mode/references/principles/principle-<name>.md` and are read on demand.",
                )

            if rel_to_skills == Path("poteto-mode/SKILL.md"):
                updated = updated.replace(
                    "Each leaf is the **principle-<title>** skill",
                    "Each leaf lives at `references/principles/principle-<title>.md`",
                )
                if POTETO_SUBAGENT_MODEL_BLOCK_RE.search(updated):
                    updated = POTETO_SUBAGENT_MODEL_BLOCK_RE.sub(
                        ANTIGRAVITY_SUBAGENT_MODEL_BLOCK, updated, count=1
                    )
                else:
                    warnings.append(
                        "poteto-mode/SKILL.md: expected upstream Subagents model block anchor not found; "
                        "verify model routing section manually."
                    )

            updated = _normalize_cursor_model_slugs(updated)

            if updated != text:
                md_path.write_text(updated, encoding="utf-8")

    guide_dir = dist_root / "docs" / "guide"
    if guide_dir.is_dir():
        for md_path in sorted(guide_dir.rglob("*.md")):
            text = md_path.read_text(encoding="utf-8")
            updated = text.replace("../harness/claude-code.md", "../../rules/AGENTS.md")
            updated = updated.replace("../../skills/tdd/SKILL.md", "../../skills/pstack-tdd/SKILL.md")
            updated = updated.replace("../../skills/teach/SKILL.md", "../../skills/pstack-teach/SKILL.md")
            updated = updated.replace("../../skills/swarm/SKILL.md", "../../skills/poteto-swarm/SKILL.md")
            updated = re.sub(
                r"\]\(\.\./\.\./skills/(principle-[a-z0-9-]+)/SKILL\.md\)",
                r"](../../skills/poteto-mode/references/principles/\1.md)",
                updated,
            )
            updated = re.sub(
                r"\[([^\]]+)\]\(\.\./\.\./automations/benny/[^)]+\)",
                r"\1 (Cursor-only, excluded in Antigravity)",
                updated,
            )
            updated = re.sub(
                r"\[([^\]]+)\]\(\.\./\.\./skills/make-bot-ui/[^)]+\)",
                r"\1 (Grok Bot-only, excluded in Antigravity)",
                updated,
            )
            updated = updated.replace(
                "~/.cursor/rules/pstack-models.mdc",
                "~/.gemini/config/rules/pstack-models.md",
            )
            updated = _normalize_cursor_model_slugs(updated)
            if updated != text:
                md_path.write_text(updated, encoding="utf-8")

    return warnings


def _ensure_script_permissions(dist_root: Path) -> None:
    for path in dist_root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix == ".sh" or path.name in EXECUTABLE_SCRIPT_NAMES:
            path.chmod(0o755)


def _stamp_manifest_version(dist_root: Path, built_version: str) -> None:
    manifest_path = dist_root / "plugin.json"
    if not manifest_path.is_file():
        return
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    data["version"] = built_version
    manifest_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def apply_overlay(overlay_root: Path, dist_root: Path, upstream_version: str) -> None:
    if overlay_root and overlay_root.is_dir():
        for src in sorted(overlay_root.rglob("*")):
            if src.is_dir():
                continue
            rel = src.relative_to(overlay_root)
            dest = dist_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)

    built_version = f"{upstream_version}-agy.1"
    _stamp_manifest_version(dist_root, built_version)
    _ensure_script_permissions(dist_root)


def install_plugin(
    dist_root: Path,
    install_dir: Path = DEFAULT_INSTALL_DIR,
    validate: bool = True,
    agy_bin: str = DEFAULT_AGY_BIN,
) -> None:
    install_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = install_dir.parent / f".{install_dir.name}.staging-{os.getpid()}"
    backup = install_dir.parent / f".{install_dir.name}.backup-{os.getpid()}"

    if staging.exists():
        shutil.rmtree(staging)
    if backup.exists():
        shutil.rmtree(backup)

    shutil.copytree(dist_root, staging)
    _ensure_script_permissions(staging)

    if validate:
        proc = subprocess.run(
            [agy_bin, "plugin", "validate", "--strict", str(staging)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            shutil.rmtree(staging, ignore_errors=True)
            raise RuntimeError(
                f"agy plugin validate --strict failed (exit {proc.returncode}):\n"
                f"{proc.stdout}{proc.stderr}"
            )

    had_existing = install_dir.exists() or install_dir.is_symlink()
    try:
        if had_existing:
            install_dir.rename(backup)
        staging.rename(install_dir)
    except Exception:
        if had_existing and backup.exists() and not install_dir.exists():
            backup.rename(install_dir)
        if staging.exists():
            shutil.rmtree(staging)
        raise
    else:
        if backup.exists():
            shutil.rmtree(backup)


def _copy_upstream_to_dist(source: Path, dist_root: Path) -> None:
    if dist_root.exists():
        shutil.rmtree(dist_root)
    dist_root.mkdir(parents=True, exist_ok=True)

    for entry in sorted(source.iterdir()):
        if entry.name in EXCLUDED_TOP_LEVEL:
            continue
        dest = dist_root / entry.name
        if entry.name == "docs" and entry.is_dir():
            for sub in sorted(entry.iterdir()):
                if sub.name == "harness":
                    continue
                sub_dest = dest / sub.name
                if sub.is_dir():
                    shutil.copytree(sub, sub_dest)
                else:
                    dest.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(sub, sub_dest)
        elif entry.name == "skills" and entry.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
            for skill_dir in sorted(entry.iterdir()):
                if not skill_dir.is_dir() or skill_dir.name in EXCLUDED_SKILLS:
                    continue
                target_name = SKILL_RENAMES.get(skill_dir.name, skill_dir.name)
                shutil.copytree(skill_dir, dest / target_name)
        elif entry.is_dir():
            shutil.copytree(entry, dest)
        else:
            shutil.copy2(entry, dest)


def build_pstack(
    source: Path,
    dist_root: Path = DEFAULT_DIST_ROOT,
    overlay_root: Path | None = DEFAULT_OVERLAY_ROOT,
    install_dir: Path | None = None,
    validate: bool = True,
    agy_bin: str = DEFAULT_AGY_BIN,
) -> BuildReport:
    upstream_version = _read_plugin_version(source)
    _copy_upstream_to_dist(source, dist_root)

    skills_dir = dist_root / "skills"
    principles_out = skills_dir / "poteto-mode" / "references" / "principles"
    moved_principles = fold_principles(skills_dir, principles_out)

    for skill_dir in sorted(skills_dir.iterdir()):
        if not skill_dir.is_dir():
            continue
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_file():
            raw = skill_md.read_text(encoding="utf-8")
            skill_md.write_text(
                normalize_skill_frontmatter(raw, expected_name=skill_dir.name),
                encoding="utf-8",
            )

    warnings = rewrite_markdown_references(dist_root)

    built_version = f"{upstream_version}-agy.1"
    if overlay_root is not None:
        apply_overlay(overlay_root, dist_root, upstream_version)
    else:
        _stamp_manifest_version(dist_root, built_version)
        _ensure_script_permissions(dist_root)

    skills_count = sum(1 for d in skills_dir.iterdir() if d.is_dir() and (d / "SKILL.md").is_file())

    if install_dir is not None:
        install_plugin(dist_root, install_dir=install_dir, validate=validate, agy_bin=agy_bin)

    return BuildReport(
        source=source,
        upstream_version=upstream_version,
        built_version=built_version,
        dist_root=dist_root,
        skills_count=skills_count,
        principles_count=len(moved_principles),
        warnings=warnings,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and install pstack for Antigravity.")
    parser.add_argument("--source", type=Path, default=None, help="Upstream pstack directory.")
    parser.add_argument("--out", type=Path, default=DEFAULT_DIST_ROOT, help="Output dist directory.")
    parser.add_argument(
        "--overlay",
        type=Path,
        default=DEFAULT_OVERLAY_ROOT,
        help="Overlay directory merged on top of transformed upstream.",
    )
    parser.add_argument("--install", action="store_true", help="Install into Antigravity plugins dir.")
    parser.add_argument(
        "--install-dir",
        type=Path,
        default=DEFAULT_INSTALL_DIR,
        help="Destination install directory when --install is passed.",
    )
    parser.add_argument("--no-validate", action="store_true", help="Skip agy plugin validate --strict.")
    parser.add_argument("--agy-bin", default=DEFAULT_AGY_BIN, help="Path to agy CLI binary.")
    args = parser.parse_args(argv)

    source = args.source if args.source is not None else discover_upstream_source()
    overlay = args.overlay if args.overlay.is_dir() else None
    install_dir = args.install_dir if args.install else None

    report = build_pstack(
        source=source,
        dist_root=args.out,
        overlay_root=overlay,
        install_dir=install_dir,
        validate=not args.no_validate,
        agy_bin=args.agy_bin,
    )
    print(
        f"Built pstack {report.built_version} from {report.source} -> {report.dist_root} "
        f"({report.skills_count} skills, {report.principles_count} folded principles)"
    )
    for warning in report.warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
