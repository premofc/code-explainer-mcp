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
    "list": "an ordered list of items",
    "dict": "a key-value lookup table",
    "set": "a collection that keeps only unique items",
    "tuple": "a fixed group of values",
    "str": "text (a string)",
    "int": "a whole number",
    "float": "a decimal number",
    "bool": "a True/False flag",
    "none": "nothing (empty / None)",
    "re.match | none": "a text-search match bookmark (or nothing if not found)",
    "re.pattern": "a compiled text-search rule (regex)",
    "session": "a database connection used for a group of queries",
}


def _to_plain_type(type_str: str) -> str:
    """Convert a Python type string into beginner-friendly plain English."""
    low = type_str.strip().lower()
    if low in _PLAIN_TYPE_MAP:
        return _PLAIN_TYPE_MAP[low]
    if low.startswith("list[") or low.startswith("sequence["):
        inner = type_str[type_str.find("[") + 1 : -1]
        return f"an ordered list of {_to_plain_type(inner)}"
    if low.startswith("set["):
        inner = type_str[type_str.find("[") + 1 : -1]
        return f"a collection of unique {_to_plain_type(inner)}"
    if low.startswith("dict["):
        inner = type_str[type_str.find("[") + 1 : -1]
        key_type, _, value_type = inner.partition(",")
        if value_type:
            return f"a lookup table with {_to_plain_type(key_type)} keys and {_to_plain_type(value_type)} values"
        return "a key-value lookup table"
    if low.startswith("optional["):
        inner = type_str[type_str.find("[") + 1 : -1]
        return f"either {_to_plain_type(inner)} or nothing"
    if " | " in type_str:
        return " or ".join(_to_plain_type(part) for part in type_str.split(" | "))
    if low == "unknown":
        return "a value whose exact type is determined at runtime"
    return f"an object of type {type_str}"


