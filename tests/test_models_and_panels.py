import importlib.util
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OVERLAY_ROOT = REPO_ROOT / "overlays" / "pstack"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-pstack.py"

SKILL_PATHS = {
    "setup-pstack": OVERLAY_ROOT / "skills" / "setup-pstack" / "SKILL.md",
    "arena": OVERLAY_ROOT / "skills" / "arena" / "SKILL.md",
    "interrogate": OVERLAY_ROOT / "skills" / "interrogate" / "SKILL.md",
    "show-me-your-work": OVERLAY_ROOT / "skills" / "show-me-your-work" / "SKILL.md",
}

FORBIDDEN_STRINGS = [
    "--dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
    "claude-fable-",
    "claude-opus-5-5-xhigh-fast",
    "claude-opus-5-5-high-fast",
    "pstack-models.mdc",
    "~/.cursor/",
]


def load_build_module():
    spec = importlib.util.spec_from_file_location("build_pstack_mod_t4", BUILD_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestModelsAndPanels(unittest.TestCase):
    def test_frontmatter_discovery_rules(self):
        for name, path in SKILL_PATHS.items():
            raw = path.read_text(encoding="utf-8")
            self.assertLess(len(raw.encode("utf-8")), 24000, f"{name} exceeds 24KB")
            m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?", raw, re.DOTALL)
            self.assertIsNotNone(m, f"{name} missing frontmatter")
            fm = m.group(1)
            self.assertIn(f"name: {name}", fm)
            if name == "setup-pstack":
                self.assertNotIn("disable-model-invocation", fm)
            else:
                self.assertIn("disable-model-invocation: true", fm)

    def test_no_forbidden_flags_or_cursor_slugs(self):
        for name, path in SKILL_PATHS.items():
            raw = path.read_text(encoding="utf-8")
            for forbidden in FORBIDDEN_STRINGS:
                self.assertNotIn(forbidden, raw, f"Forbidden string '{forbidden}' found in {name}")

    def test_setup_pstack_contract(self):
        raw = SKILL_PATHS["setup-pstack"].read_text(encoding="utf-8")
        for required in [
            "agy models",
            'swarm(action="models"',
            "~/.gemini/config/rules/pstack-models.md",
            "trigger: always_on",
            "ask_question",
            "large",
            "medium",
            "small",
            "claude-opus-5-5-high",
            "gemini-4-neon-xhigh",
            "invoke_subagent",
            "inherit",
            "pro",
            "flash",
            "flash_lite",
            "codex:",
            "~/.codex/config.toml",
        ]:
            self.assertIn(required, raw, f"setup-pstack missing: {required}")

    def test_arena_and_interrogate_option3_split_backend(self):
        for name in ("arena", "interrogate"):
            raw = SKILL_PATHS[name].read_text(encoding="utf-8")
            for required in [
                "swarm",
                'workspace: "branch"',
                "agy -p",
                "--mode plan",
                "--mode auto",
                "worktree",
                "codex:<model>",
                "codex exec",
            ]:
                self.assertIn(required, raw, f"{name} missing split-backend requirement: {required}")

    def test_show_me_your_work_and_log_sh_smoke(self):
        raw = SKILL_PATHS["show-me-your-work"].read_text(encoding="utf-8")
        for required in [
            "scripts/log.sh",
            "transcript.jsonl",
            "--mode plan",
            "--add-dir",
            "reviewed by",
            "Attention",
            "codex exec",
        ]:
            self.assertIn(required, raw, f"show-me-your-work missing: {required}")

        mod = load_build_module()
        upstream = mod.discover_upstream_source()
        with tempfile.TemporaryDirectory() as td:
            dist = Path(td) / "pstack"
            mod.build_pstack(source=upstream, dist_root=dist, overlay_root=OVERLAY_ROOT, validate=False)
            log_sh = dist / "skills" / "show-me-your-work" / "scripts" / "log.sh"
            self.assertTrue(log_sh.is_file(), "Upstream scripts/log.sh missing after overlay")

            tsv = Path(td) / "decisions.tsv"
            proc = subprocess.run(
                [
                    str(log_sh),
                    str(tsv),
                    "=SUM(A1)",
                    "+cmd\twith\ttab",
                    "-flag\nwith\nnewline",
                    "@at",
                    "tests green",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = tsv.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2, f"Expected header + 1 row, got:\n{lines}")
            self.assertEqual(lines[0], "ts\tphase\tdecision\twhy\tevidence\tresult")
            cols = lines[1].split("\t")
            self.assertEqual(len(cols), 6, f"Expected 6 TSV columns, got: {cols}")
            self.assertEqual(cols[1], "'=SUM(A1)")
            self.assertEqual(cols[2], "'+cmd with tab")
            self.assertEqual(cols[3], "'-flag with newline")
            self.assertEqual(cols[4], "'@at")
            self.assertEqual(cols[5], "tests green")


if __name__ == "__main__":
    unittest.main()
