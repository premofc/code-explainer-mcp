"""MCP tool registrations for the codeanalyser server.

Each module in this package registers one tool on the MCPServer via its
``register(server)`` function. The server package calls all of them.
"""

from .add_error_handling import register as register_add_error_handling
from .analyze_file import register as register_analyze_file
from .explain_function import register as register_explain_function
from .explain_symbol import register as register_explain_symbol
from .get_execution_flow import register as register_get_execution_flow

__all__ = [
    "register_add_error_handling",
    "register_analyze_file",
    "register_explain_function",
    "register_explain_symbol",
    "register_get_execution_flow",
]
