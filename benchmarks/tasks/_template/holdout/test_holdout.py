"""Black-box holdout tests for __TASK_ID__ (NEVER copied into arm repos)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path


def target_repo() -> Path:
    return Path(os.environ.get("BENCH_REPO", os.getcwd())).resolve()


class TestHoldout(unittest.TestCase):
    def test_replace_me_with_real_black_box_holdouts(self) -> None:
        self.fail(
            f"Replace placeholder holdout tests in {Path(__file__).name} before running A/B benchmarks "
            f"(target repo: {target_repo()})."
        )


if __name__ == "__main__":
    unittest.main()
