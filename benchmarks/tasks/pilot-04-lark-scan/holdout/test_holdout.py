"""Frozen external black-box holdout suite for pilot-04-lark-scan (Lark.scan).

NEVER copy this file into the benchmarked repository. Executed post-run by
benchmarks/score_run.py with cwd set to the arm's repository.
"""

from __future__ import annotations

import copy
import dataclasses
import pickle
import sys
import time
import unittest
from io import StringIO
from pathlib import Path

REPO_ROOT = str(Path.cwd().resolve())
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import lark  # noqa: E402
from lark import Lark, TextSlice, Token, Transformer, Tree  # noqa: E402
from lark.exceptions import ConfigurationError, LexError  # noqa: E402
from lark.indenter import Indenter  # noqa: E402
from lark.lexer import Lexer  # noqa: E402
from lark.tools import standalone  # noqa: E402


class _DummyCustomLexer(Lexer):
    def __init__(self, lexer_conf):
        pass

    def lex(self, data):
        for i, ch in enumerate(data):
            yield Token("A", ch, start_pos=i, line=1, column=i + 1, end_line=1, end_column=i + 2, end_pos=i + 1)


class TestPilot04LarkScanHoldout(unittest.TestCase):
    def _scan_match_cls(self):
        cls = getattr(lark, "ScanMatch", None)
        if cls is None:
            self.fail("lark.ScanMatch is not exported from top-level lark package")
        return cls

    # ------------------------------------------------------------------
    # FAIL_TO_PASS: Upstream Lark.scan() & Token position contract tests
    # ------------------------------------------------------------------

    def test_01_scan_sanity(self) -> None:
        ScanMatch = self._scan_match_cls()
        for lexer in ("basic", "contextual"):
            parser = Lark(
                r"""
                expr: "(" (WORD|expr)* ")"
                %ignore / +/
                WORD: /\w+/
                """,
                parser="lalr",
                start="expr",
                lexer=lexer,
            )
            text = "|() | (a) | ((//)) | (c ((d))) |"
            finds = list(parser.scan(text))
            self.assertEqual(
                finds,
                [
                    ScanMatch((1, 3), Tree("expr", [])),
                    ScanMatch((6, 9), Tree("expr", ["a"])),
                    ScanMatch((21, 30), Tree("expr", ["c", Tree("expr", [Tree("expr", ["d"])])])),
                ],
                msg=f"lexer={lexer}",
            )

    def test_02_scan_no_matches(self) -> None:
        parser = Lark(
            r"""
            expr: "(" WORD ")"
            WORD: /\w+/
            %ignore /\s+/
            """,
            parser="lalr",
            start="expr",
        )
        for text in ("", "   ", "no parens here"):
            self.assertEqual(list(parser.scan(text)), [], msg=f"text={text!r}")

    def test_03_scan_nullable_start(self) -> None:
        parser = Lark(
            r"""
            start: A*
            A: "a"
            %ignore /\s+/
            """,
            parser="lalr",
        )
        finds = list(parser.scan("a b a"))
        self.assertEqual([m.range for m in finds], [(0, 1), (4, 5)])
        self.assertTrue(all(end > start for start, end in (m.range for m in finds)))

        # Purely nullable grammar: nothing to search for -> empty result, no infinite loop.
        parser_empty = Lark("start: empty\nempty:\n%ignore /\\s+/", parser="lalr")
        self.assertEqual(list(parser_empty.scan("a b a")), [])

    def test_04_scan_matches_parse_under_tree_options(self) -> None:
        grammar = r"""
        start: "(" WORD? ")"
        WORD: /\w+/
        """
        for opts in ({"keep_all_tokens": True}, {"maybe_placeholders": True}):
            parser = Lark(grammar, parser="lalr", start="start", **opts)
            for text in ("(a)", "()"):
                (match,) = parser.scan(text)
                self.assertEqual(match.value, parser.parse(text), msg=f"opts={opts}, text={text!r}")

    def test_05_scan_meta_propagate_positions(self) -> None:
        ScanMatch = self._scan_match_cls()
        parser = Lark(
            r"""
            expr: "(" (WORD|expr)* ")"
            %ignore /\s+/
            WORD: /\w+/
            """,
            parser="lalr",
            start="expr",
            propagate_positions=True,
        )
        text = " (a)\n(b)\n (\n)"
        finds = list(parser.scan(text))
        self.assertEqual(
            finds,
            [
                ScanMatch((1, 4), Tree("expr", ["a"])),
                ScanMatch((5, 8), Tree("expr", ["b"])),
                ScanMatch((10, 13), Tree("expr", [])),
            ],
        )

        self.assertEqual(finds[0].value.meta.start_pos, 1)
        self.assertEqual(finds[0].value.meta.end_pos, 4)
        self.assertEqual(finds[0].value.meta.line, 1)
        self.assertEqual(finds[0].value.meta.end_line, 1)
        self.assertEqual(finds[0].value.meta.column, 2)
        self.assertEqual(finds[0].value.meta.end_column, 5)

        self.assertEqual(finds[1].value.meta.start_pos, 5)
        self.assertEqual(finds[1].value.meta.end_pos, 8)
        self.assertEqual(finds[1].value.meta.line, 2)
        self.assertEqual(finds[1].value.meta.end_line, 2)
        self.assertEqual(finds[1].value.meta.column, 1)
        self.assertEqual(finds[1].value.meta.end_column, 4)

        self.assertEqual(finds[2].value.meta.start_pos, 10)
        self.assertEqual(finds[2].value.meta.end_pos, 13)
        self.assertEqual(finds[2].value.meta.line, 3)
        self.assertEqual(finds[2].value.meta.end_line, 4)
        self.assertEqual(finds[2].value.meta.column, 2)
        self.assertEqual(finds[2].value.meta.end_column, 2)

    def test_06_scan_backtrack_longest_prefix(self) -> None:
        ScanMatch = self._scan_match_cls()
        parser = Lark(
            r"""
            start: expr+
            expr: "(" (WORD|expr)* ")"
            %ignore /\s+/
            WORD: /\w+/
            """,
            parser="lalr",
            start="start",
        )
        text = "(a)(b) || (c)(d(e) || (f)"
        finds = list(parser.scan(text))
        self.assertEqual(
            finds,
            [
                ScanMatch((0, 6), Tree("start", [Tree("expr", ["a"]), Tree("expr", ["b"])])),
                ScanMatch((10, 13), Tree("start", [Tree("expr", ["c"])])),
                ScanMatch((15, 18), Tree("start", [Tree("expr", ["e"])])),
                ScanMatch((22, 25), Tree("start", [Tree("expr", ["f"])])),
            ],
        )

    def test_07_scan_adjacent_non_overlapping(self) -> None:
        ScanMatch = self._scan_match_cls()
        parser = Lark(
            r"""
            expr: "(" WORD ")"
            WORD: /\w+/
            """,
            parser="lalr",
            start="expr",
        )
        finds = list(parser.scan("(a)(b)(c)"))
        self.assertEqual(
            finds,
            [
                ScanMatch((0, 3), Tree("expr", ["a"])),
                ScanMatch((3, 6), Tree("expr", ["b"])),
                ScanMatch((6, 9), Tree("expr", ["c"])),
            ],
        )

    def test_08_scan_start_inside_ignored_regex_span(self) -> None:
        parser = Lark(
            r"""
            start: "a"
            %ignore /x+a/
            """,
            parser="lalr",
        )
        self.assertEqual([m.range for m in parser.scan("xxa a")], [(2, 3), (4, 5)])

    def test_09_scan_range_starts_after_ignored_prefix(self) -> None:
        parser = Lark(
            r"""
            start: A? C
            A: "a"
            C: "c"
            %ignore /ab/
            """,
            parser="lalr",
        )
        self.assertEqual([m.range for m in parser.scan("abc")], [(2, 3)])

    def test_10_scan_textslice_positive_and_negative_bounds(self) -> None:
        ScanMatch = self._scan_match_cls()
        parser = Lark(
            r"""
            expr: "(" (WORD|expr)* ")"
            %ignore /\s+/
            WORD: /\w+/
            """,
            parser="lalr",
            start="expr",
            propagate_positions=True,
        )
        text = "()\n()(a)\n(b)\n (\n) | \n(\n)"
        expected = [
            ScanMatch((5, 8), Tree("expr", ["a"])),
            ScanMatch((9, 12), Tree("expr", ["b"])),
            ScanMatch((14, 17), Tree("expr", [])),
        ]

        finds1 = list(parser.scan(TextSlice(text, 5, -1)))
        self.assertEqual(finds1, expected)
        self.assertEqual(finds1[0].value.meta.line, 2)

        finds2 = list(parser.scan(TextSlice(text, 5 - len(text), -1 + len(text))))
        self.assertEqual(finds2, expected)
        self.assertEqual(finds2[0].value.meta.line, 2)

    def test_11_scan_requires_lalr(self) -> None:
        for ptype in ("earley", "cyk"):
            grammar = 'start: "a" "b"' if ptype == "cyk" else 'start: "(" WORD ")"\nWORD: /\\w+/'
            parser = Lark(grammar, parser=ptype, start="start")
            with self.assertRaises(ConfigurationError, msg=f"parser={ptype}"):
                list(parser.scan("ab" if ptype == "cyk" else "(a)"))

    def test_12_scan_rejects_lexer_only(self) -> None:
        parser = Lark(
            r"""
            start: WORD
            WORD: /\w+/
            """,
            parser=None,
            lexer="basic",
        )
        with self.assertRaises(ConfigurationError):
            list(parser.scan("a b c"))

    def test_13_scan_validates_eagerly(self) -> None:
        parser = Lark(
            r"""
            expr: "(" WORD ")"
            WORD: /\w+/
            """,
            parser="earley",
            start="expr",
        )
        with self.assertRaises(ConfigurationError):
            parser.scan("(a)")  # Must raise immediately without iterating.

    def test_14_scan_contextual_vs_basic(self) -> None:
        grammar = r"""
        stmt: "let" NAME "=" NUMBER
        NAME: /\w+/
        NUMBER: /\d+/
        %ignore /\s+/
        """
        text = "garbage let let = 5 more"

        parser_ctx = Lark(grammar, parser="lalr", start="stmt")
        ctx_matches = list(parser_ctx.scan(text))
        self.assertEqual(len(ctx_matches), 1)
        self.assertEqual(ctx_matches[0].range, (8, 19))
        self.assertEqual(ctx_matches[0].value.children[0].value, "let")

        parser_basic = Lark(grammar, parser="lalr", start="stmt", lexer="basic")
        self.assertEqual(list(parser_basic.scan(text)), [])

    def test_15_scan_keyword_unless_basic_lexer(self) -> None:
        parser = Lark(
            r"""
            start: TRUE | NAME
            TRUE: "true"
            NAME: /[a-z]+/
            %ignore /\s+/
            """,
            parser="lalr",
            start="start",
            lexer="basic",
        )
        finds = list(parser.scan("xx true truly yy"))
        self.assertEqual([m.range for m in finds], [(0, 2), (3, 7), (8, 13), (14, 16)])
        self.assertEqual(
            [m.value.children[0].type for m in finds],
            ["NAME", "TRUE", "NAME", "NAME"],
        )

    def test_16_scan_lexer_callback_valueerror_skips_candidate(self) -> None:
        def cb(t):
            if t.value == "bad":
                raise ValueError("user-callback rejection")
            return t

        parser = Lark(
            r"""
            start: WORD+
            WORD: "bad" | "ok" | "good" | "pretty"
            %ignore /\s+/
            """,
            parser="lalr",
            lexer_callbacks={"WORD": cb},
        )
        results = list(parser.scan("bad ok bad pretty good"))
        results2 = list(parser.scan("bad ok bad pretty good bad"))
        self.assertEqual(results, results2)
        self.assertEqual([m.range for m in results], [(4, 6), (11, 22)])
        self.assertEqual(
            [" ".join(c.value for c in m.value.children) for m in results],
            ["ok", "pretty good"],
        )

    def test_17_scan_callback_dropping_positions_raises_lex_error(self) -> None:
        def cb(t):
            return Token(t.type, t.value.upper())  # drops positions

        parser = Lark(
            r"""
            start: WORD
            WORD: /\w+/
            """,
            parser="lalr",
            lexer_callbacks={"WORD": cb},
        )
        with self.assertRaises(LexError):
            list(parser.scan("hello"))

    def test_18_scan_callback_dropping_positions_on_earlier_token_raises_lex_error(self) -> None:
        def cb(t):
            if t.value == "a":
                return Token(t.type, t.value)  # drops positions
            return t

        parser = Lark(
            r"""
            start: WORD WORD
            WORD: /[ab]/
            %ignore / +/
            """,
            parser="lalr",
            lexer_callbacks={"WORD": cb},
            propagate_positions=True,
        )
        with self.assertRaises(LexError):
            list(parser.scan("a b"))

    def test_19_scan_propagates_non_valueerror_callback_exception(self) -> None:
        def cb(t):
            raise RuntimeError("programming error in callback")

        parser = Lark(
            r"""
            start: WORD
            WORD: /\w+/
            """,
            parser="lalr",
            lexer_callbacks={"WORD": cb},
        )
        with self.assertRaises(RuntimeError):
            list(parser.scan("hi"))

    def test_20_scan_does_not_swallow_configuration_error(self) -> None:
        def cb(t):
            raise ConfigurationError("config failure")

        parser = Lark(
            r"""
            start: WORD
            WORD: /\w+/
            """,
            parser="lalr",
            lexer_callbacks={"WORD": cb},
        )
        with self.assertRaises(ConfigurationError):
            list(parser.scan("hello"))

    def test_21_scan_returns_transformer_value_and_frozen_scanmatch(self) -> None:
        ScanMatch = self._scan_match_cls()
        self.assertIn("ScanMatch", lark.__all__)
        self.assertTrue(dataclasses.is_dataclass(ScanMatch))

        class T(Transformer):
            def start(self, children):
                return sum(int(c) for c in children)

        parser = Lark(
            r"""
            start: NUMBER+
            NUMBER: /\d+/
            %ignore /\s+/
            """,
            parser="lalr",
            transformer=T(),
        )
        (match,) = parser.scan("1 2 3")
        self.assertEqual(match.range, (0, 5))
        self.assertEqual(match.value, 6)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            match.range = (0, 1)  # type: ignore[misc]

    def test_22_scan_allows_non_deepcopyable_transformer(self) -> None:
        class NoCopy:
            def __init__(self, v):
                self.v = v

            def __deepcopy__(self, memo):
                raise TypeError("not deepcopyable")

            def __eq__(self, other):
                return isinstance(other, NoCopy) and self.v == other.v

            def __hash__(self):
                return hash(self.v)

        class T(Transformer):
            def A(self, t):
                return NoCopy(t.value)

        parser = Lark(
            r"""
            start: A+
            A: "a"
            """,
            parser="lalr",
            transformer=T(),
        )
        results = list(parser.scan("aa"))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].range, (0, 2))
        self.assertEqual(results[0].value.children, [NoCopy("a"), NoCopy("a")])

    def test_23_scan_bytes(self) -> None:
        ScanMatch = self._scan_match_cls()
        parser = Lark(
            r"""
            expr: "(" (WORD|expr)* ")"
            %ignore / +/
            WORD: /\w+/
            """,
            parser="lalr",
            start="expr",
            use_bytes=True,
        )
        finds = list(parser.scan(b"|() | (a) | ((x)) |"))
        self.assertEqual(
            finds,
            [
                ScanMatch((1, 3), Tree("expr", [])),
                ScanMatch((6, 9), Tree("expr", [Token("WORD", b"a")])),
                ScanMatch((12, 17), Tree("expr", [Tree("expr", [Token("WORD", b"x")])])),
            ],
        )

    def test_24_scan_multiple_start(self) -> None:
        ScanMatch = self._scan_match_cls()
        parser = Lark(
            r"""
            a: "(" WORD ")"
            b: "[" WORD "]"
            WORD: /\w+/
            %ignore /\s+/
            """,
            parser="lalr",
            start=["a", "b"],
        )
        with self.assertRaises(ConfigurationError):
            parser.scan("(x) [y]")

        self.assertEqual(
            list(parser.scan("(x) [y]", start="a")),
            [ScanMatch((0, 3), Tree("a", ["x"]))],
        )
        self.assertEqual(
            list(parser.scan("(x) [y]", start="b")),
            [ScanMatch((4, 7), Tree("b", ["y"]))],
        )

    def test_25_scan_rejects_postlex(self) -> None:
        class MyIndenter(Indenter):
            NL_type = "_NL"
            OPEN_PAREN_types = []
            CLOSE_PAREN_types = []
            INDENT_type = "_INDENT"
            DEDENT_type = "_DEDENT"
            tab_len = 4

        parser = Lark(
            r"""
            start: NAME _NL+
            NAME: /\w+/
            _NL: /(\r?\n)+/
            %declare _INDENT _DEDENT
            """,
            parser="lalr",
            postlex=MyIndenter(),
        )
        parser.parse("hi\n")
        with self.assertRaises(ConfigurationError) as cm:
            parser.scan("hi\n")
        self.assertIn("postlex", str(cm.exception).lower())

    def test_26_scan_rejects_custom_lexer(self) -> None:
        parser = Lark('start: "a"+', parser="lalr", lexer=_DummyCustomLexer)
        with self.assertRaises(ConfigurationError):
            parser.scan("aa")

    def test_27_standalone_parser_scan(self) -> None:
        code_buf = StringIO()
        standalone.gen_standalone(Lark('start: "a"+', parser="lalr"), out=code_buf)
        context: dict = {"__doc__": None, "__name__": "test_standalone_scan"}
        exec(compile(code_buf.getvalue(), "<standalone>", "exec", dont_inherit=True), context)
        parser = context["Lark_StandAlone"]()
        self.assertEqual([m.range for m in parser.scan("xxaa yy a")], [(2, 4), (8, 9)])

    def test_28_token_deepcopy_and_pickle_preserve_positions(self) -> None:
        t = Token("A", "abc", start_pos=10, line=1, column=3, end_line=2, end_column=6, end_pos=13)
        copies = [copy.deepcopy(t), pickle.loads(pickle.dumps(t, protocol=pickle.HIGHEST_PROTOCOL))]
        for t2 in copies:
            self.assertEqual((t2.start_pos, t2.line, t2.column), (10, 1, 3))
            self.assertEqual((t2.end_line, t2.end_column, t2.end_pos), (2, 6, 13))

    def test_29_scan_multiline_incremental_line_tracking(self) -> None:
        parser = Lark(
            r"""
            item: "{" WORD "}"
            WORD: /\w+/
            %ignore / +/
            """,
            parser="lalr",
            start="item",
            propagate_positions=True,
        )
        # 4,000 lines mixing invalid candidates ("{bad!") and valid matches ("{vN}")
        lines = []
        expected_matches = 0
        for i in range(4000):
            if i % 40 == 0:
                lines.append(f"prefix {{v{i}}} suffix")
                expected_matches += 1
            elif i % 10 == 0:
                lines.append("prefix {broken! suffix")
            else:
                lines.append("plain filler line without braces")
        text = "\n".join(lines)

        t0 = time.monotonic()
        finds = list(parser.scan(text))
        elapsed = time.monotonic() - t0

        self.assertEqual(len(finds), expected_matches)
        self.assertLess(elapsed, 5.0, f"scan() took too long ({elapsed:.2f}s); likely O(n^2) line recounting")
        last = finds[-1]
        expected_line = 3961  # 1-based line for i=3960
        self.assertEqual(last.value.meta.line, expected_line)
        self.assertEqual(last.value.meta.column, 8)
        self.assertEqual(text[last.range[0] : last.range[1]], "{v3960}")

    # ------------------------------------------------------------------
    # PASS_TO_PASS: Existing Lark contracts remain intact
    # ------------------------------------------------------------------

    def test_30_pass_to_pass_parse_textslice_and_transformer(self) -> None:
        class SumPairs(Transformer):
            def pair(self, items):
                return int(items[0]) + int(items[1])

            def start(self, items):
                return list(items)

        grammar = r"""
        start: pair+
        pair: "(" NUMBER "," NUMBER ")"
        NUMBER: /\d+/
        %ignore /\s+/
        """
        lalr_parser = Lark(grammar, parser="lalr", transformer=SumPairs())
        self.assertEqual(lalr_parser.parse("(1, 2) (10, 20)"), [3, 30])

        earley_parser = Lark(grammar, parser="earley")
        self.assertEqual(SumPairs().transform(earley_parser.parse("(1, 2) (10, 20)")), [3, 30])

        lalr_pos = Lark(grammar, parser="lalr", propagate_positions=True)
        src = "prefix\n(4, 5)\nsuffix"
        tree = lalr_pos.parse(TextSlice(src, 7, 13))
        self.assertEqual(tree.meta.line, 2)
        self.assertEqual(tree.meta.column, 1)

    def test_31_pass_to_pass_standalone_parse_and_interactive(self) -> None:
        code_buf = StringIO()
        standalone.gen_standalone(Lark('start: A+ B*\nA: "a"\nB: "b"', parser="lalr"), out=code_buf)
        context: dict = {"__doc__": None, "__name__": "test_standalone_p2p"}
        exec(compile(code_buf.getvalue(), "<standalone>", "exec", dont_inherit=True), context)
        parser = context["Lark_StandAlone"]()
        StandaloneTree = context["Tree"]
        self.assertEqual(parser.parse("aab"), StandaloneTree("start", ["a", "a", "b"]))
        ip = parser.parse_interactive()
        for ch in "aab":
            ip.feed_token(context["Token"]("A" if ch == "a" else "B", ch))
        self.assertEqual(ip.feed_eof(), StandaloneTree("start", ["a", "a", "b"]))


if __name__ == "__main__":
    unittest.main()
