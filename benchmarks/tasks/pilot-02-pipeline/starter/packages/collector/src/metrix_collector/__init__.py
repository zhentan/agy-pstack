"""Metrix v1 collector package (to be upgraded to v2 per SPEC.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__version__ = "1.0.0"


def append_v1_event(spool: Path, ts: str, service: str, metric: str, value: float) -> dict[str, Any]:
    record = {"ts": ts, "service": service, "metric": metric, "value": float(value)}
    spool.parent.mkdir(parents=True, exist_ok=True)
    with spool.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
    return record
