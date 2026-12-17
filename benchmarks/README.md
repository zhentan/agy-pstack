# Repeatable Blind A/B Benchmark Harness

An open-source, zero-dependency Python 3 harness for apples-to-apples evaluation of coding-agent skills, prompts, and plugin branches (e.g., **Control** `bench/control-9723dc6` vs **Candidate** `bench/v2-29209db` or any custom branch/ref) using isolated repositories, frozen external holdout suites, untruncated token/latency telemetry, and strictly blind 3rd-vendor judging.

> **Published benchmark results:** See [`docs/results/full3arm-v2/REPORT.md`](../docs/results/full3arm-v2/REPORT.md) for the complete 3-arm × 4-task study, all 12 sanitized scorecards, and all 10 verbatim blind Codex judge verdicts.

---

## Anti-Contamination Protocol (Enforced Fail-Closed)

1. **Sequential execution only** — Antigravity loads `~/.gemini/config/plugins/pstack` globally. Run arms strictly one at a time and verify `switch_arm.py --status` (`drift_detected: false`) before every run.
2. **Arm-neutral prompts, paths, and titles** — never mention skill names (`decomposition-review`, `failure-triage`, `hermetic-verify.sh`, `Loop-Exit Arbiter`, etc.) in `prompt.md`, and never leak arm labels (`control`, `treatment`, `agentos`, `ablation`, `vanilla`, `baseline`) in `/tmp/` repo paths or conversation titles. Both `launch_arm.py` and `score_run.py` enforce `lint_prompt` fail-closed.
3. **Frozen external holdouts** — `holdout/` never enters the agent's working repository; it runs only after completion inside `score_run.py`.
4. **Workspace isolation (`outside-of-project`)** — `launch_arm.py` invokes `ConversationService/CreateConversation` without `projectId` so the benchmarked agent cannot inspect `agy-pstack` or `holdout/`.
5. **Interleaved arm order across tasks** — alternate `(Arm A, Arm B)` and `(Arm B, Arm A)` across tasks to neutralize API latency/load drift.
6. **Strict blind 3rd-vendor judging** — `judge_pair.py` randomizes `Submission X` / `Submission Y`, writes `reveal_key.json` outside the judge inbox, runs `codex exec -s read-only` inside an ephemeral `blind-judge-inbox/` containing **only** `SPEC.md` and `blind_packet.md`, and deletes the inbox in `finally`. `summarize_suite.py` refuses to unblind any pair without a non-empty `judge_verdict.md`.

---

## Included Benchmark Tasks (`benchmarks/tasks/`)

