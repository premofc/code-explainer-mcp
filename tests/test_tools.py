"""Tests for analyze_file, explain_symbol, and get_execution_flow."""

from __future__ import annotations

from pathlib import Path

from server.analyzer import (
    analyze_file,
    explain_symbol,
    get_execution_flow,
)
from server.models import (
    AnalyzerError,
    ExecutionFlow,
    FileAnalysis,
    SymbolInfo,
)

FIXTURES = Path(__file__).parent / "fixtures"
SERVICE = str(FIXTURES / "sample_service.py")
ROUTER = str(FIXTURES / "sample_router.py")


# ===========================================================================
# analyze_file
# ===========================================================================


def test_analyze_file_imports():
    result = analyze_file(SERVICE, root=FIXTURES)
    assert isinstance(result, FileAnalysis)
    modules = {i.module for i in result.imports}
    assert "fastapi" in modules
    assert "sqlalchemy.orm" in modules
    # Check that Depends and HTTPException are in the imported names.
    all_names = []
    for i in result.imports:
        all_names.extend(i.names)
    assert "Depends" in all_names
    assert "HTTPException" in all_names


def test_analyze_file_classes():
    result = analyze_file(SERVICE, root=FIXTURES)
    assert isinstance(result, FileAnalysis)
    class_names = {c.name for c in result.classes}
    assert "UserRepository" in class_names
    repo = next(c for c in result.classes if c.name == "UserRepository")
    method_names = {m.name for m in repo.methods}
    assert "get_by_id" in method_names
    assert "list_active" in method_names


def test_analyze_file_top_level_functions():
    result = analyze_file(SERVICE, root=FIXTURES)
    assert isinstance(result, FileAnalysis)
    func_names = {f.name for f in result.functions}
    assert "get_user_service" in func_names
    assert "summarize_names" in func_names
    assert "get_db" in func_names


def test_analyze_file_classification_service():
    result = analyze_file(SERVICE, root=FIXTURES)
    assert isinstance(result, FileAnalysis)
    # sample_service.py has a class named UserRepository -> repository.
    assert result.classification.kind == "repository"


def test_analyze_file_classification_router():
    result = analyze_file(ROUTER, root=FIXTURES)
    assert isinstance(result, FileAnalysis)
    assert result.classification.kind == "fastapi_router"
    evidence_text = " ".join(result.classification.evidence)
    assert "APIRouter" in evidence_text


def test_analyze_file_docstring():
    result = analyze_file(SERVICE, root=FIXTURES)
    assert isinstance(result, FileAnalysis)
    assert result.docstring is not None
    assert "Sample FastAPI service module" in result.docstring


def test_analyze_file_line_count():
    result = analyze_file(SERVICE, root=FIXTURES)
    assert isinstance(result, FileAnalysis)
    assert result.line_count > 0


def test_analyze_file_error_not_found():
    result = analyze_file("nonexistent.py", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "file_not_found"


def test_analyze_file_error_not_python(tmp_path):
    f = tmp_path / "data.txt"
    f.write_text("hello")
    result = analyze_file(str(f), root=tmp_path)
    assert isinstance(result, AnalyzerError)
    assert result.error == "not_a_python_file"


# ===========================================================================
# explain_symbol
# ===========================================================================


def test_explain_symbol_imported_external():
    result = explain_symbol(SERVICE, "Depends", root=FIXTURES)
    assert isinstance(result, SymbolInfo)
    assert result.kind == "import"
    assert result.source_module == "fastapi"
    assert result.is_external is True
    assert result.is_local_definition is False
    assert result.line is not None
    assert len(result.usage_sites) > 0


def test_explain_symbol_imported_external_http_exception():
    result = explain_symbol(SERVICE, "HTTPException", root=FIXTURES)
    assert isinstance(result, SymbolInfo)
    assert result.kind == "import"
    assert result.source_module == "fastapi"
    assert result.is_external is True


def test_explain_symbol_local_function():
    result = explain_symbol(SERVICE, "get_user_service", root=FIXTURES)
    assert isinstance(result, SymbolInfo)
    assert result.kind == "function"
    assert result.is_local_definition is True
    assert result.is_external is False
    assert result.source_module is None
    assert result.line is not None
    assert result.definition_summary is not None
    assert "get_user_service" in result.definition_summary


def test_explain_symbol_local_class():
    result = explain_symbol(SERVICE, "UserRepository", root=FIXTURES)
    assert isinstance(result, SymbolInfo)
    assert result.kind == "class"
    assert result.is_local_definition is True
    assert result.definition_summary is not None
    assert "class UserRepository" in result.definition_summary


def test_explain_symbol_parameter():
    result = explain_symbol(SERVICE, "user_id", root=FIXTURES)
    assert isinstance(result, SymbolInfo)
    assert result.kind == "parameter"
    assert result.definition_summary is not None
    assert "parameter" in result.definition_summary


def test_explain_symbol_not_found():
    result = explain_symbol(SERVICE, "does_not_exist", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "symbol_not_found"


def test_explain_symbol_error_file_not_found():
    result = explain_symbol("nope.py", "Depends", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "file_not_found"


# ===========================================================================
# get_execution_flow
# ===========================================================================


def test_execution_flow_basic():
    """get_user_endpoint -> get_user_service -> repo.get_by_id."""
    result = get_execution_flow(ROUTER, "get_user_endpoint", root=FIXTURES)
    assert isinstance(result, ExecutionFlow)
    # Entry point.
    assert result.entry_point.function_name == "get_user_endpoint"
    assert result.entry_point.depth == 0
    assert result.entry_point.resolved is True

    # Should have at least 2 steps (entry + get_user_service).
    assert len(result.steps) >= 2
    # The second step should be get_user_service (resolved from the import).
    step1 = result.steps[1]
    assert step1.function_name == "get_user_service"
    assert step1.resolved is True
    assert "sample_service.py" in step1.file

    # Find the get_by_id step (there may be an intermediate step for the
    # UserRepository() constructor call, which is unresolved).
    get_by_id_steps = [s for s in result.steps if s.function_name == "get_by_id"]
    assert len(get_by_id_steps) >= 1
    get_by_id_step = get_by_id_steps[0]
    assert get_by_id_step.resolved is True
    assert get_by_id_step.class_name == "UserRepository"


def test_execution_flow_has_note():
    result = get_execution_flow(ROUTER, "get_user_endpoint", root=FIXTURES)
    assert isinstance(result, ExecutionFlow)
    assert "heuristic" in result.note.lower() or "Depends" in result.note


def test_execution_flow_external_calls_listed():
    """get_user_service calls HTTPException (external) -- should be unresolved."""
    result = get_execution_flow(SERVICE, "get_user_service", root=FIXTURES)
    assert isinstance(result, ExecutionFlow)
    # HTTPException is from fastapi -> should appear in unresolved_calls.
    unresolved_text = " ".join(result.unresolved_calls)
    assert "HTTPException" in unresolved_text or "fastapi" in unresolved_text


def test_execution_flow_function_not_found():
    result = get_execution_flow(ROUTER, "does_not_exist", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "function_not_found"


def test_execution_flow_file_not_found():
    result = get_execution_flow("nope.py", "foo", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "file_not_found"


def test_execution_flow_no_infinite_loop():
    """A function that calls itself should not cause infinite recursion."""
    result = get_execution_flow(SERVICE, "get_db", root=FIXTURES)
    assert isinstance(result, ExecutionFlow)
    # Should complete without hanging (max depth enforced).
    assert len(result.steps) <= 12
