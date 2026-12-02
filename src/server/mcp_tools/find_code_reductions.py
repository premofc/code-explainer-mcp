"""find_code_reductions tool — duplicate logic, dead code, and reuse finder."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import find_code_reductions as _find_code_reductions
from ..common.logger import get_logger
from ..models import AnalyzerError, CodeReductionReport

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the find_code_reductions tool on the given server."""

    @server.tool(
        name="find_code_reductions",
        title="Find code reduction and reuse opportunities",
        description=(
            "Scan a Python file or directory for code reduction and reuse "
            "opportunities: duplicate statement sequences across functions/files, "
            "unused imports, unused private helpers, overly long functions (>60 lines), "
            "deep nesting (>=4), and repeated string literals.\n\n"
            "Args:\n"
            "  target: File or directory path relative to project root (default: '.').\n"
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
    def find_code_reductions(
        target: str = ".",
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> CodeReductionReport | AnalyzerError:
        """Scan a file or directory for code reduction opportunities."""
        logger.info("find_code_reductions called: target=%s", target)
        try:
            return _find_code_reductions(
                target,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("find_code_reductions unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
