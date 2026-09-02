"""Deterministic Python code analysis using the `ast` module.

This module extracts *facts* about a function -- no interpretation, no LLM.
The host LLM (Devin) takes these structured facts and turns them into a
plain-English, line-by-line explanation at whatever level the caller wants.

Public entry point: :func:`explain_function`, which returns a
:class:`FunctionExplanation` (or :class:`AnalyzerError`).
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

from .models import (
    AnalyzerError,
    CallInfo,
    CallerInfo,
    ClassInfo,
    ErrorHandlingResult,
    ExecutionFlow,
    FileAnalysis,
    FileClassification,
    FlowStep,
    FunctionExplanation,
    FunctionSignature,
    FunctionSummary,
    FunctionSummaryEntry,
    ImportInfo,
    LineBreakdown,
    Parameter,
    ReturnInfo,
    SimplificationHint,
    SymbolInfo,
)
from .common.logger import get_logger
from .common.security import PathError, get_project_root, resolve_within_root

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Source helpers
# ---------------------------------------------------------------------------


def _read_source(path: Path) -> str:
    """Read a Python source file as text, raising a clear error on failure."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Fall back to the default encoding with BOM handling.
        return path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise OSError(f"Could not read {path}: {exc}") from exc


def _unparse(node: ast.AST) -> str:
    """Best-effort source text for a node, via ast.unparse."""
    try:
        return ast.unparse(node)
    except Exception:
        return "<unparseable>"


def _source_segment(source: str, node: ast.AST) -> str:
    """Return the exact source text covered by *node*, or ast.unparse fallback."""
    seg = ast.get_source_segment(source, node)
    if seg is not None:
        return seg
    return _unparse(node)


# ---------------------------------------------------------------------------
# Import resolution
# ---------------------------------------------------------------------------


def _build_import_map(module_tree: ast.Module) -> dict[str, str]:
    """Map every imported top-level name to its source module.

    For ``import a.b.c as x`` the name ``x`` maps to ``a.b.c``.
    For ``import a.b`` the name ``a`` maps to ``a`` (the bound name).
    For ``from m import n`` the name ``n`` maps to ``m``.
    """
    imports: dict[str, str] = {}
    for node in module_tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                imports[bound] = alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            # Prefix with dots for relative imports so callers can detect
            # them via startswith("."). node.level is the number of dots.
            if node.level > 0:
                module = "." * node.level + module
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                imports[bound] = module
    return imports


def _resolve_call_source(func: ast.expr, imports: dict[str, str]) -> str | None:
    """Resolve the module an imported name comes from, for a Call's func.

    - ``foo(...)``        -> imports.get('foo')
    - ``obj.method(...)`` -> imports.get('obj')  (the object's origin)
    - anything else       -> None
    """
    if isinstance(func, ast.Name):
        return imports.get(func.id)
    if isinstance(func, ast.Attribute):
        # Walk down to the root object name.
        root = func.value
        while isinstance(root, ast.Attribute):
            root = root.value
        if isinstance(root, ast.Name):
            return imports.get(root.id)
    return None


# ---------------------------------------------------------------------------
# Function location
# ---------------------------------------------------------------------------


class _FuncHit:
    """A located function definition with its enclosing class (if any)."""

    def __init__(self, node: ast.FunctionDef | ast.AsyncFunctionDef, class_name: str | None):
        self.node = node
        self.class_name = class_name


def _find_functions(tree: ast.Module, name: str) -> list[_FuncHit]:
    """Return every function/method named *name* in the module.

    Descends into class bodies and nested functions so that methods and
    locally-defined helpers are found, but does not stop at the first match.
    """
    hits: list[_FuncHit] = []

    def visit(node: ast.AST, class_name: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, child.name)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if child.name == name:
                    hits.append(_FuncHit(child, class_name))
                # Recurse into the function body to find nested defs of the
                # same name (rare, but possible).
                visit(child, class_name)
            else:
                visit(child, class_name)

    visit(tree, None)
    return hits


# ---------------------------------------------------------------------------
# Signature extraction
# ---------------------------------------------------------------------------


