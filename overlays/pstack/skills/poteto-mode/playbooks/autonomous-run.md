### Autonomous run

**You own the exit condition. Define done, then drive to it without stopping.**

1. State the exit condition as a checkable predicate before the first iteration (tests green, repro fixed, all N PRs merged, zero visual diff). Never accept a bare duration as a finish condition.
2. Set up the Antigravity swarm and heartbeat:
   - Call `swarm(action="title", ...)` and update `plan.json` per `swarm_pane`.
   - Spawn implementation worker(s) (`workspace: "share"` or `"branch"`), an independent cross-vendor `verifier` (`workspace: "inherit"`), and a `monitor` worker running `swarm_monitor`. Start every worker brief with `Read ~/.gemini/config/plugins/pstack/skills/poteto-mode/worker.md before anything else.`
   - Arm a coordinator heartbeat with Antigravity's `schedule` tool (`CronExpression` sized to the check interval, e.g., `*/30 * * * *` or `0 * * * *`). Pair with `/goal` when you want hard no-premature-stop enforcement on the coordinator.
   - If a worker pauses on quota exhaustion, switch it live via `swarm(action="model", ...)` instead of killing its conversation.
3. Each iteration makes the smallest change the evidence justifies, verifies it against the predicate on the real artifact (tests, CLI scripts, or Antigravity's `browser` subagent), commits if it advanced, and discards changes that did not help. Belt-and-suspenders edits that "might help" get reverted.
   Sequence work via `../references/principles/principle-sequence-verifiable-units.md`, verifying each unit before starting the next.
4. Mid-run discoveries that support the goal are yours. Fix broken skills, related bugs, flaky verifiers, review noise, tooling failures, and fixable drift yourself (out-of-band fixes go in their own PR). Do not park reversible work or call `ask_question`. Surface only irreversible actions, product/preference calls no experiment can settle, or a genuine dead end.
5. Checkpoint every iteration via [`/show-me-your-work`](../../show-me-your-work/SKILL.md) using `scripts/log.sh`—one row for what changed, evidence pointer, and whether the predicate moved.
6. **Bounded cross-vendor audit loop & fail-closed honesty:** Follow Standing Rules 5–6 in `poteto-swarm/SKILL.md`—pair Round 1 with live test output, let Round 2 check post-fix invariants on Round-1-touched files (lock symmetry, `fsync`/rollback, aliasing), and if Round 2 still has open findings, invoke **one** runtime vendor-independent **Loop-Exit Arbiter** directly (triage-only, hard ceiling—no autonomous Round 3/4 full audits; never downgrade durability/locking/data-loss defects to `SYNTHETIC_LIMITATION`, and do not over-harden past the spec against valid `/tmp` or search-only ancestors). If the Arbiter classifies **zero** `REAL_BLOCKER` findings, skip edits and the post-Arbiter diff check, log `Residue`, and exit immediately; otherwise patch once and run **one** scoped read-only post-Arbiter diff check (`git diff <pre-arbiter>..HEAD`). Never claim an intermediate round closed without a `PASS` at that commit.
7. Stop when the predicate is met. A plateau means pivot, not stop. Surface a real dead end rather than spinning, and never relax the predicate to declare victory. Finish with a transcript audit and cross-vendor Attention review.

**Reply:** the exit condition, iterations run, what landed, what was discarded, final predicate state, explicit `Not verified` and `Residue` notes, and the cross-vendor `Attention` section.
