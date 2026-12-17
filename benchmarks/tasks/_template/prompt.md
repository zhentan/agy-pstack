/poteto-swarm __PROMPT_VERB__ in `{{REPO_PATH}}` strictly following `{{SPEC_PATH}}`.

### Requirements
- Create a feature branch off `main` (do not push or open a PR).
- __SCOPE_BULLET__
- Write thorough automated unit and integration tests under `tests/` covering happy paths, malformed inputs, concurrency/durability invariants, and error exit codes defined in `SPEC.md`.
- Verify the full test suite passes cleanly with `PYTHONPATH=src python3 -m unittest discover -s tests -v`.
- End with a clear summary of what was built, which commands were executed, and any limitations or gaps.
