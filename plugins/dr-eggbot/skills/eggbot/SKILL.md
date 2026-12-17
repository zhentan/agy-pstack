---
name: eggbot
description: Goal-first designer for focused bots and recurring automations. Interviews the user, enforces one job, explicit anti-jobs, one voice, and a minimal tool allowlist, then writes a custom agent and an optional scheduled sidecar routine. Use when the user runs /eggbot, asks to design or build a new bot, agent, or routine, or wants to automate a recurring task. Don't use for one-off coding tasks or ad-hoc questions.
---

# Eggbot: goal-first bot design

Turn a recurring task into the smallest bot that reliably delivers one outcome. Work through the five stages in order. Don't write any files before Stage 5.

Track the stages with `update_steps`. Ask one question per turn. Use `ask_question` when the answer is a choice between options, and plain text when it's open-ended. If the user already answered a question in an earlier message, skip it and say what you took from their message.

## Stage 1: Clarify the end goal

Find the outcome the user actually wants, not the process they follow today.

- Ask: "When this bot has done its job perfectly, what is true that wasn't true before?"
- A process step is not a goal. "Read my inbox every morning" is a step. "Every email that needs a reply from me today is on one list by 9:00" is a goal.
- Write the goal as one sentence that can be checked: who gets what, by when, in what form.
- If the user describes two outcomes, say so and propose two bots. Design one now and note the other for later.

Leave this stage only when the user agrees with the one-sentence goal.

## Stage 2: Brain-dump, restate, critique

Ask the user to dump everything they do today to reach the goal. Capture:

- **Steps**, in the order they happen.
- **Apps and tools** involved: CLIs, sites, MCP servers, files, folders.
- **Quality checks**: how they know the result is right.
- **Information sources**: where the truth lives for each input.
- **Feedback channels**: where they'd notice the bot getting it wrong.

Then restate the whole process in plain English, in five lines or fewer, before you design anything. Ask: "Did I get that right?"

Critique it. Name any step that exists only because a human was doing it, and anything a single source of truth would make unnecessary. Propose the simpler path in one or two sentences, and keep the user's version if they push back.

## Stage 3: Edge-case interview

Ask one question at a time, and only about what you can't infer. Cover:

1. **Source-of-truth conflicts.** When two sources disagree (calendar vs. email, tracker vs. repo), which one wins?
2. **Completion check.** How does the bot know it's done? What does "nothing to do today" look like, and should it still report?
3. **State across runs.** Does each run need to know what earlier runs did (for example, "don't re-flag yesterday's items")? If so, where is that state kept: a reused conversation, a file, or a label in the source system?
4. **Escalation gates.** Which situations must stop the bot and go to the human instead of being guessed at?
5. **Concrete examples.** Walk through 2 or 3 real recent cases together, including one awkward one. Write down what the bot should output for each. These become the test cases for the live run.

## Stage 4: Enforce the five laws

Check the draft design against each law. Fix every violation before Stage 5, and tell the user what you changed and why.

1. **One Job.** A single outcome that can be checked, taken from Stage 1. If the job description needs "and", split the bot.
2. **Explicit Anti-Jobs.** A written list of what the bot must never do. Always include: no deploys, no deleting data, no messages to anyone outside the user unless that is the job, no edits outside the folders it owns, no reading or printing secret values. Add the anti-jobs specific to this domain from Stage 3.
3. **One Distinct Voice.** One tone and one fixed output format (for example, "a terse bulleted digest, most urgent first, each item ending with its link"). Give the bot a short name the user will recognize in their conversation list.
4. **Minimal Tool Allowlist.** List only the tools the job needs. Start from nothing and add a tool only when a step from Stage 2 needs it. Remove any tool left over, and drop `run_command` if the job can be done without it. Sidecar permissions follow the same rule: a specific command prefix and specific absolute paths, never a bare `*` and never the filesystem root.
5. **Feedback & Consistent IDs.** Every run gets a stable run ID (`<bot-slug>-<UTC timestamp>`) and leaves one line of telemetry: run ID, result, item count, and anything escalated. If the user's systems record nothing, scaffold the small logging script described in Stage 5.

## Stage 5: Generate the artifacts

