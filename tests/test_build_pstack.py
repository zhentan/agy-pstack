import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-pstack.py"


def load_build_module():
    if not BUILD_SCRIPT.exists():
        raise ModuleNotFoundError(f"Missing build script: {BUILD_SCRIPT}")
    spec = importlib.util.spec_from_file_location("build_pstack_mod", BUILD_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def write_text(path: Path, content: str, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if executable:
        path.chmod(0o755)


def make_synthetic_upstream(root: Path, version: str = "0.15.51", include_subagents_block: bool = True) -> Path:
    write_text(
        root / "plugin.json",
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "pstack",
                "version": version,
                "description": "synthetic upstream pstack",
            },
            indent=2,
        ),
    )
    write_text(root / "LICENSE", "MIT License\n")
    write_text(root / ".cache-complete", "")
    write_text(root / ".cursor-plugin" / "plugin.json", '{"name":"pstack"}')
    write_text(root / "assets" / "logo.png", "PNG")
    write_text(root / "automations" / "benny" / "README.md", "benny")
    write_text(root / "docs" / "harness" / "claude-code.md", "claude adapter")
    write_text(root / "docs" / "guide" / "01-setup.md", "# Setup\n")
    write_text(
        root / "agents" / "poteto-agent.md",
        "---\nname: poteto-agent\nmodel: claude-opus-5-5-xhigh-fast\n---\nbody\n",
    )

    write_text(
        root / "skills" / "make-bot-ui" / "SKILL.md",
        "---\nname: make-bot-ui\ndescription: Grok Bot UI\ndisable-model-invocation: true\n---\n# Bot UI\n",
    )
    write_text(
        root / "skills" / "swarm" / "SKILL.md",
        "---\nname: swarm\ndescription: Upstream swarm\ndisable-model-invocation: true\n---\n# Swarm\n",
    )
    write_text(
        root / "skills" / "tdd" / "SKILL.md",
        "---\nname: tdd\ndescription: Upstream TDD\ndisable-model-invocation: true\n---\n# TDD\n",
    )
    write_text(
        root / "skills" / "teach" / "SKILL.md",
        "---\nname: teach\ndescription: Upstream teach\ndisable-model-invocation: true\n---\n# Teach\n",
    )
    write_text(
        root / "skills" / "benchmark-checklist" / "SKILL.md",
        "---\nname: benchmark-checklist\ndescription: Check numbers\ndisable-model-invocation: true\n---\n# Benchmark\n",
    )
    write_text(
        root / "skills" / "principle-explain-the-number" / "SKILL.md",
        "---\nname: principle-explain-the-number\ndescription: Explain numbers\ndisable-model-invocation: true\n---\n"
        "# Explain the Number\n\n"
        "For a performance number, run the [benchmark-checklist](../benchmark-checklist/SKILL.md) skill.\n",
    )
    write_text(
        root / "skills" / "principle-prove-it-works" / "SKILL.md",
        "---\nname: principle-prove-it-works\ndescription: Prove it\ndisable-model-invocation: true\n---\n"
        "# Prove It Works\n\nVerify on the real artifact.\n",
    )
    write_text(
        root / "skills" / "poteto-help" / "SKILL.md",
        "---\nname: poteto-help\ndescription: Help\ndisable-model-invocation: true\n---\n"
        "# Help\n\n"
        "- No `~/.cursor/rules/pstack-models.mdc` means defaults.\n"
        "The [README](../../README.md) and [Claude Code adapter](../../docs/harness/claude-code.md).\n"
        "| Understand | [`/teach`](../teach/SKILL.md) |\n"
        "| Fan out | [`/swarm`](../swarm/SKILL.md) |\n"
        "| Test first | [`/tdd`](../tdd/SKILL.md) |\n"
        "| Build a page whose buttons wake a Grok Bot over a webhook | [`/make-bot-ui`](../make-bot-ui/SKILL.md) |\n",
    )

    if include_subagents_block:
        subagents_section = (
            "## Subagents\n\n"
            "**Use `subagent_type: \"poteto-agent\"` for any subagent you spawn directly inside a playbook step.**\n\n"
            "**Defaults for every `Task` call.** `/setup-pstack` writes `~/.cursor/rules/pstack-models.mdc`, "
            "whose per-role lines override the defaults below and the role models in the routed skills (`arena`, `swarm`, `interrogate`).\n\n"
            "- Code, prose, and judgment: `claude-opus-5-5-xhigh-fast`.\n"
            "- Trivial mechanical edits: `claude-opus-5-5-high-fast`.\n"
            "- Diverse review and design panels: one runner each on `claude-fable-5-2-high`, `claude-opus-5-5-high-fast`, and `gemini-4-neon-xhigh`.\n\n"
            "**Fable 5.2 is an exception.** It runs outside a panel only when the user named it.\n\n"
            "**Match the model to the job.** Opus 5.5 always runs its `-fast` slug. Verification always runs on `claude-opus-5-5-high-fast`.\n\n"
            "You own every subagent's work.\n"
        )
    else:
        subagents_section = "## Subagents\n\nCompletely changed upstream wording.\n"

    write_text(
        root / "skills" / "poteto-mode" / "SKILL.md",
        "---\nname: poteto-mode\ndescription: poteto style\ndisable-model-invocation: true\nicon: crown\ncolor: yellow\n---\n"
        "# Poteto mode\n\n"
        "## Principles\n\n"
        "Each leaf is the **principle-<title>** skill.\n\n"
        f"{subagents_section}\n"
        "## Playbooks\n\nOpen `playbooks/<title>.md`.\n",
    )
    write_text(
        root / "skills" / "poteto-mode" / "playbooks" / "feature.md",
        "### Feature\n\nDelegate code-writing to a subagent using your configured feature model (default `claude-opus-5-5-xhigh-fast`).\n",
    )
    write_text(
        root / "skills" / "show-me-your-work" / "SKILL.md",
        "---\nname: show-me-your-work\ndescription: Audit log\ndisable-model-invocation: true\n---\n# Show me\n",
    )
    write_text(
        root / "skills" / "show-me-your-work" / "scripts" / "log.sh",
        "#!/usr/bin/env bash\necho ok\n",
        executable=True,
    )
    write_text(
        root / "skills" / "show-me-your-work" / "references" / "decision-log-template.tsv",
        "ts\tphase\tdecision\twhy\tevidence\tresult\n",
    )
    return root


