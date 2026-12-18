# agy-pstack

Antigravity-native port of Lauren Tan's ([`@poteto`](https://x.com/poteto)) **`pstack`** engineering harness (MIT License, upstream [`cursor/plugins/pstack`](https://github.com/cursor/plugins/tree/main/pstack)), companion **`dr-eggbot`** bot-design plugin, **`pstack-evolve`** self-improving personal memory & eval-gated skill plugin, **and a repeatable blind A/B benchmark suite** for measuring whether agent prompt/skill changes actually improve code quality and cost.

## Headline Empirical Finding (`full3arm-v2` Blind A/B Suite)

We evaluated three versions of `pstack` across 4 diverse multi-file benchmarks (12 symmetric runs, `0` Claude tokens on all runs, 10 strictly blind 3rd-vendor `codex:gpt-6.2-astra:high` pairwise judgments — full report and all 10 verbatim verdicts in **[`docs/results/full3arm-v2/REPORT.md`](docs/results/full3arm-v2/REPORT.md)**):

- **Most prompt additions made vanilla `pstack` worse:** Our initial full extraction (**`v1`**, `+36 KB`, `+3` new skills: `/decomposition-review`, `/failure-triage`, `/pr-review-etiquette`, plus `hermetic-verify.sh` in worker loops) lost **`0–8`** in blind judging (`0–4` vs vanilla `pstack`, `0–4` vs `v2`).
- **Only a 17-line audit-cap circuit breaker survived (`v2`, `+4.4 KB`, `+0` skills, `+0 B` always-on rules):** Stripping 88% of `v1`'s prompt bloat down to a bounded 2-round audit loop + runtime vendor-independent Loop-Exit Arbiter + 2-line round-closure honesty rule flipped the record to **`3–1` vs vanilla `pstack`** and **`4–0` vs `v1`**, while eliminating vanilla's runaway 6–8 round audit spirals on complex brownfield repos (`-23.6%` gross tokens, `-27.0%` uncached `in+out` tokens, `-3.8%` wall-clock time across all 4 tasks).
- **Honest two-regime trade-off:** On small greenfield tasks (`pilot-01`, `pilot-02`), vanilla exited faster (`~55m` vs `~85m`) while `v2` invested extra passes to win `2–0` on blind code quality (`4/5` vs `3/5`). On complex brownfield repos (`OpenRayneo` Rust+Python and `lark-parser/lark#1592`), vanilla spiraled into 6–8 Codex verification passes (`139.5m`/`133.5M` and `129.5m`/`95.0M`), whereas `v2` stayed capped at exactly 4 passes (`-30%` to `-67%` gross tokens, `-5%` to `-54%` wall clock).

| Aggregate Across 4 Tasks | Vanilla `pstack` (`bench/control-9723dc6`) | Full Extract `v1` (`bench/v1-526e143`) | **Minimal `v2` (`bench/v2-29209db`)** | **`v2` vs Vanilla** |
|---|---:|---:|---:|---:|
| **Blind Overall Winner** | `1–3` vs `v2`, `4–0` vs `v1` | `0–4` vs `v2`, `0–4` vs vanilla | **`3–1` vs vanilla, `4–0` vs `v1`** | **`3–1` win** |
| **Holdouts Passed** | `76/80` (`95.0%`) | `77/80` (`96.2%`) | **`77/80` (`96.2%`)** | **`+1`** |
| **Total Wall-Clock** | `378.6m` | `266.4m` | **`364.3m`** | **`-3.8%`** |
| **Total Gross / Uncached Tokens** | `276.8M` / `21.2M` | `153.4M` / `12.7M` | **`211.4M` / `15.5M`** | **`-23.6%` / `-27.0%`** |
| **Prompt Surface Added** | Baseline (`35` skills, `3,575 B` rules) | `+3` skills, `+276 B` rules, `+36.4 KB` | **`+0` skills, `+0 B` rules, `+4.4 KB`** | **`+1.5%` skill bytes** |

> **Note on `v2.1.1` (current default):** Built on top of tagged `bench/v2-29209db`, `v2.1` added fast-exit when the Loop-Exit Arbiter finds zero `REAL_BLOCKER`s. In follow-up Dockerized live-Codex `/evolve-skill` runs across all 4 tasks (`v2.2`, `v2.2.1`, `v2.2.2` vs `v2.1`), `v2.1` remained the most reliable winner (`77/80` = `96.3%` holdouts, `0` timeouts, beating `v2.2.1` and `v2.2.2` `3–1` blindly while `v2.2` hit a 3h timeout on `pilot-03`). **`v2.1.1`** keeps `v2.1`'s exact audit loop intact and applies only a 1-line Rule 2 fix removing hardcoded Claude example slugs (eliminating `zero-claude` leakage across 12/12 runs), alongside the Docker benchmark runner's live `codex-account` sync/preflight and host `umask` parity. All scores in the table above measure exact tagged `bench/v2-29209db`.

