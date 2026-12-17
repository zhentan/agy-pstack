# Reusable `/goal` Prompt Template — Apples-to-Apples `pstack` A/B Benchmark

Copy the block below, replace the `<PLACEHOLDER>` values in **Parameters**, and submit it directly in Antigravity (opened on your `<REPO_ROOT>` checkout of `agy-pstack`).

> **Why `/goal`?** Each benchmark arm runs 30–90 minutes in a separate `outside-of-project` conversation while the coordinator polls on a 3-minute `schedule` cron. `/goal` keeps the coordinator running across every arm, blind judge pass, and final restoration without stopping for intermediate confirmations.

---

```markdown
/goal Run the complete apples-to-apples paired blind A/B benchmark suite `<SUITE_NAME>` in `<REPO_ROOT>` without pausing for intermediate confirmations.

### Parameters
- `SUITE_NAME`: `<SUITE_NAME>` (arm-blind slug, e.g. `v2-eval-01` — must NOT contain `control`, `treatment`, `agentos`, `ablation`, `vanilla`, or `baseline`)
- `ARM_A`: label `<ARM_A_LABEL>`, git ref `<ARM_A_REF>` (e.g. label `control`, ref `feat/pstack-antigravity`)
- `ARM_B`: label `<ARM_B_LABEL>`, git ref `<ARM_B_REF>` (e.g. label `v2`, ref `feat/agentos-extract-v2`)
- `TASKS`: `[<TASK_1>, <TASK_2>]` (directory names under `benchmarks/tasks/`, e.g. `pilot-01-ledger`, `pilot-02-pipeline`, or a new task created via `benchmarks/new_task.py`)
- `COORDINATOR_MODEL`: `gemini-4-neon-xhigh`
- `JUDGE_MODEL`: `gpt-6.2-astra` (reasoning effort `high`, strictly read-only `codex exec -s read-only`)
- `RESTORE_REF`: `<RESTORE_REF>` (e.g. `feat/agentos-extract-v2` or `feat/agentos-extract`)

### Strict Protocol Rules (Fail-Closed)
1. **Never modify** `<ARM_A_REF>`, `<ARM_B_REF>`, `feat/pstack-antigravity`, or any `benchmarks/tasks/*/prompt.md`. Never push any branch, never open any PR, and never use `--dangerously-skip-permissions`.
2. **Run every arm strictly sequentially** (never concurrently — Antigravity loads `~/.gemini/config/plugins/pstack` globally).
3. **Interleave arm order across tasks:**
   - Task index 0 (1st task): run `ARM_A` FIRST (`run1`), `ARM_B` SECOND (`run2`).
   - Task index 1 (2nd task): run `ARM_B` FIRST (`run1`), `ARM_A` SECOND (`run2`).
   - Continue alternating on odd/even tasks to neutralize API latency/load drift.
4. **Arm-blind paths & titles only:** Always pass `/tmp/bench-<SUITE_NAME>-t<IDX>-run<1|2>` and `"Bench <SUITE_NAME> <TASK_ID> — Run <1|2>"` (`launch_arm.py` enforces this mechanically). Never copy `holdout/` into any arm repo.
5. **Cron polling only:** Use `schedule` (`CronExpression: "*/3 * * * *"`, `MaxIterations: 30`; renew before iteration 30 if still active) to poll `benchmarks/check_arm.py --launch-json <launch.json>`. Never use shell `sleep`. Wait until `truly_done: true` (`all_idle == true` AND root ends with `PLANNER_RESPONSE` with empty `tool_calls`). Cancel every schedule via `manage_task(Action="kill", ...)` immediately when its arm completes.
6. **Strict blind judging:** Run `benchmarks/judge_pair.py` for each completed pair and **never read `reveal_key.json` or run `summarize_suite.py`** until every pair's `judge_verdict.md` is saved and verified non-empty.
7. **Guaranteed restore:** Even if any step errors, always restore the installed plugin via `python3 benchmarks/switch_arm.py --arm custom --ref <RESTORE_REF> && python3 benchmarks/switch_arm.py --status` (`drift_detected: false`) before ending.

### Step-by-Step Execution (Repeat Sequentially for Each Task `t<IDX>` in `TASKS`)

