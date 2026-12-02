"""analyze_broken_file tool — syntax-error-tolerant parsing via tree-sitter-python."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzers import analyze_broken_file as _analyze_broken_file
from ..common.logger import get_logger
from ..models import AnalyzerError, BrokenFileAnalysis

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the analyze_broken_file tool on the given server."""

    @server.tool(
        name="analyze_broken_file",
        title="Analyze a Python file even with syntax errors",
        description=(
            "Use tree-sitter-python to extract classes, functions, imports, and "
            "exact syntax error locations from a Python file even when ast.parse() fails mid-edit.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  project_root: Optional root override."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def analyze_broken_file(
        file_path: str,
        project_root: str | None = None,
    ) -> BrokenFileAnalysis | AnalyzerError:
        """Analyze a Python file tolerantly using tree-sitter."""
        logger.info("analyze_broken_file called: file=%s", file_path)
        try:
            return _analyze_broken_file(file_path, project_root_override=project_root)
        except Exception as exc:
            logger.exception("analyze_broken_file unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
