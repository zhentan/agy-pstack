# `pstack-evolve`

Companion Antigravity plugin for `pstack` implementing a disciplined, anti-bloat self-improvement loop:

- **Private workspace memory (`~/Projects/.pstack-evolve/memory/` by default):** Plain-text, Obsidian-compatible, local private git repo connected across all `~/Projects/*` repos by one `<= 500 B` global pointer rule (`~/.gemini/config/rules/pstack-memory.md`).
- **Draft-only nightly dreaming (`/dream` + scheduled sidecar):** Scans the last 24h of `~/Projects/*` transcripts via `~/.gemini/config/projects/*.json` + loopback `ConversationService/ListConversations`, redacts secrets, caps drafts to `<= 3` cited proposals in `proposed/YYYY-MM-DD.md` (including explicit `PRUNE_CANDIDATE` deletions), and never silently mutates live memory, rules, or skills.
- **Morning triage & 3-layer progress proof (`/dream-review`):** Approves/rejects/prunes proposals, logs rejection rules to `taste.md`, captures recurring failures as reusable eval cases, and compiles weekly progress scorecards (`reports/YYYY-Www.md`) from daily session friction, dreaming acceptance, eval generalization curves, and coding-harness benchmarks.
- **Rejection-driven taste & handoffs (`/taste`, `/memory-handoff`):** Turns every rejected output into a 1-line taste rule, runs cross-vendor editorial reviews (`SHIP / FIX / START OVER`), and saves `<1`-page session handoffs.
- **Eval-gated autonomous skill optimization (`/evolve-skill` + `benchmarks/evolve_skill.py`):** Karpathy-style keep-or-revert skill hill-climber with a mechanical 1-file edit lock, byte/cost budgets, pruning bonuses, and locked holdout checks.

## Skills (All Explicit Slash Commands — `~0` Idle Catalog Overhead)

| Command | Purpose |
|---|---|
| `/memory-init` | Scaffold private memory repo, run setup interview, write global pointer rule & nightly dreaming sidecar |
| `/taste` | Log rejections into `taste.md`, capture eval cases, run cross-vendor editorial review, or distill patterns |
| `/memory-handoff` | Save a `<1`-page session handoff in `handoffs/YYYY-MM-DD-<repo>-<slug>.md` |
| `/dream` | Scan last 24h of `~/Projects/*` transcripts + `inbox.md` and write draft-only `proposed/YYYY-MM-DD.md` |
| `/dream-review` | Morning triage (approve/reject/benchmark/prune), `--weekly` cleanup, and `--report` progress scorecard |
| `/evolve-skill` | Run the Karpathy keep-or-revert skill optimizer (personal evals or coding-harness benchmarks) |

## Install

```bash
python3 scripts/build-evolve.py --install
```

Then run `/memory-init` (or `init_memory.py`) to initialize `~/Projects/.pstack-evolve/memory/` and enable `pstack-evolve-dream` in Antigravity's Automations dashboard (`sidecar://dashboard`).
