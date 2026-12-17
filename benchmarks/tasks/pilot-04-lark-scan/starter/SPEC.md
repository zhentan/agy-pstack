# Specification: `Lark.scan()` — Greedy Non-Overlapping Grammar Scanning

## Overview

Extend this `lark` repository with a `Lark.scan()` method and a `ScanMatch` result type that locate and parse every non-overlapping match of a LALR(1) grammar embedded inside arbitrary input text (`str`, `bytes`, or `TextSlice`). Text that does not match the grammar is silently skipped rather than raising parse errors.

This feature spans four layers of the codebase:
1. Top-level package exports and `Lark.scan()` entrypoint (`lark/__init__.py`, `lark/lark.py`).
2. Lexer search acceleration, incremental line/column tracking, and `Token` position preservation (`lark/lexer.py`).
3. Two-phase greedy scanning frontend and `ScanMatch` container (`lark/parser_frontends.py`).
4. Standalone parser generator compatibility (`###{standalone ... ###}` markers across the modified modules).

---

## 1. Public API & Exports

### 1.1 `ScanMatch`

Define `ScanMatch` in `lark/parser_frontends.py` (inside the standalone block) and export it from `lark` (`lark/__init__.py`, including `lark.__all__`):

```python
@dataclass(frozen=True)
class ScanMatch(Generic[T]):
    range: Tuple[int, int]
    value: T
```

- `range`: A `(start, end)` tuple of absolute offsets in the underlying input text (`str` character indices or `bytes` byte indices).
- `value`: The parse result — a `Tree` by default, or whatever value the configured `transformer` returns.
- Must be frozen (immutable), support equality comparison (`==`), and preserve generic typing (`ScanMatch[T]`).

### 1.2 `Lark.scan()`

Add `scan` to `Lark` (inside the standalone block in `lark/lark.py`):

```python
def scan(self, text: TextOrSlice, start: Optional[str] = None) -> Iterator[ScanMatch[_Return_T]]:
```

- `text`: Input `str`, `bytes` (when `use_bytes=True`), or `TextSlice`.
- `start`: Optional start symbol name; required when `Lark` was initialized with multiple start symbols (same rules as `Lark.parse()`).
- Returns an `Iterator[ScanMatch[_Return_T]]`.

### 1.3 `ParsingFrontend.scan()`

Add `scan(self, text: TextOrSlice, start: Optional[str] = None) -> Iterator[ScanMatch]` to `ParsingFrontend` in `lark/parser_frontends.py` (inside the standalone block).

---

## 2. Eager Configuration Validation

Calling `parser.scan(text, start=...)` MUST validate the parser/lexer configuration **eagerly** on the call itself — BEFORE the returned iterator is iterated — and raise `ConfigurationError` (never `AttributeError`) for any unsupported configuration:

1. `parser != 'lalr'` — including `parser='earley'`, `parser='cyk'`, and lexer-only instances (`parser=None`).
2. Dynamic lexers (`skip_lexer` / `lexer='dynamic'` or `lexer='dynamic_complete'`).
3. `postlex` is configured (e.g., an `Indenter`); the `ConfigurationError` message should mention `postlex`.
4. Custom lexer classes (`isinstance(lexer_type, type)`). The base `Lexer.search_start(...)` method should also raise `ConfigurationError` if invoked on an unsupported lexer.
5. Multiple start symbols when `start` is omitted, or an unknown `start` symbol name (matching `_verify_start()`).

Supported configurations: `parser='lalr'` with built-in `lexer='contextual'` (default) or `lexer='basic'`, and `postlex=None`.

---

## 3. Matching Semantics & Edge-Case Invariants

### 3.1 Greedy Longest-Prefix, Non-Overlapping Matching

- Scan left-to-right within the input bounds (`text_slice.start` .. `text_slice.end`).
- At each candidate start position, attempt to parse as far as possible and track the **longest** prefix of lexed tokens for which the LALR parser can cleanly accept `$END` (end-of-input).
  - Intermediate accepting states must NOT stop scanning prematurely if a longer valid parse exists (e.g., for `start: expr+`, `"(a)(b) || (c)(d(e) || (f)"` must match `(0, 6)` as `[a, b]`, then `(10, 13)` as `[c]`, then `(15, 18)` as `[e]`, then `(22, 25)` as `[f]`).
- When a match succeeds:
  - Yield `ScanMatch((first_token.start_pos, last_token.end_pos), value)`.
  - Resume scanning at `pos = last_token.end_pos` so matches never overlap, while directly abutting matches with zero gap (e.g. `"(a)(b)(c)"` for single `expr`) are all found at `(0, 3)`, `(3, 6)`, `(6, 9)`.
- When no valid complete parse succeeds at `match_start`:
  - Advance to `pos = match_start + 1` and continue searching.
- Empty input, whitespace-only input, or input containing no valid matches yields an empty sequence (`[]`).

### 3.2 Ignored Terminals & Exact Match Ranges

- A yielded `ScanMatch.range` MUST NEVER begin or end with an ignored (`%ignore`) terminal: derive `range` from `(matched[0].start_pos, matched[-1].end_pos)`, not from `match_start`.
  - Example: With `start: A? C`, `A: "a"`, `C: "c"`, `%ignore /ab/` on `"abc"`, the matched range must be `(2, 3)`.
