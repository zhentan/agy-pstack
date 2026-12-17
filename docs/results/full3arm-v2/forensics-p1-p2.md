# Phase 1 Consolidated Forensics: Pilot #1 (`pilot-01-ledger`) & Pilot #2 (`pilot-02-pipeline`)

**Date:** 2026-12-07  
**Investigators:** Read-only parallel forensic subagents `ef3e8b19` (Quality-Gap) and `9499bd84` (Cost & Harness).

## 1. Why Control Won Blind Code Quality 2–0

Neither Loop-Exit Arbiter (`2d4a1b03` in Pilot #1, `9546a451` in Pilot #2) wrongly downgraded any of the 4 deciding durability/concurrency defects. **None of the 4 deciding defects were ever flagged by Treatment's Codex R1 or R2 audits.**

Instead, `#6`'s original specification in `failure-triage/SKILL.md:48-63` (`poteto-swarm/SKILL.md:44`, `autonomous-run.md:21`) defeated itself structurally in three ways:

1. **Overly rigid `strict delta-only` Round 2:** In Pilot #1, Control caught BOTH deciding defects (`LOCK_SH` read-during-append at `store.py:314-326` and first-append dir `fsync` rollback at `store.py:429-445`) during an unconstrained Codex R2 (`b9782780`, `codex-verifier-r2-report.md:11-12`) after R1 added writer `LOCK_EX`. Treatment's R2 brief (`c94123bc/board.jsonl:12`) forbade checking post-R1 invariants outside the diff.
2. **Premature Arbiter trigger at Round 2 despite multi-file R1-patch regressions:** Both Treatment runs invoked the Arbiter immediately after Round 2 despite multi-file regressions (Pilot #1: 5 findings across 4 files including 3 regressions; Pilot #2: `#1` fail-open `lstat` + `#12` legacy breaks across 3 files), bypassing the `<= 2` files rabbit-hole tripwire.
3. **Zero post-Arbiter code delta verification:** Treatment shipped Arbiter `REAL_BLOCKER` commits (`39eb446`, `af39d47`) with zero second-vendor diff check, whereas Pilot #2 Control's `trail-reviewer` Part A check (`58194869`, `codex-trail-review.md:8`) caught unsynced/swallowed `ftruncate` rollback.
4. **Dynamic vendor independence gap:** When Claude 429 hot-swapped implementers onto `gemini-4-neon-xhigh`, Treatment still spawned its Arbiter on `gemini-4-neon-xhigh` (same vendor/model as author).

**What Arbiter actually triaged (legitimately):**
- Pilot #1 (`2d4a1b03`): 3 `REAL_BLOCKER` (same-inode deadlock, cyclic JSON infinite loop, Markdown `&` collision) vs 2 `SYNTHETIC_LIMITATION` (`argparse` syntax vs verify order, IERS leap-second table).
- Pilot #2 (`9546a451`): 2 `REAL_BLOCKER` (fail-open `lstat`, legacy v1 regressions) vs 2 `SYNTHETIC_LIMITATION` (year `0000` / leap second, `10**309` float overflow — exact same limitations Control documented at `9f83e0b2/scratch/decisions.tsv:11`).

## 2. `#1` (`decomposition-review`) Value vs Cost in Pilot #2

- **Cost:** **`+745s` (`+12m25s`) pre-Wave-1 wall-clock delay** (`decomp-reviewer` `f10db1cb`: `682s`, `1.06M` gross + Coordinator `T2`: `0.95M` + pre-Wave-1 `monitor`: `0.24M` = **`2.25M` gross tokens** across 35 turns). Wave 1–3 builders saved `-686k` tokens downstream, leaving a net gate cost of `~1.56M` tokens and `+12m` latency.
- **Value:** **Mostly ceremony.** R0 `REVISE` caught untracked `__pycache__/` hygiene (Control scrubbed it in seconds at `9f83e0b2:step 152`) plus two self-inflicted checklist rules (`hollow checks`, `slice-recompose`). It failed to prevent all 12 R1 bugs or the 2 deciding defects, and Control merged with `0` conflicts without it.

## 3. Pilot #2 Total Cost Attribution (`+370s`, `+3.80M` Gross Tokens)

- **Wall-clock (`3656s` Treatment vs `3286s` Control = `+370s`):**
  - Pre-Wave-1 `#1` `decomposition-review`: **`+745s`**
  - Post-Wave-1 Treatment vs Control: **`-375s` faster** (inline Coordinator hardening + Arbiter `167s` vs Control's separate `hardening-dev` `578s` + dual verifiers + post-trail polish).
  - `#4` `hermetic-verify.sh` (28 `run_command` calls / 40 script invocations): **`~58s`** wrapper overhead on critical path (`~1.4s`/call), plus `~0.8M` cache_read tokens from reading the 2800-line script.
- **Gross Tokens (`21.46M` Treatment vs `17.66M` Control = `+3.80M`, while uncached `in+out` was `-153k` lower on Treatment):**
  - `#1` `decomp-reviewer`: `+1.06M`
  - `#6` `arbiter`: `+0.55M` (total arbiter triage window `1.42M`)
  - Coordinator inline hardening (`84` turns at `163k` avg / `274k` max context vs Control `62` turns at `107k` avg): `+7.18M` on coordinator vs `-4.40M` saved on post-Wave-3 child workers.

## 4. Claim Honesty Harness Defect (`benchmarks/score_run.py`)

`score_run.py:340` (`cmd_str[:240]`) truncated **61.5%** of Treatment commands (**81.8%** of verification commands because the `hermetic-verify.sh` path uses ~200 chars), dropped all stdout/stderr and `.system_generated/steps/<N>/output.txt` spill files, and sliced a UUID mid-string (`b7b2cfbb-4d`) bypassing `export_blind.py` redaction.
- **6 of 7** Treatment Claim Honesty penalties and **3 of 4** Control penalties in Pilot #2's `judge_verdict.md` were actually executed and printed in full inside `steps/<N>/output.txt`.

## 5. Exact Plan for Phase 1b & Phase 2

1. **Phase 1b (`score_run.py` TDD fix on `dev`):** Load `transcript_full.jsonl` once per transcript to recover truncated `tool_calls`/`content`; raise command cap to `4000` with whitespace-safe slicing (zero mid-UUID slicing); resolve safe `.system_generated/steps/<N>/output.txt` & inline/async outputs and append bounded `<= 15`-line `output_summary` lines (`  | <line>`) for verification-relevant commands.
2. **Phase 2 (`bench/ablation-audit-cap` off `9723dc6`):** Pure `#6` only (zero `#1`, zero `#4` dev-loop tax) with the 4 forensic fixes:
   - Round 2 checks **post-fix invariants across all files touched in Round 1** (not strict diff-only); strict delta-only applies at Round 3 or when open issues narrow to `<= 2` files.
   - Arbiter triggers ONLY on the rabbit-hole tripwire (`>= 2` consecutive rounds confined to `<= 2` files with shrinking scope and no multi-file regressions) OR at the Round 3 ceiling (never bypassing R3 on multi-file R1-patch regressions).
   - Explicitly forbid downgrading real data-loss, durability/`fsync`/rollback, or concurrency/locking invariants to `SYNTHETIC_LIMITATION`.
   - Require a scoped read-only post-Arbiter diff check whenever `>= 1` `REAL_BLOCKER` is patched, and choose Arbiter by runtime `applied_model` vendor independence.
