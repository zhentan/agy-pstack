"""Starter v1 CLI test."""

from __future__ import annotations

import unittest

import metrix


class TestCliV1Starter(unittest.TestCase):
    def test_version(self) -> None:
        self.assertEqual(metrix.__version__, "1.0.0")


if __name__ == "__main__":
    unittest.main()
