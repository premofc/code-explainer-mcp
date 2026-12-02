"""get_repo_map_compact tool — token-budgeted PageRank repository skeleton."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzers import get_repo_map_compact as _get_repo_map_compact
from ..common.logger import get_logger
from ..models import AnalyzerError, CompactRepoMap

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the get_repo_map_compact tool on the given server."""

    @server.tool(
        name="get_repo_map_compact",
        title="Generate token-budgeted PageRank repo map",
        description=(
            "Build a compact, token-budgeted skeleton of the codebase using the "
            "persistent SQLite symbol/call-graph index and PageRank centrality so the "
            "most-referenced files and signatures appear first.\n\n"
            "Args:\n"
            "  max_tokens: Approximate token budget for compact_text (default 1500).\n"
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
    def get_repo_map_compact(
        max_tokens: int = 1500,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> CompactRepoMap | AnalyzerError:
        """Return a token-budgeted PageRank repo map."""
        logger.info("get_repo_map_compact called: max_tokens=%d scope_dir=%s", max_tokens, scope_dir)
        try:
            return _get_repo_map_compact(
                max_tokens=max_tokens,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("get_repo_map_compact unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