def _extract_parameters(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[Parameter]:
    args = node.args
    params: list[Parameter] = []

    # Positional-only, normal, then vararg, kwonly, kwarg.
    def _add(arg: ast.arg, default: ast.expr | None, kind: Parameter.model_fields["kind"].default) -> None:
        annotation = _unparse(arg.annotation) if arg.annotation is not None else None
        default_text = _unparse(default) if default is not None else None
        params.append(Parameter(name=arg.arg, annotation=annotation, default=default_text, kind=kind))

    # Positional-only args.
    pos_defaults = args.defaults  # defaults for the trailing positional args
    n_pos_only = len(args.posonlyargs)
    n_normal = len(args.args)
    n_defaults = len(pos_defaults)
    # Defaults align to the *end* of (posonly + normal).
    total_pos = n_pos_only + n_normal
    for i, arg in enumerate(args.posonlyargs):
        default_idx = i - (total_pos - n_defaults)
        default = pos_defaults[default_idx] if default_idx >= 0 else None
        _add(arg, default, "positional")

    for i, arg in enumerate(args.args):
        default_idx = (n_pos_only + i) - (total_pos - n_defaults)
        default = pos_defaults[default_idx] if default_idx >= 0 else None
        _add(arg, default, "positional")

    if args.vararg:
        _add(args.vararg, None, "args")
    for i, arg in enumerate(args.kwonlyargs):
        default = args.kw_defaults[i] if i < len(args.kw_defaults) else None
        _add(arg, default, "positional")
    if args.kwarg:
        _add(args.kwarg, None, "kwargs")

    return params


def _extract_returns(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ReturnInfo]:
    """Collect return statements that belong to *this* function only.

    Critically, we do NOT descend into nested function/class definitions,
    so a ``return`` inside an inner helper is not misattributed to the
    outer function.
    """
    returns: list[ReturnInfo] = []

    def visit(n: ast.AST) -> None:
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue  # skip nested scopes
            if isinstance(child, ast.Return):
                value_kind = _classify_return_value(child.value)
                value = _unparse(child.value) if child.value is not None else None
                returns.append(ReturnInfo(line=child.lineno, value=value, value_kind=value_kind))
            visit(child)

    visit(node)
    return returns


def _classify_return_value(value: ast.expr | None):
    if value is None:
        return "none"
    if isinstance(value, ast.Call):
        return "call"
    if isinstance(value, (ast.Constant,)):
        # `return None` is semantically the same as a bare `return`.
        if value.value is None:
            return "none"
        return "literal"
    if isinstance(value, ast.Name):
        return "name"
    if isinstance(value, ast.BinOp):
        return "binop"
    if isinstance(value, ast.Compare):
        return "compare"
    return "other"


# ---------------------------------------------------------------------------
# Line-by-line breakdown
# ---------------------------------------------------------------------------

# Map ast statement types to the LineBreakdown.statement_type literal.
_STMT_TYPE_MAP = {
    ast.Assign: "assignment",
    ast.AugAssign: "aug_assignment",
    ast.AnnAssign: "ann_assignment",
    ast.Return: "return",
    ast.If: "if",
    ast.For: "for",
    ast.While: "while",
    ast.With: "with",
    ast.AsyncFor: "for",
    ast.AsyncWith: "with",
    ast.Try: "try",
    ast.Raise: "raise",
    ast.Expr: "expr_call",
    ast.Import: "import",
    ast.ImportFrom: "import",
    ast.Pass: "pass",
    ast.Break: "break",
    ast.Continue: "continue",
    ast.FunctionDef: "function_def",
    ast.AsyncFunctionDef: "function_def",
    ast.ClassDef: "class_def",
    ast.Assert: "assert",
    ast.Global: "global",
    ast.Nonlocal: "nonlocal",
    ast.Delete: "delete",
}


def _statement_type(node: ast.stmt) -> str:
    return _STMT_TYPE_MAP.get(type(node), "other")


def _collect_calls(node: ast.AST, imports: dict[str, str]) -> list[CallInfo]:
    """Find all Call nodes inside *node* (not recursing into nested defs)."""
    calls: list[CallInfo] = []

    def visit(n: ast.AST) -> None:
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Call):
                calls.append(_call_info(child, imports))
            visit(child)

    visit(node)
    return calls


def _call_info(call: ast.Call, imports: dict[str, str]) -> CallInfo:
    func = call.func
    is_method = isinstance(func, ast.Attribute)
    name = _unparse(func)
    source = _resolve_call_source(func, imports)
    arg_count = len(call.args) + len(call.keywords)
    return CallInfo(name=name, is_method=is_method, arg_count=arg_count, line=call.lineno, resolved_source=source)


def _collect_references(node: ast.AST) -> list[str]:
    """Names referenced on this statement (variables, attributes, imports)."""
    refs: set[str] = set()

    def visit(n: ast.AST) -> None:
        for child in ast.iter_child_nodes(n):
            if isinstance(child, ast.Name):
                refs.add(child.id)
            elif isinstance(child, ast.Attribute):
                refs.add(_unparse(child))
            visit(child)

    visit(node)
    return sorted(refs)


def _describe_statement(node: ast.stmt, source: str) -> str:
    """A short factual description of what the statement does."""
    if isinstance(node, ast.Assign):
        targets = ", ".join(_unparse(t) for t in node.targets)
        return f"assigns {_unparse(node.value)} to {targets}"
    if isinstance(node, ast.AugAssign):
        op = _unparse(node.op) if hasattr(node.op, "__class__") else ""
        return f"updates {target_text(node.target)} with {op}= {_unparse(node.value)}"
    if isinstance(node, ast.AnnAssign):
        tgt = _unparse(node.target)
        ann = _unparse(node.annotation)
        if node.value:
            return f"declares {tgt}: {ann} = {_unparse(node.value)}"
        return f"declares {tgt}: {ann}"
    if isinstance(node, ast.Return):
        if node.value is None:
            return "returns from the function with no value"
        return f"returns {_unparse(node.value)}"
    if isinstance(node, ast.If):
        return f"if {_unparse(node.test)} is true, runs the following block"
    if isinstance(node, ast.For):
        return f"loops over {_unparse(node.iter)}, binding each item to {_unparse(node.target)}"
    if isinstance(node, ast.AsyncFor):
        return f"asynchronously loops over {_unparse(node.iter)}, binding each item to {_unparse(node.target)}"
    if isinstance(node, ast.While):
        return f"loops while {_unparse(node.test)} is true"
    if isinstance(node, (ast.With, ast.AsyncWith)):
        items = ", ".join(_unparse(i.context_expr) for i in node.items)
        return f"opens a context manager ({items}) for the following block"
    if isinstance(node, ast.Try):
        return "tries the following block, handling exceptions in the except/finally clauses"
    if isinstance(node, ast.Raise):
        if node.exc:
            return f"raises {_unparse(node.exc)}"
        return "re-raises the current exception"
    if isinstance(node, ast.Expr):
        return f"evaluates {_unparse(node.value)} for its side effect"
    if isinstance(node, ast.Import):
        names = ", ".join(a.name for a in node.names)
        return f"imports {names}"
    if isinstance(node, ast.ImportFrom):
        names = ", ".join(a.name for a in node.names)
        return f"imports {names} from {node.module or '.'}"
    if isinstance(node, ast.Pass):
        return "does nothing (placeholder)"
    if isinstance(node, ast.Break):
        return "exits the nearest loop"
    if isinstance(node, ast.Continue):
        return "skips to the next iteration of the nearest loop"
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        async_kw = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
        return f"defines {async_kw}function {node.name}"
    if isinstance(node, ast.ClassDef):
        return f"defines class {node.name}"
    if isinstance(node, ast.Assert):
        return f"asserts that {_unparse(node.test)} is true"
    if isinstance(node, ast.Global):
        return f"declares {', '.join(node.names)} as module-level globals"
    if isinstance(node, ast.Nonlocal):
        return f"declares {', '.join(node.names)} as enclosing-scope variables"
    if isinstance(node, ast.Delete):
        return f"deletes {', '.join(_unparse(t) for t in node.targets)}"
    return f"executes a {type(node).__name__} statement"


