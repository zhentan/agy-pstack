---
name: dream
description: Run draft-only nightly reflection across ~/Projects/* transcripts and inbox.md, append aggregate friction telemetry, and write <=3 transcript-cited proposals to proposed/YYYY-MM-DD.md.
disable-model-invocation: true
---

# `/dream` — Draft-Only Nightly Reflection

Reviews the last 24 hours of workspace transcripts across `~/Projects/*` (plus `<memory-dir>/inbox.md`) and drafts **at most 3 high-signal proposals** in `<memory-dir>/proposed/YYYY-MM-DD.md`.

## Hard Anti-Jobs (Fail-Closed)
- **NEVER** edit live memory files (`me.md`, `voice.md`, `facts.md`, `decisions.md`, `taste.md`, `projects/*`, `people/*`).
- **NEVER** edit any `SKILL.md` or `~/.gemini/config/rules/*`.
- **NEVER** run `git push`, open PRs, or include unredacted secrets/tokens.
- **NEVER** glob `~/.gemini/antigravity/brain/*/` directly — always use `dream_scan.py`.

## Workflow

1. **Run the read-only scanner + aggregate telemetry sink:**
   ```bash
   python3 ~/.gemini/config/plugins/pstack-evolve/skills/dream/scripts/dream_scan.py \
     --projects-root "$HOME/Projects" \
     --memory-dir "${PSTACK_MEMORY_DIR:-$HOME/Projects/.pstack-evolve/memory}" \
     --hours 24 \
     --append-telemetry "${PSTACK_MEMORY_DIR:-$HOME/Projects/.pstack-evolve/memory}/metrics/daily_telemetry.jsonl" \
     --format json
   ```
2. **Read existing core files selectively** (`taste.md`, `facts.md`, `README.md`) to avoid duplicating already-captured rules and to spot files exceeding 80 lines (`PRUNE_CANDIDATE`).
3. **Apply the Anti-Policy-Bloat Admission Gate:**
   - Emit **at most 3 proposals** (plus inbox triage items if `inbox.md` has non-empty notes).
   - Every proposal MUST include:
     1. **ID & Category:** `P1`..`P3`, one of `MEMORY_FACT` | `TASTE_RULE` | `SKILL_PATCH` | `NEW_SKILL` | `PRUNE_CANDIDATE`.
     2. **Target file** (exact path).
     3. **Evidence:** `>= 2` cited `conversation://<id>` steps (or 1 concrete reproducible failure / explicit inbox note).
     4. **Bloat check:** Confirms non-duplication, `<= 10`-line diff for rules/skills, notes any target file `> 80` lines, and prefers deterministic code/lint/test checks over prose rules whenever enforceable in code.
     5. **Exact unified diff** + **Eval recommendation:** `APPLY_DIRECT` (facts/taste/prune) or `BENCHMARK_FIRST` (any behavioral skill edit).
   - If nothing meets the bar, write a 3-line *"No high-signal proposals today."* note to `<memory-dir>/proposed/YYYY-MM-DD.md` and log `result=noop`.
4. **Log routine run status for `/routine-healthcheck`:**
   ```bash
   python3 ~/.gemini/config/plugins/pstack-evolve/skills/dream/scripts/dream_scan.py \
     --log-run ok --note "proposed=<count>"
   ```
   (Use `--log-run noop` when 0 proposals met the bar, or `--log-run error` if scanning failed.)
