# OpenRayneo Component 3 Specification: Persistent Agent Session, Voice Remote & 20x5 Hybrid HUD

## 1. Objective & Scope

Extend the Linux headless bridge desktop-glue suite (`linux/contrib/desktop-glue/`), systemd unit (`linux/systemd/openrayneo-voice-agent.service`), runbook (`docs/runbook.md`), and Linux test suites (`linux/contrib/desktop-glue/tests/` and `linux/tests/`) with **Component 3**:

1. A **persistent local CLI agent session manager** (`agy_session.py`) driving a warm `agy --input-format stream-json --output-format stream-json` process with Linux process-group/watchdog cleanup.
2. **Atomic `0600` runtime state and desktop hook persistence** (`remote_state.py` + `rayneo_notify.py` hook recording) protected by `/proc` PID-identity liveness checks and strict single-owner displacement guards.
3. A **hybrid `20x5` coding-agent HUD board** (`hud_board.py` + `rayneo_hud.py --watch-agents`) merging live voice-remote state, desktop agent sessions, and recent desktop hooks side-by-side.
4. **Full voice remote integration** (`rayneo_voice_agent.py` + `voice_remote_helpers.py` + `linux/systemd/openrayneo-voice-agent.service` + `docs/runbook.md`) with `--backend agy-stream` default for `--preset agy`, backwards-compatible `oneshot` mode, append-only `[tool]`/`[subagent]` streaming over `0x0d`, zero-LLM spoken meta-commands, non-destructive live `status` overlay wakes, `0x13` captions takeover detachment, and strict pre-flight CLI flag validation.

Preserve all existing passing v1/v2 Rust bridge endpoints, protocol behavior, and Python CLI contracts.

---

## 2. Target Files & Module Boundaries

Create these new focused stdlib-only Python modules under `linux/contrib/desktop-glue/`:
- `linux/contrib/desktop-glue/agy_session.py`
- `linux/contrib/desktop-glue/remote_state.py`
- `linux/contrib/desktop-glue/hud_board.py`
- `linux/contrib/desktop-glue/voice_remote_helpers.py`

Update these existing files:
- `linux/contrib/desktop-glue/rayneo_voice_agent.py`
- `linux/contrib/desktop-glue/rayneo_hud.py`
- `linux/contrib/desktop-glue/rayneo_notify.py`
- `linux/systemd/openrayneo-voice-agent.service`
- `docs/runbook.md`

Add/update automated tests:
- Python unit and subprocess tests under `linux/contrib/desktop-glue/tests/`
- Rust<->Python loopback E2E tests under `linux/tests/` (and keep existing `linux/tests/integration_v2.rs` isolated from host runtime state env/files)

---

## 3. Contract 1 — Persistent Agent Session (`linux/contrib/desktop-glue/agy_session.py`)

### 3.1 Public Symbols

Export in `__all__`:
- `AGY_MODES: tuple[str, ...] = ("accept-edits", "plan", "auto")`
- `DEFAULT_AGY_MODE: str = "accept-edits"`
- `DEFAULT_AGY_TIMEOUT_S: float = 180.0`
- `ToolActivity` (frozen dataclass):
  - Fields: `step_index: int`, `step_type: str`, `tool_name: str`, `state: str`, `label: str`, `hud_line: str`, `is_subagent: bool = False`, `subagent_name: str = ""`, `subagent_names: tuple[str, ...] = ()`
  - Property `is_active -> bool`: `False` when normalized `state` is terminal (`done`, `completed`, `complete`, `finished`, `succeeded`, `success`, `failed`, `failure`, `error`, `cancelled`, `canceled`, `denied`, `skipped`, `aborted`), otherwise `True`.
- `AgySessionInfo` (frozen dataclass):
  - Fields: `state: str = "idle"`, `conversation_id: str | None = None`, `cwd: str = ""`, `mode: str = DEFAULT_AGY_MODE`, `model: str | None = None`, `project: str | None = None`, `pid: int | None = None`, `alive: bool = False`, `num_turns: int = 0`, `active_tool: str = ""`, `subagents: tuple[str, ...] = ()`, `needs_initial_system_prompt: bool = True`, `last_error: str = ""`
