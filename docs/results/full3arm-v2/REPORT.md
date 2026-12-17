# Blind A/B Evaluation of Agent Harness Prompt Changes (`full3arm-v2`)

> **TL;DR:** Most prompt and skill additions we extracted from manual dogfooding (**`v1`**, `+36 KB`, `+3` new skills, `+276 B` always-on rules) **lost `0–8`** in strictly blind 3rd-vendor pairwise judging (`0–4` vs vanilla `pstack`, `0–4` vs `v2`). After forensic root-cause analysis and stripping **88%** of the prompt bloat down to a **17-line audit-cap circuit breaker across 3 existing files (`v2`, `+4.4 KB`, `+0` skills, `+0 B` always-on rules)**, **`v2` beat vanilla `pstack` `3–1` and swept `v1` `4–0`**, while preventing vanilla's 6–8 round audit spirals on complex brownfield repos (`-23.6%` gross tokens, `-27.0%` uncached `in+out` tokens, `-3.8%` wall-clock time across all 4 tasks).

---

## 1. Motivation & Experimental Protocol

Prompt and skill changes for autonomous coding agents frequently *feel* better during manual dogfooding while silently increasing ceremony, latency, or premature exits. To test whether extracted harness features actually earned their keep, we built a repeatable, fail-closed blind A/B benchmark harness ([`benchmarks/`](../../../benchmarks/README.md)) and ran a symmetric 3-arm × 4-task evaluation:

