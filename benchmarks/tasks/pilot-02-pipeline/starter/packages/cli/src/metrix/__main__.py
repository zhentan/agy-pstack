"""Metrix CLI entrypoint."""

from __future__ import annotations

import sys

from metrix import __version__


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--version"]:
        print(__version__)
        return 0
    print("usage: python3 -m metrix <subcommand>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