- `parse_stream_event(line: str) -> dict[str, Any] | None`:
  - Parses one NDJSON line emitted by `agy --output-format stream-json`.
  - Returns the decoded `dict` iff valid JSON object with a `str` `"event"` field; otherwise returns `None`.
- `format_tool_status(step_update: dict[str, Any]) -> ToolActivity | None`:
  - Returns `None` for non-tool steps (`step_type` in `{"agent_response", "thinking", "thought", "reasoning", "user", "system", "plan"}` unless it is a subagent step, or when neither tool name nor step type is present).
  - Extracts tool name from `step_update["tool_name"]` or `step_update["tool_info"]["name" | "tool_name"]`, and extracts parameters from `tool_info["parameters" | "arguments" | "args"]` or top-level `tool_args`/`arguments`/`args`/`input` (decoding JSON-string args if needed).
  - Normalizes `status`/`state` (lowercased, stripping optional `step_status_` prefix; mapping `completed`/`complete`/`finished`/`succeeded`/`success` -> `done`, `failed`/`failure` -> `error`, `cancelled` -> `canceled`).
  - Recognizes subagent steps when `subagent_info` is a non-empty `dict`, `tool_name == "invoke_subagent"`, or `step_type == "subagent"`. When `subagent_info.subagents` is a `list`, filters out terminal worker entries, preserves active worker names in `subagent_names`, and marks the step `"done"` when no active workers remain.
  - Formats `hud_line` as `f"[{label}]\n"` (e.g., `"[run_command: pytest]\n"` or `"[subagent: researcher]\n"`).
- `format_handoff_banner(conversation_id: str) -> str`:
  - Returns `f"Resume session in terminal: agy -r {cid}"` for non-empty trimmed `conversation_id`, else `""`.
- `AgySession`:
  - Class attribute `manages_history: bool = True`.

### 3.2 `AgySession` Lifecycle, Wire Protocol & Process Cleanup

Constructor signature:
```python
AgySession(
    *,
    agy_cmd: Sequence[str] | str = ("agy",),
    cwd: str | os.PathLike[str] | None = None,
    mode: str = DEFAULT_AGY_MODE,
    project: str | None = None,
    model: str | None = None,
    resume_id: str | None = None,
    continue_last: bool = False,
    timeout_s: float = DEFAULT_AGY_TIMEOUT_S,
    on_state: Callable[[AgySessionInfo], None] | None = None,
    on_activity: Callable[[ToolActivity], None] | None = None,
    log_fn: Callable[[str], None] | None = None,
    popen=subprocess.Popen,
)
```

Validation (raise `ValueError` immediately):
- `agy_cmd` parses to empty argv (`shlex.split` when `str`).
- `mode not in AGY_MODES`.
- Both `resume_id` (non-empty) and `continue_last=True` are provided.
- `timeout_s` is not finite or `<= 0`.

Process spawning & arguments:
- `build_argv(*, resume_id: str | None = None, continue_last: bool = False) -> list[str]` returns:
  `[*agy_cmd, "--input-format", "stream-json", "--output-format", "stream-json", "--mode", mode]`
  plus `--project <project>` (if set), `--model <model>` (if set), `--resume <resume_id>` (if set), or `--continue` (only when `not resume_id and continue_last`).
- Spawns lazily on first `respond()` (or explicit `start() -> int | None`), with `shell=False`, `cwd=self.cwd`, and child env containing `OPENRAYNEO_VOICE_AGENT=1`.
- Reuses the exact same warm child process (same PID) across subsequent `respond()` calls while alive.
- Properties/methods: `conversation_id`, `needs_initial_system_prompt`, `pid`, `snapshot() -> AgySessionInfo`, `start()`, `respond(prompt, cancel_event=None, on_delta=None, on_activity=None, on_state=None) -> str`, `cancel()`, `reset()`, `close()`, `__enter__()`, `__exit__()`.
- `needs_initial_system_prompt` starts `False` if initialized with `resume_id` or `continue_last=True`, otherwise `True`, and becomes `False` once `init` or a `conversation_id` is observed.

