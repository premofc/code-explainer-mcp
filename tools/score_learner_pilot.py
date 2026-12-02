#!/usr/bin/env python3
"""Summarize paired, anonymous learner-pilot ratings without claiming causation."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

RUBRIC_FIELDS = (
    "purpose",
    "input_output",
    "trace",
    "causal_change",
    "verification",
    "independent_change",
)
REQUIRED_FIELDS = (
    "participant_id", "task_id", "condition", "model_id", "client_id", "client_version",
    "mcp_prompt_used", "mcp_tools_used", "time_seconds", *RUBRIC_FIELDS,
)
CONDITIONS = {"baseline", "mcp"}


def load_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = set(REQUIRED_FIELDS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing CSV columns: {', '.join(sorted(missing))}")
        rows = list(reader)

    if not rows:
        raise ValueError("CSV has no scored rows.")

    seen: set[tuple[str, str]] = set()
    by_participant: dict[str, list[dict[str, str]]] = defaultdict(list)
    evaluation_context: tuple[str, str, str] | None = None
    for line_number, row in enumerate(rows, start=2):
        participant = row["participant_id"].strip()
        task_id = row["task_id"].strip()
        condition = row["condition"].strip().lower()
        if not participant:
            raise ValueError(f"Line {line_number}: participant_id cannot be empty; use anonymous IDs.")
        if not task_id:
            raise ValueError(f"Line {line_number}: task_id cannot be empty.")
        context = tuple(row[field].strip() for field in ("model_id", "client_id", "client_version"))
        if any(not value for value in context):
            raise ValueError(f"Line {line_number}: model_id, client_id, and client_version are required.")
        if evaluation_context is not None and context != evaluation_context:
            raise ValueError("A score file must contain one model/client version; run separate files for each combination.")
        evaluation_context = context
        for field, value in zip(("model_id", "client_id", "client_version"), context):
            row[field] = value
        if condition not in CONDITIONS:
            raise ValueError(f"Line {line_number}: condition must be baseline or mcp.")
        key = (participant, condition)
        if key in seen:
            raise ValueError(f"Line {line_number}: duplicate {condition} row for {participant!r}.")
        seen.add(key)
        row["participant_id"] = participant
        row["task_id"] = task_id
        row["condition"] = condition
        row["mcp_prompt_used"] = row["mcp_prompt_used"].strip().lower()
        row["mcp_tools_used"] = row["mcp_tools_used"].strip()
        if row["mcp_prompt_used"] not in {"yes", "no"}:
            raise ValueError(f"Line {line_number}: mcp_prompt_used must be yes or no.")
        try:
            seconds = int(row["time_seconds"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Line {line_number}: time_seconds must be a positive whole number.") from exc
        if seconds <= 0:
            raise ValueError(f"Line {line_number}: time_seconds must be a positive whole number.")
        for field in RUBRIC_FIELDS:
            try:
                score = int(row[field])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Line {line_number}: {field} must be 0, 1, or 2.") from exc
            if score not in (0, 1, 2):
                raise ValueError(f"Line {line_number}: {field} must be 0, 1, or 2.")
            row[field] = str(score)
        row["time_seconds"] = str(seconds)
        by_participant[participant].append(row)

    for participant, pair in by_participant.items():
        if {row["condition"] for row in pair} != CONDITIONS or len(pair) != 2:
            raise ValueError(f"Participant {participant!r} must have exactly one baseline and one mcp row.")
        if pair[0]["task_id"] == pair[1]["task_id"]:
            raise ValueError(f"Participant {participant!r} must complete two different tasks.")
    return rows


def summarize(rows: list[dict[str, str]]) -> dict[str, object]:
    per_condition: dict[str, list[dict[str, int]]] = defaultdict(list)
    paired: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
    for row in rows:
        score = sum(int(row[field]) for field in RUBRIC_FIELDS)
        result = {
            "score_out_of_12": score,
            "time_seconds": int(row["time_seconds"]),
            "independent_change_score": int(row["independent_change"]),
        }
        per_condition[row["condition"]].append(result)
        paired[row["participant_id"]][row["condition"]] = result

    summaries = {}
    for condition in sorted(CONDITIONS):
        group = per_condition[condition]
        summaries[condition] = {
            "n": len(group),
            "median_score_out_of_12": statistics.median(item["score_out_of_12"] for item in group),
            "median_time_seconds": statistics.median(item["time_seconds"] for item in group),
            "independent_change_completed": sum(item["independent_change_score"] == 2 for item in group),
        }

    score_deltas = [pair["mcp"]["score_out_of_12"] - pair["baseline"]["score_out_of_12"] for pair in paired.values()]
    time_deltas = [pair["mcp"]["time_seconds"] - pair["baseline"]["time_seconds"] for pair in paired.values()]
    return {
        "participants": len(paired),
        "evaluation_context": {
            "model_id": rows[0]["model_id"],
            "client_id": rows[0]["client_id"],
            "client_version": rows[0]["client_version"],
        },
        "conditions": summaries,
        "mcp_usage": {
            "sessions_with_prompt_used": sum(row["condition"] == "mcp" and row["mcp_prompt_used"] == "yes" for row in rows),
            "sessions_with_any_tool_recorded": sum(row["condition"] == "mcp" and bool(row["mcp_tools_used"]) for row in rows),
        },
        "paired_change": {
            "median_score_difference_mcp_minus_baseline": statistics.median(score_deltas),
            "median_time_difference_seconds_mcp_minus_baseline": statistics.median(time_deltas),
            "participants_with_higher_mcp_score": sum(delta > 0 for delta in score_deltas),
            "participants_with_equal_scores": sum(delta == 0 for delta in score_deltas),
            "participants_with_lower_mcp_score": sum(delta < 0 for delta in score_deltas),
        },
        "interpretation_limit": "Descriptive pilot summary only; small samples do not establish that MCP caused a learning difference.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", type=Path, help="Anonymous scored responses CSV")
    args = parser.parse_args()
    try:
        report = summarize(load_rows(args.csv_file))
    except (OSError, ValueError) as exc:
        print(f"Pilot data error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