def target_text(node: ast.expr) -> str:
    return _unparse(node)


def _line_breakdown(node: ast.FunctionDef | ast.AsyncFunctionDef, source: str, imports: dict[str, str]) -> list[LineBreakdown]:
    """Produce a LineBreakdown for every statement in the function body.

    Recurses into compound statements (if/for/while/with/try) so that inner
    statements are also described, but skips nested function/class bodies
    (those are separate scopes).
    """
    lines: list[LineBreakdown] = []

    def visit(n: ast.AST, depth: int) -> None:
        for child in ast.iter_child_nodes(n):
            if not isinstance(child, ast.stmt):
                continue
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # Nested def/class is its own scope; note it but don't recurse.
                lines.append(LineBreakdown(
                    line=child.lineno,
                    statement_type=_statement_type(child),
                    description=_describe_statement(child, source),
                    calls=[],
                    references=[child.name] if hasattr(child, "name") else [],
                ))
                continue
            calls = _collect_calls(child, imports)
            refs = _collect_references(child)
            lines.append(LineBreakdown(
                line=child.lineno,
                statement_type=_statement_type(child),
                description=_describe_statement(child, source),
                calls=calls,
                references=refs,
            ))
            # Recurse into compound statement bodies.
            if isinstance(child, (ast.If, ast.For, ast.While, ast.With, ast.AsyncWith, ast.AsyncFor, ast.Try)):
                visit(child, depth + 1)

    visit(node, 0)
    lines.sort(key=lambda lb: lb.line)
    return lines


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def _has_node_type(node: ast.AST, cls: type) -> bool:
    for child in ast.walk(node):
        if isinstance(child, cls):
            return True
    return False


def _is_generator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Yield) or isinstance(child, ast.YieldFrom):
            return True
    return False


def _external_libraries(node: ast.FunctionDef | ast.AsyncFunctionDef, imports: dict[str, str]) -> list[str]:
    libs: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            src = _resolve_call_source(child.func, imports)
            if src:
                # Use the top-level package name.
                libs.add(src.split(".")[0])
    return sorted(libs)


