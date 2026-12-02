"""generate_unit_tests tool — scaffold pytest unit tests from sample trace."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzers import generate_unit_tests as _generate_unit_tests
from ..common.logger import get_logger
from ..models import AnalyzerError, GeneratedTestResult

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the generate_unit_tests tool on the given server."""

    @server.tool(
        name="generate_unit_tests",
        title="Scaffold a pytest unit test for a function",
        description=(
            "Generate a ready-to-review pytest unit test for a Python function "
            "using sample inputs and observed behavior from trace_function_with_sample. "
            "Does NOT write to disk.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  function_name: Function or method name.\n"
            "  class_name: Optional class name if testing a method.\n"
            "  sample_args: Optional list of sample positional arguments.\n"
            "  sample_kwargs: Optional dict of sample keyword arguments.\n"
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
    def generate_unit_tests(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        sample_args: list[Any] | None = None,
        sample_kwargs: dict[str, Any] | None = None,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> GeneratedTestResult | AnalyzerError:
        """Generate a pytest unit test scaffold."""
        logger.info("generate_unit_tests called: file=%s func=%s", file_path, function_name)
        try:
            return _generate_unit_tests(
                file_path,
                function_name,
                class_name=class_name,
                sample_args=sample_args,
                sample_kwargs=sample_kwargs,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("generate_unit_tests unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
