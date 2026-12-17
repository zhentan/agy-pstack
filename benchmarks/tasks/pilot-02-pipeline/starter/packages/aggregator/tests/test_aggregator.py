"""Starter v1 aggregator test."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from metrix_aggregator import mean_v1


class TestAggregatorV1Starter(unittest.TestCase):
    def test_mean_v1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spool = Path(tmp) / "spool.jsonl"
            spool.write_text(
                json.dumps({"ts": "2026-12-07T10:00:00Z", "service": "api", "metric": "lat", "value": 10})
                + "\n"
                + json.dumps({"ts": "2026-12-07T10:00:10Z", "service": "api", "metric": "lat", "value": 20})
                + "\n",
                encoding="utf-8",
            )
            self.assertEqual(mean_v1(spool), {"api.lat": 15.0})


if __name__ == "__main__":
    unittest.main()