Stream-JSON turn protocol:
- Writes one NDJSON line per turn to child stdin: `{"event": "user", "message": {"content": prompt}}\n`.
- Reads NDJSON lines from stdout until `event == "result"`, `event == "error"`, EOF, timeout, or cancel:
  - `init`: extracts `conversation_id` / `conversationId` (from `ev["init"]` or top level), emits handoff banner (`format_handoff_banner(cid)`) once per unique `conversation_id` via `log_fn`, and triggers `on_state`.
  - `step_update`:
    - `step_type == "agent_response"` with non-empty `text_delta`: accumulates per `step_index` (joining separate response steps with `"\n"`), sets state `"streaming"`, and invokes `on_delta(accumulated)` monotonically (only when the candidate strictly extends the previous emitted prefix).
    - Tool / subagent steps parsed by `format_tool_status`: tracks active tools and subagents by `step_index`, sets state `"tool"` while any tool/subagent is active (falling back to `"streaming"` or `"thinking"` when terminal), fires `on_state`, and emits `on_activity(act)` once per unique active `(step_index, state, label)`.
  - `error`: raises `AgentCommandError` (imported from `voice_agent_responder`).
  - `result`:
    - Extracts `conversation_id` if present.
    - Uses `result.response` as the authoritative final answer. When `agy` concatenates multiple `agent_response` steps in `result.response` without newlines, restores the `"\n"` boundaries between accumulated steps; if `result.response` is empty, falls back to accumulated `step_texts`.
    - Raises `AgentCommandError` if `status` is present and not `"SUCCESS"` (case-insensitive), if `error` is non-empty, if `response` is empty and `denied_actions` is non-empty (naming the denied actions), or if the final answer is empty.
    - Increments `num_turns`, resets state to `"idle"` with empty `active_tool`/`subagents`, fires `on_state`, and returns the answer.

Crash, cancellation, timeout, idle exit, and Linux process-group cleanup:
- **No silent replay**: once writing to a live child's stdin is attempted, never silently retry/replay the turn on pipe failure, EOF, crash, or timeout; reap the child process group and raise `AgentCommandError`, `AgentTimeoutError`, or `TurnCancelledError` (from `voice_agent_responder`).
- **Auto-resume on next turn**: preserve the last known `conversation_id` after crash, timeout, or `cancel()` so the next `respond()` spawns a fresh child with `--resume <conversation_id>`.
- **`reset()`**: cancels/reaps any child AND clears `conversation_id`, `resume_id`, `continue_last`, `num_turns = 0`, and restores `needs_initial_system_prompt = True`.
- **`cancel()`**: must be callable concurrently from another thread while `respond()` is blocked (must not deadlock on the turn lock) and must terminate the child's entire process group (`SIGTERM`, escalating to `SIGKILL`).
- **Auto-reap on idle exit**: when the warm child exits between turns while idle, its stderr-drain thread detects EOF, reaps the child process group, and updates `snapshot().alive` to `False` and `pid` to `None`.
- **Linux orphan & grandchild protection**:
  - Put the child in its own session/process group (`os.setsid()`) and configure Linux `prctl(PR_SET_PDEATHSIG, SIGTERM)` (re-checking `os.getppid() != parent_pid` after `prctl`) from a dedicated long-lived spawner thread (so short-lived turn thread exit never triggers `PR_SET_PDEATHSIG`).
  - Attach a pipe-EOF PGID watchdog helper process: on normal reap/close the parent disarms it by writing `"ok\n"` and closing the pipe; if the parent dies abruptly (e.g., `SIGKILL`), the watchdog sees pipe EOF without `"ok\n"`, sends `SIGTERM` to `-<pgid>`, waits briefly, and escalates to `SIGKILL` on `-<pgid>`, ensuring even `SIGTERM`-ignoring grandchild processes exit cleanly.

---

## 4. Contract 2 — Runtime State & Desktop Hooks (`linux/contrib/desktop-glue/remote_state.py` & `rayneo_notify.py`)

### 4.1 Path Precedence & Constants

Export in `remote_state.py`:
- `DEFAULT_STATE_FILENAME = "openrayneo-remote.json"`
- `DEFAULT_HOOKS_FILENAME = "openrayneo-hooks.json"`
- `VALID_STATES: tuple[str, ...] = ("idle", "listening", "thinking", "tool", "streaming")`
- `DEFAULT_HOOK_TTL_S = 600.0`
- `MAX_DESKTOP_HOOKS = 8`

