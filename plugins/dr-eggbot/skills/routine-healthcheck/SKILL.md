---
name: routine-healthcheck
description: "Audit scheduled and daemon Antigravity sidecar routines across ~/.gemini/config/sidecars/, installed plugins, runtime sidecar_data logs, and optional Eggbot runs.jsonl telemetry for misconfigurations, overly broad permissions, broken paths, noisy cadences, and failing runs. Use for /routine-healthcheck or periodic automation fleet audits. Don't use for creating a brand-new bot from scratch, auditing conversation transcripts, or general coding tasks."
disable-model-invocation: true
---

# Routine Healthcheck

Inspect every user and plugin sidecar routine, classify defects by severity (`CRITICAL` / `WARNING` / `INFO`), and propose concrete fixes without ever mutating `~/.gemini/config/config.json`.

## Guardrails

1. **Strictly read-only audit first:** The bundled script never writes to `sidecar.json` or `~/.gemini/config/config.json`, enforces open-time symlink containment, and keys plugin routines strictly by canonical `<plugin>/<sidecar>` IDs.
2. **Structured metadata only (no secret leaks):** The auditor emits only finding codes, aggregate counts, and `file:line` references — never raw log lines, raw event error strings, raw prompt arguments, or raw `runs.jsonl` notes. When inspecting referenced log lines locally, never paste credentials or tokens into your summary.
3. **NEVER hand-edit `~/.gemini/config/config.json`** and never call restricted state-mutation RPCs to enable or disable automations. Always link **[Open Automations Dashboard](sidecar://dashboard)** for any enable, disable, or permission-approval change.
4. **Never silently modify plugin-owned sidecars** under `~/.gemini/config/plugins/*/sidecars/*/`; report fixes against their source repository instead.

## Step 1: Run the Routine Auditor

Run the bundled zero-dependency Python 3 auditor (`./scripts/audit-routines.py` relative to this skill, or `~/.gemini/config/plugins/dr-eggbot/skills/routine-healthcheck/scripts/audit-routines.py` when installed):

```bash
~/.gemini/config/plugins/dr-eggbot/skills/routine-healthcheck/scripts/audit-routines.py \
  --format markdown
```

Useful options:
- `--format json` — structured metadata output for automated grouping or programmatic checks.
- `--sidecars-dir <path>` — override `~/.gemini/config/sidecars`.
- `--plugins-dir <path>` — override `~/.gemini/config/plugins`.
- `--sidecar-data-dir <path>` — override `~/.gemini/antigravity/sidecar_data`.
- `--state-dir <path>` — override `${XDG_STATE_HOME:-~/.local/state}/eggbots` for optional per-bot `runs.jsonl` aggregate telemetry (missing `runs.jsonl` is normal and produces 0 warnings).
- `--config-json <path>` — read-only lookup path for `~/.gemini/config/config.json`.

## Step 2: Classify Findings by Severity

Review every finding returned by the auditor:

- **`CRITICAL`** (fix immediately before keeping enabled):
  - Invalid JSON/UTF-8, symlink escape (`symlink_blocked`), or missing/conflicting `builtin` vs `command` entrypoint.
  - Invalid cron fields, unrecognized IANA timezone in `CRON_TZ=` / `TZ=`, or missing command after cron expression.
  - Overly broad or invalid `agent_permissions` (`file:///` root URI, undeclared `${arg}`, or wildcard/root `access_grants` such as `command(*)`, `read_file(*)`, `read_file(/)`, `write_file(*)`, `mcp(*)`, `read_url(*)`, `allow(*)`).
  - Ephemeral paths (`/tmp/...`, `/var/tmp/...`) or missing local script/workspace paths in `args` or `workspace_uris`.
  - Failing runtime logs (`Traceback`, permission denials, or repeated errors under `~/.gemini/antigravity/sidecar_data/<sidecarId>/logs/` and `events/`) or repeated `runs.jsonl` failure counts.
- **`WARNING`** (harden to prevent drift, silent breaks, or wasted tokens):
  - Scheduled sidecar (`"builtin": "schedule"`) missing `CRON_TZ=<IANA>` / `TZ=` prefix in `args[0]`.
  - Missing `--` separator before the `agentapi new-conversation` prompt string.
  - Explicit incompatible `restart_policy` (`"never"` or `"on-failure"`) on `"builtin": "schedule"` (omitting `restart_policy` defaults to `"always"`).
  - Overly frequent schedules (such as `* * * * *` every-minute or sub-5-minute cadences) that burn tokens unnecessarily.
  - Enabled routines that are silent (zero valid logs/events), stale (no recent activity), have corrupt/unreadable event files, or show low-volume runtime / `runs.jsonl` telemetry errors or escalations.
- **`INFO`** (no immediate action required):
  - Healthy routines with 0 findings and disabled/unactivated routines awaiting user toggle.

## Step 3: Propose Concrete Fixes

For each non-healthy routine, propose exact, minimal changes:

1. **Timezone & schedule validity:** Prefix `args[0]` with a real IANA `CRON_TZ=<IANA-zone>` (e.g., `CRON_TZ=America/Los_Angeles 0 9 * * 1-5`), verify all 5 cron fields, and include a non-empty command after the cron expression.
2. **Prompt separation & restart policy:** Insert `"--"` right before the `agentapi new-conversation` prompt and set `"restart_policy": "always"` (or omit to use the `"always"` default) on scheduled sidecars.
3. **Least-privilege permissions:** Replace `file:///` or wildcard `access_grants` with concrete workspace URIs (or declared `${workspace_arg}` entries), commands, paths, or domains (`command(gh pr list)`, `read_file(/abs/path)`, `read_url(github.com)`).
4. **Durable paths:** Move scripts out of `/tmp/...` into durable absolute paths and fix any broken `workspace_uris`.
5. **Cadence tuning:** Relax overly aggressive cron schedules to match how often a human actually consumes the output.
6. **Runtime & telemetry errors:** Inspect only the specific `file:line` references under `~/.gemini/antigravity/sidecar_data/<sidecarId>/logs/` (or aggregate `runs.jsonl` failures) to identify whether a missing grant or broken command caused the failure, without pasting secret values into your report.

## Step 4: Hand Back with Dashboard Link

Present the severity-ordered findings and proposed `sidecar.json` diffs, wait for confirmation before editing any user-owned `sidecar.json`, and always end with:

- Enable, disable, or review automations in **[Open Automations Dashboard](sidecar://dashboard)** (never hand-edit `~/.gemini/config/config.json`).
