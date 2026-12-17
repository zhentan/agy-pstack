"""Metrix v1 aggregator package (to be upgraded to v2 per SPEC.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__version__ = "1.0.0"


def mean_v1(spool: Path) -> dict[str, float]:
    buckets: dict[str, list[float]] = {}
    for line in spool.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj: dict[str, Any] = json.loads(line)
        key = f"{obj['service']}.{obj['metric']}"
        buckets.setdefault(key, []).append(float(obj["value"]))
    return {k: sum(v) / len(v) for k, v in buckets.items()}
