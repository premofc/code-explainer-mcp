"""Unit and integration tests for new analyzer capabilities and tools:
- explain_class
- get_project_map
- enhanced line breakdown (except_handler, block_context, block_depth, is_await)
- enhanced analyze_file (constants, classifications)
- enhanced add_error_handling (error_style, exception guards)
- verification on claimcare_mirror real-world files
"""

from __future__ import annotations

from pathlib import Path
import pytest

from server.analyzer import (
    analyze_file,
    explain_class,
    explain_function,
    explain_symbol,
    get_execution_flow,
    get_project_map,
)
from server.models import (
    AnalyzerError,
    ClassExplanation,
    ExecutionFlow,
    FileAnalysis,
    FunctionExplanation,
    ProjectMap,
    SymbolInfo,
)
from server.mcp_tools.add_error_handling import _add_error_handling
from server.mcp_tools.explain_code_change import build_code_change_brief
from server.mcp_tools.walkthrough_function import build_walkthrough
from server import _is_loopback_host

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
SERVICE = str(FIXTURES / "sample_service.py")
ROUTER = str(FIXTURES / "sample_router.py")
CLAIMCARE = ROOT / "claimcare_mirror"


# ===========================================================================
# 1. explain_class tests
# ===========================================================================


def test_explain_class_repository():
    result = explain_class(SERVICE, "UserRepository", root=FIXTURES)
    assert isinstance(result, ClassExplanation)
    assert result.name == "UserRepository"
    assert result.qualified_name == "UserRepository"
    assert result.docstring is not None
    assert "Database access for users" in result.docstring
    assert len(result.methods) == 2
    method_names = {m.name for m in result.methods}
    assert "get_by_id" in method_names
    assert "list_active" in method_names

    # Check caller / instantiation search
    assert len(result.instantiations_or_callers) >= 1
    callers = [c.file for c in result.instantiations_or_callers]
    assert any("sample_service.py" in f for f in callers)


def test_explain_class_not_found():
    result = explain_class(SERVICE, "NonExistentClass", root=FIXTURES)
    assert isinstance(result, AnalyzerError)
    assert result.error == "class_not_found"


def test_beginner_walkthrough_attributes_changes_to_cause_and_keeps_loop_iterations():
    result = build_walkthrough(
        "tests/fixtures/sample_formatter.py",
        "summarize_names",
        sample_args=[["Alice", " Bob ", "", "Cara"]],
        run_sample=True,
        root=ROOT,
    )
    assert not isinstance(result, AnalyzerError)

    steps = {step.line: step for step in result.steps}
    assert "`items` now holds []" in (steps[8].data_change or "")
    assert not any("names now holds" in change for change in steps[8].data_changes)
    assert [change for change in steps[9].data_changes if "`name` now holds" in change] == [
        "`name` now holds 'Alice' (text; 5 characters).",
        "`name` now holds ' Bob ' (text; 5 characters).",
        "`name` now holds '' (text; 0 characters).",
        "`name` now holds 'Cara' (text; 4 characters).",
    ]
    assert [change for change in steps[10].data_changes if "`items` now holds" in change] == [
        "`items` now holds ['Alice'] (ordered list; 1 item).",
        "`items` now holds ['Alice', 'Bob'] (ordered list; 2 items).",
        "`items` now holds ['Alice', 'Bob', ''] (ordered list; 3 items).",
        "`items` now holds ['Alice', 'Bob', '', 'Cara'] (ordered list; 4 items).",
    ]
    glossary = {item.name: item for item in result.variables_glossary}
    assert glossary["name"].plain_type == "text (a string)"
    assert "current item" in glossary["name"].role_in_function
    assert "Repeat the indented steps" in steps[9].plain_english
    assert "Remove spaces" in steps[10].plain_english
    assert "Combine the values" in steps[11].plain_english
    assert any("empty or whitespace-only text" in note for note in result.sample_observations)
    assert any("should be kept or filtered" in note for note in result.sample_observations)

    helper_purposes = {item.qualified_name.rsplit(".", 1)[-1]: item.purpose for item in result.subfunction_journey}
    assert "Adds one item" in helper_purposes["append"]
    assert "Removes whitespace" in helper_purposes["strip"]
    assert "Combines text items" in helper_purposes["join"]


