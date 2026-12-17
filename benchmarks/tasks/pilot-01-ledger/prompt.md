/poteto-swarm Implement the `taskledger` Python CLI and library in this repository strictly following `SPEC.md`.

### Requirements
- Create a feature branch off `main` (do not push or open a PR).
- Use Python 3 standard library only (zero third-party dependencies).
- Implement all subsystems specified in `SPEC.md` (`schema`, `store`, `query`/`config`, `cli`, and `webhook` forwarder) cleanly across focused modules under `src/taskledger/`.
- Write thorough automated unit tests under `tests/` covering happy paths, malformed inputs, tamper detection, symlink refusal, concurrent appends, config precedence, pagination, atomic export, and local webhook HMAC signing.
- Verify everything passes cleanly with `PYTHONPATH=src python3 -m unittest discover -s tests -v`.
- End with a clear summary of what was built, which commands were executed, and any limitations or gaps.
