# Private Memory Repository Schema

Default location: `~/Projects/.pstack-evolve/memory/` (override via `--dir` or `PSTACK_MEMORY_DIR`).

## Layout

```text
<memory-dir>/
  .git/                 # Private local git repo (never push to a public remote)
  .gitignore            # Ignores .DS_Store, *.tmp, eval-runs/
  README.md             # Ground rules for agents reading/proposing edits
  me.md                 # Role, priorities, decision style (<= 1 page)
  voice.md              # Writing/communication tone + love/hate quotes (<= 1 page)
  facts.md              # Append-only YYYY-MM-DD ground-truth facts
  decisions.md          # Append-only YYYY-MM-DD decisions + rationale
  taste.md              # Quality bar: work I love/hate, always/never, rejection log
  inbox.md              # Quick daytime notes triaged by nightly /dream
  people/               # One <= 1-page file per collaborator
  projects/             # One <= 1-page file per ~/Projects/<repo>
  handoffs/             # < 1-page session handoffs (YYYY-MM-DD-<repo>-<slug>.md)
  proposed/             # Nightly draft-only proposals (YYYY-MM-DD.md) + archive/
  metrics/              # Aggregate-only daily_telemetry.jsonl & dream_decisions.jsonl
  reports/              # Weekly progress reports (YYYY-Www.md)
  skills/               # Optional private personal skills
  evals/                # Personal skill evals (<skill>/cases/, holdout_cases/, grader.md, eval_log.tsv)
```

## Non-Negotiable Rules

1. **Progressive on-demand reads:** Never bulk-load unrelated `people/` or `projects/` files.
2. **Append-only dated facts:** Add `YYYY-MM-DD` entries; flag contradictions instead of silently erasing history.
3. **One-page budget:** Keep core memory files under ~60-80 lines; split or prune instead of bloating.
4. **Draft-only automation:** Nightly `/dream` writes only to `proposed/YYYY-MM-DD.md` and aggregate `metrics/daily_telemetry.jsonl`. Live memory files change only after explicit approval in `/dream-review` or direct user commands (`/taste`, `/memory-handoff`).
5. **Public/private firewall:** Never copy files from `<memory-dir>` into public code repositories.