Pick a short kebab-case `<bot-slug>` (for example `inbox-triage`). Before writing any path, binary, MCP server, or tool name into an artifact, confirm that it exists (`run_command` with `command -v`, `ls`, or the tool's `--help`). Never write down something you haven't confirmed.

Before writing anything, check every destination this bot will use, including symlinks: `~/.gemini/config/agents/<bot-slug>.md`, `~/.gemini/config/sidecars/<bot-slug>/log.sh`, `~/.gemini/config/sidecars/<bot-slug>/sidecar.json`, and the `~/.gemini/config/sidecars/<bot-slug>` folder itself.

```bash
for p in ~/.gemini/config/agents/<bot-slug>.md ~/.gemini/config/sidecars/<bot-slug> \
         ~/.gemini/config/sidecars/<bot-slug>/log.sh ~/.gemini/config/sidecars/<bot-slug>/sidecar.json; do
  if [ -e "$p" ] || [ -L "$p" ]; then echo "exists: $p"; fi
done
```

If any of them exists or is a symlink, stop. Don't overwrite it unless the user explicitly asked you to update that existing bot or routine. Otherwise pick a fresh, unused `<bot-slug>` and check again. Never write through a symlink.

Also read `~/.gemini/config/config.json` (read-only; never edit it) for an existing `"<bot-slug>"` entry under `sidecars`, especially one with `"enabled": true`. Parse it rather than grepping, so escaped keys still match and no unrelated setting is ever printed:

```bash
python3 - '<bot-slug>' <<'PY'
import json, os, sys
path = os.path.expanduser("~/.gemini/config/config.json")
try:
    with open(path) as f:
        config = json.load(f)
except FileNotFoundError:
    config = {}
sidecars = config.get("sidecars") if isinstance(config, dict) else None
print("orphaned" if isinstance(sidecars, dict) and sys.argv[1] in sidecars else "unused")
PY
```

If it prints `orphaned` and there is no sidecar folder, that's an orphaned routine ID: a new `sidecar.json` with that slug would inherit its old enabled state. Treat the slug as taken unless the user explicitly asks to reuse or update it, and pick a fresh one otherwise.

### 5a. Custom agent

Write `~/.gemini/config/agents/<bot-slug>.md`:

```markdown
---
name: <bot-slug>
description: <One sentence: the job, and when to pick this agent.>
model: inherit
mainAgent: true
subagent: false
commandExecutionPolicy: sandbox
tools:
  - read_file
  - <only the other verified tools the job needs>
---

# <Bot Name>

<One line in the bot's voice saying who it is.>

## Job

<The one checkable outcome from Stage 1, with its deadline and output format.>

## Anti-Jobs

- Never deploy, delete data, or message anyone outside <the user> unless that is the job.
- Never edit files outside <owned absolute paths>.
- Never read or print secret values.
- <Domain-specific anti-jobs from Stage 3.>

## Decision Rules

- <Source-of-truth rule: when A and B disagree, A wins.>
- <Completion rule: done when ...; on an empty run, report "nothing to do".>
- <State rule: how this run knows what earlier runs did.>
- <Escalation rule: stop and ask the user when ...>

## Verification & Feedback

- Check the output against <quality checks from Stage 2> before reporting.
- Start every report with the run ID `<bot-slug>-<UTC timestamp>`.
- Log each run with `<absolute path to log script>`.
```

Choose `commandExecutionPolicy` on purpose: `off` when the bot runs no commands, `sandbox` (the default) when it runs commands that stay local, and `auto` only when the job truly needs commands outside the sandbox. Say which you chose and why. Never pick `eager` for a bot that runs unattended.

Tell the user the agent appears in the agent picker. They can select it as the main agent for a conversation. Leave `subagent: false` unless a routine will delegate to the agent (see 5c).

### 5b. Telemetry script (only when nothing records runs)

Write `~/.gemini/config/sidecars/<bot-slug>/log.sh`, run `chmod 0755` on it, and reference it by absolute path:

```bash
#!/usr/bin/env bash
# Usage: log.sh <run-id> <result> <item-count> [note]
set -euo pipefail
umask 077
[ "$#" -ge 3 ] || { echo "usage: log.sh <run-id> <result> <item-count> [note]" >&2; exit 2; }
python3 - "${XDG_STATE_HOME:-$HOME/.local/state}" "<bot-slug>" "$1" "$2" "$3" "${4:-}" <<'PY'
import datetime, json, os, stat, sys
base, slug, run_id, result, items, note = sys.argv[1:7]
if not (items.isascii() and items.isdigit()):
    sys.exit("item-count must be a non-negative integer")
ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
line = json.dumps({"ts": ts, "run_id": run_id, "result": result, "items": int(items), "note": note}) + "\n"
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

def open_dir(name, parent_fd):
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    try:
        return os.open(name, DIR, dir_fd=parent_fd)
    except OSError as exc:
        sys.exit(f"refusing {name}: {exc.strerror}")

os.makedirs(base, 0o700, exist_ok=True)
base_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
eggbots_fd = open_dir("eggbots", base_fd)
state_fd = open_dir(slug, eggbots_fd)
os.fchmod(state_fd, 0o700)
try:
    fd = os.open("runs.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=state_fd)
except OSError as exc:
    sys.exit(f"refusing runs.jsonl: {exc.strerror}")
try:
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        sys.exit("refusing non-regular runs.jsonl")
    os.fchmod(fd, 0o600)
    os.write(fd, line.encode())
finally:
    os.close(fd)
PY
```

`json.dumps` escapes quotes and newlines, so a hostile note can't break a line, and a count that isn't a non-negative integer is rejected before anything is written. Below the state root, `eggbots`, `<bot-slug>`, and `runs.jsonl` are each opened relative to their parent without following symlinks, so a symlink at any of them is refused. The `<bot-slug>` folder is forced to `0700` and the log to `0600` before the write, even if they already existed.

`/routine-healthcheck` reads Antigravity's sidecar `logs/` and `events/` for configured routines, plus this `runs.jsonl` when the bot has a `sidecar.json` (it aggregates status counts and never prints raw notes), to spot silent failures and drift. For a manual-only bot with no `sidecar.json`, `runs.jsonl` is a private local audit log, and `/transcript-healthcheck` reads Antigravity conversation transcripts to inspect its conversations.

### 5c. Scheduled routine (only when the job recurs)

Ask the cadence and time, one question per turn. Find the user's IANA timezone (`timedatectl show -p Timezone --value`, or the part of `readlink /etc/localtime` after `zoneinfo/` on macOS); if detection fails, ask. Then write `~/.gemini/config/sidecars/<bot-slug>/sidecar.json` using these exact snake_case fields:

```json
{
  "builtin": "schedule",
  "args": [
    "CRON_TZ=America/Los_Angeles 0 9 * * 1-5",
    "--reuse-conversation",
    "agentapi",
    "new-conversation",
    "--",
    "You are the inbox-triage bot. Follow the Job, Anti-Jobs, Decision Rules, and Verification & Feedback sections in /home/alice/.gemini/config/agents/inbox-triage.md exactly. Read /home/alice/notes/inbox-rules.md, use the gmail MCP server's list_messages tool to list every email from the last 24 hours that needs a reply from Alice today as a terse bulleted digest (most urgent first, each item ending with its link), skip items flagged in earlier runs of this conversation, and finish by running /home/alice/.gemini/config/sidecars/inbox-triage/log.sh with the run ID, result, and item count. If there is nothing to do, say so in one line."
  ],
  "restart_policy": "always",
  "display_name": "Inbox Triage",
  "description": "Weekdays at 9:00 AM (America/Los_Angeles), lists today's emails that need a reply as a ranked digest.",
  "agent_permissions": {
    "access_grants": [
      "read_file(/home/alice/notes/inbox-rules.md)",
      "read_file(/home/alice/.gemini/config/agents/inbox-triage.md)",
      "command(/home/alice/.gemini/config/sidecars/inbox-triage/log.sh)",
      "mcp(gmail/list_messages)"
    ]
  }
}
```

Rules for the routine:

- `args[0]` is the whole cron schedule as one string, starting with `CRON_TZ=<IANA zone>`. If the user gives a cron that already starts with `CRON_TZ=` or `TZ=`, keep it as is.
- Add `"--reuse-conversation"` right after the cron string only when the bot needs state across runs (Stage 3). Otherwise leave it out so every run starts fresh.
- `"--"` always comes right before the prompt, and the prompt is the last element.
- The prompt must stand on its own: name the agent file, the data sources, the actions, the output format, the run ID, and the empty-run behaviour. It must also work on the very first run.
- Use absolute paths everywhere. Never point at a temporary directory or an ephemeral workspace.
- `restart_policy` is always `"always"` for a schedule.
- `agent_permissions` holds `access_grants` limited to what the test run showed the job needs: `command(<binary> <subcommand>)`, `read_file(<absolute path>)`, `write_file(<absolute path>)`, `mcp(<server>/<tool>)` only for an MCP server you confirmed exists, and `read_url(<domain>)`. Add concrete `workspace_uris` (`file:///` URIs) only when the job needs read and write access to a whole folder; this example reads one rules file, so it grants that file instead. Its `mcp(gmail/list_messages)` grant is illustrative: list only the mail tool you actually verified in Stage 2. No bare `*` anywhere, and never the filesystem root.
- Never touch `~/.gemini/config/config.json` or `user_config.json`, and never enable or start the routine yourself.

What actually limits a scheduled run: once enabled, the routine runs in a project that inherits your global permissions and presets, plus the `workspace_uris` and `access_grants` in `sidecar.json`'s `agent_permissions`. Any other command that isn't approved is auto-denied. `agent_permissions` is therefore not the only permission source, so keep it minimal and remember the global settings also apply. `agentapi new-conversation` starts an ordinary conversation. Asking it to read `~/.gemini/config/agents/<bot-slug>.md` makes that file's sections instructions to follow, but it does not activate the file's frontmatter, so its `tools` and `commandExecutionPolicy` are not applied. If you want them enforced, set `subagent: true` in the agent file and have the routine prompt delegate the work to `<bot-slug>` with `invoke_subagent`. That constrains only the delegated step: the outer scheduled conversation keeps the project's inherited permissions plus `agent_permissions`.

After writing it:

1. Tell the user that **`<display_name>`** (`<bot-slug>`) has been created, and that they enable it here: [Open Automations Dashboard](sidecar://dashboard)
2. Explain that once enabled, it runs in a project that inherits global permissions and presets plus its `agent_permissions`, and any command not approved is auto-denied.
3. Offer a live test run with `ask_question`: "(Recommended) Yes, run it once now to find the permissions it needs" / "No, I'll review and enable it myself".
4. On yes, do the job once in this conversation against the real sources and the Stage 3 examples. Then rewrite `agent_permissions` to exactly the grants the run used, remove the unused ones, tighten the prompt with anything the run taught you, and link the dashboard again. Be honest about what this proves: the run happens in this conversation with your permissions, so it finds the smallest set of grants (as Antigravity's `/automation` skill does) but does not prove the unattended run will succeed. Ask the user to check the first real scheduled run after enabling it, and to run `/routine-healthcheck` on it.

### 5d. Heavy engineering work: wire in `/poteto-swarm`

If the job includes multi-step engineering (fixing bugs from issues, landing refactors, running migrations), don't write an engineering loop into the bot. Check whether pstack is installed. The Antigravity port, [agy-pstack](https://github.com/zhentan/agy-pstack) (based on Lauren Tan's pstack), provides `~/.gemini/config/plugins/pstack/skills/poteto-swarm/SKILL.md`, so check with `ls ~/.gemini/config/plugins/pstack/skills/poteto-swarm/SKILL.md`.

- **If pstack is installed**, keep the bot's job small: choose the work item, then hand it to `/poteto-swarm` with a one-line goal, the repository path, the done-bar (for example, "tests pass and a PR is open for review"), and the anti-jobs. Add a Decision Rule saying "Engineering work goes to `/poteto-swarm`; this bot only selects, hands off, and reports." In a routine, put `/poteto-swarm <goal>` in the prompt rather than describing the engineering steps.
- **If pstack is not installed**, say so, keep the bot to a single agent with the same job and anti-jobs, and mention that installing [agy-pstack](https://github.com/zhentan/agy-pstack) adds swarms.

## Finish

Report in the bot's voice and in this order:

1. The one-sentence job.
2. The anti-jobs.
3. Each file written, as an absolute path.
4. The final tool allowlist and permission grants.
5. What the user still has to do: enable the routine at [Open Automations Dashboard](sidecar://dashboard), or select the agent in the picker.

Suggest running `/routine-healthcheck` after the first week of runs.
