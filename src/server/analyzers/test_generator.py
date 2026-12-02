"""Pytest unit-test scaffold generator using sample trace & mocked dependencies."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..analyzer import _load_python_ast, _resolve_target_function
from ..models import AnalyzerError, GeneratedTestResult


def generate_unit_tests(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    sample_args: list[Any] | None = None,
    sample_kwargs: dict[str, Any] | None = None,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> GeneratedTestResult | AnalyzerError:
    """Generate a ready-to-review pytest unit test using observed sample behavior."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, _, tree = loaded

    hit = _resolve_target_function(tree, file_path, function_name, class_name)
    if isinstance(hit, AnalyzerError):
        return hit

    rel = str(resolved.relative_to(project_root)).replace("\\", "/")
    module_path = rel[:-3].replace("/", ".")
    if module_path.startswith("src."):
        module_path = module_path[4:]

    from ..mcp_tools.trace_function_with_sample import trace_function_with_sample

    tr = trace_function_with_sample(
        file_path,
        function_name,
        class_name=class_name,
        sample_args=sample_args,
        sample_kwargs=sample_kwargs,
        root=project_root,
        scope_dir=scope_dir,
        project_root_override=project_root_override,
    )

    args_str = ", ".join(tr.sample_args_used) if not isinstance(tr, AnalyzerError) else ""
    if not isinstance(tr, AnalyzerError) and tr.sample_kwargs_used:
        kw_str = ", ".join(f"{k}={v}" for k, v in tr.sample_kwargs_used.items())
        args_str = f"{args_str}, {kw_str}" if args_str else kw_str

    import_target = hit.class_name or function_name
    lines = [
        '"""Auto-scaffolded unit tests — review assertions before committing."""',
        "",
        "from unittest.mock import MagicMock, patch",
        f"from {module_path} import {import_target}",
        "",
        "",
        f"def test_{function_name}_sample_behavior():",
    ]

    mocked: list[str] = []
    if not isinstance(tr, AnalyzerError) and tr.mocked_modules:
        mocked = tr.mocked_modules
        lines.append(f"    # External/missing modules mocked during trace: {', '.join(mocked)}")

    if hit.class_name:
        lines.append(f"    obj = {hit.class_name}()")
        call_expr = f"obj.{function_name}({args_str})"
    else:
        call_expr = f"{function_name}({args_str})"

    if not isinstance(tr, AnalyzerError) and tr.exception:
        exc_type = tr.exception.split(":", 1)[0].strip()
        lines.append("    import pytest")
        lines.append(f"    with pytest.raises({exc_type}):")
        lines.append(f"        {call_expr}")
    elif not isinstance(tr, AnalyzerError) and tr.return_value_preview is not None:
        lines.append(f"    result = {call_expr}")
        lines.append(f"    assert result == {tr.return_value_preview}")
    else:
        lines.append(f"    result = {call_expr}")
        lines.append("    assert result is not None")

    test_file_suggestion = f"tests/test_{resolved.stem}.py"
    notes = [
        "Does not write to disk — review and adjust edge cases or mocks before saving.",
    ]
    if isinstance(tr, AnalyzerError):
        notes.append(f"Sample trace could not run ({tr.message}); assertion is a placeholder.")

    return GeneratedTestResult(
        file=rel,
        function_name=function_name,
        class_name=hit.class_name,
        test_file_suggestion=test_file_suggestion,
        test_code="\n".join(lines) + "\n",
        mocked_targets=mocked,
        notes=notes,
    )
