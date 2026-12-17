---
name: show-me-your-work
description: "Keep a reviewable decision trail for long-running or unattended work: a TSV log with one row per decision (what, why, evidence, result). Local by default; commit it when a reviewer needs the trail to trust the result. Use for /show-me-your-work, autonomous or multi-phase runs, or work a human reviews after stepping away."
disable-model-invocation: true
---

# Show me your work (Antigravity)

Keep one canonical append-only decision trail.

## The format

A single TSV file, one row per decision. Cells stay single-line. Evidence is a pointer, not prose.

Copy `references/decision-log-template.tsv` (header row) or let `scripts/log.sh` initialize it. Columns:
- **ts:** ISO8601 UTC timestamp.
- **phase:** phase or workstream.
- **decision:** what was chosen or done, one plain line.
- **why:** plain-language reason (no jargon tags).
- **evidence:** concrete pointer—commit SHA, PR number, `file:line`, artifact/trace/screenshot path.
- **result:** outcome or predicate state (`tests green`, `reverted`, `pixel-diff 0`, `INCONCLUSIVE`, `open`).

## Logging a row

Write rows plainly (apply [`/unslop`](../unslop/SKILL.md)). Use the bundled helper:

```bash
~/.gemini/config/plugins/pstack/skills/show-me-your-work/scripts/log.sh \
  <logfile> <phase> <decision> <why> <evidence> <result>
```

It stamps `ts`, writes the header on first use, strips tabs/newlines, and escapes leading formula characters (`=`, `+`, `-`, `@`) with a leading single quote.

Log decision points and checkpoints (forks, verified units, pivots/reverts, blockers, gate changes—one row per autonomous loop iteration). When a new run appends to an existing log, write a first row with phase `start` naming the prior range it did not write and its own conversation/agent ID as evidence.

## Where it lives & rules

Default path: `decisions.tsv` in the work directory (or `.audit/<task-slug>.tsv` for concurrent efforts), local and untracked unless a reviewer needs it committed.
- **Append-only:** supersede wrong calls with a new row; never edit or delete prior rows.
- **Prefer scripted evidence** (`../poteto-mode/references/principles/principle-encode-lessons-in-structure.md`).

## Audit the log against the Antigravity transcript

Before handing back, verify the log against this conversation's actual transcript at `<appDataDir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl` (reading specific lines of `transcript_full.jsonl` only when `truncated_fields` appears). Never glob across `~/.gemini/antigravity/brain/*/`.

Walk this run's rows against what actually happened:
- Every row maps to a real decision or action.
- Every evidence pointer resolves and proves its claim.
- Missing forks, pivots, or abandoned attempts are appended as new rows.
- Wrong or invented rows are superseded by a new row (never deleted).

## Cross-model review of the trail

Before handing back, run a read-only reviewer on a **different vendor's model** than the one that did the work (Claude vs Gemini, picked from `arena cross-judge pool` in `~/.gemini/config/rules/pstack-models.md`):

- **Inside an active swarm:** add a read-only `trail-reviewer` worker (`workspace: "inherit"`) pinned to that other-vendor model (or a thin bridge worker running `codex exec -s read-only -m <model> -c model_reasoning_effort="<effort>" -o <out>` for a `codex:<model>[:<effort>]` reviewer) and give it the `decisions.tsv` path and transcript path.
- **Outside a swarm:** run a strictly read-only headless audit via `agy -p` (or `codex exec -s read-only -m <model> -c model_reasoning_effort="<effort>" -o <out>` when using a Codex seat):
  ```bash
  agy -p --model <other-vendor-slug> --mode plan \
    --add-dir "<appDataDir>/brain/<conversation-id>/.system_generated/logs" \
    --output-format text \
    "Audit <decisions.tsv> against <transcript.jsonl> for weak evidence, skipped verification, risky choices, or hidden gaps."
  ```
  *(If `--add-dir` cannot access the log path, pipe `decisions.tsv` plus a bounded transcript summary into `agy -p --model <other-vendor-slug> --mode plan --output-format text` on stdin. Keep the review strictly read-only—never bypass permission checks.)*

The reviewer flags:
- Decisions logged with weak or absent evidence.
- Verification steps skipped or claimed without transcript proof.
- Hindsight-risky choices (premature abstractions, scope creep, symptom guards).
- Gaps a human would miss on a skim.

End every reply for a trailed run with an **`Attention`** section: put `reviewed by <model>` on its own first line, then list each flag pointing to specific rows or moments (`No flags` is valid; omitting the model name is not).
