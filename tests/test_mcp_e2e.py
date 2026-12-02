"""End-to-end MCP stdio tests and regression tests for analyzer improvements."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from server.analyzer import (
    _iter_python_files,
    explain_function,
    get_execution_flow,
)
from server.models import AnalyzerError, ExecutionFlow

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_SERVICE = "tests/fixtures/sample_service.py"
SAMPLE_ROUTER = "tests/fixtures/sample_router.py"


def _parse_tool_result(result) -> dict:
    """Extract JSON payload from an MCP CallToolResult."""
    sc = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if sc is not None:
        if isinstance(sc, dict) and "result" in sc and len(sc) == 1:
            return sc["result"]
        return sc
    assert result.content, "Expected non-empty content from MCP tool"
    text = result.content[0].text
    return json.loads(text)


# ---------------------------------------------------------------------------
# Unit regression tests for analyzer improvements
# ---------------------------------------------------------------------------


def test_iter_python_files_prunes_venv_and_caches():
    files = list(_iter_python_files(ROOT))
    assert any(f.name == "analyzer.py" for f in files)
    for f in files:
        assert ".venv" not in f.parts
        assert "__pycache__" not in f.parts
        assert ".git" not in f.parts


def test_explain_function_explicit_wrong_class_returns_error():
    res = explain_function(
        SAMPLE_SERVICE,
        "get_by_id",
        class_name="NonExistentClass",
        root=ROOT,
    )
    assert isinstance(res, AnalyzerError)
    assert res.error == "function_not_found"


def test_get_execution_flow_explicit_wrong_class_returns_error():
    res = get_execution_flow(
        SAMPLE_SERVICE,
        "get_by_id",
        class_name="NonExistentClass",
        root=ROOT,
    )
    assert isinstance(res, AnalyzerError)
    assert res.error == "function_not_found"


def test_get_execution_flow_skips_builtins_fast(tmp_path: Path):
    # Even if a project defines a function named `get` or `len`,
    # builtin calls like `len(items)` or `d.get('k')` should not falsely resolve to them.
    other = tmp_path / "other.py"
    other.write_text("def len(x):\n    return 0\n\ndef get(k):\n    return None\n", encoding="utf-8")

    entry = tmp_path / "entry.py"
    entry.write_text(
        "def run(items, d):\n"
        "    n = len(items)\n"
        "    v = d.get('a')\n"
        "    return n, v\n",
        encoding="utf-8",
    )

    flow = get_execution_flow("entry.py", "run", root=tmp_path)
    assert isinstance(flow, ExecutionFlow)
    resolved_steps = [s for s in flow.steps if s.depth > 0 and s.resolved]
    assert resolved_steps == []


def test_tree_sitter_extracts_symbols_from_broken_file(tmp_path: Path):
    from server.analyzers import analyze_broken_file

    broken = tmp_path / "broken.py"
    broken.write_text(
        "class BrokenHelper:\n"
        "    def ok_method(self, x):\n"
        "        return x + 1\n\n"
        "def incomplete_fn(a, b:\n"
        "    return a\n",
        encoding="utf-8",
    )
    res = analyze_broken_file("broken.py", root=tmp_path)
    assert res.has_syntax_errors is True
    assert len(res.syntax_issues) >= 1
    assert any(s.name == "BrokenHelper" and s.kind == "class" for s in res.symbols)
    assert any(s.name == "ok_method" and s.kind == "function" for s in res.symbols)


# ---------------------------------------------------------------------------
# Live End-to-End MCP Stdio Protocol Test
# ---------------------------------------------------------------------------


def test_mcp_stdio_end_to_end_all_tools(tmp_path: Path):
    """Spawn the real MCP server over stdio and exercise all registered tools."""

    async def _run() -> None:
        env = os.environ.copy()
        env["CODEANALYSER_ROOT"] = str(ROOT)
        env["CODEANALYSER_LOG_LEVEL"] = "WARNING"
        env["CODEANALYSER_TRACE_TEST_SECRET"] = "mcp-secret-test-only"
        env["PYTHONPATH"] = str(ROOT / "src")

        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from server import main; main()"],
            env=env,
        )

        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                init_res = await session.initialize()
                assert init_res.server_info.name == "codeanalyser"

                tools_res = await session.list_tools()
                tool_names = {t.name for t in tools_res.tools}
                expected = {
                    "explain_function",
                    "explain_class",
                    "explain_code_change",
                    "analyze_file",
                    "explain_symbol",
                    "get_execution_flow",
                    "get_project_map",
                    "add_error_handling",
                    "explain_line",
                    "analyze_data_flow",
                    "trace_function_with_sample",
                    "find_code_reductions",
                    "walkthrough_function",
                    "generate_flow_diagram",
                    "explain_api_endpoint",
                    "search_codebase_concept",
                    "explain_git_history",
                    "generate_unit_tests",
                    "resolve_symbol_semantically",
                    "analyze_broken_file",
                    "get_repo_map_compact",
                    "set_project_root",
                }
                assert expected == tool_names

                # Sample execution can have side effects; advertise that to MCP hosts.
                for t in tools_res.tools:
                    assert t.annotations is not None
                    if t.name in {"set_project_root", "trace_function_with_sample", "walkthrough_function"}:
                        assert t.annotations.read_only_hint is False
                    else:
                        assert t.annotations.read_only_hint is True
                    if t.name in {"trace_function_with_sample", "walkthrough_function"}:
                        assert t.annotations.destructive_hint is True
                        assert t.annotations.idempotent_hint is False
                        assert t.annotations.open_world_hint is True

                # 1. explain_function
                r1 = await session.call_tool(
                    "explain_function",
                    {"file_path": SAMPLE_SERVICE, "function_name": "get_user_service"},
                )
                d1 = _parse_tool_result(r1)
                assert d1["function"]["name"] == "get_user_service"
                assert len(d1["lines"]) > 0
                assert any(c["file"].endswith("sample_router.py") for c in d1["callers"])

                # 2. explain_class
                r2 = await session.call_tool(
                    "explain_class",
                    {"file_path": SAMPLE_SERVICE, "class_name": "UserRepository"},
                )
                d2 = _parse_tool_result(r2)
                assert d2["name"] == "UserRepository"
                assert len(d2["methods"]) == 2

                # 3. analyze_file (including scope_dir param)
                r3 = await session.call_tool(
                    "analyze_file",
                    {"file_path": SAMPLE_SERVICE, "scope_dir": "tests"},
                )
                d3 = _parse_tool_result(r3)
                assert d3["classification"]["kind"] in ("service", "repository")
                assert len(d3["classes"]) == 1

                # 4. explain_symbol
                r4 = await session.call_tool(
                    "explain_symbol",
                    {"file_path": SAMPLE_SERVICE, "symbol_name": "HTTPException"},
                )
                d4 = _parse_tool_result(r4)
                assert d4["kind"] == "import"
                assert d4["source_module"] == "fastapi"
                assert d4["is_external"] is True

                # 5. get_execution_flow
                r5 = await session.call_tool(
                    "get_execution_flow",
                    {"file_path": SAMPLE_ROUTER, "function_name": "get_user_endpoint"},
                )
                d5 = _parse_tool_result(r5)
                assert d5["entry_point"]["function_name"] == "get_user_endpoint"
                targets = [s["call_target"] for s in d5["steps"]]
                assert any("get_user_service" in t for t in targets)

                # 6. get_project_map
                r6 = await session.call_tool(
                    "get_project_map",
                    {"directory": "tests/fixtures"},
                )
                d6 = _parse_tool_result(r6)
                assert d6["total_files"] >= 2

                # 7. add_error_handling
                r7 = await session.call_tool(
                    "add_error_handling",
                    {
                        "file_path": SAMPLE_SERVICE,
                        "function_name": "summarize_names",
                        "error_style": "reraise",
                    },
                )
                d7 = _parse_tool_result(r7)
                assert "try:" in d7["wrapped_source"]
                assert "except Exception as e:" in d7["wrapped_source"]

                # 8. explain_line on sample_service.py line 27 (result.append(...))
                r8 = await session.call_tool(
                    "explain_line",
                    {"file_path": SAMPLE_SERVICE, "line_number": 27},
                )
                d8 = _parse_tool_result(r8)
                assert d8["enclosing_scope"] == "UserRepository.list_active"
                assert "for" in d8["block_stack"]
                assert any(v["name"] == "result" and v["inferred_type"] == "list" for v in d8["variables"])
                assert any("mutates 'result'" in se for se in d8["side_effects"])

                # 9. analyze_data_flow on summarize_names
                r9 = await session.call_tool(
                    "analyze_data_flow",
                    {"file_path": SAMPLE_SERVICE, "function_name": "summarize_names"},
                )
                d9 = _parse_tool_result(r9)
                names_var = next(v for v in d9["variables"] if v["name"] == "names")
                assert names_var["is_collection"] is True
                assert names_var["collection_kind"] == "list"

                # 10. trace_function_with_sample on sample_formatter.py
                r10 = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "tests/fixtures/sample_formatter.py",
                        "function_name": "summarize_names",
                        "sample_args": [["Alice", " Bob "]],
                    },
                )
                d10 = _parse_tool_result(r10)
                assert d10["exception"] is None
                assert d10["return_value_preview"] == "'Alice, Bob'"
                assert len(d10["steps"]) > 0
                assert any(
                    v["name"] == "items" and "'Alice'" in v["value_preview"]
                    for step in d10["steps"]
                    for v in step["variables"]
                )

                # 10b. Explicitly mock a missing external gateway and prove
                # that the call returns a MagicMock instead of making a charge.
                mocked_file = tmp_path / "mocked_payment.py"
                mocked_file.write_text(
                    "from learning_gateway import gateway\n\n"
                    "def charge(amount: int) -> str:\n"
                    "    receipt = gateway.charge(amount)\n"
                    "    return f'Requested {amount}; {receipt['status']} ({receipt['receipt_id']})'\n",
                    encoding="utf-8",
                )
                r10b = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "mocked_payment.py",
                        "function_name": "charge",
                        "sample_args": [42],
                        "mock_modules": ["learning_gateway"],
                        "project_root": str(tmp_path),
                    },
                )
                d10b = _parse_tool_result(r10b)
                assert d10b["mocked_modules"] == ["learning_gateway"]
                assert d10b["mock_modules_used"] == ["learning_gateway"]
                assert d10b["exception"] is None
                assert d10b["return_type"] == "str"
                assert "Requested 42" in d10b["return_value_preview"]
                assert "MagicMock" in d10b["return_value_preview"]
                assert any("gateway.charge(42)" in call for call in d10b["mocked_calls"])
                assert any("no real service call" in note for note in d10b["mocking_notes"])

                r10c = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "mocked_payment.py",
                        "function_name": "charge",
                        "sample_args": [42],
                        "mock_behaviors": {
                            "learning_gateway.gateway.charge": {
                                "return_value": {"status": "approved", "receipt_id": "R-42"},
                            },
                        },
                        "project_root": str(tmp_path),
                    },
                )
                d10c = _parse_tool_result(r10c)
                assert d10c["mocked_modules"] == ["learning_gateway"]
                assert d10c["mock_modules_used"] == ["learning_gateway"]
                assert d10c["exception"] is None
                assert d10c["return_value_preview"] == "'Requested 42; approved (R-42)'"
                assert any("approved" in behavior for behavior in d10c["mock_behavior_summaries"])
                assert any("test values" in note for note in d10c["mocking_notes"])

                async_file = tmp_path / "async_payment.py"
                async_file.write_text(
                    "from learning_gateway import gateway\n\n"
                    "async def charge_twice(amount: int) -> list[str]:\n"
                    "    first = await gateway.charge(amount)\n"
                    "    second = await gateway.charge(amount + 1)\n"
                    "    return [first, second]\n",
                    encoding="utf-8",
                )
                r10k = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "async_payment.py",
                        "function_name": "charge_twice",
                        "sample_args": [42],
                        "mock_behaviors": {
                            "learning_gateway.gateway.charge": {
                                "async": True,
                                "return_values": ["receipt-A", "receipt-B"],
                            },
                        },
                        "project_root": str(tmp_path),
                    },
                )
                d10k = _parse_tool_result(r10k)
                assert d10k["exception"] is None
                assert "receipt-A" in d10k["return_value_preview"]
                assert "receipt-B" in d10k["return_value_preview"]
                assert any("configured sequence" in item for item in d10k["mock_behavior_summaries"])
                assert len([call for call in d10k["mocked_calls"] if "gateway.charge" in call]) == 2

                environment_probe = tmp_path / "environment_probe.py"
                environment_probe.write_text(
                    "import os\n\n"
                    "def read_probe():\n"
                    "    return os.getenv('CODEANALYSER_TRACE_TEST_SECRET', 'missing')\n",
                    encoding="utf-8",
                )
                isolated = _parse_tool_result(await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "environment_probe.py",
                        "function_name": "read_probe",
                        "project_root": str(tmp_path),
                    },
                ))
                assert isolated["return_value_preview"] == "'missing'"
                assert isolated["inherits_environment"] is False
                inherited = _parse_tool_result(await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "environment_probe.py",
                        "function_name": "read_probe",
                        "inherit_environment": True,
                        "project_root": str(tmp_path),
                    },
                ))
                assert inherited["return_value_preview"] == "'mcp-secret-test-only'"
                assert inherited["inherits_environment"] is True

                noisy_file = tmp_path / "noisy.py"
                noisy_file.write_text(
                    "def noisy():\n"
                    "    print('x' * 12000)\n"
                    "    return 'done'\n",
                    encoding="utf-8",
                )
                bounded_output = _parse_tool_result(await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "noisy.py",
                        "function_name": "noisy",
                        "project_root": str(tmp_path),
                    },
                ))
                assert bounded_output["return_value_preview"] == "'done'"
                assert len(bounded_output["program_output"]) == 8192
                assert bounded_output["program_output_truncated"] is True

                oversized_input = _parse_tool_result(await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "noisy.py",
                        "function_name": "noisy",
                        "sample_args": ["x" * 100001],
                        "project_root": str(tmp_path),
                    },
                ))
                assert oversized_input["error"] == "invalid_sample_input"

                r10f = await session.call_tool(
                    "walkthrough_function",
                    {
                        "file_path": "mocked_payment.py",
                        "function_name": "charge",
                        "sample_args": [42],
                        "run_sample": True,
                        "mock_behaviors": {
                            "learning_gateway.gateway.charge": {
                                "return_value": {"status": "approved", "receipt_id": "R-42"},
                            },
                        },
                        "project_root": str(tmp_path),
                    },
                )
                d10f = _parse_tool_result(r10f)
                assert "approved (R-42)" in d10f["sample_run_summary"]
                assert any("no real service call" in note for note in d10f["sample_observations"])
                assert any("gateway.charge(42)" in call for call in d10f["sample_trace"]["mocked_calls"])

                r10g = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "mocked_payment.py",
                        "function_name": "charge",
                        "sample_args": [42],
                        "mock_behaviors": {
                            "learning_gateway.gateway.charge": {
                                "raise": {"type": "ValueError", "message": "card declined"},
                            },
                        },
                        "project_root": str(tmp_path),
                    },
                )
                d10g = _parse_tool_result(r10g)
                assert d10g["exception"] == "ValueError: card declined"
                assert any("raises ValueError" in behavior for behavior in d10g["mock_behavior_summaries"])

                r10i = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "mocked_payment.py",
                        "function_name": "charge",
                        "sample_args": [42],
                        "mock_behaviors": {
                            "learning_gateway.gatway.charge": {
                                "return_value": {"status": "approved", "receipt_id": "R-42"},
                            },
                        },
                        "project_root": str(tmp_path),
                    },
                )
                d10i = _parse_tool_result(r10i)
                assert d10i["uninvoked_mock_behaviors"] == ["learning_gateway.gatway.charge"]
                assert any("were configured but their targets were not called" in note for note in d10i["mocking_notes"])

                r10h = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "mocked_payment.py",
                        "function_name": "charge",
                        "mock_modules": ["learning_gateway"],
                        "mock_behaviors": {
                            "learning_gateway.gateway.charge": {
                                "raise": {"type": "SystemExit", "message": "unsupported"},
                            },
                        },
                        "project_root": str(tmp_path),
                    },
                )
                d10h = _parse_tool_result(r10h)
                assert d10h["error"] == "invalid_mock_config"

                # Automatically mock only genuinely missing requested imports.
                r10d = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "mocked_payment.py",
                        "function_name": "charge",
                        "sample_args": [7],
                        "project_root": str(tmp_path),
                    },
                )
                d10d = _parse_tool_result(r10d)
                assert d10d["automatically_mocked_modules"] == ["learning_gateway"]
                assert d10d["exception"] is None

                # Do not mask an installed package failing due to its own missing dependency.
                broken_package = tmp_path / "broken_dependency"
                broken_package.mkdir()
                (broken_package / "__init__.py").write_text(
                    "import missing_transitive_dependency\nVALUE = 1\n",
                    encoding="utf-8",
                )
                (tmp_path / "broken_import.py").write_text(
                    "from broken_dependency import VALUE\n"
                    "def use_value():\n"
                    "    return VALUE\n",
                    encoding="utf-8",
                )
                r10e = await session.call_tool(
                    "trace_function_with_sample",
                    {
                        "file_path": "broken_import.py",
                        "function_name": "use_value",
                        "project_root": str(tmp_path),
                    },
                )
                d10e = _parse_tool_result(r10e)
                assert d10e["error"] == "execution_error"
                assert "missing_transitive_dependency" in d10e["detail"]

                r10j = await session.call_tool(
                    "explain_code_change",
                    {
                        "problem_statement": "Trim whitespace from submitted names.",
                        "diff": (
                            "diff --git a/src/names.py b/src/names.py\n"
                            "--- a/src/names.py\n+++ b/src/names.py\n"
                            "@@ -1 +1 @@\n-def clean(value): return value\n+def clean(value): return value.strip()\n"
                        ),
                        "checks_reported": ["pytest passed"],
                    },
                )
                d10j = _parse_tool_result(r10j)
                assert d10j["files"][0]["path"] == "src/names.py"
                assert d10j["files"][0]["added_lines"] == 1
                assert d10j["files"][0]["removed_lines"] == 1
                assert "does not run or verify" in d10j["verification_note"]

                # 11. find_code_reductions on src/server
                r11 = await session.call_tool(
                    "find_code_reductions",
                    {"target": "src/server"},
                )
                d11 = _parse_tool_result(r11)
                assert d11["files_scanned"] >= 5

                # 12. walkthrough_function on sample_formatter.py
                r12 = await session.call_tool(
                    "walkthrough_function",
                    {
                        "file_path": "tests/fixtures/sample_formatter.py",
                        "function_name": "summarize_names",
                        "sample_args": [["Alice", " Bob ", ""]],
                        "run_sample": True,
                    },
                )
                d12 = _parse_tool_result(r12)
                assert d12["function_name"] == "summarize_names"
                assert "ordered list" in next(
                    v["plain_type"] for v in d12["variables_glossary"] if v["name"] == "names"
                )
                assert "'Alice, Bob, '" in (d12["sample_run_summary"] or "")
                assert any("blank entries should be kept or filtered" in note for note in d12["sample_observations"])
                loop_step = next(step for step in d12["steps"] if step["line"] == 9)
                append_step = next(step for step in d12["steps"] if step["line"] == 10)
                assert len([change for change in loop_step["data_changes"] if "`name` now holds" in change]) == 3
                assert len([change for change in append_step["data_changes"] if "`items` now holds" in change]) == 3
                assert "Repeat the indented steps" in loop_step["plain_english"]
                assert "Remove spaces" in append_step["plain_english"]

                r12b = await session.call_tool(
                    "walkthrough_function",
                    {
                        "file_path": "tests/fixtures/teaching_edge_cases.py",
                        "function_name": "positive_total",
                        "sample_args": [[-2, 3]],
                        "run_sample": True,
                    },
                )
                d12b = _parse_tool_result(r12b)
                assert "returned 3" in d12b["sample_run_summary"]
                assert any("number is less than 0" in step["plain_english"] for step in d12b["steps"])
                assert any("Skip the remaining steps" in step["plain_english"] for step in d12b["steps"])
                loop_changes = next(step["data_changes"] for step in d12b["steps"] if "Repeat the indented steps" in step["plain_english"])
                assert any("number` now holds -2" in change for change in loop_changes)

                # 13. Verify explain_simply MCP prompt
                prompts_res = await session.list_prompts()
                assert any(p.name == "explain_simply" for p in prompts_res.prompts)
                prompt_res = await session.get_prompt(
                    "explain_simply",
                    {"file_path": SAMPLE_SERVICE, "function_name": "summarize_names"},
                )
                assert len(prompt_res.messages) > 0
                assert any(p.name == "teach_code_change" for p in prompts_res.prompts)
                change_prompt = await session.get_prompt(
                    "teach_code_change",
                    {
                        "problem_statement": "Explain this bug fix to a beginner.",
                        "files_changed": "src/example.py",
                        "checks_run": "pytest passed",
                    },
                )
                change_prompt_text = "\n".join(m.content.text for m in change_prompt.messages if hasattr(m.content, "text"))
                assert "SDLC" in change_prompt_text
                assert "check actually run" in change_prompt_text

                # 14. generate_flow_diagram (flowchart + sequence)
                r14a = await session.call_tool(
                    "generate_flow_diagram",
                    {"file_path": SAMPLE_SERVICE, "function_name": "get_user_service", "diagram_kind": "flowchart"},
                )
                d14a = _parse_tool_result(r14a)
                assert d14a["diagram_kind"] == "flowchart"
                assert "flowchart TD" in d14a["mermaid"]

                r14b = await session.call_tool(
                    "generate_flow_diagram",
                    {"file_path": SAMPLE_ROUTER, "function_name": "get_user_endpoint", "diagram_kind": "sequence"},
                )
                d14b = _parse_tool_result(r14b)
                assert d14b["diagram_kind"] == "sequence"
                assert "sequenceDiagram" in d14b["mermaid"]

                # 15. explain_api_endpoint (with Depends unwrapping)
                r15 = await session.call_tool(
                    "explain_api_endpoint",
                    {"file_path": SAMPLE_ROUTER, "route_or_function": "/users/{user_id}"},
                )
                d15 = _parse_tool_result(r15)
                assert d15["method"] == "GET"
                assert d15["path"] == "/users/{user_id}"
                assert any(d["dependency_name"] == "get_db" for d in d15["depends_chain"])

                # 16. search_codebase_concept
                r16 = await session.call_tool(
                    "search_codebase_concept",
                    {"query": "UserRepository", "directory": "tests/fixtures"},
                )
                d16 = _parse_tool_result(r16)
                assert d16["total_matches"] >= 1
                assert any(m["name"] == "UserRepository" for m in d16["matches"])

                # 17. explain_git_history
                r17 = await session.call_tool(
                    "explain_git_history",
                    {"file_path": "src/server/models.py", "limit": 3},
                )
                d17 = _parse_tool_result(r17)
                assert len(d17["commits"]) >= 1

                # 18. generate_unit_tests
                r18 = await session.call_tool(
                    "generate_unit_tests",
                    {
                        "file_path": "tests/fixtures/sample_formatter.py",
                        "function_name": "summarize_names",
                        "sample_args": [["Alice", " Bob "]],
                    },
                )
                d18 = _parse_tool_result(r18)
                assert "def test_summarize_names_sample_behavior" in d18["test_code"]
                assert "assert result == 'Alice, Bob'" in d18["test_code"]

                # 19. resolve_symbol_semantically (Jedi)
                r19 = await session.call_tool(
                    "resolve_symbol_semantically",
                    {"file_path": SAMPLE_ROUTER, "line": 18, "symbol_name": "get_user_service"},
                )
                d19 = _parse_tool_result(r19)
                assert any(d["name"] == "get_user_service" for d in d19["definitions"])

                # 20. get_repo_map_compact (SQLite + PageRank)
                r20 = await session.call_tool(
                    "get_repo_map_compact",
                    {"max_tokens": 800, "scope_dir": "tests/fixtures"},
                )
                d20 = _parse_tool_result(r20)
                assert d20["total_files_indexed"] >= 2
                assert len(d20["compact_text"]) > 0

                # 21. analyze_broken_file (tree-sitter-python)
                r21 = await session.call_tool(
                    "analyze_broken_file",
                    {"file_path": SAMPLE_SERVICE},
                )
                d21 = _parse_tool_result(r21)
                assert d21["has_syntax_errors"] is False
                assert any(s["name"] == "UserRepository" for s in d21["symbols"])

                # 22. Verify MCP Resources
                res_list = await session.list_resources()
                assert any(str(r.uri) == "codeanalyser://project-map" for r in res_list.resources)
                assert any(str(r.uri) == "codeanalyser://teaching-guide" for r in res_list.resources)
                pm_res = await session.read_resource("codeanalyser://project-map")
                assert len(pm_res.contents) > 0
                guide_res = await session.read_resource("codeanalyser://teaching-guide")
                assert "any MCP host LLM" in guide_res.contents[0].text

                # 23. set_project_root dynamic switching
                r_set = await session.call_tool(
                    "set_project_root",
                    {"path": str(ROOT / "tests" / "fixtures")},
                )
                d_set = _parse_tool_result(r_set)
                assert d_set["active_root"].endswith("fixtures")
                r_rel = await session.call_tool(
                    "analyze_file",
                    {"file_path": "sample_formatter.py"},
                )
                d_rel = _parse_tool_result(r_rel)
                assert d_rel["file"] == "sample_formatter.py"
                # Restore root
                await session.call_tool("set_project_root", {"path": str(ROOT)})

                # 24. Error case over MCP wire
                r_err = await session.call_tool(
                    "explain_function",
                    {"file_path": "tests/fixtures/does_not_exist.py", "function_name": "foo"},
                )
                d_err = _parse_tool_result(r_err)
                assert d_err["error"] == "file_not_found"

    anyio.run(_run)
