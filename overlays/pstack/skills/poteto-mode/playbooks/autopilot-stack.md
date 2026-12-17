### Autopilot-stack

Run `playbooks/autopilot-full.md`, **without merging**.

1. **Stop at verified merge-ready (replaces step 5).** Stop once each PR is independently verified and green at its current head, then hand the PRs to the operator. After handoff, no worker pushes without explicit operator approval. Every `schedule` heartbeat prompt names `playbooks/autopilot-stack.md` so each audit tick enforces the no-merge rule.
2. **Stack a PR only when it builds on another PR.** Base a dependent PR on its parent PR's branch instead of trunk per `playbooks/opening-a-pr.md`. Each dependent PR rebases onto its parent branch while the stack root rebases onto trunk. When a lower PR advances, restack PRs above it; any upper PR whose `git patch-id` is unchanged keeps its verdict, while green CI is still required on the new head.

**Reply:** catch the operator up per [`/ketchup`](../../ketchup/SKILL.md) listing each PR, its branch/base, its independent verifier verdict, `decisions.tsv` path, and the cross-vendor `Attention` audit.