class TestBuildPstack(unittest.TestCase):
    def test_discover_upstream_source_picks_highest_semver(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            make_synthetic_upstream(cache / "aaa-old", version="0.15.9")
            make_synthetic_upstream(cache / "bbb-new", version="0.15.51")
            picked = mod.discover_upstream_source(cache)
            self.assertEqual(picked.name, "bbb-new")

            missing = cache / "does-not-exist"
            with self.assertRaises(FileNotFoundError):
                mod.discover_upstream_source(missing)

    def test_normalize_skill_frontmatter_preserves_disable_model_invocation_and_strips_cursor_keys(self):
        mod = load_build_module()
        raw = (
            "---\n"
            "name: old\n"
            'description: "Test skill"\n'
            "disable-model-invocation: true\n"
            "icon: crown\n"
            "color: yellow\n"
            "---\n\n"
            "# Body\n\nHello.\n"
        )
        normalized = mod.normalize_skill_frontmatter(raw, expected_name="poteto-mode")
        self.assertIn("name: poteto-mode\n", normalized)
        self.assertIn("disable-model-invocation: true\n", normalized)
        self.assertNotIn("icon:", normalized)
        self.assertNotIn("color:", normalized)
        self.assertTrue(normalized.endswith("# Body\n\nHello.\n"))

    def test_fold_principles_strips_frontmatter_and_shifts_relative_links(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            upstream = make_synthetic_upstream(Path(td) / "upstream")
            skills_dir = upstream / "skills"
            principles_out = skills_dir / "poteto-mode" / "references" / "principles"
            moved = mod.fold_principles(skills_dir, principles_out)
            self.assertEqual(
                sorted(moved),
                ["principle-explain-the-number", "principle-prove-it-works"],
            )
            self.assertFalse((skills_dir / "principle-explain-the-number").exists())
            self.assertFalse((skills_dir / "principle-prove-it-works").exists())

            explain_md = (principles_out / "principle-explain-the-number.md").read_text(encoding="utf-8")
            self.assertFalse(explain_md.lstrip().startswith("---"))
            self.assertIn("](../../../benchmark-checklist/SKILL.md)", explain_md)
            self.assertNotIn("](../benchmark-checklist/SKILL.md)", explain_md)

    def test_build_pstack_excludes_dead_weight_renames_collisions_and_rewrites_cursor_slugs(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            upstream = make_synthetic_upstream(root / "upstream")
            dist = root / "dist" / "pstack"
            report = mod.build_pstack(source=upstream, dist_root=dist, overlay_root=None, validate=False)

            self.assertEqual(report.upstream_version, "0.15.51")
            self.assertEqual(report.built_version, "0.15.51-agy.1")
            self.assertEqual(report.principles_count, 2)
            self.assertEqual(report.warnings, [])

            for excluded in [
                dist / "automations",
                dist / ".cursor-plugin",
                dist / ".cache-complete",
                dist / "docs" / "harness",
                dist / "skills" / "make-bot-ui",
                dist / "skills" / "swarm",
                dist / "skills" / "tdd",
                dist / "skills" / "teach",
            ]:
                self.assertFalse(excluded.exists(), f"Should be excluded: {excluded}")

            tdd_txt = (dist / "skills" / "pstack-tdd" / "SKILL.md").read_text(encoding="utf-8")
            teach_txt = (dist / "skills" / "pstack-teach" / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("name: pstack-tdd\n", tdd_txt)
            self.assertIn("name: pstack-teach\n", teach_txt)
            self.assertIn("disable-model-invocation: true\n", tdd_txt)

            help_txt = (dist / "skills" / "poteto-help" / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("make-bot-ui", help_txt)
            self.assertIn("../../rules/AGENTS.md", help_txt)
            self.assertIn("../pstack-tdd/SKILL.md", help_txt)
            self.assertIn("../pstack-teach/SKILL.md", help_txt)
            self.assertIn("../poteto-swarm/SKILL.md", help_txt)

            for md_file in (dist / "skills").rglob("*.md"):
                txt = md_file.read_text(encoding="utf-8")
                for forbidden in [
                    "claude-opus-5-5-xhigh-fast",
                    "claude-opus-5-5-high-fast",
                    "claude-fable-5-2-high",
                    "~/.cursor/rules/pstack-models.mdc",
                ]:
                    self.assertNotIn(forbidden, txt, f"{forbidden} leaked in {md_file}")

    def test_overlay_merges_without_clobbering_sibling_scripts_and_stamps_version(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            upstream = make_synthetic_upstream(root / "upstream", version="0.15.51")
            overlay = root / "overlay"
            write_text(
                overlay / "plugin.json",
                json.dumps({"name": "pstack", "version": "0.0.0-agy.1", "logo": "assets/logo.png"}),
            )
            write_text(
                overlay / "skills" / "show-me-your-work" / "SKILL.md",
                "---\nname: show-me-your-work\ndescription: Overlaid\ndisable-model-invocation: true\n---\n# Overlaid\n",
            )
            dist = root / "dist" / "pstack"
            mod.build_pstack(source=upstream, dist_root=dist, overlay_root=overlay, validate=False)

            manifest = json.loads((dist / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["version"], "0.15.51-agy.1")
            self.assertEqual(manifest["logo"], "assets/logo.png")

            overlaid_skill = (dist / "skills" / "show-me-your-work" / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("# Overlaid", overlaid_skill)

            log_sh = dist / "skills" / "show-me-your-work" / "scripts" / "log.sh"
            self.assertTrue(log_sh.exists(), "Overlay clobbered sibling scripts/log.sh")
            self.assertTrue(bool(os.stat(log_sh).st_mode & stat.S_IXUSR))
            self.assertTrue((dist / "skills" / "show-me-your-work" / "references" / "decision-log-template.tsv").exists())

    def test_install_plugin_atomic_swap_removes_ghost_files(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            upstream = make_synthetic_upstream(root / "upstream")
            dist = root / "dist" / "pstack"
            install_dir = root / "installed" / "pstack"
            write_text(install_dir / "skills" / "ghost-skill" / "SKILL.md", "ghost")

            mod.build_pstack(source=upstream, dist_root=dist, overlay_root=None, install_dir=install_dir, validate=False)
            self.assertFalse((install_dir / "skills" / "ghost-skill").exists())
            self.assertTrue((install_dir / "skills" / "poteto-mode" / "SKILL.md").exists())

            first_snapshot = sorted(str(p.relative_to(install_dir)) for p in install_dir.rglob("*"))
            mod.build_pstack(source=upstream, dist_root=dist, overlay_root=None, install_dir=install_dir, validate=False)
            second_snapshot = sorted(str(p.relative_to(install_dir)) for p in install_dir.rglob("*"))
            self.assertEqual(first_snapshot, second_snapshot)

    def test_rewrite_warns_when_expected_upstream_anchor_missing(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            upstream = make_synthetic_upstream(root / "upstream", include_subagents_block=False)
            dist = root / "dist" / "pstack"
            report = mod.build_pstack(source=upstream, dist_root=dist, overlay_root=None, validate=False)
            self.assertTrue(
                any("poteto-mode/SKILL.md" in w for w in report.warnings),
                f"Expected drift warning, got: {report.warnings}",
            )

    def test_rewrite_normalizes_all_cursor_fast_xhigh_and_fable_slugs(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            upstream = make_synthetic_upstream(root / "upstream")
            write_text(
                upstream / "skills" / "poteto-mode" / "playbooks" / "eval.md",
                "### Eval\n\n"
                "Dispatcher runs on `claude-opus-5-5-medium-fast`, helper on `claude-sonnet-5-5-low-fast`, "
                "legacy on `claude-fable-5-2-medium` and `claude-opus-5-5-xhigh`.\n",
            )
            dist = root / "dist" / "pstack"
            mod.build_pstack(source=upstream, dist_root=dist, overlay_root=None, validate=False)
            eval_txt = (dist / "skills" / "poteto-mode" / "playbooks" / "eval.md").read_text(encoding="utf-8")
            self.assertNotIn("-fast", eval_txt)
            self.assertNotIn("claude-fable-", eval_txt)
            self.assertNotIn("claude-opus-5-5-xhigh", eval_txt)
            self.assertIn("claude-opus-5-5-medium", eval_txt)
            self.assertIn("claude-sonnet-5-5-low", eval_txt)

    def test_rewrite_fixes_docs_guide_links_and_drops_excluded_targets(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            upstream = make_synthetic_upstream(root / "upstream")
            write_text(
                upstream / "docs" / "guide" / "01-setup.md",
                "See [adapter](../harness/claude-code.md) and [teach](../../skills/teach/SKILL.md) "
                "and [swarm](../../skills/swarm/SKILL.md) and [tdd](../../skills/tdd/SKILL.md).\n",
            )
            write_text(
                upstream / "docs" / "guide" / "07-overnight.md",
                "Read [benny](../../automations/benny/README.md) and [agents](../../automations/benny/FOR_AGENTS.md).\n",
            )
            write_text(
                upstream / "docs" / "guide" / "08-principles.md",
                "See [prove](../../skills/principle-prove-it-works/SKILL.md).\n",
            )
            write_text(
                upstream / "docs" / "guide" / "09-make-it-yours.md",
                "See [bot ui](../../skills/make-bot-ui/SKILL.md).\n",
            )
            dist = root / "dist" / "pstack"
            mod.build_pstack(source=upstream, dist_root=dist, overlay_root=None, validate=False)

            g1 = (dist / "docs" / "guide" / "01-setup.md").read_text(encoding="utf-8")
            self.assertIn("../../rules/AGENTS.md", g1)
            self.assertIn("../../skills/pstack-teach/SKILL.md", g1)
            self.assertIn("../../skills/poteto-swarm/SKILL.md", g1)
            self.assertIn("../../skills/pstack-tdd/SKILL.md", g1)
            self.assertNotIn("../harness/claude-code.md", g1)

            g7 = (dist / "docs" / "guide" / "07-overnight.md").read_text(encoding="utf-8")
            self.assertNotIn("../../automations/benny/", g7)

            g8 = (dist / "docs" / "guide" / "08-principles.md").read_text(encoding="utf-8")
            self.assertIn("../../skills/poteto-mode/references/principles/principle-prove-it-works.md", g8)

            g9 = (dist / "docs" / "guide" / "09-make-it-yours.md").read_text(encoding="utf-8")
            self.assertNotIn("../../skills/make-bot-ui/", g9)

    def test_poteto_help_updates_visible_slash_labels_and_principle_instructions(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            upstream = make_synthetic_upstream(root / "upstream")
            write_text(
                upstream / "skills" / "poteto-help" / "SKILL.md",
                "---\nname: poteto-help\ndescription: Help\ndisable-model-invocation: true\n---\n"
                "# Help\n\n"
                "| Understand | [`/teach`](../teach/SKILL.md) |\n"
                "| Fan out | [`/swarm`](../swarm/SKILL.md) |\n"
                "| Test first | [`/tdd`](../tdd/SKILL.md) |\n"
                "- `/how` and `/teach` explain. `/swarm` fans out.\n"
                "Typing `/principle-<name>` still loads one on demand.\n",
            )
            dist = root / "dist" / "pstack"
            mod.build_pstack(source=upstream, dist_root=dist, overlay_root=None, validate=False)
            help_txt = (dist / "skills" / "poteto-help" / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("[`/pstack-teach`](../pstack-teach/SKILL.md)", help_txt)
            self.assertIn("[`/poteto-swarm`](../poteto-swarm/SKILL.md)", help_txt)
            self.assertIn("[`/pstack-tdd`](../pstack-tdd/SKILL.md)", help_txt)
            self.assertNotIn("`/teach`", help_txt)
            self.assertNotIn("`/swarm`", help_txt)
            self.assertNotIn("`/tdd`", help_txt)
            self.assertNotIn("Typing `/principle-<name>`", help_txt)
            self.assertIn("references/principles/", help_txt)

    def test_install_plugin_preserves_existing_install_when_validation_fails(self):
        mod = load_build_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            upstream = make_synthetic_upstream(root / "upstream")
            dist = root / "dist" / "pstack"
            install_dir = root / "installed" / "pstack"
            write_text(install_dir / "sentinel.txt", "keep-me\n")

            with self.assertRaises(RuntimeError):
                mod.build_pstack(
                    source=upstream,
                    dist_root=dist,
                    overlay_root=None,
                    install_dir=install_dir,
                    validate=True,
                    agy_bin="/bin/false",
                )
            self.assertTrue((install_dir / "sentinel.txt").is_file(), "Existing install was clobbered on validation failure")
            self.assertEqual((install_dir / "sentinel.txt").read_text(encoding="utf-8"), "keep-me\n")


if __name__ == "__main__":
    unittest.main()
