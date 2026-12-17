---
name: interrogate
description: "Use for \"interrogate\", \"adversarial review\", \"multi-model review\", \"challenge this\", \"stress test this code\", \"find blind spots\", or \"tear this apart\". Adversaries try to break a change or design, and only findings proven by a run survive."
disable-model-invocation: true
---

# Interrogate (Antigravity)

Adversaries try to break a change or a design. A finding survives **only when a run proves it**. Report verified findings; do not apply fixes.

## Frame

Scope is what the user names; otherwise use the branch diff from merge base with the base branch through the current working tree. Restate the intent via [`/in-your-own-words`](../in-your-own-words/SKILL.md) from the user's message, commits, and PR description. Ask via `ask_question` if intent is unclear.

## Fan out (Option 3 Split Backend)

Read `interrogate reviewers` from `~/.gemini/config/rules/pstack-models.md` (default: `claude-opus-5-5-high, gemini-4-neon-xhigh`). Choose the execution backend using the same split rule as [`/arena`](../arena/SKILL.md):

- **Standalone (no active swarm in this conversation):** Use Antigravity's native **`swarm`** tool (`workspace: "branch"` for each adversary, concrete cross-vendor models). Reading this skill explicitly authorizes calling `swarm` for standalone Interrogate runs. Tell adversaries not to read peer adversary posts before reporting. For any `codex:<model>[:<effort>]` seat, add a thin bridge worker (`model: "gemini-4-hydrogen-medium"`) that runs `codex exec -C <worktree> -m <model> -c model_reasoning_effort="<effort>" -s workspace-write --approve-for-me -o <out>` (or `codex exec review --base <branch>` / `-s read-only`) and posts Codex's repro commands and outputs to the board.
- **Nested (already inside an active `/poteto-swarm` or `/swarm`):** Create isolated temporary git worktrees (`/tmp/interrogate-<slug>/adv-<n>/`) containing the scope's committed and uncommitted changes, and run adversaries in parallel via headless `agy -p --model <slug> --output-format text` (Antigravity models) and `codex exec -C <worktree> -m <model> -c model_reasoning_effort="<effort>" -o <out>` (`codex:<model>[:<effort>]` seats):
  - Design/plan audits that need no edits: `--mode plan` (`agy -p`) or `-s read-only` (`codex exec`).
  - Code repro runs that need scratch scripts or test execution inside the isolated worktree: run with `cwd` set to the adversary worktree using `--mode auto` (`agy -p`) or `-s workspace-write --approve-for-me` (`codex exec`), never bypassing safety gates. If `--mode auto` is unavailable on the account, report it clearly and fall back to `--mode plan` or `invoke_subagent` with `Workspace: "branch"`.
  - Remove `/tmp/interrogate-<slug>/` worktrees after Verify finishes.

Give every adversary the scope, the restated intent, and this exact brief:

> Break this change. Prove each finding with a run against the real code, such as a failing test, a repro script, or command output that shows the wrong behavior. For a design or plan, run a prototype or probe the current tree. Keep repros in your own worktree. Report each finding with a title, the exact command, the output it printed, and the output the intent requires. Leave out anything you did not run. That covers style, naming, structure, and risks that need a future change to matter. No findings is a valid result.

## Verify

Re-run every reported finding's command yourself against the real tree. Keep a finding only when the output reproduces the failure and the failure breaks the stated intent. Drop everything else and merge findings sharing one root cause. Keep every verified finding across all adversaries (do not pick only one adversary's list).

## Output

- **Intent:** the restatement.
- **Findings:** for each verified finding, the command, its observed output, how it breaks the intent, and which adversary models found it. Write `"no verified findings"` when none survive.
- **Dropped:** for each adversary, the count of dropped findings and why.
