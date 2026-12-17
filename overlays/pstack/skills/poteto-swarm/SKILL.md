---
name: poteto-swarm
description: >-
  Launch and supervise rigorous, auditable, long-running multi-agent swarms in
  Antigravity with concrete cross-vendor models, isolated worktrees, stall
  monitoring, and decision logs. Use for /poteto-swarm, overnight runs,
  autopilot PR queues, autonomous runs, or parallel fan-out/race swarms.
  Don't use for single-step edits, quick questions, or simple one-file fixes.
---

# Poteto Swarm

Run rigorous, long-running multi-agent work on Antigravity's native **`swarm`** tool. Reading this skill explicitly authorizes calling `swarm` (`title`, `models`, `add`, `status`, `model`, `kill`) to create and coordinate the swarm.

Open `update_steps` with one entry per phase before launching workers.

## Standing Rules (All Modes)

1. **Bootstrap the Swarm UI and stall recovery.**
   - Call `swarm(action="title", title="<short 4-8 word goal>")`.
   - Read the built-in `swarm_pane` skill and write `<appData>/brain/<conversation-id>/.system_generated/swarm/plan.json` after adding workers so the Swarm Overview renders cleanly.
   - For any multi-step or long-running swarm (Modes 2–4), add a dedicated `monitor` worker (`workspace: "inherit"`, fast model) whose brief instructs it to read and follow the built-in `swarm_monitor` skill (3-minute cron stall detection and re-pinging).
2. **Concrete cross-vendor models + quota hot-swap + optional Codex bridge.**
   - Read `~/.gemini/config/rules/pstack-models.md` (run `/setup-pstack` first if absent, or inspect `swarm(action="models", all=true)` directly).
   - Pin Antigravity workers strictly to concrete validated model slugs configured in `pstack-models.md` (never hardcode or spawn vendor models absent from `pstack-models.md`). Assign verifiers to a **different vendor** than the author when configured.
   - **3rd-vendor Codex seats (`codex:<model>[:<effort>]`, e.g., `codex:gpt-6.2-astra:xhigh`):** spawn a thin Antigravity bridge worker (`model: "gemini-4-hydrogen-medium"`, `workspace: "inherit"`) whose brief runs `codex exec -C <worktree> -m <model> -c model_reasoning_effort="<effort>" -s workspace-write --approve-for-me -o <report.md>` for isolated worktree implementation, or `codex exec review --base <branch> -m <model> -c model_reasoning_effort="<effort>" -o <report.md>` / `codex exec -s read-only` for independent third-vendor verification, and posts Codex's diff summary and verdict back onto the Swarm Board so `swarm_monitor` tracks it natively. Never bypass sandbox/approval safety flags.
   - If any Antigravity worker pauses on quota or capacity exhaustion, switch it live via `swarm(action="model", name="<worker>", model="<fallback-slug>")` so it keeps its conversation and resumes—never `kill` and recreate a quota-paused worker.
3. **Mandatory worker kickoff contract.**
   - Start **every** worker's `brief` with:
     `Read ~/.gemini/config/plugins/pstack/skills/poteto-mode/worker.md before anything else.`
   - Give every writing worker its own isolated copy (`workspace: "share"` for fast shared-repo copies, or `workspace: "branch"` for fully isolated clones). Readers and verifiers use `workspace: "inherit"` unless testing a clean checkout.
   - Never `kill` a writer before its branch is pushed or integrated into the target checkout; killing deletes its `share`/`branch` workspace.
4. **Decision trail & morning catch-up.**
   - Log every milestone, pivot, revert, verdict, and blocker with `~/.gemini/config/plugins/pstack/skills/show-me-your-work/scripts/log.sh` into `decisions.tsv` (or `.audit/<slug>.tsv`).
   - Summarize operator-visible state changes using [`/ketchup`](../ketchup/SKILL.md).
   - For overnight runs where you want hard no-premature-stop enforcement on the coordinator, remind the user they can pair the request with Antigravity's built-in `/goal`.
5. **Bounded cross-vendor audit loop & Loop-Exit Arbiter (max 2 audit rounds + merged Arbiter + 1 diff check).**
   - **Round 1 (Full Independent Audit + Live Test Evidence):** Run the project's test suite live in the coordinator/verifier workspace (so read-only auditors like `codex exec -s read-only` aren't blinded by blocked tempdirs or loopback sockets) and pass live test output alongside the diff for a full cross-vendor audit. Fix all valid findings.
   - **Round 2 (Post-Fix Invariant Audit — Not Blind Diff-Only):** Verify all Round 1 fixes **and** check post-fix invariants across any file modified in Round 1 (reader/writer `LOCK_SH`/`LOCK_EX` symmetry, global lock ordering, write/`fsync`/rollback completeness, lockfile/target aliasing, sibling error paths) against the spec, without opening unrelated synthetic fuzz classes outside those files. If Round 2 returns `PASS`, ship immediately.
   - **Merged Loop-Exit Arbiter at Round 2 (Hard Ceiling — Never Launch Autonomous Round 3/4 Full Audits):** If Round 2 leaves open findings, do **not** start another full audit round. Spawn **one** runtime vendor-independent **Loop-Exit Arbiter** (a different vendor from the implementers'/fixers' actual `applied_model`; check `loop-exit arbiter` in `~/.gemini/config/rules/pstack-models.md` or use an independent non-author vendor such as `codex exec -s read-only`) in strict **triage-only mode** (never hunting for new bugs) to classify every remaining item as `REAL_BLOCKER` (fix once in a single consolidated pass) or `SYNTHETIC_LIMITATION` (document under `Residue` / Limitations and exit).
     - **Non-downgrade rule:** Never downgrade real data-loss, durability (`fsync`/rollback/truncation), concurrency/locking symmetry, or security/aliasing defects to `SYNTHETIC_LIMITATION`.
     - **Anti-over-hardening guardrail:** Do not harden past the spec in ways that break valid callers (for example, rejecting legitimate writes into sticky `/tmp`, requiring `O_RDONLY` on search-only `0111` ancestor directories, or rejecting documented legacy inputs).
   - **Fast-exit on zero blockers:** If the Loop-Exit Arbiter classifies **zero** `REAL_BLOCKER` findings (every remaining item is `SYNTHETIC_LIMITATION` or `DUPLICATE`), skip any post-Arbiter edit and post-Arbiter diff check, document the residue under `Residue` / Limitations, log the `audit-arbiter` row in `decisions.tsv`, and exit immediately.
   - **Single Scoped Post-Arbiter Diff Check:** Whenever `>= 1` `REAL_BLOCKER` is patched post-Arbiter, run **one** scoped read-only diff check (`git diff <pre-arbiter>..HEAD`, confirming only the patched blockers and zero regressions) and re-run live tests before declaring `PASS` and logging an `audit-arbiter` row in `decisions.tsv`. Never chain additional full audit cycles; if that scoped check still finds a defect, apply a minimal targeted fix + re-run tests or escalate to the operator.
