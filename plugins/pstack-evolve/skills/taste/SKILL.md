---
name: taste
description: Capture rejections as 1-line taste rules, optionally turn failures into reusable eval cases, run cross-vendor editorial reviews (SHIP / FIX / START OVER), or distill recurring taste patterns.
disable-model-invocation: true
---

# `/taste` — Rejection-Driven Quality Bar & Cross-Vendor Editor

Maintain `<memory-dir>/taste.md` (`${PSTACK_MEMORY_DIR:-~/Projects/.pstack-evolve/memory}/taste.md`) as a sharp, low-bloat taste bar that prevents repeated mistakes.

## Modes

### 1. `/taste log "<reason>" [--eval-skill <skill> --split dev|holdout]`
- Distill the rejection into **one concrete, falsifiable line** prefixed with today's date (`- YYYY-MM-DD: <rule>`).
- Append under `## Rejections & Lessons` in `<memory-dir>/taste.md`.
- Check line count: if `taste.md` exceeds 80 lines, propose merging/pruning redundant lines instead of blindly appending.
- If `--eval-skill` (or user wants a regression case), run:
  ```bash
  python3 ~/.gemini/config/plugins/pstack-evolve/skills/dream-review/scripts/evolve_report.py add-case \
    --memory-dir "${PSTACK_MEMORY_DIR:-$HOME/Projects/.pstack-evolve/memory}" \
    --skill "<skill>" --case-id "<slug>" --split dev --input "<repro prompt>" --expected "<expected bar>"
  ```
- Commit the update locally in the private memory git repo (never push).

### 2. `/taste review <file|diff|text>`
- Read `<memory-dir>/taste.md` and `<memory-dir>/voice.md` (if present).
- Run an independent cross-vendor read-only editorial review (prefer `codex exec -s read-only` or a different model from `~/.gemini/config/rules/pstack-models.md`) grading ONLY against `taste.md` + `voice.md`.
- Output one strict verdict: **`SHIP`** | **`FIX`** | **`START OVER`**, quoting the exact offending line(s) and the exact broken rule without rewriting the artifact unless asked.

### 3. `/taste distill`
- Inspect `taste.md` and `proposed/archive/` decisions to identify recurring implicit rules or duplicate/stale rules to prune. Present a compact diff for explicit approval.
