"""Core tests for the pstack-evolve plugin, templates, installer, and memory scaffolder."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = REPO_ROOT / "plugins" / "pstack-evolve"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-evolve.py"
INIT_MEMORY_SCRIPT = PLUGIN_SRC / "skills" / "memory-init" / "scripts" / "init_memory.py"
AUDIT_ROUTINES_SCRIPT = (
    REPO_ROOT / "plugins" / "dr-eggbot" / "skills" / "routine-healthcheck" / "scripts" / "audit-routines.py"
)
EXPECTED_SKILLS = (
    "dream",
    "dream-review",
    "evolve-skill",
    "memory-handoff",
    "memory-init",
    "taste",
)
EXPECTED_TEMPLATES = (
    "README.md",
    "decisions.md",
    "eval-grader-template.md",
    "facts.md",
    "handoff-template.md",
    "inbox.md",
    "me.md",
    "person-template.md",
    "project-template.md",
    "taste.md",
    "voice.md",
)
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestPstackEvolvePluginAndInstaller(unittest.TestCase):
    def test_plugin_manifest_and_skills_valid(self) -> None:
        manifest_path = PLUGIN_SRC / "plugin.json"
        self.assertTrue(manifest_path.is_file(), f"Missing {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("name"), "pstack-evolve")
        self.assertEqual(manifest.get("license"), "MIT")
        self.assertTrue((PLUGIN_SRC / manifest["logo"]).is_file())
        self.assertTrue((PLUGIN_SRC / "README.md").is_file())

        skills_dir = PLUGIN_SRC / "skills"
        found_skills = tuple(sorted(p.name for p in skills_dir.iterdir() if p.is_dir()))
        self.assertEqual(found_skills, EXPECTED_SKILLS)

        for skill_name in EXPECTED_SKILLS:
            skill_md = skills_dir / skill_name / "SKILL.md"
            self.assertTrue(skill_md.is_file(), f"Missing {skill_md}")
            raw = skill_md.read_text(encoding="utf-8")
            self.assertLess(len(raw.encode("utf-8")), 24000, f"{skill_md} exceeds 24 KB")
            match = FRONTMATTER_RE.match(raw)
            self.assertIsNotNone(match, f"{skill_md} missing YAML frontmatter")
            fm = match.group(1)
            self.assertRegex(fm, rf"(?m)^name:\s*{re.escape(skill_name)}\s*$")
            self.assertRegex(fm, r"(?m)^disable-model-invocation:\s*true\s*$")
            self.assertRegex(fm, r"(?m)^description:\s*.+")

        # Zero collisions with sibling plugins or user skills
        sibling_roots = [
            REPO_ROOT / "plugins" / "dr-eggbot" / "skills",
            REPO_ROOT / "overlays" / "pstack" / "skills",
            Path.home() / ".agents" / "skills",
        ]
        skill_set = set(EXPECTED_SKILLS)
        for root in sibling_roots:
            if root.is_dir():
                existing = {p.name for p in root.iterdir() if p.is_dir()}
                self.assertEqual(
                    sorted(skill_set & existing),
                    [],
                    f"Skill collision with {root}",
                )

    def test_schema_templates_exist_and_under_one_page(self) -> None:
        self.assertTrue((PLUGIN_SRC / "schema" / "README.md").is_file())
        tdir = PLUGIN_SRC / "schema" / "templates"
        self.assertTrue(tdir.is_dir(), f"Missing {tdir}")
        found = tuple(sorted(p.name for p in tdir.iterdir() if p.is_file()))
        self.assertEqual(found, EXPECTED_TEMPLATES)
        for name in EXPECTED_TEMPLATES:
            lines = (tdir / name).read_text(encoding="utf-8").splitlines()
            self.assertGreater(len(lines), 0)
            self.assertLessEqual(len(lines), 60, f"Template {name} exceeds 60 lines")

    def test_build_evolve_stages_validates_and_installs(self) -> None:
        mod = _load_module("build_evolve_test", BUILD_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-evolve-build-") as td:
            root = Path(td)
            dist_root = root / "dist" / "pstack-evolve"
            install_dir = root / "config" / "plugins" / "pstack-evolve"
            report = mod.build_evolve(
                source=PLUGIN_SRC,
                dist_root=dist_root,
                install_dir=install_dir,
                validate=True,
            )
            self.assertTrue(report.validated)
            self.assertEqual(tuple(report.skills), EXPECTED_SKILLS)
            self.assertEqual(report.install_dir, install_dir)
            self.assertTrue((dist_root / "plugin.json").is_file())
            self.assertTrue((install_dir / "plugin.json").is_file())
            # Markdown mode normalized to 0644
            mode = stat.S_IMODE(os.stat(install_dir / "README.md").st_mode)
            self.assertEqual(mode, 0o644)
            # Idempotent re-install over existing pstack-evolve succeeds
            report2 = mod.build_evolve(
                source=PLUGIN_SRC,
                dist_root=dist_root,
                install_dir=install_dir,
                validate=True,
            )
            self.assertTrue(report2.validated)

    def test_build_evolve_refuses_symlinks_and_foreign_destination(self) -> None:
        mod = _load_module("build_evolve_test_neg", BUILD_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-evolve-neg-") as td:
            root = Path(td)
            foreign = root / "config" / "plugins" / "pstack-evolve"
            foreign.mkdir(parents=True)
            (foreign / "unrelated.txt").write_text("do not delete\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.build_evolve(
                    source=PLUGIN_SRC,
                    dist_root=root / "dist" / "pstack-evolve",
                    install_dir=foreign,
                    validate=False,
                )
            self.assertTrue((foreign / "unrelated.txt").is_file())

            # Symlink inside source copy must be rejected
            bad_src = root / "bad-src"
            bad_src.mkdir()
            (bad_src / "plugin.json").write_text(
                json.dumps({"name": "pstack-evolve", "version": "0.1.0"}),
                encoding="utf-8",
            )
            os.symlink("/etc/hosts", bad_src / "leak.md")
            with self.assertRaises(ValueError):
                mod.build_evolve(
                    source=bad_src,
                    dist_root=root / "dist2" / "pstack-evolve",
                    install_dir=None,
                    validate=False,
                )


class TestInitMemoryScaffolder(unittest.TestCase):
    def test_init_memory_creates_private_git_repo_and_is_idempotent(self) -> None:
        mod = _load_module("init_memory_test", INIT_MEMORY_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-mem-") as td:
            root = Path(td)
            projects_root = root / "Projects"
            projects_root.mkdir()
            mem_dir = projects_root / ".pstack-evolve" / "memory"

            res1 = mod.init_memory_repo(
                mem_dir,
                projects_root=projects_root,
                templates_dir=PLUGIN_SRC / "schema" / "templates",
            )
            self.assertTrue(res1["git_initialized"])
            self.assertTrue((mem_dir / ".git").is_dir())
            for subdir in (
                "people",
                "projects",
                "handoffs",
                "proposed",
                "proposed/archive",
                "metrics",
                "reports",
                "skills",
                "evals",
            ):
                self.assertTrue((mem_dir / subdir).is_dir(), f"Missing {subdir}")
            for fname in ("README.md", "me.md", "voice.md", "facts.md", "decisions.md", "taste.md", "inbox.md", ".gitignore"):
                self.assertTrue((mem_dir / fname).is_file(), f"Missing {fname}")

            # Verify git branch main, 1 commit, 0 remotes
            branch = subprocess.check_output(
                ["git", "-C", str(mem_dir), "branch", "--show-current"], text=True
            ).strip()
            self.assertEqual(branch, "main")
            remotes = subprocess.check_output(
                ["git", "-C", str(mem_dir), "remote", "-v"], text=True
            ).strip()
            self.assertEqual(remotes, "")
            commits = subprocess.check_output(
                ["git", "-C", str(mem_dir), "rev-list", "--count", "HEAD"], text=True
            ).strip()
            self.assertEqual(commits, "1")

            # User edits survive re-running init_memory_repo
            custom = "# About Me\n- Role: Custom Edited\n"
            (mem_dir / "me.md").write_text(custom, encoding="utf-8")
            res2 = mod.init_memory_repo(
                mem_dir,
                projects_root=projects_root,
                templates_dir=PLUGIN_SRC / "schema" / "templates",
            )
            self.assertFalse(res2["git_initialized"])
            self.assertEqual((mem_dir / "me.md").read_text(encoding="utf-8"), custom)

    def test_init_memory_refuses_symlink_target_or_parent(self) -> None:
        mod = _load_module("init_memory_test_sym", INIT_MEMORY_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-mem-sym-") as td:
            root = Path(td)
            real_dir = root / "real"
            real_dir.mkdir()
            link_parent = root / "link_parent"
            os.symlink(real_dir, link_parent)
            with self.assertRaises(ValueError):
                mod.init_memory_repo(
                    link_parent / "memory",
                    projects_root=root,
                    templates_dir=PLUGIN_SRC / "schema" / "templates",
                )

            link_target = root / "link_target"
            os.symlink(real_dir, link_target)
            with self.assertRaises(ValueError):
                mod.init_memory_repo(
                    link_target,
                    projects_root=root,
                    templates_dir=PLUGIN_SRC / "schema" / "templates",
                )

    def test_init_memory_pointer_rule_cap_and_atomic_write(self) -> None:
        mod = _load_module("init_memory_test_rule", INIT_MEMORY_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-mem-rule-") as td:
            root = Path(td)
            projects_root = root / "Projects"
            projects_root.mkdir()
            mem_dir = projects_root / ".pstack-evolve" / "memory"
            rule_path = root / "rules" / "pstack-memory.md"

            res = mod.init_memory_repo(
                mem_dir,
                projects_root=projects_root,
                templates_dir=PLUGIN_SRC / "schema" / "templates",
                write_rule=True,
                rule_path=rule_path,
            )
            self.assertTrue(rule_path.is_file())
            raw = rule_path.read_bytes()
            self.assertLessEqual(len(raw), mod.POINTER_RULE_MAX_BYTES)
            self.assertEqual(res["rule_bytes"], len(raw))
            mode = stat.S_IMODE(os.stat(rule_path).st_mode)
            self.assertEqual(mode, 0o600)
            text = raw.decode("utf-8")
            self.assertIn(str(mem_dir.resolve()), text)
            self.assertIn("on demand", text.lower())
            self.assertIn("public", text.lower())

    def test_init_memory_seed_projects_skips_dotfiles_and_non_git(self) -> None:
        mod = _load_module("init_memory_test_seed", INIT_MEMORY_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="pstack-mem-seed-") as td:
            root = Path(td)
            projects_root = root / "Projects"
            (projects_root / "repo-alpha" / ".git").mkdir(parents=True)
            (projects_root / ".worktrees" / ".git").mkdir(parents=True)
            (projects_root / ".archive" / ".git").mkdir(parents=True)
            (projects_root / "plain-notes").mkdir(parents=True)
            mem_dir = projects_root / ".pstack-evolve" / "memory"

            res = mod.init_memory_repo(
                mem_dir,
                projects_root=projects_root,
                templates_dir=PLUGIN_SRC / "schema" / "templates",
                seed_projects=True,
            )
            self.assertEqual(res["seeded_projects"], ["repo-alpha"])
            self.assertTrue((mem_dir / "projects" / "repo-alpha.md").is_file())
            self.assertFalse((mem_dir / "projects" / ".worktrees.md").exists())
            self.assertFalse((mem_dir / "projects" / "plain-notes.md").exists())

    def test_init_memory_sidecar_passes_routine_healthcheck_and_checks_orphans(self) -> None:
        mod = _load_module("init_memory_test_sc", INIT_MEMORY_SCRIPT)
        audit_mod = _load_module("audit_routines_test", AUDIT_ROUTINES_SCRIPT)
        # Use a durable non-/tmp directory so audit-routines.py does not flag /tmp as ephemeral
        cache_base = Path.home() / ".cache"
        cache_base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="pstack-evolve-sc-", dir=cache_base) as td:
            root = Path(td)
            projects_root = root / "Projects"
            projects_root.mkdir()
            mem_dir = projects_root / ".pstack-evolve" / "memory"
            fake_plugin = root / "plugins" / "pstack-evolve"
            (fake_plugin / "skills" / "dream" / "scripts").mkdir(parents=True)
            (fake_plugin / "skills" / "dream" / "SKILL.md").write_text("# dream\n", encoding="utf-8")
            (fake_plugin / "skills" / "dream" / "scripts" / "dream_scan.py").write_text(
                "#!/usr/bin/env python3\n", encoding="utf-8"
            )
            sidecars_dir = root / "sidecars"
            sidecar_dir = sidecars_dir / mod.SIDECAR_SLUG
            config_json = root / "config.json"
            original_cfg = json.dumps({"sidecars": {mod.SIDECAR_SLUG: {"enabled": False}}}, indent=2) + "\n"
            config_json.write_text(original_cfg, encoding="utf-8")

            res = mod.init_memory_repo(
                mem_dir,
                projects_root=projects_root,
                templates_dir=PLUGIN_SRC / "schema" / "templates",
                write_sidecar=True,
                sidecar_dir=sidecar_dir,
                config_path=config_json,
                plugin_dir=fake_plugin,
                tz="America/Los_Angeles",
                cron="0 23 * * *",
            )
            # config.json must NEVER be modified, and orphan entry must be reported
            self.assertEqual(config_json.read_text(encoding="utf-8"), original_cfg)
            self.assertTrue(res["orphan_config_entry"])
            self.assertTrue((sidecar_dir / "sidecar.json").is_file())

            # Run real dr-eggbot audit-routines.py against our generated sidecar
            report = audit_mod.run_audit(
                sidecars_dir=sidecars_dir,
                plugins_dir=root / "empty-plugins",
                sidecar_data_dir=root / "empty-sidecar-data",
                state_dir=root / "empty-state",
                config_json=config_json,
            )
            self.assertEqual(len(report["routines"]), 1)
            routine = report["routines"][0]
            self.assertEqual(routine["id"], mod.SIDECAR_SLUG)
            self.assertEqual(routine["findings"], [], f"Unexpected routine findings: {routine['findings']}")


if __name__ == "__main__":
    unittest.main()