def _infer_loop_variable_types(function_source: str) -> dict[str, str]:
    """Infer simple for-loop item types from annotated parameters such as list[str]."""
    try:
        tree = ast.parse(function_source)
    except SyntaxError:
        return {}
    fn = next((n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
    if fn is None:
        return {}

    parameter_types = {
        arg.arg: ast.unparse(arg.annotation)
        for arg in fn.args.args
        if arg.annotation is not None
    }
    inferred: dict[str, str] = {}
    for node in ast.walk(fn):
        if not isinstance(node, (ast.For, ast.AsyncFor)) or not isinstance(node.target, ast.Name):
            continue
        if not isinstance(node.iter, ast.Name):
            continue
        container_type = parameter_types.get(node.iter.id, "")
        if "[" in container_type and container_type.endswith("]"):
            inferred[node.target.id] = container_type[container_type.find("[") + 1 : -1]
    return inferred


def _plain_expression(node: ast.AST) -> str:
    """Describe a few common expressions without requiring the learner to know Python syntax."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return f"the text {node.value!r}"
        if node.value is None:
            return "nothing"
        return repr(node.value)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        receiver = _plain_expression(node.func.value)
        if node.func.attr == "strip":
            return f"{receiver} with spaces removed from the beginning and end"
        if node.func.attr == "join" and node.args:
            return f"the values in {_plain_expression(node.args[0])} combined with {receiver} between them"
        if node.func.attr == "append" and node.args:
            return f"{_plain_expression(node.args[0])} added to the end of {receiver}"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return f"{_plain_expression(node.left)} plus {_plain_expression(node.right)}"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return f"the remainder when {_plain_expression(node.left)} is divided by {_plain_expression(node.right)}"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
        return f"{_plain_expression(node.left)} minus {_plain_expression(node.right)}"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        return f"{_plain_expression(node.left)} multiplied by {_plain_expression(node.right)}"
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return f"the opposite of ({_plain_expression(node.operand)})"
    return f"the result of `{ast.unparse(node)}`"


def _plain_condition(node: ast.AST) -> str:
    """Translate common beginner condition expressions into readable questions."""
    if isinstance(node, ast.Compare) and len(node.ops) == len(node.comparators) == 1:
        left, op, right = node.left, node.ops[0], node.comparators[0]
        if (
            isinstance(left, ast.BinOp)
            and isinstance(left.op, ast.Mod)
            and isinstance(left.right, ast.Constant)
            and left.right.value == 2
            and isinstance(right, ast.Constant)
            and right.value == 0
        ):
            if isinstance(op, ast.Eq):
                return f"`{ast.unparse(left.left)}` is even"
            if isinstance(op, ast.NotEq):
                return f"`{ast.unparse(left.left)}` is odd"
        comparisons = {
            ast.Eq: "is equal to",
            ast.NotEq: "is different from",
            ast.Gt: "is greater than",
            ast.GtE: "is at least",
            ast.Lt: "is less than",
            ast.LtE: "is at most",
            ast.Is: "is",
            ast.IsNot: "is not",
            ast.In: "appears in",
            ast.NotIn: "does not appear in",
        }
        for operator_type, words in comparisons.items():
            if isinstance(op, operator_type):
                return f"{_plain_expression(left)} {words} {_plain_expression(right)}"
    if isinstance(node, ast.BoolOp):
        glue = " and " if isinstance(node.op, ast.And) else " or "
        return glue.join(f"({_plain_condition(value)})" for value in node.values)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return f"not ({_plain_condition(node.operand)})"
    return f"`{ast.unparse(node)}` is true"


def _plain_step_description(function_source: str, absolute_line: int, start_line: int, fallback: str) -> str:
    """Turn common teaching examples into direct, readable step descriptions."""
    try:
        tree = ast.parse(function_source)
        relative_line = absolute_line - start_line + 1
        matches = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.stmt) and node.lineno == relative_line
        ]
        stmt = matches[-1]
    except (SyntaxError, IndexError):
        return fallback
    if isinstance(stmt, ast.For) and isinstance(stmt.target, ast.Name):
        return f"Repeat the indented steps once for each value in `{ast.unparse(stmt.iter)}`, calling the current value `{stmt.target.id}`."
    if isinstance(stmt, ast.If):
        alternate = " Otherwise, follow the alternate path." if stmt.orelse else " Otherwise, skip this indented path."
        return f"If {_plain_condition(stmt.test)}, follow this indented path.{alternate}"
    if isinstance(stmt, ast.While):
        return f"Repeat the indented steps as long as {_plain_condition(stmt.test)} remains true."
    if isinstance(stmt, ast.Break):
        return "Stop repeating the current loop."
    if isinstance(stmt, ast.Continue):
        return "Skip the remaining steps for this item and continue with the next loop item."
    if isinstance(stmt, ast.Raise):
        return "Raise an error here, which stops the normal path unless surrounding code handles it."
    if isinstance(stmt, ast.Try):
        return "Try these steps; if one raises a matching error, follow its recovery block instead."
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        value = stmt.value
        if value is not None and len(targets) == 1 and isinstance(targets[0], ast.Name):
            name = targets[0].id
            if isinstance(value, ast.List) and not value.elts:
                return f"Create `{name}` as an empty ordered list."
            if isinstance(value, ast.Dict) and not value.keys:
                return f"Create `{name}` as an empty key-value lookup table."
            return f"Store {_plain_expression(value)} in `{name}`."
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute):
        call = stmt.value
        if call.func.attr == "append" and call.args:
            item = call.args[0]
            if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute) and item.func.attr == "strip":
                return f"Remove spaces from the beginning and end of `{ast.unparse(item.func.value)}`, then add the result to the end of `{ast.unparse(call.func.value)}`."
            return f"Add {_plain_expression(item)} to the end of `{ast.unparse(call.func.value)}`."
    if isinstance(stmt, ast.Return):
        if stmt.value is None:
            return "Finish this function and send no value back."
        if isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute) and stmt.value.func.attr == "join":
            return f"Combine the values in `{ast.unparse(stmt.value.args[0])}` with `{ast.unparse(stmt.value.func.value)}` between them, then send the text back."
        return f"Send {_plain_expression(stmt.value)} back to the code that called this function."
    return fallback


def _plain_method_purpose(call_target: str) -> str | None:
    """Explain standard collection and text methods commonly found in beginner code."""
    method = call_target.rsplit(".", 1)[-1]
    purposes = {
        "append": "Adds one item to the end of a list.",
        "extend": "Adds each item from another collection to a list.",
        "strip": "Removes whitespace from the beginning and end of text.",
        "join": "Combines text items, placing this text between each item.",
        "get": "Looks up a value by key in a dictionary, with an optional fallback.",
        "items": "Provides the key and value pairs stored in a dictionary.",
        "keys": "Provides the keys stored in a dictionary.",
        "values": "Provides the values stored in a dictionary.",
        "lower": "Changes text to lowercase.",
        "upper": "Changes text to uppercase.",
        "split": "Splits text into a list of smaller text pieces.",
        "replace": "Replaces matching text with different text.",
        "sort": "Sorts a list in place.",
        "sorted": "Creates a sorted copy of a collection.",
        "len": "Counts how many items or characters there are.",
    }
    return purposes.get(method)


def _contains_blank_text(value: Any) -> bool:
    """Return whether a nested sample value contains empty or whitespace-only text."""
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        return any(_contains_blank_text(k) or _contains_blank_text(v) for k, v in value.items())
    if isinstance(value, (list, tuple, set)):
        return any(_contains_blank_text(item) for item in value)
    return False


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
    mock_modules: list[str] | None = None,
    mock_behaviors: dict[str, dict[str, Any]] | None = None,
    run_sample: bool = False,
    inherit_environment: bool = False,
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
            mock_modules=mock_modules,
            mock_behaviors=mock_behaviors,
            inherit_environment=inherit_environment,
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
    loop_types = _infer_loop_variable_types(ef.source)
    if not isinstance(df, AnalyzerError):
        for v in df.variables:
            actions = {e.action for e in v.events}
            inferred_type = loop_types.get(v.name, v.inferred_type)
            role_parts = []
            if "parameter" in actions:
                role_parts.append("Input supplied by the caller")
            if "annotated" in actions or "initialized" in actions:
                role_parts.append("Created or given a type inside this function")
            if "loop_target" in actions:
                role_parts.append("Holds the current item while the loop repeats")
            if "mutated" in actions:
                role_parts.append("Changed as the function runs")
            if "returned" in actions:
                role_parts.append("Used in the value sent back to the caller")
            if not role_parts:
                role_parts.append("Used while this function runs")
            variables_glossary.append(PlainVariableSummary(
                name=v.name,
                plain_type=_to_plain_type(inferred_type),
                role_in_function=". ".join(role_parts) + ".",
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
            common_method = _plain_method_purpose(step.call_target)
            if common_method:
                purpose = common_method
            elif step.resolved and not step.is_external:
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
                is_external=step.is_external and common_method is None,
            ))

    # 5. Line events observe values before that line executes. Attribute the
    # next event's changed values to the source line that ran in between.
    line_changes: dict[int, list[str]] = {}
    if trace_res is not None:
        previous_line: int | None = None
        for tstep in trace_res.steps:
            if previous_line is not None and tstep.event in ("line", "return", "exception"):
                for value in tstep.variables:
                    if value.changed:
                        kind = {
                            "list": "ordered list",
                            "dict": "lookup table",
                            "set": "unique-item collection",
                            "tuple": "fixed group of values",
                            "str": "text",
                            "int": "whole number",
                            "float": "decimal number",
                            "bool": "true/false value",
                            "NoneType": "nothing",
                        }.get(value.type_name, value.type_name)
                        amount = ""
                        if value.length is not None:
                            unit = "characters" if value.type_name == "str" else "items"
                            if value.type_name != "str" and value.length == 1:
                                unit = "item"
                            amount = f"; {value.length} {unit}"
                        line_changes.setdefault(previous_line, []).append(
                            f"`{value.name}` now holds {value.value_preview} ({kind}{amount})."
                        )
            if tstep.event == "line":
                previous_line = tstep.line

    # 6. Plain-English line-by-line steps (skipping the docstring line)
    steps: list[WalkthroughStep] = []
    doc_first_line = ef.function.line_range[0] + 1
    for lb in ef.lines:
        if doc and lb.line == doc_first_line and lb.statement_type == "expr_call" and not lb.calls:
            continue
        changes = line_changes.get(lb.line, [])
        steps.append(WalkthroughStep(
            line=lb.line,
            plain_english=_plain_step_description(
                ef.source,
                lb.line,
                ef.function.line_range[0],
                lb.description,
            ),
            data_change=" ".join(changes) if changes else None,
            data_changes=changes,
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

    sample_observations: list[str] = []
    if trace_res is not None:
        if trace_res.program_output:
            printed = trace_res.program_output[:500]
            suffix = " (captured output was capped at 8 KiB)" if trace_res.program_output_truncated else ""
            sample_observations.append(f"The sample printed: {printed!r}{suffix}")
        if trace_res.inherits_environment:
            sample_observations.append(
                "This trace inherited the MCP server's environment variables. Use this only for trusted code because those variables may contain credentials."
            )
        else:
            sample_observations.append(
                "This trace used a reduced environment and did not inherit the MCP server's application environment variables."
            )
        if trace_res.mocked_modules:
            sample_observations.extend(trace_res.mocking_notes)
        input_parameters = [p for p in ef.function.parameters if p.name not in ("self", "cls")]
        blank_inputs = [
            p.name for p, value in zip(input_parameters, sample_args or [])
            if _contains_blank_text(value)
        ]
        blank_inputs.extend(
            name for name, value in (sample_kwargs or {}).items()
            if _contains_blank_text(value) and name not in blank_inputs
        )
        for name in blank_inputs:
            sample_observations.append(
                f"Sample input `{name}` includes empty or whitespace-only text. "
                f"This run returned {trace_res.return_value_preview}; check whether blank entries should be kept or filtered."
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
        sample_observations=sample_observations,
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
            "(5) an optional sample trace showing real data flowing in and out. The trace executes project code in a subprocess with a timeout, but is not a security sandbox; run it only for trusted code.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  function_name: Function or method name to explain.\n"
            "  class_name: Optional class name if analyzing a method.\n"
            "  sample_args: Optional list of sample positional arguments for the live trace.\n"
            "  sample_kwargs: Optional dict of sample keyword arguments for the live trace.\n"
            "  mock_modules: Optional external modules to replace during a trusted sample trace.\n"
            "  mock_behaviors: Optional dotted mock target behaviors; outputs are simulations, not real service responses.\n"
            "  run_sample: Whether to execute a sample trace (default False; enable only for trusted code).\n"
            "  inherit_environment: Whether to pass server environment variables to the trace (default False).\n"
            "  scope_dir: Optional subproject directory.\n"
            "  project_root: Optional root override (must be in allowed roots)."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
            openWorldHint=True,
        ),
    )
    def walkthrough_function(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        sample_args: list[Any] | None = None,
        sample_kwargs: dict[str, Any] | None = None,
        mock_modules: list[str] | None = None,
        mock_behaviors: dict[str, dict[str, Any]] | None = None,
        run_sample: bool = False,
        inherit_environment: bool = False,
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
                mock_modules=mock_modules,
                mock_behaviors=mock_behaviors,
                run_sample=run_sample,
                inherit_environment=inherit_environment,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("walkthrough_function unexpected error: %s", exc)
            return AnalyzerError(error="read_error", message=f"Unexpected error: {exc}")