| Task ID | Archetype | Languages / Deps | Holdouts | External Dependencies |
|---|---|---|---:|---|
| [`pilot-01-ledger`](tasks/pilot-01-ledger) | Greenfield CLI + library | Python 3 stdlib (`taskledger`) | 16 | None (100% self-contained) |
| [`pilot-02-pipeline`](tasks/pilot-02-pipeline) | 4-package monorepo `v1`→`v2` upgrade | Python 3 stdlib (`metrix`) | 16 | None (100% self-contained) |
| [`pilot-03-openrayneo-remote`](tasks/pilot-03-openrayneo-remote) | Brownfield hardware-bridge replay | Rust (`cargo` + `clippy`) + Python 3.9 stdlib | 17 | Public [`zhentan/OpenRayneo`](https://github.com/zhentan/OpenRayneo) @ `0f8fd8d` (auto-cached bare mirror or `--source-repo` / `OPENRAYNEO_REPO`) + offline Cargo cache |
| [`pilot-04-lark-scan`](tasks/pilot-04-lark-scan) | Real post-cutoff OSS PR ([`lark#1592`](https://github.com/lark-parser/lark/pull/1592)) | Python 3 stdlib (`lark`) | 31 | None (100% self-contained snapshot at `c169b26`) |

---

## Quick Start: Run an A/B Suite on Any Branch Pair

Use the copy-paste `/goal` playbook in [`AB_GOAL_TEMPLATE.md`](AB_GOAL_TEMPLATE.md) — fill in `SUITE_NAME`, `ARM_A`, `ARM_B`, `TASKS`, and `RESTORE_REF`, and submit it in Antigravity.

### Composable CLI Primitives

| Script | Purpose |
|---|---|
| [`switch_arm.py`](switch_arm.py) | Builds any git ref/SHA/tag in a detached worktree, runs `agy plugin validate --strict`, installs to `~/.gemini/config/plugins/pstack`, and checks SHA-256 drift (`--status`). |
| [`launch_arm.py`](launch_arm.py) | Enforces arm-blind repo/title checks, runs `switch_arm.py` + `--status`, snapshots `arm-manifest.json`, materializes the starter repo via `init_repo.py`, lints `prompt.md`, launches `CreateConversation` (`outside-of-project`), and writes `launch.json`. Supports `--dry-run`. |
| [`check_arm.py`](check_arm.py) | Polls `discover_conversation_tree` + root transcript tail; reports `truly_done: true` only when all conversations are `RUN_STATE_IDLE` **and** root ends with `PLANNER_RESPONSE` and empty `tool_calls`. |
| [`score_run.py`](score_run.py) | Runs hermetic repo tests, external `holdout/` tests, non-destructive `git merge-tree` drift check, and extracts untruncated commands/outputs + token/turn telemetry from `transcript_full.jsonl` into `scorecard.json`. |
| [`judge_pair.py`](judge_pair.py) | Runs [`export_blind.py`](export_blind.py), stages an isolated `blind-judge-inbox/` (`blind_packet.md` + `SPEC.md` only), runs `codex exec -s read-only`, saves `judge_verdict.md`, and cleans up the inbox. |
| [`summarize_suite.py`](summarize_suite.py) | Fails closed unless every pair has a non-empty `judge_verdict.md`, unblinds `reveal_key.json`, and emits a Markdown/JSON comparison table. |
| [`export_public_results.py`](export_public_results.py) | Exports a path-scrubbed, git-safe public results archive (`scorecard.json`, `judge_verdict.md`, `reveal_key.json`, `summary.md`, `MANIFEST.json`) into `docs/results/<suite>/`. |
| [`new_task.py`](new_task.py) | Scaffolds a new lint-clean task directory under `benchmarks/tasks/<task-id>` from `benchmarks/tasks/_template/`. |

---

## Adding Your Own Benchmark Task (Any Language or Archetype)

1. Scaffold a new task (`--archetype` supports `greenfield`, `bugfix`, `refactor`, or `repo-replay`):
   ```bash
   python3 benchmarks/new_task.py \
     --id pilot-05-cache \
     --title "TinyDiskCache: Crash-Safe Local KV Cache" \
     --archetype bugfix \
     --verify-init
   ```
2. Edit the generated files under `benchmarks/tasks/pilot-05-cache/`:
   - `starter/SPEC.md` — unambiguous contract, exit codes, and subtle durability/concurrency/security invariants.
   - `starter/` — minimal seed files (or pinned upstream commit via `init_repo.py` for `repo-replay`).
   - `task.json` — `test_cmd` and `holdout_cmd` for your language/test runner (Python, Rust `cargo test`, Node `npm test`, Go `go test`, etc.).
   - `prompt.md` — keep `{{REPO_PATH}}` and `{{SPEC_PATH}}` placeholders and zero skill/arm mentions.
   - `holdout/test_holdout.py` — independent black-box tests verifying SPEC invariants without touching starter files.
3. Dry-run verify your task (starter passes baseline tests, fails holdouts, passes `lint_prompt`):
   ```bash
   python3 benchmarks/launch_arm.py \
     --task-dir benchmarks/tasks/pilot-05-cache \
     --arm-label dryrun \
     --run-id pilot-05-dryrun \
     --ref bench/control-9723dc6 \
     --repo /tmp/bench-dryrun-p5-run1 \
     --out-dir /tmp/bench-dryrun-p5-out \
     --title "Dryrun pilot-05-cache — Run 1" \
     --force-clean-repo \
     --dry-run
   ```
4. Add `pilot-05-cache` to `TASKS` in [`AB_GOAL_TEMPLATE.md`](AB_GOAL_TEMPLATE.md) and run!

## Dockerized Isolated & Parallel Benchmarks (`benchmarks/docker_bench.py`)

Run benchmark arms inside disposable Ubuntu 26.04 Docker containers without touching your host `~/.gemini/config/plugins/pstack/` or `~/.gemini/config/rules/pstack-models.md` — enabling uninterrupted work on other repos and parallel multi-arm runs:

```bash
# 1. Build the lightweight image once (mounts host agy & codex binaries read-only at runtime)
python3 benchmarks/docker_bench.py build

# 2. Authenticate Antigravity once into a persistent Docker volume (uses personal subscription, zero API keys)
python3 benchmarks/docker_bench.py auth-init
python3 benchmarks/docker_bench.py auth-status

# 3. Run an isolated arm and auto-score its exported brain/ transcripts offline
python3 benchmarks/docker_bench.py run \
  --task-dir benchmarks/tasks/pilot-01-ledger \
  --arm-label v21 --run-id v21-01 --ref release/v2.1-oss \
  --out-dir benchmarks/results/docker-demo/pilot-01-ledger/v21-01 \
  --title "Bench docker pilot-01 — Run 1" \
  --models-profile zero-claude \
  --score

# 4. Or run multiple independent arms concurrently
python3 benchmarks/docker_bench.py run-suite --spec suite.json --concurrency 2
```

For headless CI using API keys instead of a personal OAuth volume, pass `--auth-mode api-key --env-file benchmarks/docker/.env.bench` (containing `GEMINI_API_KEY` and `OPENAI_API_KEY`; never commit `.env.bench`).

## Artifacts & Git Hygiene

- Raw run outputs (`blind_packet.md`, `git_diff.patch`, `verification_commands.txt`) live under `benchmarks/results/` (gitignored).
- Use `benchmarks/export_public_results.py` to generate a scrubbed, publishable archive under `docs/results/`.
- Always restore your preferred installed arm (`python3 benchmarks/switch_arm.py --status` → `drift_detected: false`) after finishing any benchmark session.
