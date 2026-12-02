"""explain_api_endpoint tool — FastAPI route & Depends() end-to-end tracer."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzers import explain_api_endpoint as _explain_api_endpoint
from ..common.logger import get_logger
from ..models import AnalyzerError, EndpointExplanation

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the explain_api_endpoint tool on the given server."""

    @server.tool(
        name="explain_api_endpoint",
        title="Trace an API endpoint including Depends() chains",
        description=(
            "Analyze a FastAPI/APIRouter endpoint by handler name or route path "
            "(e.g. '/users/{user_id}'). Extracts HTTP method, path, request params, "
            "response model, HTTP status codes, unwrapped Depends() dependency chain, "
            "and cross-file execution steps.\n\n"
            "Args:\n"
            "  file_path: Path to the router .py file.\n"
            "  route_or_function: Route path substring or handler function name.\n"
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
    def explain_api_endpoint(
        file_path: str,
        route_or_function: str,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> EndpointExplanation | AnalyzerError:
        """Trace an API endpoint end-to-end."""
        logger.info("explain_api_endpoint called: file=%s target=%s", file_path, route_or_function)
        try:
            return _explain_api_endpoint(
                file_path,
                route_or_function,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("explain_api_endpoint unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
