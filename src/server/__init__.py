"""MCP server for the codeanalyser project.

Creates and runs the MCP server with all tools registered. Designed for
stdio transport, which Codex can use for local MCP servers.

Architecture: this server only extracts deterministic facts from Python
source code using ``ast``. It does NOT call any LLM. The host LLM
receives the structured facts and produces the plain-English explanation.
"""

from __future__ import annotations

import argparse
import ipaddress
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
    register_explain_code_change,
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


def _is_loopback_host(host: str) -> bool:
    """Return whether an HTTP bind host can only accept local connections."""
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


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
    register_explain_code_change(server)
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
            "1. Call `walkthrough_function` (or `analyze_file` for a whole file) first. Set run_sample=true only when the project code is trusted; otherwise explain the static flow without executing it.\n"
            "2. Start with the real-world business use case and where it is called from.\n"
            "3. Explain each variable and programming term in plain English, using the glossary and ordered data_changes.\n"
            "4. Explain each step's purpose, show repeated loop changes in order, and walk through a concrete input to the final output.\n"
            "5. Explain standard methods such as append, strip, and join in everyday words. Use sample_observations to discuss edge cases and mocking_notes/mock_behavior_summaries/mocked_calls/uninvoked_mock_behaviors to explain simulations; explicitly say no real service behavior was verified. Mention unresolved calls and uncertainty instead of guessing.\n"
            "6. If this code was just written or changed, also use `teach_code_change` to explain the goal, plan, changed files and behavior, problem solved, checks and results, SDLC stage, and one concept the learner can practice."
        )

    @server.prompt(
        name="teach_code_change",
        title="Teach code changes through the development cycle",
        description="A host-LLM teaching workflow for explaining code it has just written or changed, including plan, implementation, tests, and the learner's next step.",
    )
    def teach_code_change(
        problem_statement: str,
        files_changed: str = "",
        change_summary: str = "",
        checks_run: str = "",
    ) -> str:
        """Guide any MCP host LLM to teach a code change with evidence and SDLC context."""
        return (
            "Act as a patient programming coach while completing the requested code task. "
            "First understand the user's goal and inspect relevant source. Before editing, form a short plan. "
            "After editing, inspect the actual diff and run relevant checks when requested or needed. "
            "Do not invent files, behavior, test outcomes, or reasons that are not supported by the diff and tool results.\n\n"
            f"Learner's problem or goal: {problem_statement}\n"
            f"Files changed (if known): {files_changed or 'Inspect the actual diff.'}\n"
            f"Change summary (if known): {change_summary or 'Inspect the actual diff.'}\n"
            f"Checks run (if known): {checks_run or 'Report only checks actually run.'}\n\n"
            "Use this teaching cycle in the final explanation:\n"
            "1. Goal: restate the problem in everyday language.\n"
            "2. Plan: explain the approach and why it fits the problem.\n"
            "3. Changes: call `explain_code_change` with the actual unified diff and observed checks. Explain each changed file and important code in small steps. Use `explain_line`, `explain_symbol`, `walkthrough_function`, or `explain_class` for grounded details.\n"
            "4. Cause and result: connect the old behavior or failure to the change and show how the new behavior addresses it.\n"
            "5. Verification: name each check actually run and its result; say when behavior was not checked.\n"
            "6. SDLC: identify the work as planning, design, implementation, verification, or maintenance, and state what naturally comes next.\n"
            "7. Learning: define new terms, give one small example, and ask one optional check-for-understanding question.\n\n"
            "Keep the explanation proportional to the change. Separate observed facts from inference. "
            "If the learner asked only for a direct code explanation, answer that request without forcing a full SDLC report."
        )

    @server.resource(
        "codeanalyser://teaching-guide",
        name="teaching_guide",
        title="Cross-LLM beginner teaching guide",
        description="Instructions any MCP host LLM can read to explain code and code changes for beginners.",
        mime_type="text/plain",
    )
    def teaching_guide_resource() -> str:
        return (
            "CODEANALYSER TEACHING GUIDE (for any MCP host LLM)\n"
            "Use walkthrough_function for beginner function questions; explain_class for classes; analyze_file or project maps for architecture; explain_line for a specific line.\n"
            "Translate analyzer facts into plain language. Define terms, explain common methods, preserve loop iterations from data_changes, and show concrete inputs and outputs. Treat heuristic or unresolved calls as uncertain. Explain mocks, configured behavior, and mock calls as simulations; never imply a real external service was contacted.\n"
            "When you write or change code, inspect the actual diff and explain: the user's goal, your plan, each changed file and important behavior, the problem solved, checks actually run and their results, the SDLC stage, and one useful concept to practice. Use the teach_code_change prompt when available.\n"
            "Never claim tests passed unless they ran. Never claim a behavior was verified if it was not. For untrusted code, do not request a sample execution trace."
        )

    logger.info("All 22 tools, 3 resources, and 2 teaching prompts registered")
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

    if args.transport == "streamable-http" and not _is_loopback_host(args.host):
        parser.error(
            "streamable-http is unauthenticated and may bind only to a loopback address; "
            "use an authenticated gateway for remote access."
        )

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
    "register_explain_code_change",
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