---

## What's in This Repository

### 1. `pstack` Antigravity Plugin (`scripts/build-pstack.py` + `overlays/pstack/`)
Deterministic generator that takes an upstream `pstack` tree (auto-discovered from your local cache or passed via `--source`), applies Antigravity transforms, and merges `overlays/pstack/` on top:

- **Native 3-vendor swarms (`/poteto-swarm`):** Drives Antigravity's native `swarm` tool with concrete cross-vendor models configured in `pstack-models.md` (including 3rd-vendor OpenAI Codex `codex:<model>[:<effort>]` seats via a thin bridge worker), live quota hot-swapping (`swarm(action="model")`), isolated `share`/`branch` worktrees, Swarm UI `plan.json`, `swarm_monitor` stall recovery, `schedule` heartbeats, `/goal` pairing, and append-only `decisions.tsv` trails.
- **Bounded cross-vendor audit loop & Loop-Exit Arbiter (`v2`/`v2.1.1`):** Round 1 full audit + live test output → Round 2 post-fix invariant audit → runtime vendor-independent Loop-Exit Arbiter (non-downgrade rule for durability/locking/data-loss, anti-over-hardening guardrail, fast-exit on zero `REAL_BLOCKER`s, max 1 scoped post-Arbiter diff check) + fail-closed `Not verified` / `Residue` reporting.
- **Zero-bloat skill catalog:** Preserves `disable-model-invocation: true` on manual-only skills, folds the 24 `principle-*` leaves into `skills/poteto-mode/references/principles/`, and renames colliding skills (`/pstack-tdd`, `/pstack-teach`, `/poteto-swarm`).
- **Split-backend panels (`/arena`, `/interrogate`):** Native `swarm` standalone, or isolated parallel headless `agy -p` / `codex exec` worktrees when nested inside an active swarm.
- **Antigravity-native audit & worktree tooling:** Updates `/show-me-your-work` for Antigravity `transcript.jsonl`, scopes prior-session lookups via `ConversationService/ListConversations`, and hardens `worktree-audit.sh`.

### 2. `dr-eggbot` Companion Plugin (`scripts/build-dreggbot.py` + `plugins/dr-eggbot/`)
Self-contained plugin for designing focused custom agents and recurring sidecar automations, and auditing them over time:
- **`/eggbot` designer & `dr-eggbot` agent:** 5-stage goal-first interview enforcing Five Laws (One Job, Explicit Anti-Jobs, One Distinct Voice, Minimal Tool Allowlist, Feedback & Consistent IDs).
- **`/transcript-healthcheck` & `/routine-healthcheck`:** Workspace-scoped, read-only transcript friction and sidecar fleet auditors (`scan-transcripts.py`, `audit-routines.py`) with strict symlink/containment guards.
- **Hardened atomic installer (`scripts/build-dreggbot.py`):** Staged copy, pre-swap `agy plugin validate --strict`, exclusive `fcntl.flock`, and safe rollback.

### 3. `pstack-evolve` Companion Plugin (`scripts/build-evolve.py` + `plugins/pstack-evolve/` + `benchmarks/evolve_skill.py`)

