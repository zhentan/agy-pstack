#!/usr/bin/env python3
"""Check whether a benchmark arm conversation tree has truly finished (immune to swarm_wait)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from lib.common import discover_conversation_tree


def inspect_transcript_tail(cid: str, brain_dir: Path | None = None) -> dict[str, Any]:
    root = brain_dir or (Path.home() / ".gemini" / "antigravity" / "brain")
    transcript = root / cid / ".system_generated" / "logs" / "transcript.jsonl"
    if not transcript.is_file():
        return {"exists": False}
    lines = [ln for ln in transcript.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if not lines:
        return {"exists": True, "lines": 0}
    last = json.loads(lines[-1])
    tool_calls = last.get("tool_calls") or []
    tool_names = [tc.get("name") for tc in tool_calls if isinstance(tc, dict)]
    text = last.get("content") or last.get("response") or last.get("text") or last.get("message") or ""
    if isinstance(text, dict):
        text = json.dumps(text)
    return {
        "exists": True,
        "lines": len(lines),
        "last_type": last.get("type"),
        "last_step": last.get("step_index"),
        "created_at": last.get("created_at"),
        "tool_calls": tool_names,
        "text_preview": str(text)[:220].replace("\n", " "),
    }


def check_arm_status(
    root_id: str,
    *,
    ls_address: str | None = None,
    csrf_token: str | None = None,
    brain_dir: Path | None = None,
) -> dict[str, Any]:
    addr = ls_address or os.environ["ANTIGRAVITY_LS_ADDRESS"]
    csrf = csrf_token or os.environ["ANTIGRAVITY_CSRF_TOKEN"]
    tree = discover_conversation_tree(root_id, addr, csrf)
    all_idle = bool(tree) and all(c.get("run_state") == "RUN_STATE_IDLE" for c in tree)
    root_tail = inspect_transcript_tail(root_id, brain_dir=brain_dir)
    truly_done = (
        all_idle
        and root_tail.get("last_type") == "PLANNER_RESPONSE"
        and len(root_tail.get("tool_calls") or []) == 0
    )
    return {
        "root_id": root_id,
        "tree_size": len(tree),
        "all_idle": all_idle,
        "truly_done": truly_done,
        "states": {c["id"][:8]: c.get("run_state", "") for c in tree},
        "root_tail": root_tail,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Poll completion status of one benchmark arm.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--conversation-id", help="Root conversation ID.")
    group.add_argument("--launch-json", type=Path, help="Path to launch.json written by launch_arm.py.")
    parser.add_argument("--brain-dir", type=Path, default=None)
    parser.add_argument(
        "--exit-code",
        action="store_true",
        help="Exit 2 while still running and 0 only when truly_done is true.",
    )
    args = parser.parse_args(argv)

    root_id = args.conversation_id
    if args.launch_json:
        root_id = json.loads(args.launch_json.read_text(encoding="utf-8"))["conversation_id"]

    status = check_arm_status(root_id, brain_dir=args.brain_dir)
    print(json.dumps(status, indent=2, sort_keys=True))
    if args.exit_code and not status["truly_done"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
