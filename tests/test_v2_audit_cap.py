"""Targeted tests for feat/agentos-extract-v2 minimal audit-cap and honesty overlay."""

from __future__ import annotations

import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SWARM_SKILL = REPO_ROOT / "overlays/pstack/skills/poteto-swarm/SKILL.md"
AUTONOMOUS_RUN = REPO_ROOT / "overlays/pstack/skills/poteto-mode/playbooks/autonomous-run.md"
AUTOPILOT_FULL = REPO_ROOT / "overlays/pstack/skills/poteto-mode/playbooks/autopilot-full.md"
AGENTS_MD = REPO_ROOT / "overlays/pstack/rules/AGENTS.md"


class TestAgentosExtractV2Invariants(unittest.TestCase):
    def test_zero_always_on_rule_bloat_and_zero_extra_skills(self) -> None:
        self.assertEqual(AGENTS_MD.stat().st_size, 3575)
        overlay_skills = sorted(
            p.parent.name for p in (REPO_ROOT / "overlays/pstack/skills").glob("*/SKILL.md")
        )
        self.assertNotIn("decomposition-review", overlay_skills)
        self.assertNotIn("failure-triage", overlay_skills)
        self.assertNotIn("pr-review-etiquette", overlay_skills)
        self.assertFalse(
            (REPO_ROOT / "overlays/pstack/skills/poteto-mode/scripts/hermetic-verify.sh").exists()
        )

    def test_bounded_audit_cap_hard_ceiling_and_guardrails(self) -> None:
        text = SWARM_SKILL.read_text(encoding="utf-8")
        for required in (
            "max 2 audit rounds + merged Arbiter + 1 diff check",
            "Post-Fix Invariant Audit",
            "Never Launch Autonomous Round 3/4 Full Audits",
            "runtime vendor-independent",
            "REAL_BLOCKER",
            "SYNTHETIC_LIMITATION",
            "Never downgrade real data-loss, durability",
            "Anti-over-hardening guardrail",
            "sticky `/tmp`",
            "search-only `0111`",
            "Fast-exit on zero blockers",
            "Single Scoped Post-Arbiter Diff Check",
        ):
            self.assertIn(required, text, f"poteto-swarm/SKILL.md missing {required!r}")

    def test_fail_closed_verification_and_round_closure_honesty(self) -> None:
        text = SWARM_SKILL.read_text(encoding="utf-8")
        for required in (
            "Fail-closed verification & round-closure honesty",
            "Never claim an audit round",
            "Not verified",
            "Residue",
        ):
            self.assertIn(required, text, f"poteto-swarm/SKILL.md missing {required!r}")

    def test_playbooks_reference_standing_rules_5_and_6(self) -> None:
        auto = AUTONOMOUS_RUN.read_text(encoding="utf-8")
        full = AUTOPILOT_FULL.read_text(encoding="utf-8")
        self.assertIn("Standing Rules 5–6", auto)
        self.assertIn("Not verified", auto)
        self.assertIn("Residue", auto)
        self.assertIn("zero** `REAL_BLOCKER`", auto)
        self.assertIn("Standing Rules 5–6", full)
        self.assertIn("no autonomous Round 3/4", full)
        self.assertIn("fast-exit on zero `REAL_BLOCKER`s", full)

    def test_no_unsafe_flags_or_cursor_leaks(self) -> None:
        for path in (SWARM_SKILL, AUTONOMOUS_RUN, AUTOPILOT_FULL):
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("--dangerously-skip-permissions", raw)
            self.assertNotIn("--yolo", raw)
            self.assertNotIn("danger-full-access", raw)


if __name__ == "__main__":
    unittest.main()
