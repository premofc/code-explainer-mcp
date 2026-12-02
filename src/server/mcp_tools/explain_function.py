"""explain_function tool — line-by-line function fact extraction."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import explain_function as _explain_function
from ..models import AnalyzerError, FunctionExplanation
from ..common.logger import get_logger

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the explain_function tool on the given server."""

    @server.tool(
        name="explain_function",
        title="Explain a Python function",
        description=(
            "Extract deterministic facts about a Python function so the host "
            "LLM can explain it line-by-line. Returns: the function signature "
            "(parameters, return type, decorators, async status, docstring), a "
            "line-by-line classification of every statement in the body (what "
            "each line IS and what it does, with calls and references), all "
            "external calls with their import source resolved, every place in "
            "the project that calls this function, and simplification hints "
            "with concrete replacement code.\n\n"
            "This tool does NOT generate explanations -- it returns structured "
            "facts. The host LLM should turn these facts into a plain-English, "
            "line-by-line explanation covering: what each line does and why, "
            "the overall purpose of the function, where it is called from, and "
            "how the code could be simplified.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file (relative to project root or "
            "absolute within the root).\n"
            "  function_name: Name of the function or method to analyze.\n"
            "  class_name: If the function is a method, the class that defines "
            "it (to disambiguate when the same method name exists in multiple "
            "classes). Optional.\n"
            "  scope_dir: Optional subproject directory (e.g. 'claimcare_mirror')."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def explain_function(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        scope_dir: str | None = None,
    ) -> FunctionExplanation | AnalyzerError:
        """Analyze a Python function and return structured facts for the LLM."""
        logger.info("explain_function called: file=%s func=%s class=%s scope_dir=%s", file_path, function_name, class_name, scope_dir)
        try:
            result = _explain_function(file_path, function_name, class_name=class_name, scope_dir=scope_dir)
            if isinstance(result, AnalyzerError):
                logger.warning("explain_function returned error: %s — %s", result.error, result.message)
            else:
                logger.info("explain_function succeeded: %s lines analyzed", len(result.lines))
            return result
        except Exception as exc:
            logger.exception("explain_function unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