Path resolution helpers:
- `state_file_path(env=None, explicit=None) -> Path`:
  1. `explicit` (if non-empty)
  2. `OPENRAYNEO_REMOTE_STATE` in `env`/`os.environ`
  3. `$XDG_RUNTIME_DIR/openrayneo-remote.json` (if `XDG_RUNTIME_DIR` is non-empty)
  4. `$HOME/.cache/openrayneo/remote.json` fallback
- `hooks_file_path(env=None, explicit=None) -> Path`:
  1. `explicit` (if non-empty)
  2. `OPENRAYNEO_HOOKS_STATE` in `env`/`os.environ`
  3. `$XDG_RUNTIME_DIR/openrayneo-hooks.json` (if `XDG_RUNTIME_DIR` is non-empty)
  4. `$HOME/.cache/openrayneo/hooks.json` fallback

### 4.2 JSON Schemas, Permissions & Locking

- `RemoteState` frozen dataclass (with `to_dict()`, `from_dict(data)`, properties `project`, `is_working`):
  - JSON keys:
    - `pid`: positive `int` (reject `bool` or `<= 0`)
    - `conversation_id`: `str`
    - `cwd`: `str`
    - `mode`: `str`
    - `state`: one of `VALID_STATES` (`idle`, `listening`, `thinking`, `tool`, `streaming`)
    - `active_tool`: `str`
    - `subagents`: JSON array of `str` (stored as `tuple[str, ...]`)
    - `updated_at`: finite `float`
    - `owner_token`: `str`
    - `boot_id`: `str`
    - `start_ticks`: non-negative `int` or `null`
- `DesktopHookEntry` frozen dataclass (with `to_dict()`, `from_dict(data)`):
  - Stored in `openrayneo-hooks.json` / `hooks.json` as `{"entries": [ ... ]}`.
  - Entry JSON keys: `agent` (canonical name), `project` (`str`), `status` (`str`), `summary` (`str`), `updated_at` (finite `float`).
- File security & atomicity:
  - Serialize writes/deletes with an exclusive `fcntl.flock` on `<target>.lock` (opened with `O_NOFOLLOW`, mode `0600`).
  - Write to a unique sibling temp file opened with `O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW` and mode `0600` (plus explicit `os.fchmod(fd, 0o600)`), then atomically commit via `os.replace(tmp, target)`.
  - When creating a missing leaf parent directory (e.g., `~/.cache/openrayneo`), set its permissions to `0700` without altering permissions on already-existing parent directories.
  - Open reads with `O_NOFOLLOW`; return `None` / `[]` gracefully on missing, corrupt, or symlinked files.

### 4.3 Linux `/proc` PID-Identity Liveness & Ownership Guard

- `process_identity(pid: int) -> tuple[str, int] | None`:
  - Reads `/proc/sys/kernel/random/boot_id` and `/proc/<pid>/stat` (parsing fields after the last `")"` to handle spaces/parens in `comm`; field index 0 is state and field index 19 is `starttime` clock ticks).
  - Returns `None` if PID is invalid, unreadable, or in a dead/zombie state (`Z`, `X`, `x`).
- `is_pid_alive(pid: int) -> bool`:
  - Returns `True` iff `pid` exists (`os.kill(pid, 0)` succeeds or raises `PermissionError`) and `/proc/<pid>/stat` is not zombie/dead (`Z`, `X`, `x`).
- `is_state_live(state, *, pid_alive=is_pid_alive, identity_fn=process_identity, require_identity=None) -> bool` and `read_remote_state(path=None, *, env=None, require_live=True, pid_alive=is_pid_alive, identity_fn=process_identity, require_identity=None) -> RemoteState | None`:
  - On Linux (`require_identity` defaults to `True`), fail closed (`False` / `None`) if:
    - PID is dead or zombie, OR
    - `boot_id` is empty or `start_ticks is None`, OR
    - live `process_identity(state.pid)` does not equal `(state.boot_id, state.start_ticks)` (catches PID reuse and cross-boot stale files).