> **Multi-harness home (Codex CLI + Antigravity + standalone `audit-cap`):** `pstack-evolve` now lives in its dedicated multi-harness repository **[`zhentan/pstack-evolve`](https://github.com/zhentan/pstack-evolve)** (native Codex marketplace `codex plugin marketplace add zhentan/pstack-evolve` + seamless in-place Antigravity upgrade via `scripts/install.py --harness antigravity`). Use `zhentan/pstack-evolve` for new installs and updates; the Antigravity-only copy here is retained for legacy `v2.1.1` reference.

Self-contained companion plugin (`+0 B` added to `pstack`, all 6 skills `disable-model-invocation: true`) for private workspace memory, draft-only nightly dreaming, 3-layer progress reporting, and Karpathy-style eval-gated skill evolution:
- **Private workspace memory (`/memory-init`, `/taste`, `/memory-handoff`):** Idempotently scaffolds a private local git repo at `~/Projects/.pstack-evolve/memory/` (configurable via `--dir` / `PSTACK_MEMORY_DIR`) wired across all `~/Projects/*` repos by one `<= 500 B` global pointer rule (`~/.gemini/config/rules/pstack-memory.md`).
- **Draft-only nightly dreaming & 3-layer progress proof (`/dream`, `/dream-review`):** Cross-project loopback-only scanner (`dream_scan.py`) with secret redaction, anti-bloat cap (`<= 3` cited drafts in `proposed/YYYY-MM-DD.md`), aggregate friction telemetry (`metrics/daily_telemetry.jsonl`), failure-to-eval capture (`evolve_report.py add-case`), and weekly verdict reports (`reports/YYYY-Www.md`), monitored by `/routine-healthcheck`.
- **Eval-gated autonomous skill hill-climber (`/evolve-skill` + `benchmarks/evolve_skill.py`):** Enforces a mechanical 1-file edit lock, byte/cost budgets, `KEEP (PRUNE)` bonuses, locked holdouts with `OVERFIT_WARNING`, and optional `--memory-dir` memory A/B testing in `benchmarks/launch_arm.py`.

### 4. Repeatable Blind A/B Benchmark Harness (`benchmarks/`)
Zero-dependency Python 3 harness for apples-to-apples agent/skill/prompt evaluation — see **[`benchmarks/README.md`](benchmarks/README.md)** for the full operator guide and **[`benchmarks/AB_GOAL_TEMPLATE.md`](benchmarks/AB_GOAL_TEMPLATE.md)** for the copy-paste autonomous `/goal` runner:
- **4 ready-to-run tasks** spanning greenfield Python (`pilot-01-ledger`), 4-package monorepo upgrade (`pilot-02-pipeline`), brownfield Rust+Python hardware bridge (`pilot-03-openrayneo-remote`), and a real post-cutoff OSS PR (`pilot-04-lark-scan`, `lark-parser/lark#1592`), plus a scaffolder (`benchmarks/new_task.py`) for adding your own tasks in any language.
- **Fail-closed anti-contamination:** `switch_arm.py` (SHA-256 drift verification), `launch_arm.py` (arm-blind repo/title/prompt linter, `outside-of-project`), `check_arm.py` (transcript-verified completion), `score_run.py` (hermetic repo + hidden holdout tests + untruncated telemetry), `judge_pair.py` (isolated read-only 3rd-vendor Codex judge with `reveal_key.json` excluded), `summarize_suite.py`, and `export_public_results.py`.
- **Dockerized zero-host-mutation parallel runner (`benchmarks/docker_bench.py`):** Runs parallel isolated benchmark arms (`run-suite --concurrency N`) in disposable containers with `--auth-mode oauth-volume` or `api-key`, read-only `codex-account` credential staging + fail-closed preflight (`auth-status --require-codex`), host `umask` parity (`--umask`, matching host `/proc/self/status` by default), offline `app_data/brain` transcript scoring, and automatic secret scrubbing.

---

## Prerequisites

- Python 3.10+ (standard library only; zero external dependencies)
- Antigravity CLI (`agy`) and Git (`git`)
- Optional: OpenAI Codex CLI (`codex`) for 3rd-vendor review/judge seats
- Optional: Rust toolchain (`cargo`, `clippy`) if running `pilot-03-openrayneo-remote`
- Optional: GitHub CLI (`gh`) and `bun` (`~/.bun/bin/bun`) for `watch-pr`

## Build, Install & Verify

```bash
# 1. Build dist/pstack/ from an upstream pstack checkout, validate --strict,
#    and install to ~/.gemini/config/plugins/pstack/
python3 scripts/build-pstack.py --install
# Or pass an explicit upstream pstack path:
python3 scripts/build-pstack.py --source /path/to/cursor-plugins/pstack --install

# 2. Build dist/dr-eggbot/, validate --strict, and install to ~/.gemini/config/plugins/dr-eggbot/
python3 scripts/build-dreggbot.py --install

# 3. Build dist/pstack-evolve/, validate --strict, and install to ~/.gemini/config/plugins/pstack-evolve/
python3 scripts/build-evolve.py --install

# 4. Run the full unit test suite (pstack, dr-eggbot, pstack-evolve, benchmark harness, release hygiene)
python3 -m unittest discover -s tests -v

# 5. Run end-to-end plugin build verification & strict validation
python3 tests/verify_build.py
agy plugin validate --strict ~/.gemini/config/plugins/pstack
agy plugin validate --strict ~/.gemini/config/plugins/dr-eggbot
agy plugin validate --strict ~/.gemini/config/plugins/pstack-evolve
```

## Quickstart in Antigravity

1. Run **`/setup-pstack`** once to detect live entitled models via `agy models` (and optional `codex`) and write `~/.gemini/config/rules/pstack-models.md`.
2. Start a multi-agent run with **`/poteto-swarm`** (optionally paired with `/goal` for overnight continuation).
3. Run your own blind A/B benchmark of any skill/prompt change by following [`benchmarks/README.md`](benchmarks/README.md).

## License & Attribution

Distributed under the **[MIT License](LICENSE)**. Original `pstack` skills, playbooks, principles, and scripts are © Lauren Tan ([`cursor/plugins/pstack`](https://github.com/cursor/plugins/tree/main/pstack)), MIT License. See **[NOTICE](NOTICE)** for full third-party license attributions (`pstack`, `lark-parser/lark`, and `OpenRayneo`).
