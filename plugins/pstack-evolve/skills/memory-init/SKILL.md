---
name: memory-init
description: Scaffold the private workspace memory git repository, run a concise setup interview, install the <=500 B global pointer rule, and stage the nightly dreaming sidecar.
disable-model-invocation: true
---

# `/memory-init` — Initialize Private Workspace Memory & Nightly Dreaming

Sets up your private local git memory repo (default `~/Projects/.pstack-evolve/memory/`, configurable via `--dir` or `PSTACK_MEMORY_DIR`) and wires it across every `~/Projects/*` repository without adding bloat to `pstack`.

## Workflow

1. **Resolve paths:** Check `PSTACK_MEMORY_DIR` or default to `~/Projects/.pstack-evolve/memory` with `--projects-root ~/Projects`.
2. **Run deterministic scaffolder:**
   ```bash
   python3 ~/.gemini/config/plugins/pstack-evolve/skills/memory-init/scripts/init_memory.py \
     --dir "${PSTACK_MEMORY_DIR:-$HOME/Projects/.pstack-evolve/memory}" \
     --projects-root "$HOME/Projects" \
     --seed-projects \
     --write-rule \
     --write-sidecar
   ```
   - Idempotent: never overwrites existing user Markdown files.
   - Writes `~/.gemini/config/rules/pstack-memory.md` (`<= 500 B`, `0600`).
   - Writes `~/.gemini/config/sidecars/pstack-evolve-dream/sidecar.json` without ever mutating `~/.gemini/config/config.json`.
3. **Optional concise interview (skip if files already filled):** Ask up to 3 short batches (max 10-15 high-leverage questions total; never dump 25 questions at once) to populate `me.md`, `voice.md`, `taste.md`, and `facts.md` under `<= 1` page each, then commit locally inside the private memory repo.
4. **Handoff for activation:** Give the user the clickable `[Open Automations Dashboard](sidecar://dashboard)` link so they can enable `pstack-evolve-dream` themselves.

## Hard Constraints
- Never copy private memory files into public code repos.
- Never push the private memory repo to any remote without explicit user instruction.
- Never write `~/.gemini/config/config.json`.
