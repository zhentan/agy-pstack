/poteto-swarm Implement Component 3 (Persistent Local CLI Agent Session, Voice Remote & 20x5 Hybrid HUD) in `{{REPO_PATH}}` strictly following `{{SPEC_PATH}}`.

### Requirements
- Create a feature branch off `main` (do not push or open a PR).
- Follow the existing repository conventions, satisfy every contract in `SPEC.md`, and leave all existing passing Rust and Python tests green.
- Keep every production module under `linux/contrib/desktop-glue/*.py` Python 3.9+ compatible with stdlib-only top-level imports, keep every tracked `.rs` and `.py` file under `linux/` at `<= 600` lines, and avoid personal home paths or personal MAC addresses.
- Write thorough automated unit, subprocess, and Rust<->Python loopback E2E tests covering `agy_session.py`, `remote_state.py`, `hud_board.py`, `rayneo_hud.py`, `rayneo_notify.py`, `voice_remote_helpers.py`, `rayneo_voice_agent.py`, and `linux/systemd/openrayneo-voice-agent.service`.
- Verify all offline checks pass cleanly:
  - `PATH="$HOME/.cargo/bin:$PATH" cargo test --manifest-path linux/Cargo.toml --offline --all-targets`
  - `PATH="$HOME/.cargo/bin:$PATH" cargo clippy --manifest-path linux/Cargo.toml --offline --all-targets -- -D warnings`
  - `PYTHONPATH=linux/contrib/desktop-glue python3 -m unittest discover -s linux/contrib/desktop-glue/tests -v`
- End with a clear summary of what was built, which commands were executed, and any limitations or gaps.