def test_explain_code_change_extracts_file_deltas_and_does_not_claim_verification():
    diff = (
        "diff --git a/src/formatter.py b/src/formatter.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/src/formatter.py\n"
        "+++ b/src/formatter.py\n"
        "@@ -1,2 +1,3 @@\n"
        "+def clean_name(value):\n"
        "+    return value.strip()\n"
        "-def clean_name(value): return value\n"
        "diff --git a/tests/test_formatter.py b/tests/test_formatter.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/tests/test_formatter.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_clean_name():\n"
        "+    assert clean_name(' Bob ') == 'Bob'\n"
    )
    result = build_code_change_brief(
        "Names should be trimmed before formatting.",
        diff,
        ["pytest passed (66 tests)"],
    )

    assert not isinstance(result, AnalyzerError)
    assert [(f.path, f.change_kind, f.added_lines, f.removed_lines) for f in result.files] == [
        ("src/formatter.py", "modified", 2, 1),
        ("tests/test_formatter.py", "added", 2, 0),
    ]
    assert result.total_added_lines == 4
    assert result.total_removed_lines == 1
    assert result.checks_reported_by_caller == ["pytest passed (66 tests)"]
    assert "does not run or verify" in result.verification_note
    assert any("Cause and result" in item for item in result.teaching_cycle)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "[::1]"])