- `write_remote_state(state, path=None, *, env=None, expected_owner=None, force_claim=False) -> bool`
- `clear_remote_state(path=None, *, env=None, pid=None, owner_token=None) -> bool`
- `RemoteStateTracker`:
  - Claims the state file on `__init__` (`force_claim=True`) with a unique `owner_token` and live `(boot_id, start_ticks)`.
  - `update(state=None, *, conversation_id=None, cwd=None, mode=None, active_tool=None, subagents=None) -> bool`: verifies `(pid, owner_token)` still owns the on-disk file; if displaced by another owner, marks `displaced = True` permanently and returns `False` without overwriting. Setting `state="idle"` clears `active_tool` and `subagents` unless explicitly overridden.
  - `close() -> bool`: removes the state file only if this tracker still owns `(pid, owner_token)`. Supports context-manager protocol.

### 4.4 Desktop Hooks & `rayneo_notify.py` Integration

- `canonical_agent_name(name: str) -> str`:
  - Normalizes `"antigravity"` / `"agy"` -> `"agy"`, `"claude"` / `"claude code"` / `"claude-code"` -> `"claude"`, `"codex"` / `"openai codex"` / `"openai-codex"` -> `"codex"`, `"gemini"` / `"gemini cli"` / `"gemini-cli"` -> `"gemini"`.
- `record_desktop_hook(agent, project, status, summary="", *, path=None, env=None, updated_at=None, max_age_s=600.0, max_entries=8) -> DesktopHookEntry | None`
- `read_desktop_hooks(path=None, *, env=None, now=None, max_age_s=600.0, max_entries=8) -> list[DesktopHookEntry]`
  - Upserts under flock keyed by `(canonical_agent, project)` keeping newest `updated_at`, drops entries where `now - updated_at > max_age_s`, sorts newest-first, caps at `max_entries`.
- In `linux/contrib/desktop-glue/rayneo_notify.py`:
  - `--hook claude` and `--hook codex` record canonical hook entries (`claude`, `codex`) when producing a notification.
  - `--hook antigravity` passes the hook metadata to its detached delivery child so `--hook antigravity` still writes `{}` and exits immediately (under 1s even if the hooks lock is busy), and the detached child records the `"agy"` hook entry.
  - Status mapping: `antigravity` with `error` or `terminationReason == "ERROR"` -> `"error"`, else `"done"`; `claude` with `hook_event_name == "Notification"` -> `"attention"`, else `"done"`; `codex` -> `"done"`.
  - Do NOT record a hook entry when `OPENRAYNEO_VOICE_AGENT=1` or when `parse_hook_payload` returns `None` (e.g., `USER_CANCELED`, `SubagentStop`).

---

## 5. Contract 3 — Hybrid 20x5 Agent HUD Board (`linux/contrib/desktop-glue/hud_board.py` & `rayneo_hud.py`)

### 5.1 Pure Formatter Module (`hud_board.py`) & Re-exports

Extract pure grid formatting and board rendering into `linux/contrib/desktop-glue/hud_board.py` and re-export all public symbols in `rayneo_hud.py`:
- `GRID_WIDTH = 20`, `GRID_ROWS = 5`
- `AgentSession`, `char_width`, `display_width`, `format_row`, `format_grid`, `parse_supervisor_status`, `extract_battery`, `render_agent_board`

### 5.2 Hybrid `render_agent_board` Layout Contract

```python
render_agent_board(
    sessions: Sequence[AgentSession] | None,
    battery: int | None,
    *,
    remote_state: RemoteState | None = None,
    desktop_hooks: Sequence[DesktopHookEntry] = (),
    now: datetime | None = None,
    now_ts: float | None = None,
    hook_ttl_s: float = DEFAULT_HOOK_TTL_S,
    width: int = GRID_WIDTH,
    rows: int = GRID_ROWS,
) -> str
```

