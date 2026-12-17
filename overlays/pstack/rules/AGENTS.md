# pstack Antigravity Harness

Applies to `pstack` skills (`~/.gemini/config/plugins/pstack/`). Map Cursor names to Antigravity primitives; never pass rejected Cursor slugs or flags.

## Tool & Primitive Mapping

| Cursor / Upstream | Antigravity Equivalent |
| --- | --- |
| `Task` (single delegate) | `invoke_subagent` (`poteto-agent`, `comment-sicko`, `self`, `research`, `browser`; `Model`: `inherit`, `pro`, `flash`, `flash_lite`). Never start a swarm for one delegate. |
| `Task` (fan-out, owners/verifiers, panels) | Native `swarm` (`action: "add"`, concrete `model` from `~/.gemini/config/rules/pstack-models.md` validated via `swarm(action="models", all=true)`, `workspace: "share"`/`"branch"` for writers, `"inherit"` for readers; hot-swap paused workers with `swarm(action="model")`). |
| `AskQuestion` / Todolist | `ask_question` (plain text in `-p` mode) / `update_steps` (+ `update_focus`). |
| `/loop <interval>` | `schedule` (`CronExpression` / `DurationSeconds`); pair with `/goal` for hard continuation. |
| `environment: "cloud"` | `workspace: "share"` (shared repo objects, isolated copy) or `"branch"` (isolated clone). |
| `readonly: true` / `resume` | `research` (or read-only `swarm` worker + `git status`) / `send_message` to idle `conversationId` (prefer fresh delegates). |
| `Grep`, `Glob` | `run_command` with `rg` / `fd`. |

## Model Routing

- Read `~/.gemini/config/rules/pstack-models.md` (created by `/setup-pstack`).
- **In `swarm` or headless `agy -p`:** pass validated concrete slugs (`claude-opus-5-5-high`, `gemini-4-neon-xhigh`, etc.). Never bypass permission or sandbox safety gates.
- **3rd-vendor Codex (`codex:<model>[:<effort>]`):** when `codex` CLI is installed, run via a thin `swarm` bridge worker (`gemini-4-hydrogen-medium`) calling `codex exec -C <worktree> -m <model> -c model_reasoning_effort="<effort>" -s workspace-write --approve-for-me -o <out>` (writes) or `codex exec -s read-only` / `codex exec review --base <branch>` (reviews), posting results to the board.
- **Single-delegate `invoke_subagent`:** map roles to tiers (`pro` for Opus/Neon/Codex, `flash` for Sonnet/Hydrogen, `inherit` for `auto`/`inherit-parent`).

## Paths, Renames & Transcripts

- Root: `~/.gemini/config/plugins/pstack/`; models: `~/.gemini/config/rules/pstack-models.md`; principles: `skills/poteto-mode/references/principles/principle-<slug>.md`.
- Renames: `/swarm` -> `/poteto-swarm`, `/tdd` -> `/pstack-tdd`, `/teach` -> `/pstack-teach`.
- Current transcript: `<appDataDir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl` (`transcript_full.jsonl` for truncated lines).
- Workspace-scoped prior sessions (`session-pickup`, `recall`, `automate-me`, `eval`): query `ConversationService/ListConversations` scoped to `$ANTIGRAVITY_PROJECT_ID` (never glob `~/.gemini/antigravity/brain/*/`):
  ```bash
  curl -sS -X POST "http://$ANTIGRAVITY_LS_ADDRESS/product.v1.ConversationService/ListConversations" \
    -H "Content-Type: application/json" -H "Connect-Protocol-Version: 1" \
    -H "x-antigravity-csrf-token: $ANTIGRAVITY_CSRF_TOKEN" \
    -d '{"projectId":"'"$ANTIGRAVITY_PROJECT_ID"'","pageSize":50}'
  ```

## Substitutions & Skips

- `cursor-team-kit`: use `browser` subagent (`control-ui`), `run_command` scripts (`control-cli`), and `/unslop` + `/no-comments` (`/deslop`).
- `watch-pr`: try `~/.bun/bin/bun` if `bun` is off `PATH`, else use `gh pr view` / `gh pr checks`.
- Cursor Automations / Bugbot triggers: skip with one line (`Skipped in Antigravity: <step>.`); triage existing GitHub Bugbot comments via `gh`.
