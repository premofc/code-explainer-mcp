"""generate_flow_diagram tool — Mermaid flowchart & sequence diagram generator."""

from __future__ import annotations

from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzers import generate_flow_diagram as _generate_flow_diagram
from ..common.logger import get_logger
from ..models import AnalyzerError, FlowDiagramResult

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the generate_flow_diagram tool on the given server."""

    @server.tool(
        name="generate_flow_diagram",
        title="Generate Mermaid flowchart or sequence diagram",
        description=(
            "Generate a visual Mermaid diagram for a Python function. "
            "Use diagram_kind='flowchart' for branches/loops/returns inside a single function, "
            "or diagram_kind='sequence' for cross-file call chains (Router -> Service -> Repo).\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  function_name: Function or method name.\n"
            "  class_name: Optional class name if analyzing a method.\n"
            "  diagram_kind: 'flowchart' (default) or 'sequence'.\n"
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
    def generate_flow_diagram(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        diagram_kind: Literal["flowchart", "sequence"] = "flowchart",
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> FlowDiagramResult | AnalyzerError:
        """Generate a Mermaid diagram for a function."""
        logger.info("generate_flow_diagram called: file=%s func=%s kind=%s", file_path, function_name, diagram_kind)
        try:
            return _generate_flow_diagram(
                file_path,
                function_name,
                class_name=class_name,
                diagram_kind=diagram_kind,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("generate_flow_diagram unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
