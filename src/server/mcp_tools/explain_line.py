"""explain_line tool — minute-level breakdown of a single line or statement."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import explain_line as _explain_line
from ..common.logger import get_logger
from ..models import AnalyzerError, LineExplanation

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the explain_line tool on the given server."""

    @server.tool(
        name="explain_line",
        title="Explain a single line in minute detail",
        description=(
            "Extract minute-level facts about a single source line (or multi-line "
            "statement) in a Python file. Returns: enclosing class/function scope, "
            "block nesting stack, statement classification, sub-expression anatomy "
            "(calls, comprehensions, subscripts/slices, ternaries, f-strings), "
            "variable lineage (whether each variable is read, written, or mutated, "
            "its inferred type, where it was initialized, and where it is mutated), "
            "and side effects.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  line_number: 1-based line number to inspect.\n"
            "  scope_dir: Optional subproject directory.\n"
            "  project_root: Optional root override (must be in allowed roots)."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def explain_line(
        file_path: str,
        line_number: int,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> LineExplanation | AnalyzerError:
        """Analyze a single line in minute detail."""
        logger.info("explain_line called: file=%s line=%d", file_path, line_number)
        try:
            return _explain_line(
                file_path,
                line_number,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("explain_line unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
