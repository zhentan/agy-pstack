---
name: arena
description: "Spawn N parallel candidates at the same task, pick a base, graft the strongest parts of the losers into it. Use for /arena, 'arena this', 'throw it in the arena', or when one attempt at a non-trivial artifact would lock in the wrong shape."
disable-model-invocation: true
---

# Arena (Antigravity)

Open `update_steps` with one entry per phase (Frame, Fan out, Cross-judge, Pick, Graft, Verify) before launching anything.

## Execution Backend (Split Mode)

Choose the runner backend based on whether this conversation already has an active swarm:

- **Standalone (no active swarm in this conversation):** Use Antigravity's native **`swarm`** tool (`workspace: "branch"` for each candidate). Reading this skill explicitly authorizes calling `swarm` for standalone Arena runs. Instruct each candidate strictly not to read or reference peer candidates' posts on the board so attempts stay independent. For any `codex:<model>[:<effort>]` seat, spawn a thin bridge worker (`model: "gemini-4-hydrogen-medium"`) that runs `codex exec -C <worktree> -m <model> -c model_reasoning_effort="<effort>" -s workspace-write --approve-for-me -o <out>` (or `-s read-only` for design bakeoffs) and posts Codex's artifact pointer and rationale to the board.
- **Nested (already inside an active `/poteto-swarm` or `/swarm`):** Do **not** add Arena candidates to the active project swarm's shared board. Instead, create isolated git worktrees (`/tmp/arena-<slug>/candidate-<n>/`) and run candidates in parallel via headless `agy -p --model <slug> --output-format text` (for Antigravity models) and `codex exec -C <worktree> -m <model> -c model_reasoning_effort="<effort>" -o <out>` (for `codex:<model>[:<effort>]` seats):
  - Read-only design/plan bakeoffs: pass `--mode plan` (`agy -p`) or `-s read-only` (`codex exec`).
  - Code/prototype bakeoffs needing file edits or test runs inside their isolated worktree: run with `cwd` set to the candidate worktree and pass `--mode auto` (`agy -p`) or `-s workspace-write --approve-for-me` (`codex exec`), never bypassing safety gates. If `--mode auto` is unavailable on the account, report it clearly and fall back to `--mode plan` or `invoke_subagent` with `Workspace: "branch"`.
  - Clean up temporary `/tmp/arena-<slug>/` worktrees after Phase F finishes.

## Phase A: Frame

Every candidate receives the exact same task prompt.

1. State the artifact each candidate must produce.
2. Derive the rubric: 3–6 concrete, gradeable criteria for success on *this* task. Candidates never see the rubric; only Phase C and Phase D use it.
3. Read `arena runners` from `~/.gemini/config/rules/pstack-models.md` (default: `claude-opus-5-5-high, gemini-4-neon-xhigh`). Keep at least two runners from distinct vendors when available. Validate slugs against `swarm(action="models", all=true)` or `agy models`; drop or replace any unentitled slug and say so.
4. Assign every candidate an isolated output path (`workspace: "branch"` in standalone `swarm`, or its own `/tmp/arena-<slug>/candidate-<n>/` worktree in nested mode), per `../poteto-mode/references/principles/principle-separate-before-serializing-shared-state.md`.

## Phase B: Fan out

Launch all N candidates in parallel in a single turn. Give each candidate the identical task prompt, paths to shared grounding files, its isolated workspace/output path, and instructions to deliver the artifact plus a short rationale naming considered alternatives and rejections. If a candidate drops out or emits no output, continue with N-1 and note the dropout.

## Phase C: Cross-judge

After Phase B completes, run one read-only judge from `arena cross-judge pool` in `~/.gemini/config/rules/pstack-models.md` (default: `claude-opus-5-5-high, gemini-4-neon-xhigh`), choosing the **first entry from a vendor different from the parent session** (Claude vs Gemini vs Codex).
- In standalone mode, add a read-only `judge` worker (`workspace: "inherit"`) to the swarm pinned to that model (or a thin bridge worker running `codex exec -s read-only` for a `codex:<model>[:<effort>]` judge).
- In nested mode, run `agy -p --model <judge-slug> --mode plan --output-format text` (or `codex exec -s read-only -m <model> -c model_reasoning_effort="<effort>" -o <out>` for a Codex judge) passing the rubric and candidate output paths/diffs.
The judge scores each candidate by neutral label (`candidate-1`, `candidate-2`, ...) on every rubric criterion and recommends a base.

## Phase D: Pick a base

Read every candidate end to end before picking. Score each against the rubric criterion by criterion and compare with the cross-judge's verdict. Agreement confirms the pick; disagreement signals bias or an ambiguous rubric—read both rationales before deciding. Prefer the base a future maintainer can extend most cleanly without breaking invariants (or the smaller API on a tie, per `../poteto-mode/references/principles/principle-laziness-protocol.md`).

## Phase E: Graft

Scan each losing candidate once more for 1–2 ideas worth porting into the base. Fold grafts in by hand under one coherent mental model (`../poteto-mode/references/principles/principle-redesign-from-first-principles.md`). If candidates converged on one shape, ship the consensus without grafting; if they wildly diverged, reframe Phase A and re-run rather than averaging.

## Phase F: Verify

Verify the synthesized artifact on the real artifact (`../poteto-mode/references/principles/principle-prove-it-works.md`). Clean up temporary nested worktrees or retire completed standalone swarm workers only after integrating the winning changes.

## Outputs

One synthesized artifact, plus a short synthesis note naming the chosen base and why, the cross-judge's verdict (and model), each graft with its source candidate, rejections, any dropouts or convergence, and the verification result.
