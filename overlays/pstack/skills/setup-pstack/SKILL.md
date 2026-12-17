---
name: setup-pstack
description: >-
  Configure which Antigravity models pstack uses per role and at what reasoning
  budget. Detects live entitled models via `agy models` and writes an always-on
  Antigravity rule at `~/.gemini/config/rules/pstack-models.md`. Use for
  /setup-pstack, "configure pstack models", or changing pstack's model budget.
---

# Setup pstack (Antigravity)

Write `~/.gemini/config/rules/pstack-models.md`, an always-on Antigravity rule that configures `pstack`'s per-role models.

## Steps

### 1. Detect available models

Run `agy models` to enumerate the real model slugs entitled on this account. If this conversation already has an active swarm, also cross-check `swarm(action="models", all=true)`. Also check whether the OpenAI Codex CLI is installed (`command -v codex`): if present, inspect `~/.codex/config.toml` and `~/.codex/models_cache.json` to offer an optional 3rd-vendor `codex:<model>[:<effort>]` seat (for example `codex:gpt-6.2-astra:xhigh` or `codex:gpt-6.2-sol:high`). Never write a concrete model slug you have not confirmed is available. The aliases `inherit-parent` and `auto` are always valid.

### 2. Load current state

If `~/.gemini/config/rules/pstack-models.md` already exists, read its `# budget` line and role entries as the starting state. Otherwise start from the Antigravity defaults in Step 5 below, validating each default slug against the Step 1 detected list (substituting the closest detected slug of the same family if a default is not entitled).

### 3. Pick budget, map roles, and confirm

**(a) Ask for a budget** via `ask_question` (naming the current budget if the file exists; otherwise note that `large` matches defaults):
- `large — maximum reasoning (xhigh/high)`
- `medium — balanced reasoning (high/medium)`
- `small — fast/light reasoning (medium/low)`

**(b) Map each role along detected levels.** Step down along each model family's real detected ladder (`xhigh` > `high` > `medium` > `low`), clamping to the highest detected level at or below target:
- `large` keeps each role's default level (e.g., `claude-opus-5-5-high`, `claude-sonnet-5-5-high`, `gemini-4-neon-xhigh`).
- `medium` lowers one step (`claude-opus-5-5-medium`, `claude-sonnet-5-5-medium`, `gemini-4-neon-high`).
- `small` lowers two steps (`claude-opus-5-5-low`, `claude-sonnet-5-5-low`, `gemini-4-neon-medium`).
- `inherit-parent` and `auto` never change.

**(c) Show the working table and confirm** via `ask_question` whether to accept as-is or adjust specific roles. Explain clearly:
- **Concrete slugs** apply inside native `swarm` workers (`swarm(action="add", model=...)`) and nested headless `agy -p --model <slug>` panels (`arena`, `interrogate`, `show-me-your-work`). Optional `codex:<model>[:<effort>]` seats run via `codex exec` (directly or through a lightweight `swarm` bridge worker) as a 3rd distinct vendor (OpenAI/Codex alongside Anthropic/Claude and Google/Gemini).
- **Single-delegate `invoke_subagent` calls outside a swarm** only accept Antigravity tiers (`inherit`, `pro`, `flash`, `flash_lite`): Opus / Neon / Codex map to `pro`, lighter Sonnet / Hydrogen roles map to `flash` (or `flash_lite`), and `inherit-parent`/`auto` map to `inherit`.
- For `arena cross-judge pool`, list preferred models in priority order; Arena picks the first entry from a vendor different from the parent session (Claude vs Gemini vs Codex).

### 4. Validate

Every concrete slug written must appear verbatim in Step 1's detected model list (`inherit-parent` and `auto` always pass). If any chosen slug is unavailable, stop and ask again.

### 5. Write `~/.gemini/config/rules/pstack-models.md`

Overwrite the full file so re-runs stay idempotent, with `trigger: always_on` YAML frontmatter:

```markdown
---
trigger: always_on
description: pstack per-role model choices for Antigravity (overrides skill defaults)
---
# pstack model configuration for Antigravity. One line per role.
# Concrete slugs run directly on `swarm` workers and headless `agy -p` panels.
# Single-delegate `invoke_subagent` calls outside swarms map roles to tiers (`inherit`, `pro`, `flash`, `flash_lite`).
# `inherit-parent` or `auto` runs on the parent session model.
# defaults: agy-1
# budget: large
feature, refactoring: claude-opus-5-5-high
bug-fix: claude-opus-5-5-high
perf-issue: claude-opus-5-5-high
hillclimb: claude-opus-5-5-high
judgment and prose: claude-opus-5-5-high
swarm workers: claude-sonnet-5-5-high
arena runners: claude-opus-5-5-high, gemini-4-neon-xhigh
arena cross-judge pool: claude-opus-5-5-high, gemini-4-neon-xhigh
interrogate reviewers: claude-opus-5-5-high, gemini-4-neon-xhigh
```

*(Substitute any unentitled defaults with the user's confirmed Step 3 slugs.)*

### 6. Confirm

Tell the user `~/.gemini/config/rules/pstack-models.md` was written and takes effect in new sessions; re-running `/setup-pstack` updates it.

### 7. Offer a verification skill (optional)

Check whether the active project already has a `verify-*` skill or live test harness. If not, offer once to generate one with `/create-verification-skill`. Move on without pushing if declined.

### 8. Offer a formal verification skill (optional)

Check whether the active project already has a formal verification skill. If not, offer once to generate one with `/create-formal-verification-skill`. Move on without pushing if declined.
