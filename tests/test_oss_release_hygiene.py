"""Open-source release hygiene and public results archive integrity tests."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "benchmarks"))

import export_public_results

_USER_HOME_LEAK_RE = re.compile(r"/(?:home|Users)/([a-z][a-z0-9._-]{1,31})(?=/|$|[\s\"'`,)])")
_ALLOWED_DOC_USERS = frozenset({"alice", "bob", "u", "user", "username", "linuxbrew"})


class TestOssReleaseHygiene(unittest.TestCase):
    def test_license_and_notice_present(self) -> None:
        lic = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
        notice = (REPO_ROOT / "NOTICE").read_text(encoding="utf-8")
        self.assertIn("MIT License", lic)
        self.assertIn("cursor/plugins/pstack", notice)
        self.assertIn("lark-parser/lark", notice)
        self.assertIn("OpenRayneo", notice)

    def test_scrub_text_removes_host_specific_paths(self) -> None:
        sample = (
            "/home/alice/Projects/agy-pstack/benchmarks/tasks/pilot-01-ledger "
            "/home/alice/.local/share/uv/python/cpython-3.12/bin/python3 "
            "/home/alice/.gemini/config/plugins/pstack "
            "/Users/bob/.gemini/antigravity/brain/abc "
            "/home/linuxbrew/.linuxbrew/bin"
        )
        scrubbed = export_public_results.scrub_text(sample, repo_root=Path("/home/alice/Projects/agy-pstack"))
        self.assertIn("<REPO_ROOT>/benchmarks/tasks/pilot-01-ledger", scrubbed)
        self.assertIn("python3", scrubbed)
        self.assertIn("<PLUGIN_INSTALL_DIR>", scrubbed)
        self.assertIn("<ANTIGRAVITY_BRAIN_DIR>/abc", scrubbed)
        self.assertIn("/home/linuxbrew/.linuxbrew/bin", scrubbed)
        self.assertNotIn("/home/alice", scrubbed)
        self.assertNotIn("/Users/bob", scrubbed)

    def test_no_hardcoded_user_paths_in_shipped_code_or_public_results(self) -> None:
        scan_roots = (
            REPO_ROOT / "README.md",
            REPO_ROOT / "LICENSE",
            REPO_ROOT / "NOTICE",
            REPO_ROOT / "overlays",
            REPO_ROOT / "plugins",
            REPO_ROOT / "scripts",
            REPO_ROOT / "benchmarks",
            REPO_ROOT / "docs",
            REPO_ROOT / "tests",
        )
        self.assertFalse((REPO_ROOT / "docs" / "superpowers").exists(), "Internal planning docs must not be shipped")
        leaks: list[tuple[str, str]] = []
        for root in scan_roots:
            paths = [root] if root.is_file() else sorted(root.rglob("*"))
            for path in paths:
                if not path.is_file():
                    continue
                rel = path.relative_to(REPO_ROOT)
                if rel.parts[:2] == ("benchmarks", "results") or "__pycache__" in rel.parts:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                for match in _USER_HOME_LEAK_RE.finditer(text):
                    if match.group(1) not in _ALLOWED_DOC_USERS:
                        leaks.append((str(rel), match.group(0)))
        self.assertEqual(leaks, [], f"Hardcoded host home paths found: {leaks}")

    def test_pilot_03_init_repo_is_portable(self) -> None:
        src = (REPO_ROOT / "benchmarks/tasks/pilot-03-openrayneo-remote/init_repo.py").read_text(encoding="utf-8")
        self.assertIn("https://github.com/zhentan/OpenRayneo.git", src)
        self.assertIn("--source-repo", src)
        self.assertIn("OPENRAYNEO_REPO", src)

    def test_public_results_archive_manifest_is_complete_and_consistent(self) -> None:
        archive = REPO_ROOT / "docs" / "results" / "full3arm-v2"
        manifest = json.loads((archive / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["runs"]), 12)
        self.assertEqual(len(manifest["pairs"]), 10)
        self.assertTrue((archive / "REPORT.md").is_file())
        self.assertTrue((archive / "summary.md").is_file())
        self.assertTrue((archive / "forensics-p1-p2.md").is_file())

        for run in manifest["runs"]:
            sc_path = archive / run["scorecard"]
            self.assertTrue(sc_path.is_file(), f"Missing archived scorecard: {sc_path}")
            sc = json.loads(sc_path.read_text(encoding="utf-8"))
            self.assertEqual(sc["provenance"]["task_id"], run["task_id"])

        for pair in manifest["pairs"]:
            verdict = archive / pair["judge_verdict"]
            reveal = archive / pair["reveal_key"]
            self.assertTrue(verdict.is_file() and verdict.stat().st_size > 1000)
            self.assertTrue(reveal.is_file())
            rk = json.loads(reveal.read_text(encoding="utf-8"))
            self.assertIn("X", rk)
            self.assertIn("Y", rk)

    def test_pstack_evolve_plugin_and_docs_present(self) -> None:
        self.assertTrue((REPO_ROOT / "plugins" / "pstack-evolve" / "plugin.json").is_file())
        self.assertTrue((REPO_ROOT / "scripts" / "build-evolve.py").is_file())
        self.assertTrue((REPO_ROOT / "benchmarks" / "evolve_skill.py").is_file())
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("pstack-evolve", readme)
        self.assertIn("scripts/build-evolve.py", readme)
        self.assertIn(".pstack-evolve/memory", readme)


if __name__ == "__main__":
    unittest.main()
