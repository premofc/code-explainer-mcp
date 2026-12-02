"""explain_class tool — structural class fact extraction."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import explain_class as _explain_class
from ..models import AnalyzerError, ClassExplanation
from ..common.logger import get_logger

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the explain_class tool on the given server."""

    @server.tool(
        name="explain_class",
        title="Explain a Python class",
        description=(
            "Extract detailed structural facts about a Python class definition. "
            "Returns: base classes, decorators (e.g. @dataclass, @router), whether "
            "it is a dataclass, Pydantic model, or Protocol, all class/instance "
            "attributes with annotations and defaults, all methods with signatures, "
            "dependency injection parameters from __init__, project-wide callers/instantiations, "
            "and the exact class source code.\n\n"
            "This tool does NOT generate explanations -- it returns structured facts. "
            "The host LLM should turn these facts into a clear explanation of what the class "
            "represents, its fields, its role in the architecture, and how other services use it.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file containing the class.\n"
            "  class_name: Name of the class to analyze.\n"
            "  scope_dir: Optional subproject directory (e.g. 'claimcare_mirror')."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def explain_class(
        file_path: str,
        class_name: str,
        scope_dir: str | None = None,
    ) -> ClassExplanation | AnalyzerError:
        """Analyze a Python class and return structured facts for the LLM."""
        logger.info("explain_class called: file=%s class=%s scope_dir=%s", file_path, class_name, scope_dir)
        try:
            result = _explain_class(file_path, class_name, scope_dir=scope_dir)
            if isinstance(result, AnalyzerError):
                logger.warning("explain_class returned error: %s — %s", result.error, result.message)
            else:
                logger.info(
                    "explain_class succeeded: %s methods, %s attributes",
                    len(result.methods),
                    len(result.attributes),
                )
            return result
        except Exception as exc:
            logger.exception("explain_class unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
