"""MCP server for the codeanalyser project.

Creates and runs the MCP server with all tools registered. Designed for
stdio transport, which is what Devin CLI uses for local MCP servers.

Architecture: this server only extracts deterministic facts from Python
source code using ``ast``. It does NOT call any LLM. The host LLM (Devin)
receives the structured facts and produces the plain-English explanation.
"""

from __future__ import annotations

import argparse
import os

from mcp.server.mcpserver import MCPServer

from .analyzer import analyze_file as _analyze_file
from .analyzers import get_repo_map_compact as _get_repo_map_compact
from .common.logger import setup_logger
from .mcp_tools import (
    register_add_error_handling,
    register_analyze_broken_file,
    register_analyze_data_flow,
    register_analyze_file,
    register_explain_api_endpoint,
    register_explain_class,
    register_explain_function,
    register_explain_git_history,
    register_explain_line,
    register_explain_symbol,
    register_find_code_reductions,
    register_generate_flow_diagram,
    register_generate_unit_tests,
    register_get_execution_flow,
    register_get_project_map,
    register_get_repo_map_compact,
    register_resolve_symbol_semantically,
    register_search_codebase_concept,
    register_set_project_root,
    register_trace_function_with_sample,
    register_walkthrough_function,
)


def create_server() -> MCPServer:
    """Build and return the MCP server with all tools registered."""
    logger = setup_logger()
    logger.info("Creating codeanalyser MCP server")

    server = MCPServer("codeanalyser")

    # Register each tool from its dedicated module.
    register_explain_function(server)
    register_explain_class(server)
    register_analyze_file(server)
    register_explain_symbol(server)
    register_get_execution_flow(server)
    register_get_project_map(server)
    register_add_error_handling(server)
    register_explain_line(server)
    register_analyze_data_flow(server)
    register_trace_function_with_sample(server)
    register_find_code_reductions(server)
    register_walkthrough_function(server)
    register_generate_flow_diagram(server)
    register_explain_api_endpoint(server)
    register_search_codebase_concept(server)
    register_explain_git_history(server)
    register_generate_unit_tests(server)
    register_resolve_symbol_semantically(server)
    register_analyze_broken_file(server)
    register_get_repo_map_compact(server)
    register_set_project_root(server)

    @server.resource(
        "codeanalyser://project-map",
        name="project_map",
        title="Compact PageRank Project Map",
        description="Token-budgeted skeleton of the most-referenced files and symbols in the project.",
        mime_type="text/plain",
    )
    def project_map_resource() -> str:
        res = _get_repo_map_compact(max_tokens=1500)
        return res.compact_text if hasattr(res, "compact_text") else res.model_dump_json(indent=2)

    @server.resource(
        "codeanalyser://file/{file_path}",
        name="file_analysis",
        title="Python File Analysis",
        description="Structured JSON summary of a Python file (imports, classes, functions, classification).",
        mime_type="application/json",
    )
    def file_analysis_resource(file_path: str) -> str:
        return _analyze_file(file_path).model_dump_json(indent=2)

    @server.prompt(
        name="explain_simply",
        title="Explain code in plain English with sample data",
        description="Guide the LLM to explain any function or file in beginner-friendly, non-technical language with real sample data and full sub-function flow.",
    )
    def explain_simply(file_path: str, function_name: str = "") -> str:
        """Return a teaching prompt that enforces plain-English, example-driven explanations."""
        target = f"function `{function_name}` in `{file_path}`" if function_name else f"file `{file_path}`"
        return (
            f"Explain {target} for someone with basic or no coding background.\n"
            "1. Call `walkthrough_function` (or `analyze_file` for a whole file) first.\n"
            "2. Start with the real-world business use case and where it is called from.\n"
            "3. Explain what each variable holds in plain English (e.g. 'an ordered list', 'a lookup table') — avoid Python jargon.\n"
            "4. Walk through a concrete sample input and trace the full journey through every sub-function called, showing the final output."
        )

    logger.info("All 21 tools, 2 resources, and explain_simply prompt registered")
    return server


def main() -> None:
    """Entry point for the ``codeanalyser-mcp`` console script."""
    parser = argparse.ArgumentParser(description="codeanalyser MCP server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default=os.environ.get("CODEANALYSER_TRANSPORT", "stdio"),
        help="MCP transport mode (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host for HTTP transport (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port for HTTP transport (default: 8000)")
    args, _ = parser.parse_known_args()

    logger = setup_logger()
    logger.info("Starting codeanalyser MCP server (transport=%s)", args.transport)
    try:
        server = create_server()
        if args.transport == "streamable-http":
            server.settings.host = args.host
            server.settings.port = args.port
            server.run(transport="streamable-http")
        else:
            server.run(transport="stdio")
    except KeyboardInterrupt:
        logger.info("Server stopped by user (KeyboardInterrupt)")
    except Exception as exc:
        logger.exception("Server crashed: %s", exc)
        raise
    finally:
        logger.info("Server shutdown complete")


__all__ = [
    "create_server",
    "main",
    "register_add_error_handling",
    "register_analyze_broken_file",
    "register_analyze_data_flow",
    "register_analyze_file",
    "register_explain_api_endpoint",
    "register_explain_class",
    "register_explain_function",
    "register_explain_git_history",
    "register_explain_line",
    "register_explain_symbol",
    "register_find_code_reductions",
    "register_generate_flow_diagram",
    "register_generate_unit_tests",
    "register_get_execution_flow",
    "register_get_project_map",
    "register_get_repo_map_compact",
    "register_resolve_symbol_semantically",
    "register_search_codebase_concept",
    "register_set_project_root",
    "register_trace_function_with_sample",
    "register_walkthrough_function",
]