| Arm | Immutable Git Tag | Prompt Surface vs Baseline | What Changed |
|---|---|---|---|
| **`control`** (vanilla `pstack`) | `bench/control-9723dc6` | Baseline (`35` skills, `3,575 B` always-on rules, `294,436 B` skills) | Clean Antigravity port of [`pstack`](https://github.com/cursor/plugins/tree/main/pstack) + `dr-eggbot` |
| **`v1`** (full extract) | `bench/v1-526e143` *(and `8f0258d` on `pilot-01`*)* | `+3` skills (`38`), `+276 B` rules (`3,851 B`), `+36,355 B` skills (`+12.3%`) | Added `/decomposition-review`, `/failure-triage`, `/pr-review-etiquette`, 2,800-line `hermetic-verify.sh` in worker loops, and an early 2-round audit cap |
| **`v2`** (minimal circuit breaker) | `bench/v2-29209db` | **`+0` skills (`35`), `+0 B` rules (`3,575 B`), `+4,447 B` skills (`+1.5%`)** | Kept **only** the bounded cross-vendor audit loop + runtime vendor-independent Loop-Exit Arbiter (non-downgrade rule for durability/locking/data-loss, anti-over-hardening guardrail, 1 scoped post-Arbiter diff check) + 2-line round-closure honesty rule across 3 existing files |

*\*Caveat: Archived `pilot-01-ledger` `v1` (`c94123bc`) ran on pre-wiring commit `8f0258d` (`0` activations for `#1`/`#3`/`#4`); `pilot-02`, `pilot-03`, and `pilot-04` `v1` all ran on `526e143`.*

### Anti-Contamination & Blinding Controls
1. **Strict sequential execution** (global plugin directory switched and SHA-256 verified via `benchmarks/switch_arm.py` before every run).
2. **Arm-blind repositories & prompts:** Every arm runs in an isolated `/tmp/bench-<suite>-<task>-run<N>` repo with arm-neutral titles, `0` git remotes, `0` `holdout/` files inside the workspace, and `lint_prompt == []` (mechanically banning arm names or skill names from prompts).
3. **Symmetric model pool (`0` Claude tokens on all 12 runs):** Coordinator and workers ran on `gemini-4-neon-xhigh`, Codex audit seats on `gpt-6.2-astra:xhigh`, and Loop-Exit Arbiter on `gemini-4-neon-xhigh` / `codex`.
4. **Frozen external holdouts + hermetic repo tests:** Every completed arm is scored outside the repo in a fresh temp `HOME` via `benchmarks/score_run.py`.
5. **Strictly isolated 3rd-vendor blind judge:** `benchmarks/judge_pair.py` randomizes `Submission X` vs `Submission Y`, writes `reveal_key.json` outside the judge sandbox, copies only `SPEC.md` and `blind_packet.md` into an isolated read-only `codex exec -s read-only -m gpt-6.2-astra -c model_reasoning_effort="high"` inbox, and deletes the inbox immediately after saving `judge_verdict.md`. No `reveal_key.json` was read until all 10 pairwise verdicts were written.

---

## 2. Benchmark Tasks (4 Diverse Workloads)

| Task | Archetype | Scope | Holdouts |
|---|---|---|---:|
| [`pilot-01-ledger`](../../../benchmarks/tasks/pilot-01-ledger) | Greenfield Python CLI + library | Crash-safe hash-chained JSONL ledger (`flock`, `fsync`, rollback, symlink refusal, webhook) | 16 |
| [`pilot-02-pipeline`](../../../benchmarks/tasks/pilot-02-pipeline) | 4-package monorepo upgrade | `v1` → `v2` multi-package metrics collector/aggregator/exporter/CLI with backwards compatibility | 16 |
| [`pilot-03-openrayneo-remote`](../../../benchmarks/tasks/pilot-03-openrayneo-remote) | Brownfield Rust + Python replay | [OpenRayneo](https://github.com/zhentan/OpenRayneo) @ `0f8fd8d` Component 3: persistent stream-json session, PGID watchdog, `0600` `/proc` state, 20x5 HUD, Rust loopback E2E | 17 |
| [`pilot-04-lark-scan`](../../../benchmarks/tasks/pilot-04-lark-scan) | Real post-cutoff OSS PR | [`lark-parser/lark#1592`](https://github.com/lark-parser/lark/pull/1592) (*Add `Lark.scan()`*, merged 2026-07-18): lexer search, two-phase greedy scanner, standalone generator | 31 |

---

## 3. Aggregate Results Across All 4 Tasks

| Metric (4 Tasks Combined) | `control` (`9723dc6`) | `v1` (`526e143` / `8f0258d`*) | **`v2` (`29209db`)** | **`v2` vs `control`** | **`v2` vs `v1`** |
|---|---:|---:|---:|---:|---:|
| **Blind Overall Winner** | `1–3` vs `v2`, `4–0` vs `v1` | `0–4` vs `v2`, `0–4` vs `control` | **`3–1` vs `control`, `4–0` vs `v1`** | **`3–1` win** | **`4–0` sweep** |
| **Blind Claim Honesty H2H** | `1–2–1` vs `v2`, `4–0` vs `v1` | `0–4` vs `v2`, `0–4` vs `control` | **`2–1–1` vs `control`, `4–0` vs `v1`** | `7` vs `8` unsupported | `8` vs `18` unsupported |
| **Holdouts Passed** | `76/80` (`95.0%`) | `77/80` (`96.2%`) | **`77/80` (`96.2%`)** | **`+1`** | Tie |
| **Total Wall-Clock Time** | `22,719s` (`378.6m`) | `15,987s` (`266.4m`) | **`21,858s` (`364.3m`)** | **`-3.8%`** | `+36.7%` |
| **Total Gross Tokens** | `276.76M` | `153.43M` | **`211.44M`** | **`-23.6%`** | `+37.8%` |
| **Total Uncached (`in+out`)** | `21.21M` | `12.67M` | **`15.49M`** | **`-27.0%`** | `+22.3%` |
| **Total Convs / Planner Turns** | `47` / `1,890` | `34` / `1,156` | **`39` / `1,554`** | **`-17.0%` / `-17.8%`** | `+14.7%` / `+34.4%` |
| **Total `codex-exec` Activations** | `24` (up to **8** audit passes/task) | `15` (plus `3×` `decomp` on `p3`) | **`22` (exactly 4 audit passes/task)** | `-2` (zero spirals) | `+7` |

Transitivity held **100%** across all 10 pairwise matchups:
- `pilot-01-ledger`: **`v2` > `control` > `v1`**
- `pilot-02-pipeline`: **`v2` > `control` > `v1`**
- `pilot-03-openrayneo-remote`: **`control` > `v2` > `v1`** on blind code quality (while `v2` beat `control` on holdouts `14/17` vs `13/17`, claim honesty `0` vs `2`, wall clock `-4.8%`, and gross tokens `-30.2%`)
- `pilot-04-lark-scan`: **`v2` > `control` > `v1`**

---

## 4. Two-Regime Trade-Off Analysis (No Free-Lunch Spin)

| Regime | Task | Holdouts (`v2` vs `control`) | Blind Quality (`v2` vs `control`) | Wall Clock (`v2` vs `control`) | Gross Tokens (`v2` vs `control`) | Real Audit Passes (`v2` vs `control`) |
|---|---|---:|---|---:|---:|---:|
| **Greenfield** | `pilot-01-ledger` | `16/16` vs `16/16` | **`4/5`** vs `3/5` | `82.9m` vs **`54.9m`** (`+51%`) | `34.1M` vs **`17.7M`** (`+92%`) | `4` vs **`3`** |
| **Greenfield** | `pilot-02-pipeline` | `16/16` vs `16/16` | **`4/5`** vs `3/5` | `88.7m` vs **`54.8m`** (`+62%`) | `53.1M` vs **`30.6M`** (`+74%`) | `4` vs **`2`** |
| **Brownfield** | `pilot-03-openrayneo` | **`14/17`**† vs `13/17`† | `3/5` vs **`4/5`** | **`132.8m`** vs `139.5m` (`-5%`) | **`93.2M`** vs `133.5M` (`-30%`) | **`4`** vs `6` |
| **Brownfield (OSS PR)** | `pilot-04-lark-scan` | `31/31` vs `31/31` | **`3/5`** vs `2/5` | **`59.9m`** vs `129.5m` (`-54%`) | **`31.1M`** vs `95.0M` (`-67%`) | **`4`** vs `8` (+2 trail) |

1. **Small greenfield tasks (`pilot-01`, `pilot-02`):** Vanilla `pstack` converged in 2–3 Codex passes (`~55m`), while `v2` ran all 4 passes (`~85m`). That extra work bought **`2–0` blind code-quality wins** (`4/5` vs `3/5` both times) by fixing concrete durability and locking defects (lock-order deadlocks, unlocked `LOCK_SH` readers, silent rollback failure, `<spool>.lock` replacement), at a real `+51%–62%` latency cost.
2. **Complex brownfield tasks (`pilot-03`, `pilot-04`):** Vanilla `pstack` has no structural audit cap and fell into runaway verification spirals — **6 Codex passes / 21 conversations / 133.5M gross tokens** on `pilot-03`, and **8 Codex verification passes + 2 trail reviews / 129.5m / 95.0M gross tokens** on `pilot-04` (where layering 8 rounds of fixes actively degraded its architecture to `2/5` vs `v2`'s `3/5`). `v2` obeyed its hard 4-pass ceiling (`R1` → `R2` → `Arbiter` → `post-Arbiter`) **4/4 times**, saving `-30%` to `-67%` gross tokens and `-5%` to `-54%` wall clock.
3. **Why `v1` lost `0–8`:** Forensic analysis ([`forensics-p1-p2.md`](./forensics-p1-p2.md)) showed that `v1`'s looser Round-2 cutoff + non-hardened Arbiter exited too early across all 4 tasks (e.g., 2 Codex passes on `pilot-04`), shipping real defects while paying heavy ceremony overhead from `/decomposition-review` (`+745s`/`+2.25M` on `pilot-02`, 3 pre-Wave-1 rounds on `pilot-03`) and `hermetic-verify.sh` (`30×` calls on `pilot-02`, `51×` on `pilot-03`, `13×` on `pilot-04`).

---

## 5. Honest Limitations & Disclosed Caveats

- **Sample size (`N = 4` tasks, 1 run per arm per task):** `3–1` on blind quality vs vanilla (or `5–1` including the earlier `bench/ablation6-3bbf3bf` pair on `pilot-01`/`pilot-02`) is directional rather than a p < 0.01 statistical proof. What *is* mechanistically unambiguous is vanilla's unbounded audit-loop failure mode (`6` passes on `p3`, `8` passes on `p4`, `15` passes in our Run #0 bootstrap build) vs `v2`'s exact 4-pass cap (`4/4` tasks).
- **†`pilot-03-openrayneo-remote` holdouts:** All 3 arms failed the same 3 voice-agent fake-bridge wake-polling tests (`test_11`, `test_12`, `test_13`, whereas reference PR #2 `da13480` passed `17/17`). `control` additionally failed `test_16` because `agy_session.py:165` used Python 3.10+ PEP 604 syntax (`threading.Thread | None`) in violation of the Python 3.9 requirement. Holdouts were kept frozen and unedited to preserve scoring validity.
- **Honest `v2` misses:** On `pilot-03`, `v2` lost blind architecture `3/5` vs `4/5` to `control` (startup watchdog window, unguarded HTTP 400 abort flag, ANSI escape edge leak). On `pilot-04`, all 3 arms missed `SPEC.md:102` when a lexer callback raises `ValueError` after an accepting prefix.
- **Post-benchmark `v2.1` refinement:** After freezing and tagging `bench/v2-29209db`, we added one symmetric fast-exit sentence (`v2.1`, commit `52e1bf9`) explicitly skipping post-Arbiter edits and the post-Arbiter diff check whenever the Loop-Exit Arbiter classifies **zero** `REAL_BLOCKER` findings. `v2.1` is verified by unit tests (`tests/test_v2_audit_cap.py`) and strict plugin validation (`agy plugin validate --strict`), and has **not** yet been re-benchmarked end-to-end; all numbers in this report measure exact tag `bench/v2-29209db`.

---

## 6. Inspecting Raw Evidence & Reproducing

Everything needed to audit or reproduce this study is checked into this repository:
- **Unblinded summary table:** [`summary.md`](./summary.md)
- **Machine-readable index:** [`MANIFEST.json`](./MANIFEST.json)
- **All 12 sanitized scorecards:** [`runs/<task>/<arm>/scorecard.json`](./runs/)
- **All 10 verbatim blind Codex judge verdicts + reveal keys:** [`pairs/<task>/<matchup>/judge_verdict.md`](./pairs/)
- **Phase 1 root-cause forensics (`pilot-01` & `pilot-02`):** [`forensics-p1-p2.md`](./forensics-p1-p2.md)
- **Full dogfood + ablation timeline:** [`docs/agentos-extract-eval.md`](../../agentos-extract-eval.md)
- **Re-run or add your own task:** Follow [`benchmarks/README.md`](../../../benchmarks/README.md).
