"""search_codebase_concept tool — cross-file symbol, route, and pattern search."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzers import search_codebase_concept as _search_codebase_concept
from ..common.logger import get_logger
from ..models import AnalyzerError, CodebaseSearchResult

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the search_codebase_concept tool on the given server."""

    @server.tool(
        name="search_codebase_concept",
        title="Search symbols, routes, decorators, and patterns",
        description=(
            "Search all Python files in the project for a class, function, route, "
            "decorator, base class, or text pattern without needing to know the file path first.\n\n"
            "Args:\n"
            "  query: Search text (case-insensitive).\n"
            "  directory: Subdirectory to search (default: '.').\n"
            "  max_results: Maximum matches to return (default 30, max 100).\n"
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
    def search_codebase_concept(
        query: str,
        directory: str = ".",
        max_results: int = 30,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> CodebaseSearchResult | AnalyzerError:
        """Search the codebase for a symbol, route, or concept."""
        logger.info("search_codebase_concept called: query=%s dir=%s", query, directory)
        try:
            return _search_codebase_concept(
                query,
                directory=directory,
                max_results=max_results,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("search_codebase_concept unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
