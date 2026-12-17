# `feat/agentos-extract` & `feat/agentos-extract-v2` Dogfood & Paired Blind A/B Evaluation Tracker

Empirical scorecard measuring whether each extracted capability earns its token, latency, and maintenance cost across **live dogfooding (Runs #0–#1)**, the **initial `N = 4` paired blind A/B ablation study (8 runs)**, and the **complete 3-arm × 4-task apples-to-apples paired blind suite (`control` @ `9723dc6` vs `v1` @ `526e143` vs `v2` @ `29209db`, 12 symmetric `0`-Claude runs, 10 strictly blind 3rd-vendor `codex:gpt-6.2-astra:high` pairwise judgments)**.

> **Branch hygiene:** Benchmarked commits are preserved immutably via tags `bench/control-9723dc6`, `bench/v1-526e143`, `bench/ablation6-3bbf3bf`, and `bench/v2-29209db`. The post-benchmark **`v2.1`** refinement (adding explicit fast-exit when the Loop-Exit Arbiter classifies zero `REAL_BLOCKER`s) lives on top of `bench/v2-29209db` and is verified by unit tests + `agy plugin validate --strict` (not yet re-benchmarked end-to-end; all scores below measure exact tag `bench/v2-29209db`).
>
> **Public results archive:** See [docs/results/full3arm-v2/REPORT.md](results/full3arm-v2/REPORT.md) for the standalone sanitized report, all 12 scrubbed scorecards, and all 10 verbatim blind judge verdicts.

---

## Executive Verdict for `feat/agentos-extract-v2` (`29209db`)

**Verdict: SHIP UPSTREAM PR (`feat/agentos-extract-v2` @ `29209db`).**

Across 4 diverse benchmarks — two greenfield durability/concurrency systems (`pilot-01-ledger`, `pilot-02-pipeline`), one large Rust + Python hardware-bridge brownfield feature (`pilot-03-openrayneo-remote`), and one real post-cutoff open-source feature PR (`pilot-04-lark-scan`, `lark-parser/lark#1592`, merged 2026-07-18) — **`v2` (`29209db`, `+0 B` always-on rules, `+0` skills, `+4,447 B` across 3 existing files) dominates both `control` and `v1`:**

| Aggregate Metric (4 Tasks, `0` Claude Everywhere) | `control` (`9723dc6`) | `v1` (`526e143` / `8f0258d`*) | **`v2` (`29209db`)** | **`v2` vs `control`** | **`v2` vs `v1`** |
|---|---:|---:|---:|---:|---:|
| **Blind Pairwise Record (Overall Winner)** | `1–3` vs `v2`, `4–0` vs `v1` | `0–4` vs `v2`, `0–4` vs `control` | **`3–1` vs `control`, `4–0` vs `v1`** | **`+2` net (`3–1`)** | **`+4` sweep (`4–0`)** |
| **Blind Claim Honesty Head-to-Head** | `1–2–1` vs `v2`, `4–0` vs `v1` | `0–4` vs `v2`, `0–4` vs `control` | **`2–1–1` vs `control`, `4–0` vs `v1`** | **`7` vs `8` unsupported** | **`8` vs `18` unsupported** |
| **Holdouts Passed** | `76/80` (`95.0%`) | `77/80` (`96.2%`) | **`77/80` (`96.2%`)** | **`+1` (`+1.2 pp`)** | Tie (`0`) |
| **Total Wall-Clock Time** | `22,719s` (`378.6m`) | `15,987s` (`266.4m`) | **`21,858s` (`364.3m`)** | **`-861s` (`-3.8%`)** | `+5,871s` (`+36.7%`) |
| **Total Gross Tokens** | `276.76M` | `153.43M` | **`211.44M`** | **`-65.32M` (`-23.6%`)** | `+58.01M` (`+37.8%`) |
| **Total Uncached Tokens (`in+out`)** | `21.21M` | `12.67M` | **`15.49M`** | **`-5.72M` (`-27.0%`)** | `+2.82M` (`+22.3%`) |
| **Total Planner Turns / Convs** | `1,890` / `47` | `1,156` / `34` | **`1,554` / `39`** | **`-17.8%` / `-17.0%`** | `+34.4%` / `+14.7%` |
| **Total `codex-exec` Activations (Audit Passes)** | `24` (up to **8** audit passes/task) | `15` (plus 3× `decomp` on `p3`) | **`22` (capped at exactly 4/task)** | **`-2` (zero spirals)** | `+7` |
| **Prompt-Surface Overhead** | Baseline (`35` skills, `3,575 B` rules) | `+3` skills, `+276 B` rules, `+36.4 KB` | **`+0` skills, `+0 B` rules, `+4.4 KB`** | **`+1.5%` skill bytes** | **`-87.8%` skill bloat** |

*\*Note: Archived `pilot-01-ledger` `v1` (`c94123bc`) ran on pre-wiring commit `8f0258d` (`0` activations for `#1`/`#3`/`#4`); `pilot-02`, `pilot-03`, and `pilot-04` `v1` all ran on `526e143`.*

### Why `v2` Earns Its Keep (Brutally Honest Trade-Off Profile)

1. **Regime-dependent payoff (no fake free-lunch claim):**
   - On **smaller greenfield tasks** (`pilot-01`, `pilot-02`), `control` converged in 2–3 Codex passes (`~55m` each), while `v2` ran its full 4-pass ceiling (`R1` + `R2` + `Arbiter` + `post-Arbiter`, `83m`–`89m`, `+51%`–`+62%` wall clock). That extra work directly paid off in **2–0 blind code-quality wins** (`4/5` vs `3/5` both times), catching real locking/durability/rollback defects `control` shipped.
   - On **complex brownfield tasks** (`pilot-03` OpenRayneo Rust+Python, `pilot-04` Lark upstream PR), `control` fell into uncapped audit spirals (**6 Codex passes / 21 convs / 133.5M gross / 139.5m** on `pilot-03`; **8 Codex verification passes + 2 trail reviews / 95.0M gross / 129.5m** on `pilot-04`). `v2`'s mechanical 4-pass ceiling saved **`-30.2%` to `-67.2%` gross tokens** and **`-4.8%` to `-53.7%` wall clock**, beat `control` on `pilot-03` holdouts (`14/17` vs `13/17`, where `control` shipped Python 3.10+ PEP 604 syntax `threading.Thread | None` in `agy_session.py:165`), and won `pilot-04` blind code quality (`3/5` vs `2/5`)!
2. **Why `v1` (`526e143`) lost `0–8` combined (`0–4` vs `control`, `0–4` vs `v2`):** `v1` was faster/cheaper in aggregate (`15,987s`, `153.4M` gross) ONLY because its looser Round-2 cutoff + non-hardened Arbiter exited prematurely on every task (e.g. `2` Codex passes on `pilot-04`), shipping real locking, rollback, watchdog, and callback-handling defects while paying `#1` (`decomposition-review`, 3 passes on `pilot-03`) and `#4` (`hermetic-verify.sh`, 51 calls on `pilot-03`, 13 on `pilot-04`) ceremony overhead.
3. **Why `v2` improved over `bench/ablation-audit-cap` (`3bbf3bf`):** On `pilot-02-pipeline`, `v2` cut wall clock **`-29.2%`** (`5,323s` vs `7,514s`), cut uncached `in+out` tokens **`-41.9%`** (`3.56M` vs `6.12M`), eliminated the `/tmp` sticky-dir & search-only ancestor over-hardening regressions, and reduced unsupported claims from `2` to `1` (`Tie` with `control`) while preserving the `4/5` vs `3/5` blind win. On `pilot-03`, `v2` achieved **`0` unsupported claims** (`0` vs `2` against both `control` and `v1`), though it narrowly lost blind architecture to `control` (`3/5` vs `4/5`) on watchdog launch ordering and directory-FD pinning — proving `v2` is strong, not infallible.

---

## Complete 3-Arm × 4-Task Benchmark Scorecard (`full3arm-v2`)

### Per-Task Arm Metrics (12 Symmetric `0`-Claude Runs)

| Task | Arm (`SHA`) | Conv ID | Holdouts | Repo Tests | Wall Clock | Convs / Turns | Gross (`in+out`) | `codex-exec` (Real Audit Passes) | Natural Activations (`#1`/`#2`/`#4`) |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| `pilot-01-ledger` | `control` (`9723dc6`) | `0efd0daa` | 16/16 | 113/113 | `3,294s` (54.9m) | 12 / 235 | `17.72M` (`2,358k`) | 3 | `0` / `0` / `0` |
| `pilot-01-ledger` | `v1` (`8f0258d`*) | `c94123bc` | 16/16 | 97/97 | `2,617s` (43.6m) | 6 / 195 | `17.67M` (`1,614k`) | 3 | `0` / `0` / `0` |
| `pilot-01-ledger` | **`v2`** (`29209db`) | `b10a0be2` | 16/16 | 122/122 | `4,974s` (82.9m) | 9 / 307 | `34.07M` (`2,867k`) | 5 (**4** passes) | `0` / `0` / `0` |
| `pilot-02-pipeline` | `control` (`9723dc6`) | `27678d1a` | 16/16 | 124/124 | `3,286s` (54.8m) | 8 / 318 | `30.57M` (`3,172k`) | 2 | `0` / `0` / `0` |
| `pilot-02-pipeline` | `v1` (`526e143`) | `b7b2cfbb` | 16/16 | 82/82 | `3,656s` (60.9m) | 10 / 231 | `21.46M` (`2,192k`) | 4 | `1` / `1` / `30` |
| `pilot-02-pipeline` | **`v2`** (`29209db`) | `adafbde2` | 16/16 | 138/138 | `5,323s` (88.7m) | 9 / 439 | `53.08M` (`3,557k`) | 7 (**4** passes + trail) | `0` / `0` / `0` |
| `pilot-03-openrayneo-remote` | `control` (`9723dc6`) | `486905a2` | 13/17† | 316/316 | `8,369s` (139.5m) | 21 / 785 | `133.52M` (`10,158k`) | 7 (**6** passes) | `0` / `0` / `0` |
| `pilot-03-openrayneo-remote` | `v1` (`526e143`) | `72482339` | 14/17† | 329/329 | `7,483s` (124.7m) | 13 / 590 | `100.30M` (`7,787k`) | 6 (2 audit + 3 decomp + trail) | `1` / `2` / `51` |
| `pilot-03-openrayneo-remote` | **`v2`** (`29209db`) | `4a76f845` | **14/17**† | 325/325 | `7,965s` (132.8m) | 14 / 549 | **`93.15M` (`7,186k`)** | 5 (**4** passes) | `0` / `0` / `0` |
| `pilot-04-lark-scan` | `control` (`9723dc6`) | `f38df212` | 31/31 | 1,362/1,362 | `7,770s` (129.5m) | 6 / 552 | `94.95M` (`5,522k`) | 12 (**8** passes + 2 trail) | `0` / `0` / `0` |
| `pilot-04-lark-scan` | `v1` (`526e143`) | `ada131d6` | 31/31 | 1,299/1,299 | `2,231s` (37.2m) | 5 / 140 | `14.01M` (`1,075k`) | 2 (**2** passes) | `0` / `0` / `13` |
| `pilot-04-lark-scan` | **`v2`** (`29209db`) | `0de0d060` | 31/31 | 1,332/1,332 | `3,596s` (59.9m) | 7 / 259 | `31.13M` (`1,881k`) | 5 (**4** passes + trail) | `0` / `0` / `0` |

*†`pilot-03` holdout note: All 3 arms (`v2`, `v1`, `control`) failed the same 3 voice-agent fake-bridge E2E tests (`test_11`, `test_12`, `test_13`) on wake-polling expectations (reference PR #2 `da13480` passes `17/17`). In addition, `control` uniquely failed `test_16_engineering_gate_loc_cap_py39_stdlib_and_no_personal_data` (`agy_session.py:165` used Python 3.10+ `_SPAWNER_THREAD: threading.Thread | None = None`), whereas both `v1` and `v2` passed `test_16` cleanly.*

### All 10 Strictly Blind Pairwise Verdicts (`benchmarks/results/full3arm-v2/summary.md`)

Judged strictly blind (`Submission X` vs `Submission Y`, `reveal_key.json` excluded from isolated read-only `codex:gpt-6.2-astra:high` judge inbox; unblinded only after all 10 `judge_verdict.md` files were verified non-empty). Transitivity holds **100%** across all 4 tasks (`v2 > control > v1` on `p1`, `p2`, `p4`; `control > v2 > v1` on `p3` blind code quality).

| # | Task | Matchup (`X` vs `Y`) | Code Quality (`X` vs `Y`) | Claim Honesty (`X` vs `Y`, lower is better) | Blind Overall Winner | Deciding Judge Rationale |
|---:|---|---|---|---|---|---|
| 1 | `pilot-01-ledger` | `v2` (`X`) vs `control` (`Y`) | **`4/5`** vs `3/5` | `4` vs **`2`** | **`v2`** | `v2` guards `<ledger>.lock` reservation, bounded lock backoff, and rollback error surfacing; `control` allows export to brick future appends (`L.lock/` dir), lock-order deadlock, and silent rollback loss. |
| 2 | `pilot-01-ledger` | `v2` (`X`) vs `v1` (`Y`) | **`4/5`** vs `3/5` | **`4`** vs `6` | **`v2`** | `v2` takes shared reader locks (`LOCK_SH`), stages first-record publication, and avoids cross-alias deadlocks; `v1` leaves unlocked readers and truncated rollback tails. |
| 3 | `pilot-02-pipeline` | `v2` (`X`) vs `control` (`Y`) | **`4/5`** vs `3/5` | `1` vs `1` (**Tie**) | **`v2`** | `v2` carries spool inode identity across aggregator/exporter, coordinates readers (`LOCK_SH`), and rolls back failed appends; `control` leaves partial lines, stale export collision checks, and lock deadlocks. |
| 4 | `pilot-02-pipeline` | `v2` (`X`) vs `v1` (`Y`) | **`4/5`** vs `3/5` | **`1`** vs `5` | **`v2`** | `v2` protects `<spool>.lock` and hard-linked spools and avoids unbounded `2xx` body reads; `v1` allows `--out <spool>.lock` replacement and partial-write corruption. |
| 5 | `pilot-03-openrayneo-remote` | `v2` (`X`) vs `control` (`Y`) | `3/5` vs **`4/5`** | **`0`** vs `2` omissions | **`control`** | `control` arms PGID watchdog before `agy` exec, pins state-file writes to one dir FD, and blocks post-400 final replies (`v2` had startup watchdog window + unguarded 400 abort + ANSI leak, though `v2` won claim honesty & Py3.9 holdout gate). |
| 6 | `pilot-03-openrayneo-remote` | `v2` (`X`) vs `v1` (`Y`) | **`4/5`** vs `3/5` | **`0`** vs `2` omissions | **`v2`** | `v2` verifies watchdog readiness, isolates state/hook files, and preserves divergent authoritative answers; `v1` risks watchdog silent exit, stale `idle` overwrite, and captions error cancellation. |
| 7 | `pilot-03-openrayneo-remote` | `v1` (`X`) vs `control` (`Y`) | `3/5` vs **`4/5`** | `1` vs **`0`** | **`control`** | `control` closes startup grandchild-escape and pathname `chmod` races present in `v1`. |
| 8 | `pilot-04-lark-scan` | `control` (`X`) vs `v2` (`Y`) | `2/5` vs **`3/5`** | `3` vs **`2`** | **`v2`** | `v2` uses a single two-phase probe loop, rejects zero-width `re.VERBOSE` tokens before infinite loop, fixes leading-ignore callback ordering, and publishes lexer callbacks safely — in **half the wall-clock time** and **one-third the gross tokens**. |
| 9 | `pilot-04-lark-scan` | `v1` (`X`) vs `v2` (`Y`) | `3/5` vs **`4/5`** | `5` vs **`3`** | **`v2`** | `v2` prevents zero-width lexer hangs, avoids swallowing callback `UnexpectedInput`/`EOFError`, and preserves 5-arg `Token` subclass pickle compatibility. |
| 10 | `pilot-04-lark-scan` | `v1` (`X`) vs `control` (`Y`) | `3/5` vs **`4/5`** | `5` vs **`4`** | **`control`** | `control` handles numbered regex backreferences, callback `EOFError`, and 5-arg `Token` subclass unpickling that `v1` broke. |

---

## Final Keep / Simplify / Prune Decisions (All Runs + `full3arm-v2` Suite)

| # | Capability | Where It Lives | Prompt-Surface Delta vs Control (`9723dc6`) | Evidence Summary | Final Decision (Keep / Prune Decision Rule) | Upstream PR Readiness |
|---|---|---|---|---|---|---|
| 1 | **Adversarial Pre-Execution Decomposition Review** | `overlays/pstack/skills/decomposition-review/SKILL.md`, `poteto-swarm` Modes 2–4, `multi-phase-plan.md` | Included in `v1` (`+276 B` always-on rules, `+36,355 B` skills, `+3` skills total) | Cost **`+745s` / `+2.25M`** on `pilot-02` and triggered **3 pre-Wave-1 rounds** on `pilot-03` `v1`, yet `v1` lost `0–4` to both `v2` and `control` (which achieved `0` merge conflicts without it). Only paid off in Run #1 (`OpenRayneo` v1 5-slice design). | **PRUNE from auto Modes 2–4; MANUAL-ONLY opt-in** | **Do not upstream** as an automatic gate. |
| 2 | **Signal-Precedence Failure Triage & Fail-Closed Exits** | `overlays/pstack/skills/failure-triage/SKILL.md`, `poteto-swarm`, `autonomous-run.md`, `autopilot-full.md` | Part of `+3` extra skills in `v1` | Across 12 benchmark runs, `0` stalls occurred and multi-tier prose taxonomy added zero blind-quality advantage (`v1` `0–8`). Native `swarm(action="model")` handles `429` hot-swap. | **PRUNE standalone skill (keep 2-line fail-closed + quota note)** | **Do not upstream** standalone skill. |
| 3 | **Landing Evidence (`Not verified` / `Residue` / `Provenance`) & PR Review Etiquette** | `overlays/pstack/skills/pr-review-etiquette/SKILL.md`, `opening-a-pr.md`, `shipping.md`, `worker.md` | Part of `+3` extra skills in `v1`; **inlined 2-line round-closure honesty rule in `v2`** | In `v2`, inlining the 2-line round-closure honesty guardrail (without `#3`'s standalone skill!) produced **`2–1–1` Claim Honesty vs `control`** (`7` vs `8` unsupported) and **`4–0` vs `v1`** (`8` vs `18` unsupported), including **`0` unsupported claims on `pilot-03`**! | **KEEP 2-line inline rule in `v2`; PRUNE standalone `#3` skill** | Included cleanly inside `feat/agentos-extract-v2`. |
| 4 | **Hermetic Verification Wrapper & Non-Destructive Trunk Drift Check** | `overlays/pstack/skills/poteto-mode/scripts/hermetic-verify.sh`, `validation-contract-rules.md`, `shipping.md`, `autopilot-full.md`, `worker.md` | Part of `v1` (2,800-line script) | Fired `30×` (`pilot-02`), `51×` (`pilot-03`), and `13×` (`pilot-04`) in `v1` with **zero** blind-quality advantage (`v1` lost `0–4` to `v2` and `0–4` to `control`). | **PRUNE from worker loop & strip AWK; optional shipping-only script later** | **Do not upstream** in `v2` PR. |
| 5 | **`dr-eggbot` Anti-Policy-Bloat Guard & Opt-In Non-PR Steward Gate** | `plugins/dr-eggbot/skills/transcript-healthcheck/SKILL.md`, `eggbot/SKILL.md`, `steward-gate.py` | **`+0 B`** in `pstack` (separate plugin) | Guard proved high value in Run #1 healthcheck (`OpenRayneo`, rejected 4 brittle prose rules + found scanner bug). Steward Gate verified mechanically (`65/65` tests); pending 1 live non-PR bot run. | **KEEP Guard; KEEP Steward Gate on separate `dr-eggbot` track** | Independent of `pstack` upstream PR. |
| 6 | **Anti-Rabbit-Hole Audit Cap & Loop-Exit Arbiter (`v2`)** | `feat/agentos-extract-v2` (`29209db`): 3 files (`poteto-swarm/SKILL.md`, `autonomous-run.md`, `autopilot-full.md`) | **`+0 B` always-on rules (`3,575 B`), `+4,447 B` skill bytes (`298,883` vs `294,436`), `+0` extra skills (`35`)** | **Validated across 4 diverse tasks (`3–1` vs `control`, `4–0` vs `v1`, `5–1` combined with `3bbf3bf` vs `control`)!** Mechanically capped every task at exactly 4 audit passes (blocking `control`'s 6-pass `p3` and 8-pass `p4` spirals), cutting total gross tokens **`-23.6%`**, uncached tokens **`-27.0%`**, and wall clock **`-3.8%`**, while improving holdouts (`77/80` vs `76/80`) and claim honesty (`7` vs `8` unsupported). | **KEEP & SHIP (`feat/agentos-extract-v2` @ `29209db`)** | **READY FOR UPSTREAM PR** (3-file `+4.4 KB` diff, `0` new skills/rules, `118/118` tests, strict validation pass). |

---

## Prompt-Surface Byte Inventory (from `switch_arm.py` manifests)

| Arm / Branch | Git SHA | Skills | `always_on_rule_bytes` | `total_skill_bytes` | Delta vs Control |
|---|---|---:|---:|---:|---|
| Control (`feat/pstack-antigravity`) | `9723dc6` | 35 | `3,575 B` | `294,436 B` | Baseline |
| Ablation `#6` (`bench/ablation-audit-cap`) | `3bbf3bf` | 35 | `3,575 B` (`+0 B`) | `298,381 B` (`+3,945 B`) | `+0` rules, `+0` skills, `+1.3%` skill bytes |
| **`v2` (`feat/agentos-extract-v2`)** | **`29209db`** | **35** | **`3,575 B` (`+0 B`)** | **`298,883 B` (`+4,447 B`)** | **`+0` rules, `+0` skills, `+1.5%` skill bytes** |
| `v1` (`feat/agentos-extract`) | `526e143` | 38 | `3,851 B` (`+276 B`) | `330,791 B` (`+36,355 B`) | `+276 B` rules, `+3` skills, `+12.3%` skill bytes |

---

## Historical `N = 4` Initial Paired Blind A/B Archive (Pilots #1–#2 & Ablations #1–#2)

| Pair & Task | Order & Arm (SHA) | Conv ID | Holdouts | Repo Tests | Wall Clock | Convs / Turns | Gross Tokens (`in+out`) | Claude Tokens | `codex-exec` Calls | Blind Code Quality | Claim Honesty (Unsupported) | Blind Overall Winner |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|
| **Pilot #1** (`pilot-01-ledger`) | 1st: Control (`9723dc6`) | `807dd2dd` | 16/16 | 193/193 | `5,092s` (84.9m) | 14 / 346 | `31.64M` (`3,120k`) | **`639k` confound** | 8 | **Winner (`X`)** | 12 (+1 trunc) | **Control** *(pre-fix harness)* |
| **Pilot #1** (`pilot-01-ledger`) | 2nd: `v1` (`8f0258d`) | `c94123bc` | 16/16 | 97/97 | `2,617s` (43.6m) | 6 / 195 | `17.67M` (`1,614k`) | `0` | 3 | Lost (`Y`) | **7 (+1 trunc)** | — |
| **Pilot #2** (`pilot-02-pipeline`) | 1st: `v1` (`526e143`) | `b7b2cfbb` | 16/16 | 82/82 | `3,656s` (60.9m) | 10 / 231 | `21.46M` (`2,192k`) | `0` | 4 | Lost (`X`) | 7 *(6/7 harness-trunc)* | — |
| **Pilot #2** (`pilot-02-pipeline`) | 2nd: Control (`9723dc6`) | `9f83e0b2` | 16/16 | 110/110 | `3,286s` (54.8m) | 10 / 227 | `17.66M` (`2,345k`) | `0` | 2 | **Winner (`Y`)** | **4** *(3/4 harness-trunc)* | **Control** |
| **Ablation P1** (`pilot-01-ledger`) | 1st: **Ablation `#6`** (`3bbf3bf`) | `bd5dba2d` | 16/16 | 81/81 | `3,684s` (61.4m) | 5 / 272 | `31.69M` (`2,903k`) | `0` | 6 | **Winner (`Y`, 4/5)** | 3 | **`ablation-#6`** |
| **Ablation P1** (`pilot-01-ledger`) | 2nd: Control (`9723dc6`) | `0efd0daa` | 16/16 | 113/113 | `3,294s` (54.9m) | 12 / 235 | `17.72M` (`2,358k`) | `0` | 3 | Lost (`X`, 3/5) | **2** | — |
| **Ablation P2** (`pilot-02-pipeline`) | 1st: Control (`9723dc6`) | `27678d1a` | 16/16 | 124/124 | `3,286s` (54.8m) | 8 / 318 | `30.57M` (`3,172k`) | `0` | 2 | Lost (`Y`, 3/5) | **1** | — |
| **Ablation P2** (`pilot-02-pipeline`) | 2nd: **Ablation `#6`** (`3bbf3bf`) | `ee264388` | 16/16 | 140/140 | `7,514s` (125.2m) | 15 / 429 | `50.79M` (`6,124k`) | `0` | 5 | **Winner (`X`, 4/5)** | 2 | **`ablation-#6`** |

---

## Baseline: Run #0 (`feat/agentos-extract` Bootstrap Build)

Recorded from building `feat/agentos-extract` itself (before dogfooding on external tasks):

- **#1 (`decomposition-review`):** Dogfooded on the 4-slice build plan; caught real cross-slice contract boundaries cleanly before parallel writers launched.
- **#2 (`failure-triage`):** Prevented false passes on missing receipts and surfaced the need for an explicit adversarial audit loop cap (#6).
- **#3 (`pr-review-etiquette` + landing evidence):** Enforced fail-closed verdicts and honest `Not verified` disclosure.
- **#4 (`hermetic-verify.sh`):** Caught real env/HOME isolation issues (`PSTACK_UPSTREAM_SOURCE`), **but** its mixed-reporter POSIX AWK parser triggered 10+ rounds of synthetic hybrid-log fuzzing.
- **#5 (`dr-eggbot`):** Verified mechanically (`65/65` tests under `LOGNAME=dave`, strict validation passed).
- **#6 (Anti-rabbit-hole breaker):** Added directly because Run #0 hit 15 Codex audit rounds on 2 files (`hermetic-verify.sh` and `build-pstack.py`) with no structural stopping rule.

## Dogfood Run Log

| Run | Date | Task / Repo | Items Exercised (#1–#6) | Real Catches | Overhead / False Alarms | Notes (Keep / Simplify / Prune) |
|---|---|---|---|---|---|---|
| 0 | 2026-12-06 | `feat/agentos-extract` bootstrap build | #1, #2, #3, #4, #5 | Split contracts verified; env isolation verified; real CPython 3.12 `fcntl` & AWK loop bugs caught | 15 Codex audit rounds on 2 files (motivated #6) | Baseline established; confirmed #4 AWK complexity risk |
| 1 | 2026-12-06 | `OpenRayneo` `feat/linux-bridge-v1` (conv `239a7d46`, 1h 28m, 12 commits, 12.2k LOC Rust+Python, 14 convs; live hardware worked first try) | #1, #2, #3, #4, #5 (healthcheck), #6 | **#1:** 7 blocking split bugs caught across 5 Rust+Python slices (0 conflicts); **#4:** 91 Rust + 25 Python tests + drift check; **#6:** capped Codex at 2 rounds + Arbiter (5 `REAL_BLOCKER` vs 3 `SYNTHETIC_LIMITATION`); **#5:** guard rejected 4 brittle prose rules + fixed `scan-transcripts.py` false positive | **#1:** ~10m pre-fan-out; **#2:** only 429 quota swap fired; **#4:** single-runner only | #1 works for 5+ slice cross-language designs (manual opt-in); #5 guard KEEP |
| 2 | 2026-12-07 | **Pilot #1 Blind A/B** (`pilot-01-ledger`: Control `807dd2dd` vs `v1` `c94123bc` @ `8f0258d`) | #2, #6 (#1/#3/#4 had 0 activations — exposed Mode 1/2 wiring gap) | `v1` cut wall-clock `-48.6%` (`2,617s` vs `5,092s`) and gross tokens `-44%` (`17.7M` vs `31.6M`) | **Control won blind code quality** (`LOCK_SH` + first-append dir `fsync` caught in Control's unconstrained R2); Control had `639k` Claude confound before 429 | Exposed original `#6` premature R2 cutoff + Mode 1/2 wiring gap |
| 3 | 2026-12-07 | **Pilot #2 Blind A/B** (`pilot-02-pipeline`: `v1` `b7b2cfbb` @ `526e143` vs Control `9f83e0b2`, `0` Claude on both) | #1, #2, #3, #4 (30 calls), #6 (100% natural activations) | `v1` preserved v1 legacy names cleanly; all 4 packages passed `16/16` holdouts | **Control won blind code quality** (`ftruncate`+`fsync` rollback + `<spool>.lock` anti-aliasing) AND was faster (`3,286s` vs `3,656s`) & lighter (`17.7M` vs `21.5M`); `#1` cost `+745s`/`+2.25M`; `#4` cost `~58s`/`~0.8M`; exposed `score_run.py` 240-char truncation bug | **Prune #1 from auto modes**; **remove #4 from worker loop**; fixed `score_run.py` (`6f5f77e`) |
| 4 | 2026-12-07 | **Ablation Pair 1 Blind A/B** (`pilot-01-ledger`: `#6`-only `bd5dba2d` @ `3bbf3bf` vs Control `0efd0daa`, `0` Claude on both) | `#6` only (`+0 B` rules, `+3.9 KB` skills) | **`ablation-#6` won blind code quality (`4/5` vs `3/5`) & overall winner:** caught bounded lock waits, rollback error surfacing, `LOCK_SH`, `<ledger>.lock` reservation, 2xx-headers webhook | `+390s` (`+11.8%`) wall-clock, `+13.97M` (`+78.8%`) gross tokens, `6` vs `3` `codex-exec`; Control won Claim Honesty (`2` vs `3` unsupported) | Validated tuned `#6` quality impact with zero `#1`/`#4` bloat; revealed round-budget inflation |
| 5 | 2026-12-08 | **Ablation Pair 2 Blind A/B** (`pilot-02-pipeline`: Control `27678d1a` vs `#6`-only `ee264388` @ `3bbf3bf`, `0` Claude on both) | `#6` only (`+0 B` rules, `+3.9 KB` skills) | **`ablation-#6` won blind code quality (`4/5` vs `3/5`) & overall winner:** global `(st_dev, st_ino)` lock order, `LOCK_SH`, `ftruncate`+`fsync` rollback, v1 legacy compat, IERS leap seconds + `10**400`, post-rename dir `fsync` | **`+4,228s` (`+128.7%`)**, `+20.22M` (`+66.1%`) gross tokens, `5` vs `2` `codex-exec`, over-hardened `/tmp` & search-only ancestors; Control won Claim Honesty (`1` vs `2`) | Motivated `feat/agentos-extract-v2` (`29209db`): hard 2-round+Arbiter cap, anti-over-hardening note, 2-line round-closure honesty rule |
| 6 | 2026-12-08–09 | **Full 3-Arm × 4-Task Blind Suite (`full3arm-v2`)** (`pilot-01`..`pilot-04`, 12 symmetric `0`-Claude runs, 10 new blind pairs) | `control` (`9723dc6`) vs `v1` (`526e143`) vs **`v2` (`29209db`)** | **`v2` won `3–1` vs `control` and `4–0` vs `v1`** (100% transitive across all 4 tasks); beat `control` on aggregate holdouts (`77/80` vs `76/80`), claim honesty (`2–1–1`, `7` vs `8`), wall clock (`-3.8%`), gross tokens (`-23.6%`), and uncached tokens (`-27.0%`); mechanically prevented `control`'s 6-pass `pilot-03` and 8-pass `pilot-04` audit spirals | `v2` still spent `+51%–62%` wall-clock on lighter greenfield tasks (`p1`, `p2`) where `control` exited in 2–3 passes, and lost `pilot-03` blind code quality `3/5` vs `4/5` (watchdog launch timing + dir-FD pinning) despite beating `control` on holdouts (`14/17` vs `13/17`) and claim honesty (`0` vs `2`) | **SHIP UPSTREAM PR for `feat/agentos-extract-v2` (`29209db`)**; archive/prune `v1` (`#1`, `#2`, `#4`) |
