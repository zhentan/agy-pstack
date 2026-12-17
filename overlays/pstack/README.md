# pstack for Antigravity

Antigravity-native port of Lauren Tan's ([`@poteto`](https://x.com/poteto)) **`pstack`** engineering workflow plugin (`cursor/plugins/pstack`, MIT License), adapted for long-running Antigravity swarms.

## Quickstart

1. Run **`/setup-pstack`** to detect your live Antigravity models (`agy models`), pick a budget, and write `~/.gemini/config/rules/pstack-models.md`.
2. Run **`/poteto-swarm`** (or describe an overnight swarm / autopilot queue in plain English) to spin up a native Antigravity swarm with isolated worktrees, concrete cross-vendor models, `swarm_monitor` stall recovery, `schedule` heartbeats, and an append-only `decisions.tsv` audit trail.
3. Run **`/poteto-mode`** for rigorous day-to-day playbooks (investigation, bug-fix, perf, feature, refactoring, shipping, babysit).

## Key Entrypoints

| Command | Purpose |
| --- | --- |
| `/setup-pstack` | Detect available Antigravity models and configure per-role slugs & budget |
| `/poteto-swarm` | Native Antigravity swarms: fan-out/race, autonomous run, autopilot-stack, autopilot-full |
| `/poteto-mode` | Playbook router for rigorous engineering work (22 playbooks + 24 principles in `references/principles/`) |
| `/arena` | Multi-model parallel bakeoff + cross-vendor judge + synthesis |
| `/interrogate` | Multi-model adversarial review keeping only proof-by-run findings |
| `/show-me-your-work` | Append-only `decisions.tsv` trail with transcript audit and cross-vendor Attention review |
| `/ketchup` | Plain-language catch-up of changes and pending operator calls |
| `/no-comments` | Spawn `comment-sicko`, audit comment kills, and fix root-cause workarounds |
| `/pstack-tdd` | Test-first bugfix workflow (renamed to avoid colliding with `~/.agents/skills/tdd`) |
| `/pstack-teach` | Combined `/how` + `/why` walkthrough (renamed to avoid colliding with `~/.agents/skills/teach`) |
| `/poteto-help` | Interactive guide to choosing the right pstack skill or playbook |

## Antigravity Notes

- Only `poteto-swarm` and `setup-pstack` load into the model's automatic catalog; all other skills preserve `disable-model-invocation: true` so they only run when explicitly invoked via `/<name>` or read from another skill.
- The 24 `principle-*` leaves live at `skills/poteto-mode/references/principles/principle-<name>.md` to keep `/` autocomplete clean.
- Harness mappings between upstream Cursor names and Antigravity tools live in [rules/AGENTS.md](./rules/AGENTS.md).
