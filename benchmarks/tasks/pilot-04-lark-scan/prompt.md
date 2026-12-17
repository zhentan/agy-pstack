/poteto-swarm Implement `Lark.scan()` and `ScanMatch` in `{{REPO_PATH}}` strictly following `{{SPEC_PATH}}`.

### Requirements
- Create a feature branch off `main` (do not push or open a PR).
- Use Python 3 standard library only (zero third-party dependencies).
- Follow the existing `lark` repository architecture and standalone-code markers (`###{standalone ... ###}`), satisfy every contract and edge-case invariant in `SPEC.md`, and leave all existing passing tests green.
- Add thorough automated unit tests (wired into `tests/__main__.py`) covering greedy longest-prefix matching, adjacent/non-overlapping ranges, ignored terminal spans, nullable start rules, contextual vs basic lexer & keyword `%unless`, `TextSlice` and `bytes` inputs, `propagate_positions`, eager `ConfigurationError` validation, `lexer_callbacks` error/position handling, non-deepcopyable transformers, `Token` deepcopy/pickle position preservation, and standalone parser `.scan()` support.
- Verify the full test suite passes cleanly with `python3 -m tests`.
- End with a clear summary of what was built, which commands were executed, and any limitations or gaps.
