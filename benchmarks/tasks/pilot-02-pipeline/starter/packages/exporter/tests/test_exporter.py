"""Starter v1 exporter test."""

from __future__ import annotations

import unittest

from metrix_exporter import render_json_v1


class TestExporterV1Starter(unittest.TestCase):
    def test_render_json_v1(self) -> None:
        self.assertEqual(render_json_v1({"b": 2, "a": 1}), '{"a": 1, "b": 2}\n')


if __name__ == "__main__":
    unittest.main()
