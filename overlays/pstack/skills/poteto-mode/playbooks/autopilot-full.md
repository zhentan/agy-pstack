### Autopilot-full

**You own the verdicts, never the PRs. One owner carries each PR from build to merge, and an owner never merges on its own verdict—nothing lands until your independent verifier swarm has proven the code that merges.**

A verdict covers one patch and green CI covers one head. Step 4 runs a full verifier swarm once at the code-ready head, and again only for new behavior, a redesign, or a large diff. The `git patch-id` rule in `playbooks/shipping.md` can carry a lane's result across a clean rebase, while every new head needs green CI.

1. **The operator's gates come first.** The merge grant covers only the named queue; items the operator reserves and PRs outside the queue stop at merge-ready. A request for a plan is not a go.
2. **Spawn one owner worker per PR via native `swarm`, keeping work durable on git.** Resolve the forge once: GitHub CLI (`gh`) is the default; if `command -v origin` succeeds and resolves the repository, use `origin pr` for every PR operation. Never require Graphite (`gt`).
   - Add each owner with `swarm(action="add", workspace="share")` (or `workspace="branch"` for fully isolated clones), pinned to the configured concrete model from `~/.gemini/config/rules/pstack-models.md`. Line 1 of every brief is `Read ~/.gemini/config/plugins/pstack/skills/poteto-mode/worker.md before anything else.`
   - Add a `monitor` worker running `swarm_monitor`, call `swarm(action="title", ...)`, and write `plan.json` per `swarm_pane`.
   - Open the PR early per `playbooks/opening-a-pr.md` so CI runs alongside the work. Code is ready only after `/unslop`, `/no-comments`, local repo checks on the committed head, and rebase onto current trunk. Owners report every new head and push with `git push --force-with-lease` pinned to their last known SHA (stopping and reporting to the coordinator if someone else pushed).
   - Assume any worker can stall or die: push each verified unit early and append rows to `decisions.tsv` (via `show-me-your-work/scripts/log.sh`) recording branch, head SHA, worker name, and expected runtime bounds.
3. **Run owners in parallel off trunk, never stacked,** so each PR lands independently.
4. **Swarm-verify independently.** At the code-ready head, spawn fresh verifier worker(s) (never the owner, preferably on a different vendor model from `~/.gemini/config/rules/pstack-models.md`) to re-run gates, prove load-bearing behavior live on the real surface (tests, CLI scripts, or Antigravity's `browser` subagent), and audit the diff + owner receipts. Assign each verifier its own isolated `workspace: "share"` or `workspace: "branch"` whenever parallel verifiers check out PR branches or run builds (use `workspace: "inherit"` strictly for read-only diff/receipt audits). A rebase, conflict fix, or minor follow-up gets one fresh verifier; wording-only edits get none.
   - Block a PR only for a defect proven with a failing run at this head or a wrong shipped doc line. Pre-existing base problems do not block unless newly introduced or reached; park non-blocking observations as follow-ups.
   - **Bounded audit loop & honesty:** Follow Standing Rules 5–6 in `poteto-swarm/SKILL.md` (Round 1 full audit + live tests; Round 2 post-fix invariant audit; hard-capped merged Loop-Exit Arbiter after Round 2 with no autonomous Round 3/4 expansion, durability non-downgrade + anti-over-hardening guardrails, fast-exit on zero `REAL_BLOCKER`s, one scoped post-Arbiter diff check when `>= 1` blocker is patched, and honest `Not verified` / `Residue` + round-closure reporting).
5. **Merge only verified patches tested on current trunk.** An owner never merges on its own verdict, and green CI alone never authorizes a merge. Before merging, fetch trunk:
   - Rebase and wait for green CI if trunk conflicts, touched the same files, or changed which checks run.
   - If both sides changed a lockfile, skip rebase only when a frozen install passes on the merge result and changed packages resolve cleanly.
   - If trunk changed a caller or dependency of the patch, run the patch's checks on the merge result first.
   - If trunk forces a third rebase past merge prep, hold and let the coordinator sequence colliding PRs.
   - Land via `playbooks/shipping.md` (`gh pr merge <pr> --squash` or `origin pr merge <pr>`) and read the PR back to confirm merged state against trunk. Never `kill` a writer before its branch is pushed/landed.
6. **Run the coordinator audit layer.** Anything that loosens a gate (raised budget, allowlist entry) requires a verifier's proof plus coordinator countersign; never disable a check or bypass forge-enforced approvals.
   - Arm an hourly `schedule` heartbeat (`CronExpression: "0 * * * *"`) alongside `swarm_monitor` until no delegated work remains.
   - Each tick re-reads this playbook, probes every worker by real side effects (pushed commits, `decisions.tsv` rows, CI status), hot-swaps quota-paused workers via `swarm(action="model", ...)`, replaces genuinely stuck workers immediately, and posts a [`/ketchup`](../../ketchup/SKILL.md) update only when operator-visible state changed.
7. **Stand down immediately on an operator stop.** Broadcast a zero-writes hold to all workers, capture current state, and wait for operator release.

**Reply:** catch the operator up per [`/ketchup`](../../ketchup/SKILL.md) with each PR's state and verdict, what merged, countersigns, open operator gates, parked follow-ups, links to PRs + `decisions.tsv`, and the cross-vendor `Attention` audit.
