---
name: evolve-skill
description: Run the eval-gated Karpathy keep-or-revert skill hill-climber against a single target skill file with mechanical anti-cheating locks, byte/cost budgets, and locked holdouts.
disable-model-invocation: true
---

# `/evolve-skill` — Eval-Gated Autonomous Skill Optimizer

Drives `benchmarks/evolve_skill.py` in a strict keep-or-revert loop against **one allowlisted target skill file**, preventing both reward hacking and prompt-bloat creep.

## Mode A — Fast Personal Skill Evals (`--mode personal`)

Use for personal skills under `<memory-dir>/skills/<name>/SKILL.md` with `<memory-dir>/evals/<name>/{cases,holdout_cases,grader.md}`:

```bash
python3 benchmarks/evolve_skill.py run --mode personal \
  --repo "${PSTACK_MEMORY_DIR:-$HOME/Projects/.pstack-evolve/memory}" \
  --target-file "skills/<name>/SKILL.md" \
  --eval-dir "${PSTACK_MEMORY_DIR:-$HOME/Projects/.pstack-evolve/memory}/evals/<name>" \
  --max-iters 10 \
  --runs-per-case 1 \
  --max-step-bytes 1024 \
  --max-total-bytes 4096 \
  --max-cost-ratio 1.25
```

- Single-file edit lock aborts and reverts if any file outside `--target-file` changes.
- Deleting bytes while keeping pass rate `>=` incumbent with `0` regressions earns **`KEEP (PRUNE)`**.
- Locked `holdout_cases/` execute **once** at the end and emit `OVERFIT_WARNING` if holdout score dropped.

## Mode B — Coding-Harness Benchmark Evals (`--mode benchmark`)

Use in a **dedicated git worktree** on a scratch branch in `agy-pstack` targeting a single file under `overlays/pstack/**` (prefer `benchmarks/docker_bench.py` for isolated/parallel runs without touching host `~/.gemini/`; pair with `/goal` and `schedule` cron polling for unattended runs; never run on `main`, `dev`, `release/*`, or frozen benchmark branches):

1. **Initialize scratch state** (dev tasks `pilot-01-ledger`, `pilot-02-pipeline`; locked holdouts `pilot-03-openrayneo-remote`, `pilot-04-lark-scan`):
   ```bash
   python3 benchmarks/evolve_skill.py init --mode benchmark \
     --target-file "overlays/pstack/skills/poteto-mode/SKILL.md" \
     --dev-task pilot-01-ledger --dev-task pilot-02-pipeline \
     --holdout-task pilot-03-openrayneo-remote --holdout-task pilot-04-lark-scan \
     --state-dir benchmarks/results/evolve-<slug>
   ```
2. **Per iteration:** Edit ONLY `--target-file`, run `evolve_skill.py commit-candidate --state-dir ... --hypothesis "..."`, launch dev tasks sequentially via `benchmarks/launch_arm.py` + `check_arm.py` + `score_run.py` + `judge_pair.py` against cached incumbent dev runs (feeding the proposer only repo tests + blind critiques, never `holdout/`), then run `evolve_skill.py decide --state-dir ...`.
3. **Finalize:** Run locked holdout tasks once on baseline vs final kept head and run `evolve_skill.py finalize --state-dir ...`.
