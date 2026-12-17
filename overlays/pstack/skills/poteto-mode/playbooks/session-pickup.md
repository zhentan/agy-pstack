### Session pickup

**You own the resume point. Read the prior trail, don't redo it.**

1. **Locate the prior trail inside the current workspace only.** Never glob across `~/.gemini/antigravity/brain/*/` (that crosses workspace boundaries and reads unrelated private chats). Instead:
   - Query workspace-scoped conversations via `ConversationService/ListConversations` filtered to `$ANTIGRAVITY_PROJECT_ID`:
     ```bash
     curl -sS -X POST "http://$ANTIGRAVITY_LS_ADDRESS/product.v1.ConversationService/ListConversations" \
       -H "Content-Type: application/json" -H "Connect-Protocol-Version: 1" \
       -H "x-antigravity-csrf-token: $ANTIGRAVITY_CSRF_TOKEN" \
       -d '{"projectId":"'"$ANTIGRAVITY_PROJECT_ID"'","pageSize":30}'
     ```
   - Read the target conversation's `<appDataDir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl` (opening `transcript_full.jsonl` only for specific truncated lines), plus any `decisions.tsv`, `/tmp/<slug>-resume.md`, or pushed PR/branch.
   - Delegate parsing a long transcript to a `research` subagent so only a tight timeline enters the main context (per `../references/principles/principle-guard-the-context-window.md`).
2. **Reconstruct operational state.** Inspect the branch, worktree, `git log`, `git diff` against base, open PRs (`gh pr list`), and `decisions.tsv`. Treat the prior trail as authoritative input—resist re-deriving settled facts.
3. **Diff done vs pending.** Compare what already shipped against the goal, name the exact resume point, and do not re-run settled repros or redo completed work.
4. **Route remaining work.** Hand off to the matching playbook (or `/poteto-swarm` for multi-worker/overnight work) and decide the next action: continue execution, ship a verified result, ratify/override a prior finding, or postmortem a failed run.
5. **Verify inherited claims on the real artifact** (`../references/principles/principle-prove-it-works.md`) before calling work done; a prior self-report alone is not proof.

**Reply:** where the prior session stopped, what you inherited vs redid (ideally nothing redone), the resume point, and the outcome.
