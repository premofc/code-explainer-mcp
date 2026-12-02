import csv

import pytest

from tools.score_learner_pilot import load_rows, summarize
from tools.create_learner_pilot_assignments import create_assignments


FIELDS = [
    "participant_id", "task_id", "condition", "model_id", "client_id", "client_version",
    "mcp_prompt_used", "mcp_tools_used", "time_seconds",
    "purpose", "input_output", "trace", "causal_change", "verification", "independent_change",
]


def write_scores(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def score_row(participant, task, condition, score, seconds):
    return {
        "participant_id": participant,
        "task_id": task,
        "condition": condition,
        "model_id": "model-test",
        "client_id": "client-test",
        "client_version": "1.0",
        "mcp_prompt_used": "yes" if condition == "mcp" else "no",
        "mcp_tools_used": "walkthrough_function" if condition == "mcp" else "",
        "time_seconds": str(seconds),
        **{field: str(score) for field in FIELDS[9:]},
    }


def test_pilot_summarizes_paired_scores_without_causal_claim(tmp_path):
    path = tmp_path / "scores.csv"
    write_scores(path, [
        score_row("anon-01", "A", "baseline", 1, 600),
        score_row("anon-01", "B", "mcp", 2, 540),
        score_row("anon-02", "B", "baseline", 1, 610),
        score_row("anon-02", "A", "mcp", 1, 650),
    ])

    report = summarize(load_rows(path))

    assert report["participants"] == 2
    assert report["evaluation_context"]["model_id"] == "model-test"
    assert report["mcp_usage"]["sessions_with_any_tool_recorded"] == 2
    assert report["conditions"]["baseline"]["median_score_out_of_12"] == 6
    assert report["paired_change"]["participants_with_higher_mcp_score"] == 1
    assert report["paired_change"]["participants_with_equal_scores"] == 1
    assert "do not establish" in report["interpretation_limit"]


def test_pilot_rejects_incomplete_pairs(tmp_path):
    path = tmp_path / "scores.csv"
    write_scores(path, [score_row("anon-01", "A", "mcp", 2, 500)])

    with pytest.raises(ValueError, match="exactly one baseline and one mcp"):
        load_rows(path)


def test_pilot_rejects_scores_outside_rubric(tmp_path):
    path = tmp_path / "scores.csv"
    write_scores(path, [
        score_row("anon-01", "A", "baseline", 1, 600),
        score_row("anon-01", "B", "mcp", 3, 540),
    ])

    with pytest.raises(ValueError, match="must be 0, 1, or 2"):
        load_rows(path)


def test_assignments_balance_task_condition_and_order_and_are_reproducible():
    assignments = create_assignments(12, seed=7)
    assert assignments == create_assignments(12, seed=7)
    assert len(assignments) == 12
    assert {row["participant_id"] for row in assignments} == {f"anon-{i:03}" for i in range(1, 13)}
    assert {row["first_condition"] for row in assignments} == {"baseline", "mcp"}
    assert sum(row["first_condition"] == "mcp" for row in assignments) == 6
    assert sum(row["first_task"] == "A" for row in assignments) == 6


def test_assignments_reject_invalid_participant_count():
    with pytest.raises(ValueError, match="between 1 and 500"):
        create_assignments(0)
