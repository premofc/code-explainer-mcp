"""Tests for the add_error_handling tool."""

from __future__ import annotations

from pathlib import Path

from server.mcp_tools.add_error_handling import _add_error_handling
from server.models import AnalyzerError, ErrorHandlingResult

FIXTURES = Path(__file__).parent / "fixtures"
SERVICE = str(FIXTURES / "sample_service.py")


def test_add_error_handling_basic():
    result = _add_error_handling(SERVICE, "get_user_service", class_name=None, root=FIXTURES)
    assert isinstance(result, ErrorHandlingResult)
    assert result.function_name == "get_user_service"
    assert "def get_user_service" in result.wrapped_source
    assert "try:" in result.wrapped_source
    assert "except Exception as e:" in result.wrapped_source
    assert "logger" in result.wrapped_source


def test_add_error_handling_includes_logger_import():
    result = _add_error_handling(SERVICE, "get_user_service", root=FIXTURES)
    assert isinstance(result, ErrorHandlingResult)
    # sample_service.py does NOT have a logger, so logger_import should be provided.
    assert result.has_existing_logger is False
    assert result.logger_import is not None
    assert "import logging" in result.logger_import
    assert "getLogger" in result.logger_import


def test_add_error_handling_preserves_docstring():
    result = _add_error_handling(SERVICE, "get_user_service", root=FIXTURES)
    assert isinstance(result, ErrorHandlingResult)
    assert "Fetch a user and raise 404" in result.wrapped_source


def test_add_error_handling_preserves_decorators():
    result = _add_error_handling(str(FIXTURES / "sample_router.py"), "get_user_endpoint", root=FIXTURES)
    assert isinstance(result, ErrorHandlingResult)
    assert "@router.get" in result.wrapped_source


def test_add_error_handling_has_notes():
    result = _add_error_handling(SERVICE, "get_user_service", root=FIXTURES)
    assert isinstance(result, ErrorHandlingResult)
    assert len(result.notes) > 0


def test_add_error_handling_method():
    result = _add_error_handling(SERVICE, "get_by_id", class_name="UserRepository", root=FIXTURES)
    assert isinstance(result, ErrorHandlingResult)
    assert result.class_name == "UserRepository"
    assert "def get_by_id" in result.wrapped_source
    assert "try:" in result.wrapped_source


def test_add_error_handling_original_source():
    result = _add_error_handling(SERVICE, "get_user_service", root=FIXTURES)
    assert isinstance(result, ErrorHandlingResult)
    assert "def get_user_service" in result.original_source


def test_add_error_handling_function_not_found():
    result = _add_error_handling(SERVICE, "does_not_exist", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "function_not_found"


def test_add_error_handling_file_not_found():
    result = _add_error_handling("nonexistent.py", "foo", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "file_not_found"


def test_add_error_handling_not_python(tmp_path):
    f = tmp_path / "notpython.txt"
    f.write_text("hello")
    result = _add_error_handling(str(f), "foo", root=tmp_path)
    assert isinstance(result, AnalyzerError)
    assert result.error == "not_a_python_file"


def test_add_error_handling_syntax_error(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n    pass\n")
    result = _add_error_handling(str(bad), "broken", root=tmp_path)
    assert isinstance(result, AnalyzerError)
    assert result.error == "syntax_error"


def test_add_error_handling_existing_logger(tmp_path):
    """If the file already has a logger, logger_import should be None."""
    f = tmp_path / "with_logger.py"
    f.write_text(
        "import logging\n"
        "logger = logging.getLogger(__name__)\n\n"
        "def my_func(x: int) -> int:\n"
        "    return x * 2\n"
    )
    result = _add_error_handling(str(f), "my_func", root=tmp_path)
    assert isinstance(result, ErrorHandlingResult)
    assert result.has_existing_logger is True
    assert result.logger_import is None


def test_add_error_handling_optional_return_returns_none():
    """Functions with Optional/None return type should return None on error."""
    result = _add_error_handling(SERVICE, "get_by_id", class_name="UserRepository", root=FIXTURES)
    assert isinstance(result, ErrorHandlingResult)
    # get_by_id returns dict | None, so the except block should return None.
    assert "return None" in result.wrapped_source
