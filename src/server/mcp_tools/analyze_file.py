"""analyze_file tool — whole-file structured summary."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import analyze_file as _analyze_file
from ..models import AnalyzerError, FileAnalysis
from ..common.logger import get_logger

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the analyze_file tool on the given server."""

    @server.tool(
        name="analyze_file",
        title="Analyze a Python file",
        description=(
            "Extract a structured summary of an entire Python file. Returns: "
            "all imports (with modules), all classes (with their methods, bases, "
            "decorators, docstrings), all top-level functions, a rule-based "
            "classification of what kind of file this is (FastAPI router, "
            "SQLAlchemy model, Pydantic schema, test, service, repository, etc.) "
            "with the evidence that drove the classification, and the module "
            "docstring.\n\n"
            "This tool does NOT generate explanations -- it returns structured "
            "facts. The host LLM should turn these facts into an overview of the "
            "file's purpose and structure.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file (relative to project root or "
            "absolute within the root).\n"
            "  scope_dir: Optional subproject directory (e.g. 'claimcare_mirror')."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def analyze_file(
        file_path: str,
        scope_dir: str | None = None,
    ) -> FileAnalysis | AnalyzerError:
        """Analyze a Python file and return a structured summary."""
        logger.info("analyze_file called: file=%s scope_dir=%s", file_path, scope_dir)
        try:
            result = _analyze_file(file_path, scope_dir=scope_dir)
            if isinstance(result, AnalyzerError):
                logger.warning("analyze_file returned error: %s — %s", result.error, result.message)
            else:
                logger.info(
                    "analyze_file succeeded: %d imports, %d classes, %d functions, classified as %s",
                    len(result.imports),
                    len(result.classes),
                    len(result.functions),
                    result.classification.kind,
                )
            return result
        except Exception as exc:
            logger.exception("analyze_file unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
