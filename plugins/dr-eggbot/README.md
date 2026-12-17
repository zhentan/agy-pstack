# Dr. Eggbot

Dr. Eggbot designs small, focused bots and keeps the fleet healthy. The pattern comes from Lauren Tan's goal-first bot design: start from the outcome you want, not from the steps you happen to do today, then build the smallest bot that reliably delivers it.

## Philosophy

Every bot Dr. Eggbot ships follows four rules.

- **One job.** A bot owns exactly one outcome you can check. If you describe two outcomes, you get two bots.
- **Anti-jobs.** Every bot lists what it must never do: no deploys, no deleted data, no messages to outsiders, no editing files it doesn't own. Anything not on the job list is off limits.
- **One voice.** Each bot has one consistent tone and output format, so you can tell at a glance which bot wrote what.
- **Minimal tools.** The tool allowlist and sidecar permissions cover exactly what a verified test run needed. Unused tools get removed, and no grant uses a wildcard.

On top of those four, every bot records what it did under a consistent run ID. That gives the healthchecks something to measure.

## Commands

| Command | What it does |
| --- | --- |
| `/eggbot` | Runs the five-stage design interview (goal, brain-dump and critique, edge cases, the structural laws, artifacts) and writes a custom agent to `~/.gemini/config/agents/<bot-slug>.md`. If the bot needs a schedule, it also writes a routine to `~/.gemini/config/sidecars/<bot-slug>/sidecar.json`. You can also trigger it in plain English, for example "design a bot that…" or "automate this recurring task". |
| `/transcript-healthcheck` | Reads recent conversation transcripts and reports repeated friction: retries, permission stalls, wasted turns, and drift from the bot's job. |
| `/routine-healthcheck` | Audits scheduled sidecars: cron and timezone, prompts that don't stand on their own, overly broad `agent_permissions`, and routines that fail or produce nothing. |

You can also pick **Dr. Eggbot** as the main agent for a conversation, or another agent can delegate design and audit work to it as a subagent.

## What `/eggbot` produces

1. **A custom agent** with `model: inherit`, the smallest verified `tools` list, an explicit `commandExecutionPolicy`, and `## Job`, `## Anti-Jobs`, `## Decision Rules`, and `## Verification & Feedback` sections.
2. **An optional routine** using the native schedule sidecar format (`"builtin": "schedule"` with a `CRON_TZ=<IANA zone>` cron), scoped `access_grants` (plus `workspace_uris` only when the job needs a whole folder), and a self-contained prompt. Dr. Eggbot never enables the routine and never edits `~/.gemini/config/config.json`. Before reusing a slug, it checks existing files and reads `config.json` to catch orphaned routine IDs. It links you to the [Automations dashboard](sidecar://dashboard) and offers a test run in the current conversation to find the smallest set of permissions the job needs. That run uses Dr. Eggbot's own permissions, so check the first real scheduled run after you enable it (`/routine-healthcheck` helps). A scheduled run gets your global permissions and presets plus the routine's `agent_permissions`. Reading the agent file as instructions does not apply its `tools` list.
3. **Optional telemetry scaffolding.** If nothing records what the bot did, it writes a small logging script so each run leaves one line tagged with its run ID.

## Coding bots and pstack

When a bot's job is heavy, multi-step engineering work (fixing a bug from an issue, landing a refactor, running an overnight migration), Dr. Eggbot doesn't build a new engineering loop. If pstack is installed (the Antigravity port is [agy-pstack](https://github.com/zhentan/agy-pstack), based on Lauren Tan's pstack), the generated agent or routine prompt hands the engineering work to `/poteto-swarm` and keeps the bot's own job small: choose the work item, start the swarm with a clear goal and done-bar, and report the result. Without pstack, the bot stays a single agent with the same job and anti-jobs.

## Install

From the repository root:

```bash
python3 scripts/build-dreggbot.py --install
```

This rebuilds `dist/dr-eggbot/`, runs `agy plugin validate --strict` on a staged copy, and only then swaps it into `~/.gemini/config/plugins/dr-eggbot/`. If validation fails, your existing install stays as it was.
