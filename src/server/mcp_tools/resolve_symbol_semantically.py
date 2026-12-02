"""resolve_symbol_semantically tool — Jedi-powered exact type & definition lookup."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzers import resolve_symbol_semantically as _resolve_symbol_semantically
from ..common.logger import get_logger
from ..models import AnalyzerError, SemanticResolution

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the resolve_symbol_semantically tool on the given server."""

    @server.tool(
        name="resolve_symbol_semantically",
        title="Resolve exact type and definition via Jedi",
        description=(
            "Use Jedi static analysis for compiler-grade go-to-definition, "
            "type inference, and cross-file reference counting at a specific line.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  line: 1-based line number.\n"
            "  column: Optional 0-based column offset.\n"
            "  symbol_name: Optional symbol text on that line to locate column automatically.\n"
            "  project_root: Optional root override."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def resolve_symbol_semantically(
        file_path: str,
        line: int,
        column: int | None = None,
        symbol_name: str | None = None,
        project_root: str | None = None,
    ) -> SemanticResolution | AnalyzerError:
        """Resolve a symbol's exact type and definition using Jedi."""
        logger.info("resolve_symbol_semantically called: file=%s line=%d", file_path, line)
        try:
            return _resolve_symbol_semantically(
                file_path,
                line,
                column=column,
                symbol_name=symbol_name,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("resolve_symbol_semantically unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
