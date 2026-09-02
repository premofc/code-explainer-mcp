"""MCP server for the codeanalyser project.

Creates and runs the MCP server with all tools registered. Designed for
stdio transport, which is what Devin CLI uses for local MCP servers.

Architecture: this server only extracts deterministic facts from Python
source code using ``ast``. It does NOT call any LLM. The host LLM (Devin)
receives the structured facts and produces the plain-English explanation.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .common.logger import setup_logger
from .mcp_tools import (
    register_add_error_handling,
    register_analyze_file,
    register_explain_function,
    register_explain_symbol,
    register_get_execution_flow,
)


def create_server() -> MCPServer:
    """Build and return the MCP server with all tools registered."""
    logger = setup_logger()
    logger.info("Creating codeanalyser MCP server")

    server = MCPServer("codeanalyser")

    # Register each tool from its dedicated module.
    register_explain_function(server)
    register_analyze_file(server)
    register_explain_symbol(server)
    register_get_execution_flow(server)
    register_add_error_handling(server)

    logger.info("All 5 tools registered: explain_function, analyze_file, explain_symbol, get_execution_flow, add_error_handling")
    return server


def main() -> None:
    """Entry point for the ``codeanalyser-mcp`` console script.

    Runs the MCP server over stdio, which is what Devin CLI expects for
    local MCP servers.
    """
    logger = setup_logger()
    logger.info("Starting codeanalyser MCP server (stdio transport)")
    try:
        server = create_server()
        server.run()
    except KeyboardInterrupt:
        logger.info("Server stopped by user (KeyboardInterrupt)")
    except Exception as exc:
        logger.exception("Server crashed: %s", exc)
        raise
    finally:
        logger.info("Server shutdown complete")
