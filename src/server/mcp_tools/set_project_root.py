"""set_project_root tool — dynamically switch the active project root at runtime."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..common.logger import get_logger
from ..common.security import PathError, set_active_root
from ..models import AnalyzerError, ProjectRootStatus

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the set_project_root tool on the given server."""

    @server.tool(
        name="set_project_root",
        title="Switch active project root dynamically",
        description=(
            "Dynamically switch the active project root directory for all subsequent "
            "codeanalyser tools when moving to a different repository or folder. "
            "Disabled only if CODEANALYSER_ALLOW_DYNAMIC_ROOT=0.\n\n"
            "Args:\n"
            "  path: Absolute or user-home-relative path to the new project directory."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def set_project_root(path: str) -> ProjectRootStatus | AnalyzerError:
        """Switch the active project root dynamically."""
        logger.info("set_project_root called: path=%s", path)
        try:
            prev, active = set_active_root(path)
            logger.info("Active project root switched: %s -> %s", prev, active)
            return ProjectRootStatus(
                previous_root=str(prev),
                active_root=str(active),
                message=f"Active project root switched to {active}",
            )
        except PathError as exc:
            logger.warning("set_project_root rejected: %s", exc)
            return AnalyzerError(error="outside_project_root", message=str(exc))
        except Exception as exc:
            logger.exception("set_project_root unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