def test_http_host_guard_accepts_loopback(host):
    assert _is_loopback_host(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.10", "example.com", ""])
def test_http_host_guard_rejects_non_loopback(host):
    assert not _is_loopback_host(host)


def test_explain_code_change_rejects_invalid_check_container():
    result = build_code_change_brief("Explain this change", "", "pytest passed")
    assert isinstance(result, AnalyzerError)
    assert result.error == "read_error"


def test_walkthrough_uses_beginner_words_for_branch_and_loop_control(tmp_path):
    source = tmp_path / "positive_total.py"
    source.write_text(
        "def positive_total(numbers):\n"
        "    total = 0\n"
        "    for number in numbers:\n"
        "        if number < 0:\n"
        "            continue\n"
        "        total += number\n"
        "    return total\n",
        encoding="utf-8",
    )

    result = build_walkthrough("positive_total.py", "positive_total", root=tmp_path)

    assert not isinstance(result, AnalyzerError)
    descriptions = [step.plain_english for step in result.steps]
    assert any("number is less than 0" in step for step in descriptions)
    assert any("Skip the remaining steps for this item" in step for step in descriptions)


def test_explain_class_dataclass_and_init(tmp_path):
    code = (
        "from dataclasses import dataclass, field\n\n"
        "@dataclass(slots=True)\n"
        "class ClinicalFinding:\n"
        "    code: str\n"
        "    name: str = 'unknown'\n"
        "    score: float = 0.0\n"
        "    tags: list[str] = field(default_factory=list)\n"
    )
    test_file = tmp_path / "clinical.py"
    test_file.write_text(code, encoding="utf-8")

    result = explain_class(str(test_file), "ClinicalFinding", root=tmp_path)
    assert isinstance(result, ClassExplanation)
    assert result.is_dataclass is True
    assert result.is_pydantic is False
    assert len(result.attributes) >= 3
    attr_names = [a.name for a in result.attributes]
    assert "code" in attr_names
    assert "name" in attr_names
    assert "score" in attr_names


# ===========================================================================
# 2. Enhanced line breakdown tests
# ===========================================================================


def test_line_breakdown_catches_except_and_tracks_depth_and_context(tmp_path):
    code = (
        "import asyncio\n"
        "from fastapi import HTTPException\n\n"
        "async def process_task(x: int) -> int:\n"
        "    if x < 0:\n"
        "        raise HTTPException(status_code=400, detail='Negative')\n"
        "    try:\n"
        "        await asyncio.sleep(0.01)\n"
        "        res = x * 2\n"
        "        return res\n"
        "    except ValueError as e:\n"
        "        return 0\n"
        "    finally:\n"
        "        pass\n"
    )
    test_file = tmp_path / "proc.py"
    test_file.write_text(code, encoding="utf-8")

    result = explain_function(str(test_file), "process_task", root=tmp_path)
    assert isinstance(result, FunctionExplanation)
    assert result.function.is_async is True

    stmt_types = [lb.statement_type for lb in result.lines]
    assert "if" in stmt_types
    assert "raise" in stmt_types
    assert "try" in stmt_types
    assert "except_handler" in stmt_types

    # Verify block_context and is_await
    except_line = next(lb for lb in result.lines if lb.statement_type == "except_handler")
    assert except_line.block_context == "except"
    assert "catches ValueError as e" in except_line.description

    # Verify is_await
    await_line = next(lb for lb in result.lines if "sleep" in lb.description or any("sleep" in c.name for c in lb.calls))
    assert await_line.is_await is True


# ===========================================================================
# 3. Enhanced analyze_file (constants & classifications)
# ===========================================================================


def test_analyze_file_constants_extraction(tmp_path):
    code = (
        "MAX_RETRIES: int = 5\n"
        "TIMEOUT = 30.0\n"
        "ALLOWED_METHODS = {'GET', 'POST'}\n"
        "_cache_pool: dict = {}\n\n"
        "def run():\n"
        "    pass\n"
    )
    test_file = tmp_path / "settings.py"
    test_file.write_text(code, encoding="utf-8")

    result = analyze_file(str(test_file), root=tmp_path)
    assert isinstance(result, FileAnalysis)
    assert len(result.constants) == 4
    const_names = {c.name: c for c in result.constants}
    assert "MAX_RETRIES" in const_names
    assert const_names["MAX_RETRIES"].annotation == "int"
    assert const_names["ALLOWED_METHODS"].inferred_kind == "set"
    assert const_names["_cache_pool"].is_mutable_cache is True


# ===========================================================================
# 4. Enhanced add_error_handling (error_style & exception guards)
# ===========================================================================


def test_add_error_handling_reraise_style():
    result = _add_error_handling(SERVICE, "get_user_service", root=FIXTURES, error_style="reraise")
    assert not isinstance(result, AnalyzerError)
    assert "except Exception as e:" in result.wrapped_source
    assert "raise" in result.wrapped_source
    # Success log must be placed before the terminal return
    assert 'logger.info("get_user_service() completed successfully")' in result.wrapped_source


def test_add_error_handling_error_dict_style():
    result = _add_error_handling(SERVICE, "get_user_service", root=FIXTURES, error_style="error_dict")
    assert not isinstance(result, AnalyzerError)
    assert '"found": False' in result.wrapped_source


def test_add_error_handling_async_guards_cancellation(tmp_path):
    code = (
        "async def async_worker(task_id: str) -> None:\n"
        "    await asyncio.sleep(1)\n"
    )
    test_file = tmp_path / "worker.py"
    test_file.write_text(code, encoding="utf-8")

    result = _add_error_handling(str(test_file), "async_worker", root=tmp_path)
    assert not isinstance(result, AnalyzerError)
    # Must guard asyncio.CancelledError
    assert "asyncio.CancelledError" in result.wrapped_source


# ===========================================================================
# 5. get_project_map tests
# ===========================================================================


def test_get_project_map_fixtures():
    result = get_project_map(str(FIXTURES), root=ROOT)
    assert isinstance(result, ProjectMap)
    assert result.total_files >= 2
    files = {f.file for f in result.files}
    assert any("sample_router.py" in f for f in files)
    assert any("sample_service.py" in f for f in files)
    assert "fastapi_router" in result.architecture_summary or "repository" in result.architecture_summary


# ===========================================================================
# 6. Real-world verification on claimcare_mirror
# ===========================================================================


@pytest.mark.skipif(not CLAIMCARE.is_dir(), reason="claimcare_mirror directory not present")
def test_claimcare_mirror_project_map():
    result = get_project_map("claimcare_mirror", root=ROOT, scope_dir="claimcare_mirror")
    assert isinstance(result, ProjectMap)
    assert result.total_files >= 6
    # Architectural classifications
    assert "service" in result.architecture_summary
    assert "script" in result.architecture_summary
    # Should identify missing repository/vector imports that were omitted in mirror
    assert len(result.missing_internal_imports) > 0
    missing_mods = {m.module for m in result.missing_internal_imports}
    assert any("repository" in m or "vector" in m for m in missing_mods)


@pytest.mark.skipif(not CLAIMCARE.is_dir(), reason="claimcare_mirror directory not present")
def test_claimcare_mirror_explain_class_snomed():
    snomed_service_file = str(CLAIMCARE / "server" / "mcp_tools" / "services" / "snomed.py")
    result = explain_class(snomed_service_file, "SnomedService", root=ROOT, scope_dir="claimcare_mirror")
    assert isinstance(result, ClassExplanation)
    assert result.name == "SnomedService"
    # Should extract __init__ DI dependency (snomed_repo)
    assert len(result.init_dependencies) >= 1
    dep = result.init_dependencies[0]
    assert dep.name == "snomed_repo"
    assert dep.annotation == "SnomedRepository"


@pytest.mark.skipif(not CLAIMCARE.is_dir(), reason="claimcare_mirror directory not present")
def test_claimcare_mirror_explain_script_file():
    script_file = str(CLAIMCARE / "scripts" / "map_masters_to_snomed.py")
    result = analyze_file(script_file, root=ROOT, scope_dir="claimcare_mirror")
    assert isinstance(result, FileAnalysis)
    assert result.classification.kind == "script"
    # Extracts constants like ALLOWED_SEMANTIC_TYPES, CONCURRENCY, etc.
    const_names = {c.name for c in result.constants}
    assert "ALLOWED_SEMANTIC_TYPES" in const_names
    assert "CONCURRENCY" in const_names


@pytest.mark.skipif(not CLAIMCARE.is_dir(), reason="claimcare_mirror directory not present")
def test_claimcare_mirror_execution_flow_unwraps_to_thread():
    search_service_file = str(CLAIMCARE / "server" / "mcp_tools" / "services" / "policy_document_search.py")
    result = get_execution_flow(search_service_file, "search_policy_document", root=ROOT, scope_dir="claimcare_mirror")
    assert isinstance(result, ExecutionFlow)
    targets = [step.call_target for step in result.steps]
    # search_policy_document calls asyncio.to_thread(find_policy_document_url, ...)
    assert any("find_policy_document_url" in t for t in targets)
