"""get_execution_flow tool — heuristic cross-file call chain tracing."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import get_execution_flow as _get_execution_flow
from ..models import AnalyzerError, ExecutionFlow
from ..common.logger import get_logger

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the get_execution_flow tool on the given server."""

    @server.tool(
        name="get_execution_flow",
        title="Trace a function's call chain",
        description=(
            "Heuristically trace the call chain starting from a function, "
            "following calls across files in the project. Returns an ordered "
            "list of steps: each step shows the file, function, line, and the "
            "call that leads to the next step. Calls that cannot be resolved "
            "statically (external libraries, dynamic dispatch, FastAPI Depends) "
            "are listed as unresolved.\n\n"
            "This is a HEURISTIC trace, not ground truth. Python's dynamic "
            "dispatch means some calls cannot be resolved. The host LLM should "
            "present this as a likely flow, noting any unresolved calls.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file containing the entry function.\n"
            "  function_name: Name of the function to start tracing from.\n"
            "  class_name: If the entry function is a method, its class. Optional.\n"
            "  scope_dir: Optional subproject directory (e.g. 'claimcare_mirror')."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def get_execution_flow(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        scope_dir: str | None = None,
    ) -> ExecutionFlow | AnalyzerError:
        """Trace a call chain from a function across the project."""
        logger.info("get_execution_flow called: file=%s func=%s class=%s scope_dir=%s", file_path, function_name, class_name, scope_dir)
        try:
            result = _get_execution_flow(file_path, function_name, class_name=class_name, scope_dir=scope_dir)
            if isinstance(result, AnalyzerError):
                logger.warning("get_execution_flow returned error: %s — %s", result.error, result.message)
            else:
                logger.info(
                    "get_execution_flow succeeded: %d steps, %d unresolved",
                    len(result.steps),
                    len(result.unresolved_calls),
                )
            return result
        except Exception as exc:
            logger.exception("get_execution_flow unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