Invariants:
- Always returns exactly `rows` (default 5) newline-separated rows; every row has `display_width(row) == width` (default 20), with ANSI escapes stripped and East Asian wide/fullwidth characters counted as width 2.
- Row 0 (header): `"AGENTS"` left-aligned, `"BAT <N>%"` (or `"BAT --%"` when `battery is None`) right-aligned.
- Row 4 (footer): `"HH:MM"` left-aligned, `"[Crown=off]"` right-aligned.
- Body rows (Rows 1..3, 3 rows for `rows=5`):
  - **Legacy parity**: when `remote_state is None` and there are no active (non-expired) `desktop_hooks`:
    - If `sessions is None`: Row 1 is `"supervisor n/a"`.
    - If `sessions` is empty: Row 1 is `"(no active agents)"`.
    - Otherwise: supervisor sessions sorted with `"working"` (`*`) before `"idle"` (`·`), project left and agent name right.
  - **Hybrid merge**: when `remote_state` is live and/or active `desktop_hooks` exist:
    - Deduplicate `desktop_hooks` against supervisor sessions by `(canonical_agent_name(agent), project)` (supervisor sessions take precedence). Remaining hooks sort newest-first with marker `!` (`error`), `?` (`attention`), or `·` (other), project/summary left and canonical agent right.
    - When `remote_state` is present, Row 1 is always reserved for it: marker `>` when `remote_state.is_working` (`state != "idle"`) or `·` when idle, project name (`remote_state.project` or `"agy"`) on the left, and `"voice"` on the right (or a compact active tool/subagent badge when body rows are full).
    - When `remote_state` has an active tool or subagents:
      - If fewer than 2 desktop rows are shown (i.e. a spare body row exists), render a dedicated indented detail row on Row 2 (`"  [run] ..."` / `"  [sub] ..."` / `"  [tool] ..."`) and desktop row(s) below it.
      - If 2 or more desktop rows exist, render both desktop rows side-by-side on Rows 2..3 and fold a compact tool/subagent badge onto Row 1 so desktop agents remain visible.
    - Works even when `sessions is None` (supervisor CLI missing/unavailable): still renders live `remote_state` and/or active `desktop_hooks`.

### 5.3 `rayneo_hud.py --watch-agents` CLI Additions

Add optional flags to `rayneo_hud.py`:
- `--state-file <path>`: live voice-remote state JSON path (defaults via `remote_state.state_file_path()`).
- `--hooks-file <path>`: recent desktop hooks JSON path (defaults via `remote_state.hooks_file_path()`).

During `--watch-agents`, each poll tick reads `read_remote_state(...)` and `read_desktop_hooks(...)` alongside supervisor status and sends updated `20x5` frames via `POST /v1/captions/text` (`replace=True`, `final=True`) only when the frame changes.

---

## 6. Contract 4 — Voice Remote Integration (`rayneo_voice_agent.py`, `voice_remote_helpers.py`, Systemd & Runbook)

### 6.1 CLI Flags, Defaults, Precedence & Strict Validation

`rayneo_voice_agent.py` accepts all existing v2 flags plus:
- `--backend {auto,agy-stream,oneshot}` (default `auto`):
  - `auto` + `--preset agy` + no `--agent-cmd` -> `"agy-stream"`
  - `auto` + (`--preset claude|codex` OR `--agent-cmd` given) -> `"oneshot"`
  - `oneshot` -> `"oneshot"` (preserves v2 `AgentResponder` behavior)
  - `agy-stream` -> `"agy-stream"` (only valid with `--preset agy` and without `--agent-cmd`)
- `--mode {accept-edits,plan,auto}` (default from `OPENRAYNEO_AGY_MODE` or `"accept-edits"`)
- `--cwd <dir>` (workspace precedence: `--cwd` > `OPENRAYNEO_AGY_CWD` > `os.getcwd()`)
- `--project <name>` (forwarded to `AgySession(project=...)`)
- `--agy-model` (alias `--agent-model`; default from `OPENRAYNEO_AGY_MODEL`)
- `--agy-cmd <cmd>` (default from `OPENRAYNEO_AGY_CMD` or `"agy"`)
- `--resume <id>` (resume explicit conversation ID)
- `--continue` (resume most recent conversation; mutually exclusive with `--resume`)
- `--state-file <path>` (override live `RemoteStateTracker` output file)
- `--timeout-s`: defaults to `180.0` for `agy-stream`, `45.0` for `oneshot`.

