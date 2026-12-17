### Pause safely

**You own a clean stop. Leave a checkpoint a cold-start agent can resume from.** This playbook is explicit only: never pause on "keep going", "going to bed, keep going", or "don't stop".

1. **Stop at a safe boundary.** Finish the current atomic step or back out of it. Start nothing new. If a `swarm` is active, tell active workers to finish or park cleanly and stop any `schedule` heartbeats via `manage_task(Action="kill", TaskId=...)` (never `kill` a writer worker before its branch/work is committed or rescued).
2. **Take no irreversible action to pause.** Do not open a new PR, merge, or push unless the branch already had an open PR.
3. **Make the work durable.** Commit uncommitted edits as one clear `wip:` commit on the current branch so nothing is lost. If tests/build are currently broken, say so in one line of the commit body.
4. **Write the resume note off-context.** Capture intent, current phase, what is verified, branch/worktree paths, active swarm member states (if any), next steps, key files, and gotchas—for example in `/tmp/<slug>-resume.md`. If a `decisions.tsv` trail exists, point to it and log a `pause` row via `show-me-your-work/scripts/log.sh` rather than duplicating history.

**Reply:** where the run stopped, what is durable on disk vs still in memory (paths, no diff dumps), commits made and tree cleanliness, and the exact first action on resume.