6. **Fail-closed verification & round-closure honesty.**
   - Cite only test counts, timings, and exit-0 commands directly observed at the reported HEAD (never mask a failing command behind an unguarded pipe).
   - Never claim an audit round ("all Round 1/2 findings fixed at `<sha>`") is closed unless a subsequent audit at that commit returned `PASS`; otherwise state the exact remaining findings.
   - End every final summary with concise **`Not verified`** (untested external surfaces such as live third-party HTTPS/hardware) and **`Residue`** (Arbiter-classified `SYNTHETIC_LIMITATION`s or parked follow-ups).

## Choose the Mode

Match the user's request to one of four modes (ask once via `ask_question` only if genuinely ambiguous):

### Mode 1: Fan-Out / Race (Parallel Coverage or Competition)
Use for parallel sweeps across files/packages, multi-arm races, or verification gauntlets.
1. **Frame:** State the done predicate, output artifact, and shape (`slices` via `tasks: [...]`, `race` via `n` or per-arm `add`, or mixed). For races, declare `first pass`, `rank all`, or `best-of` upfront.
2. **Fan out:** Add workers in one turn using the `swarm workers` model from `~/.gemini/config/rules/pstack-models.md` (or per-arm models for a model race). Give every brief the goal, exact slice/arm, SHAs + measurement method (when verifying/benchmarking), and required status (`PASS`, `ISSUES`, or `BLOCKED` with evidence).
3. **Aggregate:** Verify every worker recorded the requested SHAs and method; respawn once on missing receipts, then record a gap (a gap never counts as `PASS`). If a worker drops out, proceed with N-1 and note it.
4. **Report:** One consolidated in-chat table with verdicts, issue one-liners, gaps/dropouts, and the race selection rule.

### Mode 2: Autonomous Run (Single Hard Objective Until Done)
Follow [`playbooks/autonomous-run.md`](../poteto-mode/playbooks/autonomous-run.md):
- State a falsifiable exit predicate upfront (never a raw time duration).
- Spawn specialist worker(s) + an independent cross-vendor `verifier` + `monitor` (`swarm_monitor`).
- Arm a `schedule` heartbeat (`CronExpression`, e.g., `*/30 * * * *` or `0 * * * *`) to audit progress, check `decisions.tsv`, hot-swap stalled/quota-paused workers, and pivot on plateaus.
- Make one smallest justified change per unit, verify on the real artifact, commit progress, revert non-progress, and log one `decisions.tsv` row per cycle.
- End with [`/show-me-your-work`](../show-me-your-work/SKILL.md) transcript audit + cross-vendor Attention review.

### Mode 3: Autopilot-Stack (Multi-PR Queue to Verified Merge-Ready)
Follow [`playbooks/autopilot-stack.md`](../poteto-mode/playbooks/autopilot-stack.md):
- Spawn one owner worker per independent workstream (`workspace: "share"` or `"branch"`), opening ready PRs early via `gh` (or `origin pr`).
- After an owner finishes `/no-comments`, `/unslop`, local checks, and rebase onto base, dispatch fresh verifier worker(s) (never the author) to prove behavior live (tests, CLI scripts, or Antigravity's `browser` subagent) and audit the diff.
- Run `swarm_monitor` + hourly `schedule` audit heartbeat probing workers by real side effects (pushed commits, `decisions.tsv`, PR checks).
- Stop at verified green PRs with verdicts, `decisions.tsv` cross-vendor review, and a `/ketchup` handoff. Never merge.

### Mode 4: Autopilot-Full (Multi-PR Queue Through Verified Merge)
Follow [`playbooks/autopilot-full.md`](../poteto-mode/playbooks/autopilot-full.md) **only when the operator explicitly grants merge authority for the named queue**:
- Everything in Mode 3, plus verified-only bottom-up landing via [`playbooks/shipping.md`](../poteto-mode/playbooks/shipping.md).
- An owner **never merges on its own verdict**. Only a clean independent verifier verdict matching the exact patch (`git patch-id`) and green CI on current trunk authorizes merging.
- Stand down immediately on any operator stop order (zero-writes hold across all workers).
