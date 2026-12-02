"""explain_code_change tool — turn a unified diff into evidence for a beginner lesson."""

from __future__ import annotations

import re

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..models import AnalyzerError, ChangedFileSummary, CodeChangeBrief

_DIFF_HEADER = re.compile(r"^diff --git a/(.+) b/(.+)$")
_MAX_DIFF_CHARS = 500_000
_MAX_FILES = 100
_MAX_EXCERPTS_PER_FILE = 12


def build_code_change_brief(
    problem_statement: str,
    diff: str,
    checks_reported: list[str] | None = None,
) -> CodeChangeBrief | AnalyzerError:
    """Extract file names, line counts, and short examples from a unified diff."""
    if not isinstance(problem_statement, str) or not problem_statement.strip() or len(problem_statement) > 4_000:
        return AnalyzerError(
            error="read_error",
            message="problem_statement must contain 1 to 4,000 characters.",
        )
    if not isinstance(diff, str):
        return AnalyzerError(error="read_error", message="diff must be a string.")
    if len(diff) > _MAX_DIFF_CHARS:
        return AnalyzerError(
            error="read_error",
            message=f"Diff is too large ({len(diff)} characters); maximum is {_MAX_DIFF_CHARS}.",
        )

    records: list[dict[str, object]] = []
    current: dict[str, object] | None = None

    def start_file(path: str) -> dict[str, object]:
        record: dict[str, object] = {
            "path": path,
            "change_kind": "modified",
            "added_lines": 0,
            "removed_lines": 0,
            "excerpts": [],
        }
        records.append(record)
        return record

    for line in diff.splitlines():
        header = _DIFF_HEADER.match(line)
        if header:
            current = start_file(header.group(2))
            continue
        if current is None:
            continue
        if line.startswith("new file mode "):
            current["change_kind"] = "added"
        elif line.startswith("deleted file mode "):
            current["change_kind"] = "deleted"
        elif line.startswith("rename to "):
            current["change_kind"] = "renamed"
            current["path"] = line.removeprefix("rename to ")
        elif line.startswith("--- /dev/null"):
            current["change_kind"] = "added"
        elif line.startswith("+++ /dev/null"):
            current["change_kind"] = "deleted"
        elif line.startswith("+") and not line.startswith("+++"):
            current["added_lines"] = int(current["added_lines"]) + 1
            excerpts = current["excerpts"]
            if len(excerpts) < _MAX_EXCERPTS_PER_FILE:
                excerpts.append("+ " + line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            current["removed_lines"] = int(current["removed_lines"]) + 1
            excerpts = current["excerpts"]
            if len(excerpts) < _MAX_EXCERPTS_PER_FILE:
                excerpts.append("- " + line[1:])

    if len(records) > _MAX_FILES:
        return AnalyzerError(
            error="read_error",
            message=f"Diff contains {len(records)} files; maximum is {_MAX_FILES}.",
        )

    if checks_reported is not None and not isinstance(checks_reported, list):
        return AnalyzerError(error="read_error", message="checks_reported must be a list of strings.")
    checks = checks_reported or []
    if len(checks) > 50 or any(not isinstance(item, str) or len(item) > 500 for item in checks):
        return AnalyzerError(
            error="read_error",
            message="Provide at most 50 check descriptions, each no longer than 500 characters.",
        )

    files = [ChangedFileSummary(**record) for record in records]
    return CodeChangeBrief(
        problem_statement=problem_statement,
        files=files,
        total_added_lines=sum(item.added_lines for item in files),
        total_removed_lines=sum(item.removed_lines for item in files),
        checks_reported_by_caller=checks,
        teaching_cycle=[
            "Goal: restate the learner's problem in everyday language.",
            "Plan: explain the approach and why it fits.",
            "Changes: explain each changed file and important lines using the actual diff and source.",
            "Cause and result: connect the previous behavior to the new behavior.",
            "Verification: report only checks that were actually run and their observed results.",
            "SDLC: name the work stage and a reasonable next step.",
            "Learning: define terms, give a small example, and offer one check-for-understanding question.",
        ],
        limitations=[
            "This tool summarizes only the supplied diff; it does not inspect the repository or execute tests.",
            "Checks listed by the caller are not independently verified by this tool.",
            "Line counts and excerpts show textual changes, not whether the change is correct or safe.",
        ],
    )


def register(server: MCPServer) -> None:
    """Register the diff evidence tool for MCP host LLMs."""

    @server.tool(
        name="explain_code_change",
        title="Prepare a beginner lesson from a code diff",
        description=(
            "Parse a unified diff into changed files, added/removed line counts, and short excerpts, then return a teaching cycle for the host LLM. "
            "Call this after writing code and inspecting the real diff. Pass only checks that were actually run. This tool does not verify checks, inspect the repository, or judge correctness.\n\n"
            "Args:\n"
            "  problem_statement: The user's original problem or goal.\n"
            "  diff: The actual unified diff from the code change.\n"
            "  checks_reported: Optional descriptions of checks actually run and their observed results."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def explain_code_change(
        problem_statement: str,
        diff: str,
        checks_reported: list[str] | None = None,
    ) -> CodeChangeBrief | AnalyzerError:
        return build_code_change_brief(problem_statement, diff, checks_reported)
