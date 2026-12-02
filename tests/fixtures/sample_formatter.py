"""Clean importable fixture for live tracing and walkthrough tests."""

from __future__ import annotations


def summarize_names(names: list[str]) -> str:
    """Build a comma-separated summary from a list of names."""
    items: list[str] = []
    for name in names:
        items.append(name.strip())
    return ", ".join(items)
