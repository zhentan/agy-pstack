---
name: dream-review
description: Morning triage for nightly proposed/YYYY-MM-DD.md drafts (approve, reject to taste.md, capture eval cases, benchmark skill patches), weekly hygiene cleanup, and 3-layer progress reports.
disable-model-invocation: true
---

# `/dream-review` — Morning Triage, Weekly Hygiene & Progress Scorecard

Turns draft proposals in `<memory-dir>/proposed/YYYY-MM-DD.md` into curated, low-bloat improvements and measures whether the harness is actually getting better.

## Modes

### 1. Default Morning Triage (`/dream-review`)
1. Read the latest unreviewed `<memory-dir>/proposed/YYYY-MM-DD.md`.
2. Present each proposal concisely (category, target, evidence, diff, eval recommendation) and ask for a single decision per proposal:
   - **Approve (`approve` / `prune`):** Apply the exact diff inside `<memory-dir>` (keeping `YYYY-MM-DD` dates), commit locally in the private memory repo.
   - **Reject (`reject`):** Do not apply; optionally append a 1-line rejection reason to `taste.md` (and optionally capture an eval case via `evolve_report.py add-case`).
   - **Benchmark (`benchmark`):** For `SKILL_PATCH`, hand off to `/evolve-skill` instead of merging blindly.
3. Record every decision in `metrics/dream_decisions.jsonl`:
   ```bash
   python3 ~/.gemini/config/plugins/pstack-evolve/skills/dream-review/scripts/evolve_report.py record-decision \
     --memory-dir "${PSTACK_MEMORY_DIR:-$HOME/Projects/.pstack-evolve/memory}" \
     --date YYYY-MM-DD --proposal-id P1 --category TASTE_RULE --action approve --reason "<short note>"
   ```
4. Move the reviewed file to `<memory-dir>/proposed/archive/YYYY-MM-DD.md` and commit locally.

### 2. Progress Report (`/dream-review --report`)
Generate and display the 3-layer progress report (7d vs prior-7d friction, dreaming acceptance & bloat caps, eval holdout curves, benchmark table, and `IMPROVING / INSUFFICIENT DATA / FLAT / REGRESSING` verdict):
```bash
python3 ~/.gemini/config/plugins/pstack-evolve/skills/dream-review/scripts/evolve_report.py report \
  --memory-dir "${PSTACK_MEMORY_DIR:-$HOME/Projects/.pstack-evolve/memory}" \
  --write
```

### 3. Weekly Cleanup (`/dream-review --weekly`)
1. Run `evolve_report.py report --write` first to inspect bloat caps and trends.
2. Flag files over 80 lines for splitting/pruning, contradictions in `facts.md`, facts >90 days stale, and unused rules/skills for deletion. Apply only what the user approves and commit locally.
