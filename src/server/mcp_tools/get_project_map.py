"""get_project_map tool — project architecture, classifications, and missing internal dependencies."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import get_project_map as _get_project_map
from ..models import AnalyzerError, ProjectMap
from ..common.logger import get_logger

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the get_project_map tool on the given server."""

    @server.tool(
        name="get_project_map",
        title="Map project architecture and missing dependencies",
        description=(
            "Scan a project or subproject directory (e.g. 'claimcare_mirror') and produce an "
            "architectural map. Returns: list of files with line counts, class/function counts, "
            "classification (service, repository, mcp_tool, script, model, schema, test, config, etc.), "
            "categorized internal and external imports, a summary count of architecture roles, and "
            "a report of missing internal imports (modules referenced by internal imports that do not "
            "exist on disk — critical when evaluating mirrored or partially ported codebases).\n\n"
            "This tool does NOT generate explanations -- it returns structured facts. "
            "The host LLM should turn this into a concise architectural breakdown, highlighting "
            "the core layers and any gaps or missing files in the codebase.\n\n"
            "Args:\n"
            "  directory: Directory to map relative to project root (default: '.').\n"
            "  scope_dir: Optional subproject directory (e.g. 'claimcare_mirror') to focus on."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def get_project_map(
        directory: str = ".",
        scope_dir: str | None = None,
    ) -> ProjectMap | AnalyzerError:
        """Map project architecture and missing dependencies."""
        logger.info("get_project_map called: directory=%s scope_dir=%s", directory, scope_dir)
        try:
            result = _get_project_map(directory, scope_dir=scope_dir)
            if isinstance(result, AnalyzerError):
                logger.warning("get_project_map returned error: %s — %s", result.error, result.message)
            else:
                logger.info(
                    "get_project_map succeeded: %d files, %d missing imports",
                    result.total_files,
                    len(result.missing_internal_imports),
                )
            return result
        except Exception as exc:
            logger.exception("get_project_map unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
