"""explain_symbol tool — symbol origin and usage lookup."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import explain_symbol as _explain_symbol
from ..models import AnalyzerError, SymbolInfo
from ..common.logger import get_logger

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the explain_symbol tool on the given server."""

    @server.tool(
        name="explain_symbol",
        title="Explain a symbol in a file",
        description=(
            "Determine where a symbol (function, class, variable, parameter, "
            "or imported name) comes from in a file and how it is used. Returns: "
            "the symbol kind, the line where it is defined or imported, the "
            "source module if imported (e.g. 'fastapi'), whether it is external "
            "or locally defined, and every line number where it is referenced.\n\n"
            "This tool does NOT generate explanations -- it returns structured "
            "facts. The host LLM should use these facts (especially the "
            "source_module and is_external fields) to decide whether to look up "
            "external documentation (e.g. via Context7) or explain a local "
            "definition.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  symbol_name: The name to look up (e.g. 'Depends', 'UserRepository', "
            "'get_user_service').\n"
            "  scope_dir: Optional subproject directory (e.g. 'claimcare_mirror')."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def explain_symbol(
        file_path: str,
        symbol_name: str,
        scope_dir: str | None = None,
    ) -> SymbolInfo | AnalyzerError:
        """Look up a symbol's origin and usage in a file."""
        logger.info("explain_symbol called: file=%s symbol=%s scope_dir=%s", file_path, symbol_name, scope_dir)
        try:
            result = _explain_symbol(file_path, symbol_name, scope_dir=scope_dir)
            if isinstance(result, AnalyzerError):
                logger.warning("explain_symbol returned error: %s — %s", result.error, result.message)
            else:
                logger.info("explain_symbol succeeded: kind=%s external=%s", result.kind, result.is_external)
            return result
        except Exception as exc:
            logger.exception("explain_symbol unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