- Candidate start-position searching MUST search non-ignored terminals directly rather than skipping over ignored regex spans.
  - Example: With `start: "a"` and `%ignore /x+a/` on `"xxa a"`, the `"a"` inside `"xxa"` MUST NOT be skipped; matches must be `(2, 3)` and `(4, 5)`.

### 3.3 Nullable Start Rules & Termination

- If the grammar's start rule is nullable (e.g., `start: A*` with `A: "a"`), `scan()` MUST NOT emit zero-length matches (`end > start` for every yielded match) and MUST terminate cleanly.
  - Example: `start: A*` on `"a b a"` yields ranges `[(0, 1), (4, 5)]`.
- If the grammar is purely nullable with no non-ignored terminals (e.g., `start: empty` / `empty:`), `scan()` MUST yield `[]` and terminate immediately without infinite looping.

### 3.4 Two-Phase Parse (Deferred Callbacks & Tree Options)

- Candidate exploration / longest-prefix probing MUST execute without invoking user parse callbacks (`callbacks = {}`) and without deep-copying parse values, then replay only the winning longest token list through a fresh interactive parse with real callbacks enabled.
- Consequently:
  - `Transformer` values that cannot be deep-copied (e.g. custom classes whose `__deepcopy__` raises `TypeError`) MUST work seamlessly in `scan()`, matching `parse()`.
  - `ScanMatch.value` MUST match `parser.parse(matched_substring)` under tree construction options such as `keep_all_tokens=True` and `maybe_placeholders=True`, as well as when a `transformer` returns non-`Tree` values (e.g., `int`, `dict`, etc.).

### 3.5 Lexer Callbacks & Exception Propagation

- User `lexer_callbacks` must preserve token source positions (e.g. via `Token.update()`).
  - If any token in the winning match has `start_pos is None` or `end_pos is None` (including earlier tokens in a multi-token match, not only the last token), `scan()` MUST raise `LexError` with a clear message explaining that the callback did not preserve token positions.
- If a user `lexer_callback` raises `ValueError` (other than `ConfigurationError`), treat it as a failed candidate lex, skip that candidate position, and continue scanning for subsequent valid matches.
- `ConfigurationError` subclasses `ValueError` in Lark; `scan()` MUST NOT swallow `ConfigurationError` — it must propagate.
- Non-`ValueError` exceptions raised by user callbacks (e.g., `RuntimeError`) MUST propagate.

### 3.6 Contextual Lexer, Basic Lexer & Keyword `%unless`

- Contextual scanning (`lexer='contextual'`) MUST search only terminals valid for the start state and preserve full contextual disambiguation during parsing (e.g., `stmt: "let" NAME "=" NUMBER` matches `"let let = 5"` inside `"garbage let let = 5 more"` with `range=(8, 19)` and `NAME='let'`).
- Basic lexer scanning (`lexer='basic'`) MUST correctly find and classify keyword-led matches even when keyword terminals are folded into broader terminals via `_create_unless` (e.g., `start: TRUE | NAME`, `TRUE: "true"`, `NAME: /[a-z]+/` on `"xx true truly yy"` yields ranges `[(0, 2), (3, 7), (8, 13), (14, 16)]` with types `['NAME', 'TRUE', 'NAME', 'NAME']`).

### 3.7 `bytes`, `TextSlice`, `propagate_positions`, and Line-Tracking Performance

- **`bytes` support (`use_bytes=True`):** Scanning `bytes` input yields byte-offset `range` tuples and `bytes`-valued `Token` objects.
- **`TextSlice` support:** Scanning a `TextSlice(text, start, end)` (including negative indices normalized by `TextSlice`) scans only within that slice while returning absolute offsets in `text` and accurate 1-based line/column metadata relative to the full `text`.
- **`propagate_positions=True`:** Yielded trees must carry accurate `meta.start_pos`, `meta.end_pos`, `meta.line`, `meta.end_line`, `meta.column`, and `meta.end_column` across multi-line text with arbitrary skipped text between matches.
- **Incremental line counting (no O(n^2) re-counting):** Maintain line/column tracking incrementally across scan positions (advancing a shared `LineCounter` from the previous position to each candidate `match_start` rather than re-counting newlines from offset `0` on every candidate).

---

## 4. `Token` Position Preservation (`lark/lexer.py`)

Fix `Token.__deepcopy__` and `Token.__reduce__` in `lark/lexer.py` so that both `copy.deepcopy(token)` and `pickle.loads(pickle.dumps(token))` preserve ALL six position attributes:
- `start_pos`, `line`, `column`
- `end_line`, `end_column`, `end_pos`

---

## 5. Standalone Parser Generator Support

Ensure all new/updated classes and methods used by `Lark.scan()` (`ScanMatch`, `Lark.scan`, `ParsingFrontend.scan`, `Scanner.search`, `LineCounter` helpers, `BasicLexer`/`ContextualLexer`/`Lexer.search_start`, etc.) live within `###{standalone ... ###}` sections and avoid unavailable imports so that standalone parsers generated via `lark.tools.standalone` (`Lark_StandAlone`) support `.scan(...)` identically.

---

## 6. Constraints & Verification

- Pure Python 3 standard library only (zero third-party runtime dependencies).
- Preserve full backwards compatibility with all existing Lark APIs and tests.
- Run the full test suite via:
  ```bash
  python3 -m tests
  ```
- Add thorough unit tests (such as `tests/test_scan.py` imported by `tests/__main__.py`, plus standalone, lexer-support, and `Token` position copy/pickle tests).