def _estimate_complexity(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Rough heuristic from nesting depth and branch count."""
    branches = 0
    max_depth = 0

    def visit(n: ast.AST, depth: int) -> None:
        nonlocal branches, max_depth
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.If, ast.For, ast.While, ast.Try, ast.AsyncFor)):
                branches += 1
                max_depth = max(max_depth, depth + 1)
                visit(child, depth + 1)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            else:
                visit(child, depth)

    visit(node, 0)
    if max_depth >= 3 or branches >= 6:
        return "high"
    if max_depth >= 2 or branches >= 3:
        return "medium"
    return "low"


# ---------------------------------------------------------------------------
# Simplification detection
# ---------------------------------------------------------------------------


def _detect_simplifications(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[SimplificationHint]:
    hints: list[SimplificationHint] = []

    for child in ast.walk(node):
        if isinstance(child, ast.For):
            hint = _check_list_comprehension(child)
            if hint:
                hints.append(hint)
            hint = _check_enumerate_pattern(child)
            if hint:
                hints.append(hint)
            hint = _check_sum_pattern(child)
            if hint:
                hints.append(hint)
        if isinstance(child, ast.AugAssign):
            hint = _check_string_concat(child)
            if hint:
                hints.append(hint)

    return hints


def _check_list_comprehension(for_node: ast.For) -> SimplificationHint | None:
    """Detect: result = []; for x in items: result.append(expr) -> [expr for x in items]."""
    body = for_node.body
    if len(body) != 1:
        return None
    stmt = body[0]
    if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
        return None
    call = stmt.value
    if not isinstance(call.func, ast.Attribute) or call.func.attr != "append":
        return None
    if not isinstance(call.func.value, ast.Name):
        return None
    if len(call.args) != 1:
        return None
    list_name = call.func.value.id
    appended = _unparse(call.args[0])
    target = _unparse(for_node.target)
    iterable = _unparse(for_node.iter)
    return SimplificationHint(
        pattern="manual_list_append_loop",
        lines=[for_node.lineno, stmt.lineno],
        current=f"Creates an empty list '{list_name}', then appends '{appended}' inside a for-loop over {iterable}.",
        suggestion=f"Replace the loop with a list comprehension that builds the list in one expression.",
        example=f"{list_name} = [{appended} for {target} in {iterable}]",
    )


def _check_enumerate_pattern(for_node: ast.For) -> SimplificationHint | None:
    """Detect: for i in range(len(items)): x = items[i] -> for i, x in enumerate(items)."""
    iter_node = for_node.iter
    if not (isinstance(iter_node, ast.Call) and isinstance(iter_node.func, ast.Name) and iter_node.func.id == "range"):
        return None
    if len(iter_node.args) != 1:
        return None
    arg = iter_node.args[0]
    if not (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "len"):
        return None
    if len(arg.args) != 1 or not isinstance(arg.args[0], ast.Name):
        return None
    seq_name = arg.args[0].id
    if not isinstance(for_node.target, ast.Name):
        return None
    idx_name = for_node.target.id
    return SimplificationHint(
        pattern="range_len_indexing",
        lines=[for_node.lineno],
        current=f"Loops over range(len({seq_name})) using an index variable '{idx_name}', which requires manual indexing.",
        suggestion=f"Use enumerate() to get both the index and the item directly.",
        example=f"for {idx_name}, item in enumerate({seq_name}):",
    )


def _check_sum_pattern(for_node: ast.For) -> SimplificationHint | None:
    """Detect: total = 0; for x in items: total += x -> total = sum(items)."""
    body = for_node.body
    if len(body) != 1:
        return None
    stmt = body[0]
    if not isinstance(stmt, ast.AugAssign) or not isinstance(stmt.op, ast.Add):
        return None
    if not isinstance(stmt.target, ast.Name):
        return None
    if not isinstance(stmt.value, ast.Name):
        return None
    if stmt.target.id != stmt.value.id:
        # total += x  -- target is total, value is x (different names) -> good
        pass
    else:
        return None
    target = _unparse(for_node.target)
    iterable = _unparse(for_node.iter)
    return SimplificationHint(
        pattern="manual_sum_loop",
        lines=[for_node.lineno, stmt.lineno],
        current=f"Accumulates a sum by adding each item to '{stmt.target.id}' inside a for-loop.",
        suggestion="Use the built-in sum() instead of a manual accumulation loop.",
        example=f"{stmt.target.id} = sum({iterable})",
    )


def _contains_string_constant(node: ast.AST) -> bool:
    """True if *node* contains a string Constant anywhere inside it."""
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            return True
    return False


def _check_string_concat(node: ast.AugAssign) -> SimplificationHint | None:
    """Detect: s += ... involving a string -> ''.join([...]).

    Catches both ``s += "literal"`` and ``s += name + ", "`` where a string
    constant is nested inside the appended expression.
    """
    if not isinstance(node.op, ast.Add):
        return None
    if not isinstance(node.target, ast.Name):
        return None
    if not _contains_string_constant(node.value):
        return None
    return SimplificationHint(
        pattern="string_concat_in_loop",
        lines=[node.lineno],
        current=f"Builds a string by repeatedly concatenating with +=, which creates a new string each time.",
        suggestion="Collect the pieces in a list and join them once at the end with str.join().",
        example=f"parts.append(...)  # then: result = ''.join(parts)",
    )


# ---------------------------------------------------------------------------
# Caller search (project-level)
# ---------------------------------------------------------------------------


def _find_callers(
    target_name: str,
    class_name: str | None,
    root: Path,
    source_file: Path,
) -> list[CallerInfo]:
    """Search all .py files under *root* for calls to *target_name*.

    Matches:
      - direct calls: ``target_name(...)`` at module or function level
      - method calls: ``self.target_name(...)`` or ``cls.target_name(...)``
        when the function is a method of *class_name*

    The file that *defines* the function is included too, since a function
    may be recursive or called by a sibling.
    """
    callers: list[CallerInfo] = []

    for py_file in root.rglob("*.py"):
        # Skip the venv and hidden directories.
        parts = py_file.parts
        if ".venv" in parts or "venv" in parts or "__pycache__" in parts:
            continue
        try:
            file_source = _read_source(py_file)
            tree = ast.parse(file_source, filename=str(py_file))
        except (SyntaxError, OSError):
            continue

        rel = str(py_file.relative_to(root)).replace("\\", "/")

        def visit(n: ast.AST, enclosing: str | None) -> None:
            for child in ast.iter_child_nodes(n):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    visit(child, child.name)
                    continue
                if isinstance(child, ast.ClassDef):
                    visit(child, child.name)
                    continue
                if isinstance(child, ast.Call):
                    matched = _call_matches(child.func, target_name, class_name)
                    if matched:
                        callers.append(CallerInfo(
                            file=rel,
                            line=child.lineno,
                            enclosing=enclosing,
                            call_kind=matched,
                        ))
                visit(child, enclosing)

        visit(tree, None)

    return callers


def _call_matches(func: ast.expr, target_name: str, class_name: str | None) -> str | None:
    """Return 'direct' or 'attribute' if *func* is a call to target_name."""
    if isinstance(func, ast.Name) and func.id == target_name:
        return "direct"
    if isinstance(func, ast.Attribute) and func.attr == target_name:
        # self.method() / cls.method() / instance.method()
        if isinstance(func.value, ast.Name) and func.value.id in ("self", "cls"):
            return "attribute"
        # Any other attribute call to the name also counts (e.g. repo.get_by_id).
        return "attribute"
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def explain_function(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    root: Path | None = None,
) -> FunctionExplanation | AnalyzerError:
    """Extract structured facts about a function for the host LLM to explain.

    Args:
        file_path: Path to the .py file (relative to project root or absolute).
        function_name: Name of the function/method to analyze.
        class_name: If the function is a method, the class that defines it.
            Required to disambiguate when the same method name exists in
            multiple classes. If None, a top-level function is assumed, but
            if the only match is a method, that method is used.
        root: Project root for path sandboxing and caller search. Defaults
            to the configured project root (env var or cwd).

    Returns:
        A :class:`FunctionExplanation` with all facts, or an
        :class:`AnalyzerError` if the file/function could not be found.
    """
    logger.info("explain_function: file=%s func=%s class=%s", file_path, function_name, class_name)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("explain_function: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    # Resolve and validate the file path.
    try:
        resolved = resolve_within_root(file_path, project_root)
    except PathError as exc:
        logger.warning("explain_function: path outside root: %s", exc)
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved.exists():
        logger.warning("explain_function: file not found: %s", resolved)
        return AnalyzerError(
            error="file_not_found",
            message=f"File not found: {file_path}",
            detail=str(resolved),
        )
    if resolved.suffix != ".py":
        logger.warning("explain_function: not a Python file: %s", resolved)
        return AnalyzerError(error="not_a_python_file", message=f"Not a Python file: {file_path}")

    # Read and parse.
    try:
        source = _read_source(resolved)
    except OSError as exc:
        logger.error("explain_function: read error: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        tree = ast.parse(source, filename=str(resolved))
    except SyntaxError as exc:
        logger.warning("explain_function: syntax error in %s: %s (line %s)", file_path, exc.msg, exc.lineno)
        return AnalyzerError(
            error="syntax_error",
            message=f"Could not parse {file_path}: {exc.msg}",
            detail=f"line {exc.lineno}",
        )

    try:
        imports = _build_import_map(tree)

        # Locate the function.
        hits = _find_functions(tree, function_name)
        if not hits:
            logger.warning("explain_function: function %r not found in %s", function_name, file_path)
            return AnalyzerError(
                error="function_not_found",
                message=f"No function named {function_name!r} in {file_path}",
            )

        # Disambiguate by class_name if provided.
        if class_name:
            filtered = [h for h in hits if h.class_name == class_name]
            if filtered:
                hits = filtered

        if len(hits) > 1:
            # Prefer a top-level function if one exists.
            top_level = [h for h in hits if h.class_name is None]
            if len(top_level) == 1:
                hits = top_level
            elif class_name is None:
                # Multiple matches and no class hint -- pick the first but note it.
                pass

        hit = hits[0]
        node = hit.node
        actual_class = hit.class_name

        # Build the signature.
        qualified = f"{actual_class}.{function_name}" if actual_class else function_name
        decorators = [_unparse(d) for d in node.decorator_list]
        docstring = ast.get_docstring(node)
        return_annotation = _unparse(node.returns) if node.returns is not None else None
        parameters = _extract_parameters(node)
        return_statements = _extract_returns(node)
        end_line = node.end_lineno or node.lineno

        signature = FunctionSignature(
            name=function_name,
            qualified_name=qualified,
            is_async=isinstance(node, ast.AsyncFunctionDef),
            is_method=actual_class is not None,
            class_name=actual_class,
            decorators=decorators,
            docstring=docstring,
            parameters=parameters,
            return_annotation=return_annotation,
            return_statements=return_statements,
            line_range=(node.lineno, end_line),
        )

        # Line-by-line breakdown.
        lines = _line_breakdown(node, source, imports)

        # All distinct external calls in the body.
        all_calls = _collect_calls(node, imports)
        # Deduplicate by (name, line).
        seen: set[tuple[str, int]] = set()
        distinct_calls: list[CallInfo] = []
        for c in all_calls:
            key = (c.name, c.line)
            if key not in seen:
                seen.add(key)
                distinct_calls.append(c)

        # Callers across the project.
        callers = _find_callers(function_name, actual_class, project_root, resolved)

        # Simplification hints.
        simplifications = _detect_simplifications(node)

        # Summary.
        summary = FunctionSummary(
            returns_count=len(return_statements),
            has_loops=_has_node_type(node, (ast.For, ast.While, ast.AsyncFor)),
            has_conditionals=_has_node_type(node, ast.If),
            has_try_except=_has_node_type(node, ast.Try),
            has_with=_has_node_type(node, (ast.With, ast.AsyncWith)),
            is_generator=_is_generator(node),
            external_libraries=_external_libraries(node, imports),
            estimated_complexity=_estimate_complexity(node),
        )

        # Exact source text of the function.
        func_source = _source_segment(source, node)

        logger.info("explain_function: success, %d lines, %d callers", len(lines), len(callers))
        return FunctionExplanation(
            function=signature,
            lines=lines,
            external_calls=distinct_calls,
            callers=callers,
            simplifications=simplifications,
            summary=summary,
            source=func_source,
        )
    except Exception as exc:
        logger.exception("explain_function: unexpected error: %s", exc)
        return AnalyzerError(error="read_error", message=f"Unexpected error analyzing function: {exc}")


# ===========================================================================
# Tool 2: analyze_file
# ===========================================================================


def _extract_imports(tree: ast.Module) -> list[ImportInfo]:
    imports: list[ImportInfo] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
            imports.append(ImportInfo(line=node.lineno, module=names[0] if names else "", names=names, is_from_import=False))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level > 0:
                module = "." * node.level + module
            names = [a.name for a in node.names if a.name != "*"]
            imports.append(ImportInfo(line=node.lineno, module=module, names=names, is_from_import=True))
    return imports


def _function_summary_entry(node: ast.FunctionDef | ast.AsyncFunctionDef, class_name: str | None) -> FunctionSummaryEntry:
    qualified = f"{class_name}.{node.name}" if class_name else node.name
    return FunctionSummaryEntry(
        name=node.name,
        qualified_name=qualified,
        is_async=isinstance(node, ast.AsyncFunctionDef),
        is_method=class_name is not None,
        class_name=class_name,
        line=node.lineno,
        parameters=_extract_parameters(node),
        return_annotation=_unparse(node.returns) if node.returns is not None else None,
        decorators=[_unparse(d) for d in node.decorator_list],
        docstring=ast.get_docstring(node),
    )


def _extract_classes(tree: ast.Module) -> list[ClassInfo]:
    classes: list[ClassInfo] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        methods: list[FunctionSummaryEntry] = []
        nested: list[str] = []
        for child in node.body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods.append(_function_summary_entry(child, node.name))
            elif isinstance(child, ast.ClassDef):
                nested.append(child.name)
        classes.append(ClassInfo(
            name=node.name,
            line=node.lineno,
            bases=[_unparse(b) for b in node.bases],
            decorators=[_unparse(d) for d in node.decorator_list],
            docstring=ast.get_docstring(node),
            methods=methods,
            nested_classes=nested,
        ))
    return classes


def _extract_top_level_functions(tree: ast.Module) -> list[FunctionSummaryEntry]:
    funcs: list[FunctionSummaryEntry] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append(_function_summary_entry(node, None))
    return funcs


def _classify_file(tree: ast.Module, imports: list[ImportInfo], file_name: str) -> FileClassification:
    """Rule-based file classification based on concrete signals."""
    evidence: list[str] = []
    imported_names: dict[str, str] = {}
    for imp in imports:
        for n in imp.names:
            imported_names[n] = imp.module

    all_decorators: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            all_decorators.extend(_unparse(d) for d in node.decorator_list)

    if "APIRouter" in imported_names:
        evidence.append("imports APIRouter from fastapi")
        if any(d.startswith("router.") or ".get(" in d or ".post(" in d for d in all_decorators):
            evidence.append("uses route decorators (e.g. @router.get)")
            return FileClassification(kind="fastapi_router", evidence=evidence)

    if "FastAPI" in imported_names:
        evidence.append("imports FastAPI from fastapi")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "FastAPI":
                evidence.append("instantiates FastAPI()")
                return FileClassification(kind="fastapi_app", evidence=evidence)

    sqlalchemy_modules = {m for m in imported_names.values() if m.startswith("sqlalchemy")}
    if sqlalchemy_modules:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases_text = [_unparse(b) for b in node.bases]
                if any("Base" in b for b in bases_text):
                    evidence.append(f"class {node.name} inherits from a SQLAlchemy Base")
                    return FileClassification(kind="model", evidence=evidence)

    pydantic_modules = {m for m in imported_names.values() if m.startswith("pydantic")}
    if pydantic_modules:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases_text = [_unparse(b) for b in node.bases]
                if any("BaseModel" in b for b in bases_text):
                    evidence.append(f"class {node.name} inherits from pydantic BaseModel")
                    return FileClassification(kind="schema", evidence=evidence)

    if file_name.startswith("test_") or file_name.endswith("_test.py"):
        evidence.append(f"file name matches test pattern: {file_name}")
        return FileClassification(kind="test", evidence=evidence)
    if "pytest" in imported_names or "unittest" in imported_names:
        evidence.append("imports pytest or unittest")
        return FileClassification(kind="test", evidence=evidence)

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and ("Repository" in node.name or "Repo" in node.name):
            evidence.append(f"defines class {node.name} (repository pattern by naming)")
            return FileClassification(kind="repository", evidence=evidence)

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and "Service" in node.name:
            evidence.append(f"defines class {node.name} (service by naming)")
            return FileClassification(kind="service", evidence=evidence)

    if "config" in file_name.lower() or "settings" in file_name.lower():
        evidence.append(f"file name suggests configuration: {file_name}")
        return FileClassification(kind="config", evidence=evidence)

    if file_name in ("main.py", "__main__.py"):
        evidence.append(f"file is named {file_name}")
        return FileClassification(kind="main", evidence=evidence)

    if file_name in ("utils.py", "helpers.py", "util.py"):
        evidence.append(f"file is named {file_name}")
        return FileClassification(kind="utility", evidence=evidence)

    return FileClassification(kind="unknown", evidence=evidence or ["no classification rules matched"])


def analyze_file(file_path: str, *, root: Path | None = None) -> FileAnalysis | AnalyzerError:
    """Extract a structured summary of an entire Python file."""
    logger.info("analyze_file: file=%s", file_path)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("analyze_file: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        resolved = resolve_within_root(file_path, project_root)
    except PathError as exc:
        logger.warning("analyze_file: path outside root: %s", exc)
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved.exists():
        logger.warning("analyze_file: file not found: %s", resolved)
        return AnalyzerError(error="file_not_found", message=f"File not found: {file_path}", detail=str(resolved))
    if resolved.suffix != ".py":
        logger.warning("analyze_file: not a Python file: %s", resolved)
        return AnalyzerError(error="not_a_python_file", message=f"Not a Python file: {file_path}")

    try:
        source = _read_source(resolved)
    except OSError as exc:
        logger.error("analyze_file: read error: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        tree = ast.parse(source, filename=str(resolved))
    except SyntaxError as exc:
        logger.warning("analyze_file: syntax error in %s: %s (line %s)", file_path, exc.msg, exc.lineno)
        return AnalyzerError(error="syntax_error", message=f"Could not parse {file_path}: {exc.msg}", detail=f"line {exc.lineno}")

    try:
        imports = _extract_imports(tree)
        classes = _extract_classes(tree)
        functions = _extract_top_level_functions(tree)
        classification = _classify_file(tree, imports, resolved.name)
        module_docstring = ast.get_docstring(tree)
        line_count = source.count("\n") + 1

        rel = str(resolved.relative_to(project_root)).replace("\\", "/")

        logger.info(
            "analyze_file: success, %d imports, %d classes, %d functions, classified as %s",
            len(imports), len(classes), len(functions), classification.kind,
        )
        return FileAnalysis(
            file=rel,
            line_count=line_count,
            imports=imports,
            classes=classes,
            functions=functions,
            classification=classification,
            docstring=module_docstring,
        )
    except Exception as exc:
        logger.exception("analyze_file: unexpected error: %s", exc)
        return AnalyzerError(error="read_error", message=f"Unexpected error analyzing file: {exc}")


# ===========================================================================
# Tool 3: explain_symbol
# ===========================================================================


def _find_name_usage(tree: ast.AST, name: str) -> list[int]:
    """Find all line numbers where *name* is referenced as a Name node."""
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name:
            if node.lineno not in lines:
                lines.append(node.lineno)
    return sorted(lines)


def _find_import_line(tree: ast.Module, name: str) -> int | None:
    """Find the line number where *name* is imported."""
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound == name:
                    return node.lineno
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound = alias.asname or alias.name
                if bound == name:
                    return node.lineno
    return None


def explain_symbol(
    file_path: str,
    symbol_name: str,
    *,
    root: Path | None = None,
) -> SymbolInfo | AnalyzerError:
    """Determine where a symbol comes from and how it's used in a file."""
    logger.info("explain_symbol: file=%s symbol=%s", file_path, symbol_name)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("explain_symbol: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        resolved = resolve_within_root(file_path, project_root)
    except PathError as exc:
        logger.warning("explain_symbol: path outside root: %s", exc)
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved.exists():
        logger.warning("explain_symbol: file not found: %s", resolved)
        return AnalyzerError(error="file_not_found", message=f"File not found: {file_path}", detail=str(resolved))
    if resolved.suffix != ".py":
        logger.warning("explain_symbol: not a Python file: %s", resolved)
        return AnalyzerError(error="not_a_python_file", message=f"Not a Python file: {file_path}")

    try:
        source = _read_source(resolved)
    except OSError as exc:
        logger.error("explain_symbol: read error: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        tree = ast.parse(source, filename=str(resolved))
    except SyntaxError as exc:
        logger.warning("explain_symbol: syntax error in %s: %s (line %s)", file_path, exc.msg, exc.lineno)
        return AnalyzerError(error="syntax_error", message=f"Could not parse {file_path}: {exc.msg}", detail=f"line {exc.lineno}")

    try:
        imports = _build_import_map(tree)

        # Case 1: Is it imported?
        if symbol_name in imports:
            source_module = imports[symbol_name]
            is_external = not source_module.startswith(".") and "/" not in source_module
            usage_sites = _find_name_usage(tree, symbol_name)
            logger.info("explain_symbol: found import, module=%s external=%s", source_module, is_external)
            return SymbolInfo(
                name=symbol_name,
                kind="import",
                line=_find_import_line(tree, symbol_name),
                source_module=source_module,
                is_external=is_external,
                is_local_definition=False,
                usage_sites=usage_sites,
            )

        # Case 2: Is it a locally defined function or class?
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol_name:
                summary = f"defines {'async ' if isinstance(node, ast.AsyncFunctionDef) else ''}function {symbol_name}"
                if node.returns is not None:
                    summary += f" -> {_unparse(node.returns)}"
                usage_sites = _find_name_usage(tree, symbol_name)
                logger.info("explain_symbol: found local function at line %d", node.lineno)
                return SymbolInfo(
                    name=symbol_name,
                    kind="function",
                    line=node.lineno,
                    source_module=None,
                    is_external=False,
                    is_local_definition=True,
                    usage_sites=usage_sites,
                    definition_summary=summary,
                )
            if isinstance(node, ast.ClassDef) and node.name == symbol_name:
                bases = [_unparse(b) for b in node.bases]
                summary = f"defines class {symbol_name}"
                if bases:
                    summary += f" inheriting from {', '.join(bases)}"
                usage_sites = _find_name_usage(tree, symbol_name)
                logger.info("explain_symbol: found local class at line %d", node.lineno)
                return SymbolInfo(
                    name=symbol_name,
                    kind="class",
                    line=node.lineno,
                    source_module=None,
                    is_external=False,
                    is_local_definition=True,
                    usage_sites=usage_sites,
                    definition_summary=summary,
                )

        # Case 3: Is it a top-level variable assignment?
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == symbol_name:
                        usage_sites = _find_name_usage(tree, symbol_name)
                        logger.info("explain_symbol: found variable at line %d", node.lineno)
                        return SymbolInfo(
                            name=symbol_name,
                            kind="variable",
                            line=node.lineno,
                            source_module=None,
                            is_external=False,
                            is_local_definition=True,
                            usage_sites=usage_sites,
                            definition_summary=f"assigns {_unparse(node.value)} to {symbol_name}",
                        )

        # Case 4: Is it a parameter in any function?
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                    if arg.arg == symbol_name:
                        usage_sites = _find_name_usage(node, symbol_name)
                        logger.info("explain_symbol: found parameter in function %s", node.name)
                        return SymbolInfo(
                            name=symbol_name,
                            kind="parameter",
                            line=node.lineno,
                            source_module=None,
                            is_external=False,
                            is_local_definition=False,
                            usage_sites=usage_sites,
                            definition_summary=f"parameter of function {node.name}",
                        )

        logger.warning("explain_symbol: symbol %r not found in %s", symbol_name, file_path)
        return AnalyzerError(
            error="symbol_not_found",
            message=f"Symbol {symbol_name!r} not found in {file_path}",
        )
    except Exception as exc:
        logger.exception("explain_symbol: unexpected error: %s", exc)
        return AnalyzerError(error="read_error", message=f"Unexpected error looking up symbol: {exc}")


# ===========================================================================
# Tool 4: get_execution_flow
# ===========================================================================


_MAX_FLOW_DEPTH = 10


def get_execution_flow(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    root: Path | None = None,
) -> ExecutionFlow | AnalyzerError:
    """Heuristically trace a call chain from a function across the project."""
    logger.info("get_execution_flow: file=%s func=%s class=%s", file_path, function_name, class_name)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("get_execution_flow: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        resolved = resolve_within_root(file_path, project_root)
    except PathError as exc:
        logger.warning("get_execution_flow: path outside root: %s", exc)
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved.exists():
        logger.warning("get_execution_flow: file not found: %s", resolved)
        return AnalyzerError(error="file_not_found", message=f"File not found: {file_path}", detail=str(resolved))
    if resolved.suffix != ".py":
        logger.warning("get_execution_flow: not a Python file: %s", resolved)
        return AnalyzerError(error="not_a_python_file", message=f"Not a Python file: {file_path}")

    try:
        source = _read_source(resolved)
        tree = ast.parse(source, filename=str(resolved))
    except SyntaxError as exc:
        logger.warning("get_execution_flow: syntax error in %s: %s (line %s)", file_path, exc.msg, exc.lineno)
        return AnalyzerError(error="syntax_error", message=f"Could not parse {file_path}: {exc.msg}", detail=f"line {exc.lineno}")
    except OSError as exc:
        logger.error("get_execution_flow: read error: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        hits = _find_functions(tree, function_name)
        if not hits:
            logger.warning("get_execution_flow: function %r not found in %s", function_name, file_path)
            return AnalyzerError(error="function_not_found", message=f"No function named {function_name!r} in {file_path}")
        if class_name:
            filtered = [h for h in hits if h.class_name == class_name]
            if filtered:
                hits = filtered
        hit = hits[0]

        rel = str(resolved.relative_to(project_root)).replace("\\", "/")
        imports = _build_import_map(tree)

        entry_step = FlowStep(
            depth=0,
            file=rel,
            function_name=function_name,
            class_name=hit.class_name,
            qualified_name=f"{hit.class_name}.{function_name}" if hit.class_name else function_name,
            line=hit.node.lineno,
            call_target="",
            is_async=isinstance(hit.node, ast.AsyncFunctionDef),
            is_external=False,
            resolved=True,
        )

        steps: list[FlowStep] = [entry_step]
        unresolved: list[str] = []
        visited: set[str] = set()
        visited.add(f"{rel}:{function_name}")

        _trace_calls(hit.node, rel, imports, project_root, steps, unresolved, visited, depth=1)

        note = (
            "Heuristic static trace. FastAPI Depends() chains resolve at runtime "
            "and are NOT followed. Dynamic dispatch (e.g. overridden methods, "
            "interface implementations) may not be resolved correctly."
        )

        logger.info("get_execution_flow: success, %d steps, %d unresolved", len(steps), len(unresolved))
        return ExecutionFlow(entry_point=entry_step, steps=steps, unresolved_calls=unresolved, note=note)
    except Exception as exc:
        logger.exception("get_execution_flow: unexpected error: %s", exc)
        return AnalyzerError(error="read_error", message=f"Unexpected error tracing flow: {exc}")


def _trace_calls(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    current_file: str,
    imports: dict[str, str],
    root: Path,
    steps: list[FlowStep],
    unresolved: list[str],
    visited: set[str],
    depth: int,
) -> None:
    """Recursively trace calls from *node*, appending FlowSteps."""
    if depth > _MAX_FLOW_DEPTH:
        return

    # Only collect calls from the function body, not from default argument
    # values (e.g. Depends(get_db) in the signature) -- those are evaluated
    # at definition time, not as part of the execution flow.
    calls: list[CallInfo] = []
    for stmt in node.body:
        calls.extend(_collect_calls(stmt, imports))

    for call in calls:
        # Relative imports (from .module import x) are local to the project,
        # so treat them as resolvable, not external.
        is_relative_import = call.resolved_source is not None and call.resolved_source.startswith(".")
        if call.resolved_source is not None and not is_relative_import:
            unresolved.append(f"{call.name} (from {call.resolved_source})")
            steps.append(FlowStep(
                depth=depth,
                file=current_file,
                function_name="",
                class_name=None,
                qualified_name=call.name,
                line=call.line,
                call_target=call.name,
                is_async=False,
                is_external=True,
                resolved=False,
            ))
            continue

        target_name = call.name.rsplit(".", 1)[-1] if "." in call.name else call.name
        if target_name is None:
            unresolved.append(call.name)
            steps.append(FlowStep(
                depth=depth,
                file=current_file,
                function_name="",
                class_name=None,
                qualified_name=call.name,
                line=call.line,
                call_target=call.name,
                is_async=False,
                is_external=False,
                resolved=False,
            ))
            continue

        found = _find_function_in_project(target_name, None, root, exclude_visited=visited)
        if found is None:
            unresolved.append(f"{call.name} (definition not found in project)")
            steps.append(FlowStep(
                depth=depth,
                file=current_file,
                function_name=target_name,
                class_name=None,
                qualified_name=target_name,
                line=call.line,
                call_target=call.name,
                is_async=False,
                is_external=False,
                resolved=False,
            ))
            continue

        found_file, found_node, found_class = found
        found_rel = str(found_file.relative_to(root)).replace("\\", "/")
        visit_key = f"{found_rel}:{found_class or ''}:{target_name}"
        visited.add(visit_key)

        steps.append(FlowStep(
            depth=depth,
            file=found_rel,
            function_name=target_name,
            class_name=found_class,
            qualified_name=f"{found_class}.{target_name}" if found_class else target_name,
            line=call.line,
            call_target=call.name,
            is_async=isinstance(found_node, ast.AsyncFunctionDef),
            is_external=False,
            resolved=True,
        ))

        found_imports = _build_import_map_from_file(found_file)
        _trace_calls(found_node, found_rel, found_imports, root, steps, unresolved, visited, depth + 1)


def _build_import_map_from_file(path: Path) -> dict[str, str]:
    """Build an import map by parsing a file (used during flow tracing)."""
    try:
        source = _read_source(path)
        tree = ast.parse(source, filename=str(path))
        return _build_import_map(tree)
    except (OSError, SyntaxError):
        return {}


def _find_function_in_project(
    function_name: str,
    class_name: str | None,
    root: Path,
    exclude_visited: set[str],
) -> tuple[Path, ast.FunctionDef | ast.AsyncFunctionDef, str | None] | None:
    """Search all .py files under root for a function definition."""
    for py_file in root.rglob("*.py"):
        parts = py_file.parts
        if ".venv" in parts or "venv" in parts or "__pycache__" in parts:
            continue
        try:
            source = _read_source(py_file)
            tree = ast.parse(source, filename=str(py_file))
        except (OSError, SyntaxError):
            continue

        hits = _find_functions(tree, function_name)
        if not hits:
            continue

        candidates = hits
        if class_name:
            candidates = [h for h in hits if h.class_name == class_name]
        if not candidates:
            candidates = [h for h in hits if h.class_name is None]
        if not candidates:
            candidates = hits

        hit = candidates[0]
        rel = str(py_file.relative_to(root)).replace("\\", "/")
        visit_key = f"{rel}:{hit.class_name or ''}:{function_name}"
        if visit_key in exclude_visited:
            continue
        return (py_file, hit.node, hit.class_name)

    return None
