#!/usr/bin/env python3
"""Create anonymous, balanced task/condition order for the beginner pilot."""

from __future__ import annotations

import argparse
import csv
import random
import sys

PATTERNS = (
    ("A", "baseline", "B", "mcp"),
    ("B", "baseline", "A", "mcp"),
    ("A", "mcp", "B", "baseline"),
    ("B", "mcp", "A", "baseline"),
)


def create_assignments(participants: int, seed: int | None = None) -> list[dict[str, str]]:
    if participants < 1 or participants > 500:
        raise ValueError("participants must be between 1 and 500.")
    rng = random.Random(seed)
    patterns = list(PATTERNS) * (participants // len(PATTERNS))
    patterns.extend(rng.sample(PATTERNS, participants % len(PATTERNS)))
    rng.shuffle(patterns)
    return [
        {
            "participant_id": f"anon-{index:03}",
            "first_task": pattern[0],
            "first_condition": pattern[1],
            "second_task": pattern[2],
            "second_condition": pattern[3],
        }
        for index, pattern in enumerate(patterns, start=1)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("participants", type=int, help="Number of anonymous learner IDs to prepare (1–500)")
    parser.add_argument("--seed", type=int, help="Optional seed to reproduce the assignment order")
    args = parser.parse_args()
    try:
        rows = create_assignments(args.participants, args.seed)
    except ValueError as exc:
        parser.error(str(exc))
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