Strict pre-flight validation (must fail via `parser.error(...)` with exit code `2` **before** any HTTP request or subprocess spawn):
- `--backend agy-stream` combined with `--agent-cmd` or with `--preset != agy`.
- Any `agy-stream`-only flag passed explicitly on the CLI (`--cwd`, `--mode`, `--project`, `--agy-model`/`--agent-model`, `--agy-cmd`, `--resume`, `--continue`, `--state-file`) when the resolved backend is `oneshot`. (Environment variables like `OPENRAYNEO_AGY_MODE` must NOT falsely trigger this error when the flag was not passed on the CLI.)
- Invalid `--mode`, empty `--resume`, `--resume` combined with `--continue`.
- Empty `--cwd` or non-existent `--cwd` directory (in `agy-stream` mode).
- Empty or malformed `--agy-cmd` (in `agy-stream` mode).
- Non-finite or `<= 0`: `--timeout-s`, `--poll-interval-s`, `--silence-s`.
- `<= 0`: `--max-reply-chars`.
- `< 0` or non-finite: `--max-history`, `--history-ttl-s`, `--no-speech-s`.
- Out of range `[10, 600]`: `--native-duration`.
- Non-loopback `--base-url`.

Public symbols exported by `rayneo_voice_agent.py` (and defined/re-exported via `voice_remote_helpers.py`):
- `BACKENDS`, `VoiceBridgeClient` (adding `get_captions()` calling `GET /v1/captions`), `AppendStreamSender`, `VoiceAgent`, `AgySession`, `AGY_MODES`, `RemoteStateTracker`, `build_parser`, `resolve_backend`, `resolve_cwd`, `classify_meta_command`, `run_loop`, `run_voice_agent_cli`, `main`.
- `run_voice_agent_cli(argv=None, *, recorder_factory=None, transcriber_factory=None, client_factory=None, stop_event=None, on_ready=None) -> int` is the production entrypoint invoked by `main(argv)`.
- `VoiceAgent(...)` extends the v2 constructor with optional keyword parameters `state_tracker: RemoteStateTracker | None = None`, `enable_meta_commands: bool = False`, `cwd: str = ""`, and `mode: str = ""` (keeping existing `start_turn`, `on_exit`, `sync_snapshot`, `wait`, `stop`, `show_thinking`, `stream_replies` contracts).

### 6.2 Zero-LLM Spoken Meta-Commands & Prompt Forwarding

When running with `agy-stream` (`enable_meta_commands=True`):
- `classify_meta_command(text: str) -> str | None`:
  - Returns `None` immediately for any text starting with `"/"` (after leading whitespace) so slash commands (`/reset`, `/status`, `/stop`, `/cancel`, etc.) pass straight through to the agent.
  - Otherwise strips punctuation, lowercases, collapses whitespace, and matches:
    - `"reset"`: `"new chat"`, `"new conversation"`, `"reset"`, `"reset chat"`, `"start over"`
    - `"status"`: `"status"`, `"agent status"`, `"session status"`
    - `"cancel"`: `"stop"`, `"cancel"`
- Meta-command actions (echo ASR, handle locally without invoking the LLM, post `final=True` reply):
  - `reset`: calls `responder.reset()`, clears local history, updates remote state to `"idle"` with `conversation_id=""`, replies `"Started new chat."`.
  - `status`: replies with concise formatted status containing `"Status: <state>"`, git `"<repo>@<branch>"` (or directory name if not a git repo), `"mode <mode>"` (if set), `"session <cid>"` (or `"session none"`), plus `"tool <active_tool>"` and `"subagents <names>"` when active.
  - `cancel`: cancels active responder turn, updates remote state to `"idle"` (preserving `conversation_id`), replies `"Cancelled."`.
- Existing spoken dismiss phrases (`bye`, `goodbye`, `close`, `dismiss`, `exit`, `never mind`, `nevermind`, `quit`, `done`) continue to dismiss via `POST /v1/assistant/native/exit` without calling the LLM.
- Because `AgySession.manages_history` is `True`, do not wrap turns in `"Conversation so far:"` history blocks; prepend `system_prompt` only when `needs_initial_system_prompt` is `True` and the transcript does not start with `"/"`.

### 6.3 Append-Only `0x0d` Streaming (`AppendStreamSender`)

Preserve `0x0d type=32` append-only wire semantics on `POST /v1/assistant/native/reply`:
- Emits at most one `"Thinking...\n"` (`final=False`) when `show_thinking=True`.
- Streams active `[tool]` / `[subagent]` status lines (`final=False`, capped at 8 status lines per turn, skipping consecutive duplicates, cleanly inserting a newline boundary if partial answer text was already emitted without a trailing newline).
- Throttles monotonic answer prefix deltas (`0.30s` interval, staying within `max_reply_chars - 3`) and sends only the remaining unsent suffix on `final=True`.
- Aborts further streaming cleanly if any non-final post fails (`4xx` -> `"rejected"`, `5xx`/network error -> `"unknown"`); never double-posts corrupted answer text when delivery is uncertain.

