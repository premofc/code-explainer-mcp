"""Tests for the code analyzer.

These test the deterministic fact extraction directly, not the MCP
transport. The MCP server layer is thin (it just delegates), so verifying
the analyzer is sufficient for v1.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.analyzer import explain_function
from server.models import AnalyzerError, FunctionExplanation

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = str(FIXTURES / "sample_service.py")


# ---------------------------------------------------------------------------
# Top-level function
# ---------------------------------------------------------------------------


def test_top_level_function_signature():
    result = explain_function(SAMPLE, "get_user_service", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    sig = result.function
    assert sig.name == "get_user_service"
    assert sig.qualified_name == "get_user_service"
    assert sig.is_async is False
    assert sig.is_method is False
    assert sig.class_name is None
    assert sig.docstring is not None
    assert "Fetch a user and raise 404" in sig.docstring

    # Parameters: user_id (positional, int), db (keyword with default Depends(get_db))
    assert len(sig.parameters) == 2
    user_id_param = sig.parameters[0]
    assert user_id_param.name == "user_id"
    assert user_id_param.annotation == "int"
    assert user_id_param.default is None

    db_param = sig.parameters[1]
    assert db_param.name == "db"
    assert db_param.annotation == "Session"
    assert db_param.default is not None
    assert "Depends" in db_param.default


def test_top_level_function_lines_and_calls():
    result = explain_function(SAMPLE, "get_user_service", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)

    # Should have line entries for each statement.
    assert len(result.lines) > 0
    line_types = {lb.statement_type for lb in result.lines}
    assert "assignment" in line_types
    assert "if" in line_types
    assert "raise" in line_types
    assert "return" in line_types

    # External calls should include the repo method call and HTTPException.
    call_names = {c.name for c in result.external_calls}
    assert "repo.get_by_id" in call_names
    assert "HTTPException" in call_names

    # HTTPException is imported from fastapi.
    http_call = next(c for c in result.external_calls if c.name == "HTTPException")
    assert http_call.resolved_source == "fastapi"


def test_top_level_function_callers():
    result = explain_function(SAMPLE, "get_user_service", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    # sample_router.py calls get_user_service directly.
    assert len(result.callers) == 1
    caller = result.callers[0]
    assert "sample_router.py" in caller.file
    assert caller.enclosing == "get_user_endpoint"
    assert caller.call_kind == "direct"


# ---------------------------------------------------------------------------
# Method (with class_name)
# ---------------------------------------------------------------------------


def test_method_with_class_name():
    result = explain_function(SAMPLE, "get_by_id", class_name="UserRepository", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    sig = result.function
    assert sig.is_method is True
    assert sig.class_name == "UserRepository"
    assert sig.qualified_name == "UserRepository.get_by_id"

    # Two parameters: self, db, user_id
    assert len(sig.parameters) == 3
    assert sig.parameters[0].name == "self"

    # Two return statements (None and the dict).
    assert len(sig.return_statements) == 2
    assert any(r.value_kind == "none" for r in sig.return_statements)


def test_method_callers_found():
    result = explain_function(SAMPLE, "get_by_id", class_name="UserRepository", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    # get_user_service calls repo.get_by_id(...)
    caller_files = [c.file for c in result.callers]
    assert any("sample_service.py" in f for f in caller_files)
    caller = next(c for c in result.callers if "sample_service.py" in c.file)
    assert caller.call_kind == "attribute"


# ---------------------------------------------------------------------------
# Simplification detection
# ---------------------------------------------------------------------------


def test_list_comprehension_hint():
    result = explain_function(SAMPLE, "list_active", class_name="UserRepository", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    hints = [h for h in result.simplifications if h.pattern == "manual_list_append_loop"]
    assert len(hints) == 1
    hint = hints[0]
    assert "result" in hint.example
    assert "for" in hint.example


def test_string_concat_hint():
    result = explain_function(SAMPLE, "summarize_names", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    hints = [h for h in result.simplifications if h.pattern == "string_concat_in_loop"]
    assert len(hints) == 1


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def test_summary_fields():
    result = explain_function(SAMPLE, "list_active", class_name="UserRepository", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    s = result.summary
    assert s.has_loops is True
    assert s.returns_count == 1
    # list_active has no calls to imported names (db is a parameter, User is
    # undefined), so external_libraries is correctly empty.
    assert s.external_libraries == []


def test_summary_external_libraries():
    result = explain_function(SAMPLE, "get_user_service", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    # get_user_service calls HTTPException, which is imported from fastapi.
    assert "fastapi" in result.summary.external_libraries


# ---------------------------------------------------------------------------
# Error cases
# ---------------------------------------------------------------------------


def test_file_not_found():
    result = explain_function("nonexistent.py", "foo", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "file_not_found"


def test_function_not_found():
    result = explain_function(SAMPLE, "does_not_exist", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "function_not_found"


def test_outside_project_root():
    # An absolute path outside the fixtures dir.
    result = explain_function("C:/Windows/System32/drivers/etc/hosts", "foo", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "outside_project_root"


def test_not_a_python_file(tmp_path):
    txt = tmp_path / "notpython.txt"
    txt.write_text("hello")
    result = explain_function(str(txt), "foo", root=tmp_path)
    assert isinstance(result, AnalyzerError)
    assert result.error == "not_a_python_file"


def test_syntax_error(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n    pass\n")
    result = explain_function(str(bad), "broken", root=tmp_path)
    assert isinstance(result, AnalyzerError)
    assert result.error == "syntax_error"


# ---------------------------------------------------------------------------
# Source text
# ---------------------------------------------------------------------------


def test_source_text_returned():
    result = explain_function(SAMPLE, "get_db", root=FIXTURES)
    assert isinstance(result, FunctionExplanation)
    assert "def get_db" in result.source
    assert "Session" in result.source
