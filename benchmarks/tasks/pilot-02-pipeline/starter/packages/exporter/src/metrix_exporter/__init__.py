"""Metrix v1 exporter package (to be upgraded to v2 per SPEC.md)."""

from __future__ import annotations

import json
from typing import Any

__version__ = "1.0.0"


def render_json_v1(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True) + "\n"