### 6.4 Non-Destructive Live `status` Overlay & `0x13` Captions Takeover Detachment

- **Non-destructive live `status` overlay**:
  - When a new wake (`wakeID != active_wake_id`) arrives while `agy-stream` is busy in inference (past audio capture), start an overlay capture turn and suppress further `0x0d` reply posts from the primary turn without killing `agy` yet.
  - If the overlay hears `status` (`agent status` / `session status`), immediately reply with live status (including current active tool/subagents) while the primary `agy` turn continues uninterrupted.
  - If the overlay hears `stop`/`cancel`, `new chat`/`reset`, or a normal new prompt, cancel and join the primary turn first before executing the command or new turn.
- **`0x13` captions takeover detachment**:
  - When `sync_snapshot` observes native assistant transition to `active: False` while `agy-stream` is in inference (not capturing), query `GET /v1/captions`.
  - If `active` is truthy OR `phase` is one of `"starting"`, `"layout"`, `"settling"`, or `"active"`, detach by suppressing `0x0d` reply posts and keep the `agy` process running to completion instead of cancelling it.
  - If captions are not active (e.g., idle / user exited native assistant normally), cancel the obsolete turn as before.

### 6.5 Systemd Unit & Runbook

- `linux/systemd/openrayneo-voice-agent.service`:
  - Install instructions list all 7 voice desktop-glue modules: `{dictate_backends,rayneo_dictate,voice_agent_responder,agy_session,remote_state,voice_remote_helpers,rayneo_voice_agent}.py`.
  - Sets `WorkingDirectory=%h` and `Environment=OPENRAYNEO_AGY_CWD=%h`.
  - `ExecStart` runs `rayneo_voice_agent.py --preset agy --backend agy-stream --mode accept-edits`.
  - Uses portable `%h` paths (no personal `/home/<user>` paths other than `/home/linuxbrew/.linuxbrew/bin`).
- `docs/runbook.md`:
  - Documents the hybrid voice remote (`--preset agy` defaulting to `--backend agy-stream`, backwards-compatible `oneshot`/`claude`/`codex`/`--agent-cmd`), workspace precedence (`--cwd` > `OPENRAYNEO_AGY_CWD` > cwd), flags (`--mode`, `--project`, `--agy-model`, `--resume`, `--continue`), `OPENRAYNEO_VOICE_AGENT=1`, `agy -r <conversation_id>` terminal handoff, zero-LLM meta-commands, `0600` runtime state (`remote_state.py`), and hybrid `20x5` HUD (`hud_board.py` / `rayneo_hud.py --watch-agents`).

---

## 7. Engineering Constraints & Verification Gates

1. **Python 3.9+ & stdlib-only imports**: Every production module `linux/contrib/desktop-glue/*.py` must parse under Python 3.9 syntax, contain only Python standard library or sibling desktop-glue top-level imports (no third-party imports at module import time), and contain no module-level runtime `X | Y` union expressions outside `if TYPE_CHECKING:`.
2. **Module size cap (`<= 600` LOC)**: Every tracked `.rs` and `.py` file under `linux/` (both production and test files) must be at most `600` lines.
3. **No personal data**: Zero hardcoded personal `/home/<username>` paths (except `/home/linuxbrew`), `/Users/<username>` paths, or personal Bluetooth MAC addresses in tracked Linux production code, systemd units, or `docs/runbook.md`.
4. **Offline test & lint gates**:
   - `cargo test --manifest-path linux/Cargo.toml --offline --all-targets` passes (including Rust<->Python loopback E2E coverage of warm multi-turn sessions, meta-commands, hybrid HUD liveness/fallback, and `SIGKILL` grandchild cleanup).
   - `cargo clippy --manifest-path linux/Cargo.toml --offline --all-targets -- -D warnings` passes with zero warnings.
   - `PYTHONPATH=linux/contrib/desktop-glue python3 -m unittest discover -s linux/contrib/desktop-glue/tests -v` passes with zero failures or errors.
