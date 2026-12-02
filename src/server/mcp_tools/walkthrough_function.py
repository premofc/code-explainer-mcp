"""walkthrough_function tool — beginner-friendly, end-to-end story of a function."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import (
    _find_functions,
    _parse_file_cached,
    analyze_data_flow,
    explain_function,
    get_execution_flow,
)
from ..common.logger import get_logger
from ..common.security import get_project_root
from ..models import (
    AnalyzerError,
    ExecutionFlow,
    FunctionWalkthrough,
    PlainVariableSummary,
    SubfunctionStep,
    WalkthroughStep,
)
from .trace_function_with_sample import trace_function_with_sample

logger = get_logger(__name__)

_PLAIN_TYPE_MAP = {
    "list": "an ordered list (collection) of items",
    "dict": "a key-value lookup table (dictionary)",
    "set": "a unique collection of items (no duplicates)",
    "tuple": "a fixed group of values",
    "str": "text (a string)",
    "int": "a whole number",
    "float": "a decimal number",
    "bool": "a True/False flag",
    "none": "nothing (empty / None)",
    "re.match | none": "a text-search match bookmark (or nothing if not found)",
    "re.pattern": "a compiled text-search rule (regex)",
}


def _to_plain_type(type_str: str) -> str:
    """Convert a Python type string into beginner-friendly plain English."""
    low = type_str.strip().lower()
    if low in _PLAIN_TYPE_MAP:
        return _PLAIN_TYPE_MAP[low]
    if low.startswith("list["):
        return f"an ordered list of items ({type_str})"
    if low.startswith("dict["):
        return f"a key-value lookup table ({type_str})"
    if low.startswith("optional[") or "| none" in low:
        return f"either {type_str} or nothing (None)"
    if type_str == "unknown":
        return "a value whose exact type is determined at runtime"
    return f"an object of type {type_str}"


def _lookup_docstring(abs_file: Path, func_name: str, class_name: str | None) -> str | None:
    """Best-effort docstring lookup for a resolved project sub-function."""
    try:
        _, tree = _parse_file_cached(abs_file)
        hits = _find_functions(tree, func_name)
        if class_name:
            hits = [h for h in hits if h.class_name == class_name] or hits
        if hits:
            return ast.get_docstring(hits[0].node)
    except Exception:
        pass
    return None


def build_walkthrough(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    sample_args: list[Any] | None = None,
    sample_kwargs: dict[str, Any] | None = None,
    run_sample: bool = True,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> FunctionWalkthrough | AnalyzerError:
    """Build a complete, beginner-friendly walkthrough of a function and its sub-functions."""
    eff_root = root
    if eff_root is None and project_root_override:
        eff_root = get_project_root(override=project_root_override)

    ef = explain_function(
        file_path,
        function_name,
        class_name=class_name,
        root=eff_root,
        scope_dir=scope_dir,
    )
    if isinstance(ef, AnalyzerError):
        return ef

    df = analyze_data_flow(
        file_path,
        function_name,
        class_name=class_name,
        root=eff_root,
        scope_dir=scope_dir,
        project_root_override=project_root_override,
    )

    flow = get_execution_flow(
        file_path,
        function_name,
        class_name=class_name,
        root=eff_root,
        scope_dir=scope_dir,
    )

    trace_res = None
    if run_sample:
        tr = trace_function_with_sample(
            file_path,
            function_name,
            class_name=class_name,
            sample_args=sample_args,
            sample_kwargs=sample_kwargs,
            root=eff_root,
            scope_dir=scope_dir,
            project_root_override=project_root_override,
        )
        if not isinstance(tr, AnalyzerError):
            trace_res = tr

    # 1. Use case summary
    doc = ef.function.docstring
    if doc:
        use_case = doc.splitlines()[0].strip()
    else:
        use_case = f"Runs `{ef.function.qualified_name}` with {len(ef.function.parameters)} input(s)."
    if ef.callers:
        caller_places = ", ".join(
            f"{c.enclosing or 'module level'} in {c.file}" for c in ef.callers[:3]
        )
        use_case += f" Called from: {caller_places}."

    # 2. Inputs summary
    inputs_summary: list[str] = []
    for p in ef.function.parameters:
        if p.name in ("self", "cls"):
            continue
        p_type = _to_plain_type(p.annotation) if p.annotation else "any value"
        default_note = f" (defaults to {p.default})" if p.default is not None else " (required)"
        inputs_summary.append(f"{p.name}: {p_type}{default_note}")

    # 3. Variables glossary
    variables_glossary: list[PlainVariableSummary] = []
    if not isinstance(df, AnalyzerError):
        for v in df.variables:
            actions = ", ".join(dict.fromkeys(e.action for e in v.events))
            variables_glossary.append(PlainVariableSummary(
                name=v.name,
                plain_type=_to_plain_type(v.inferred_type),
                role_in_function=f"First appears at line {v.first_line}; actions: {actions}.",
            ))

    # 4. Sub-function journey (full call chain)
    proj_root = eff_root or get_project_root(override=project_root_override)
    subfunction_journey: list[SubfunctionStep] = []
    if isinstance(flow, ExecutionFlow):
        seen_sub: set[tuple[int, str, str]] = set()
        for step in flow.steps:
            if step.depth == 0:
                continue
            key = (step.depth, step.file, step.qualified_name)
            if key in seen_sub:
                continue
            seen_sub.add(key)
            if step.resolved and not step.is_external:
                doc_str = _lookup_docstring(proj_root / step.file, step.function_name, step.class_name)
                purpose = doc_str.splitlines()[0].strip() if doc_str else f"Helper `{step.qualified_name}` in {step.file}."
            elif step.is_external:
                purpose = f"Built-in or external library call `{step.call_target}`."
            else:
                purpose = f"Unresolved or dynamic call `{step.call_target}`."
            subfunction_journey.append(SubfunctionStep(
                depth=step.depth,
                file=step.file,
                qualified_name=step.qualified_name,
                line=step.line,
                purpose=purpose,
                is_external=step.is_external,
            ))

    # 5. Map runtime variable changes by line from sample_trace
    line_changes: dict[int, list[str]] = {}
    if trace_res is not None:
        for tstep in trace_res.steps:
            if tstep.changed_vars:
                parts = []
                for v in tstep.variables:
                    if v.name in tstep.changed_vars:
                        len_str = f", {v.length} item(s)" if v.length is not None else ""
                        parts.append(f"{v.name} becomes {v.value_preview} ({v.type_name}{len_str})")
                if parts:
                    line_changes.setdefault(tstep.line, []).append("; ".join(parts))

    # 6. Plain-English line-by-line steps (skipping the docstring line)
    steps: list[WalkthroughStep] = []
    doc_first_line = ef.function.line_range[0] + 1
    for lb in ef.lines:
        if doc and lb.line == doc_first_line and lb.statement_type == "expr_call" and not lb.calls:
            continue
        changes = line_changes.get(lb.line)
        data_change = changes[0] if changes else None
        steps.append(WalkthroughStep(
            line=lb.line,
            plain_english=lb.description,
            data_change=data_change,
        ))

    # 7. Sample run summary
    sample_summary = None
    if trace_res is not None:
        args_desc = ", ".join(trace_res.sample_args_used)
        if trace_res.exception:
            sample_summary = f"Ran with ({args_desc}) -> raised {trace_res.exception}"
        else:
            sample_summary = (
                f"Ran with ({args_desc}) -> returned {trace_res.return_value_preview} "
                f"({trace_res.return_type}) in {trace_res.total_steps_executed} step(s)."
            )

    rel_file = str((proj_root / file_path).resolve().relative_to(proj_root)).replace("\\", "/") if not Path(file_path).is_absolute() else file_path

    return FunctionWalkthrough(
        file=rel_file,
        function_name=function_name,
        class_name=ef.function.class_name,
        use_case_summary=use_case,
        called_from=ef.callers,
        inputs_summary=inputs_summary,
        variables_glossary=variables_glossary,
        steps=steps,
        subfunction_journey=subfunction_journey,
        sample_run_summary=sample_summary,
        sample_trace=trace_res,
    )


def register(server: MCPServer) -> None:
    """Register the walkthrough_function tool on the given server."""

    @server.tool(
        name="walkthrough_function",
        title="Beginner-friendly end-to-end function walkthrough",
        description=(
            "Produce a complete, beginner-friendly walkthrough of a Python function "
            "(ideal for someone who does not know the codebase). Combines: "
            "(1) business use case & where it is called from, "
            "(2) plain-English variable glossary (e.g. 'ordered list', 'key-value lookup'), "
            "(3) step-by-step plain-English flow, "
            "(4) full sub-function journey across the codebase with each helper's purpose, and "
            "(5) a live sample dry-run showing real data flowing in and out.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  function_name: Function or method name to explain.\n"
            "  class_name: Optional class name if analyzing a method.\n"
            "  sample_args: Optional list of sample positional arguments for the live trace.\n"
            "  sample_kwargs: Optional dict of sample keyword arguments for the live trace.\n"
            "  run_sample: Whether to run the sandboxed sample trace (default True).\n"
            "  scope_dir: Optional subproject directory.\n"
            "  project_root: Optional root override (must be in allowed roots)."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def walkthrough_function(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        sample_args: list[Any] | None = None,
        sample_kwargs: dict[str, Any] | None = None,
        run_sample: bool = True,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> FunctionWalkthrough | AnalyzerError:
        """Return a beginner-friendly end-to-end walkthrough of a function."""
        logger.info("walkthrough_function called: file=%s func=%s", file_path, function_name)
        try:
            return build_walkthrough(
                file_path,
                function_name,
                class_name=class_name,
                sample_args=sample_args,
                sample_kwargs=sample_kwargs,
                run_sample=run_sample,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("walkthrough_function unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