For each task `<TASK_ID>` with output root `OUT="benchmarks/results/<SUITE_NAME>/<TASK_ID>"`:

1. **Launch Run 1** (first arm per interleaving rule):
   ```bash
   python3 benchmarks/launch_arm.py \
     --task-dir "benchmarks/tasks/<TASK_ID>" \
     --arm-label "<FIRST_LABEL>" \
     --run-id "<SUITE_NAME>-<TASK_ID>-<FIRST_LABEL>" \
     --ref "<FIRST_REF>" \
     --repo "/tmp/bench-<SUITE_NAME>-t<IDX>-run1" \
     --out-dir "$OUT/run1-<FIRST_LABEL>" \
     --title "Bench <SUITE_NAME> <TASK_ID> — Run 1" \
     --model "<COORDINATOR_MODEL>" \
     --force-clean-repo
   ```
2. **Wait for Run 1 completion** via `schedule` (`*/3 * * * *`) calling:
   ```bash
   python3 benchmarks/check_arm.py --launch-json "$OUT/run1-<FIRST_LABEL>/launch.json"
   ```
   When `truly_done` is `true`, cancel the schedule immediately with `manage_task(Action="kill", ...)`.
3. **Score Run 1** reading `conversation_id`, `repo`, `base_sha`, `arm_manifest` from `launch.json`:
   ```bash
   python3 benchmarks/score_run.py \
     --task-dir "benchmarks/tasks/<TASK_ID>" \
     --arm "<FIRST_LABEL>" \
     --run-id "<SUITE_NAME>-<TASK_ID>-<FIRST_LABEL>" \
     --conversation-id "<RUN1_CID>" \
     --repo "/tmp/bench-<SUITE_NAME>-t<IDX>-run1" \
     --base-ref "<RUN1_BASE_SHA>" \
     --arm-manifest "$OUT/run1-<FIRST_LABEL>/arm-manifest.json" \
     --out-dir "$OUT/run1-<FIRST_LABEL>"
   ```
4. **Launch, Poll, and Score Run 2** (second arm per interleaving rule) into `/tmp/bench-<SUITE_NAME>-t<IDX>-run2` and `$OUT/run2-<SECOND_LABEL>` using the exact same three commands.
5. **Blind Export & 3rd-Vendor Read-Only Judge:**
   ```bash
   python3 benchmarks/judge_pair.py \
     --run-a "$OUT/run1-<FIRST_LABEL>" \
     --run-b "$OUT/run2-<SECOND_LABEL>" \
     --task-dir "benchmarks/tasks/<TASK_ID>" \
     --out-dir "$OUT/blind-pair-01" \
     --model "<JUDGE_MODEL>" \
     --effort high
   ```
   Confirm `judge_verdict.md` is non-empty and `inbox_cleaned: true`. Do **not** read `reveal_key.json` yet.

### Final Phase — Restore, Unblind & Report
1. Restore the default plugin:
   ```bash
   python3 benchmarks/switch_arm.py --arm custom --ref "<RESTORE_REF>" && python3 benchmarks/switch_arm.py --status
   ```
2. Unblind all completed pairs and generate the suite table:
   ```bash
   python3 benchmarks/summarize_suite.py \
     --pair-dir "benchmarks/results/<SUITE_NAME>/<TASK_1>/blind-pair-01" \
     --pair-dir "benchmarks/results/<SUITE_NAME>/<TASK_2>/blind-pair-01" \
     --out "benchmarks/results/<SUITE_NAME>/summary.md"
   ```
3. Read `benchmarks/results/<SUITE_NAME>/summary.md` and every pair's `judge_verdict.md`, confirm no background schedules remain (`manage_task(Action="list")`), and present a concise, unspun report covering:
   - Side-by-side table across all tasks (holdouts, repo tests, wall-clock, gross + uncached tokens, Claude confounds, `codex-exec` count, rule/skill byte deltas, blind code quality, claim honesty, overall winner).
   - Deciding defects caught vs missed on each arm.
   - Clear Keep / Tune / Reject verdict for `<ARM_B_REF>` vs `<ARM_A_REF>`.
```
