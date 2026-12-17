"""Baseline starter smoke test."""

from __future__ import annotations

import unittest

import taskledger


class TestStarterSmoke(unittest.TestCase):
    def test_package_imports(self) -> None:
        self.assertEqual(taskledger.__version__, "0.1.0")


if __name__ == "__main__":
    unittest.main()
