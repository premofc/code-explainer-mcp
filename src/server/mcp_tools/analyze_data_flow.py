"""analyze_data_flow tool — variable lifecycle, type, and mutation tracking."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import analyze_data_flow as _analyze_data_flow
from ..common.logger import get_logger
from ..models import AnalyzerError, DataFlowAnalysis

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the analyze_data_flow tool on the given server."""

    @server.tool(
        name="analyze_data_flow",
        title="Track variable data flow in a function",
        description=(
            "Track every variable inside a Python function from initialization "
            "through assignments, mutations (.append, .insert, subscript writes, "
            "+=), loop bindings, and returns. Reports inferred types and whether "
            "each variable is a collection (list, dict, set, tuple).\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  function_name: Function or method name.\n"
            "  class_name: Optional class name if analyzing a method.\n"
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
    def analyze_data_flow(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> DataFlowAnalysis | AnalyzerError:
        """Analyze variable data flow inside a function."""
        logger.info("analyze_data_flow called: file=%s func=%s", file_path, function_name)
        try:
            return _analyze_data_flow(
                file_path,
                function_name,
                class_name=class_name,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("analyze_data_flow unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
