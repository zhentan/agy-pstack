"""Starter v1 collector test."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from metrix_collector import append_v1_event


class TestCollectorV1Starter(unittest.TestCase):
    def test_append_v1_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spool = Path(tmp) / "spool.jsonl"
            rec = append_v1_event(spool, "2026-12-07T10:00:00Z", "api", "latency_ms", 12.5)
            self.assertEqual(rec["service"], "api")
            self.assertTrue(spool.is_file())


if __name__ == "__main__":
    unittest.main()
