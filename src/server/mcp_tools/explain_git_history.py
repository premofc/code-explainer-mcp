"""explain_git_history tool — git commit history & caller blast radius."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzers import explain_git_history as _explain_git_history
from ..common.logger import get_logger
from ..models import AnalyzerError, GitHistoryResult

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the explain_git_history tool on the given server."""

    @server.tool(
        name="explain_git_history",
        title="Explain recent git history & caller blast radius",
        description=(
            "Show recent git commits touching a file or specific function, "
            "plus all callers in the codebase (blast radius if modified).\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  function_name: Optional function name to narrow history and compute callers.\n"
            "  class_name: Optional class name if narrowing to a method.\n"
            "  limit: Max commits to return (default 5, max 20).\n"
            "  scope_dir: Optional subproject directory.\n"
            "  project_root: Optional root override."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def explain_git_history(
        file_path: str,
        function_name: str | None = None,
        class_name: str | None = None,
        limit: int = 5,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> GitHistoryResult | AnalyzerError:
        """Return recent git history and caller blast radius."""
        logger.info("explain_git_history called: file=%s func=%s", file_path, function_name)
        try:
            return _explain_git_history(
                file_path,
                function_name=function_name,
                class_name=class_name,
                limit=limit,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("explain_git_history unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
