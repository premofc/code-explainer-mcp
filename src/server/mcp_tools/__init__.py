"""MCP tool registrations for the codeanalyser server.

Each module in this package registers one tool on the MCPServer via its
``register(server)`` function. The server package calls all of them.
"""

from .add_error_handling import register as register_add_error_handling
from .analyze_broken_file import register as register_analyze_broken_file
from .analyze_data_flow import register as register_analyze_data_flow
from .analyze_file import register as register_analyze_file
from .explain_api_endpoint import register as register_explain_api_endpoint
from .explain_code_change import register as register_explain_code_change
from .explain_class import register as register_explain_class
from .explain_function import register as register_explain_function
from .explain_git_history import register as register_explain_git_history
from .explain_line import register as register_explain_line
from .explain_symbol import register as register_explain_symbol
from .find_code_reductions import register as register_find_code_reductions
from .generate_flow_diagram import register as register_generate_flow_diagram
from .generate_unit_tests import register as register_generate_unit_tests
from .get_execution_flow import register as register_get_execution_flow
from .get_project_map import register as register_get_project_map
from .get_repo_map_compact import register as register_get_repo_map_compact
from .resolve_symbol_semantically import register as register_resolve_symbol_semantically
from .search_codebase_concept import register as register_search_codebase_concept
from .set_project_root import register as register_set_project_root
from .trace_function_with_sample import register as register_trace_function_with_sample
from .walkthrough_function import register as register_walkthrough_function

__all__ = [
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
