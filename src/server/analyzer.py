"""Deterministic Python code analysis using the `ast` module.

This module extracts *facts* about a function -- no interpretation, no LLM.
The host LLM (Devin) takes these structured facts and turns them into a
plain-English, line-by-line explanation at whatever level the caller wants.

Public entry point: :func:`explain_function`, which returns a
:class:`FunctionExplanation` (or :class:`AnalyzerError`).
"""

from __future__ import annotations

import ast
import builtins
from collections.abc import Iterator
import hashlib
import os
from pathlib import Path
import tokenize

from .models import (
    AnalyzerError,
    CallInfo,
    CallerInfo,
    ClassAttribute,
    ClassExplanation,
    ClassInfo,
    CodeReductionFinding,
    CodeReductionReport,
    ConstantInfo,
    DataFlowAnalysis,
    ErrorHandlingResult,
    ExecutionFlow,
    ExpressionPart,
    FileAnalysis,
    FileClassification,
    FileMapEntry,
    FlowStep,
    FunctionExplanation,
    FunctionSignature,
    FunctionSummary,
    FunctionSummaryEntry,
    ImportInfo,
    LineBreakdown,
    LineExplanation,
    MissingImportInfo,
    Parameter,
    ProjectMap,
    ReturnInfo,
    SimplificationHint,
    SymbolInfo,
    VariableEvent,
    VariableFlow,
    VariableLineage,
)
from .common.logger import get_logger
from .common.security import PathError, get_project_root, resolve_within_root

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Source helpers
# ---------------------------------------------------------------------------


def _is_within_root(path: Path, root: Path) -> bool:
    """Return True if path resolves strictly within root."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, RuntimeError):
        return False


def _read_source(path: Path) -> str:
    """Read a Python source file as text, honoring PEP 263 source encodings."""
    try:
        with tokenize.open(path) as f:
            return f.read()
    except (UnicodeDecodeError, SyntaxError) as exc:
        raise OSError(f"Could not decode {path}: {exc}") from exc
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


_IGNORED_DIRS = frozenset({
    ".venv",
    "venv",
    ".env",
    "env",
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "dist",
    "build",
    "site-packages",
})

# Mtime-keyed AST cache: path_str -> (mtime_ns, size, source, tree)
_AST_CACHE: dict[str, tuple[int, int, str, ast.Module]] = {}
_AST_CACHE_MAX = 512


def _iter_python_files(search_root: Path) -> Iterator[Path]:
    """Yield ``.py`` files under *search_root*, pruning venv/cache/VCS dirs."""
    for dirpath, dirnames, filenames in os.walk(search_root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in _IGNORED_DIRS
            and not d.startswith(".")
            and not d.endswith(".egg-info")
        )
        base = Path(dirpath)
        for fname in sorted(filenames):
            if fname.endswith(".py"):
                yield base / fname


def _parse_file_cached(path: Path) -> tuple[str, ast.Module]:
    """Read and parse a Python file, reusing the cached AST when unchanged."""
    stat = path.stat()
    key = str(path)
    cached = _AST_CACHE.get(key)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2], cached[3]

    source = _read_source(path)
    tree = ast.parse(source, filename=key)
    if len(_AST_CACHE) >= _AST_CACHE_MAX:
        _AST_CACHE.clear()
    _AST_CACHE[key] = (stat.st_mtime_ns, stat.st_size, source, tree)
    return source, tree


def _detect_scope_dir(file_path: str, project_root: Path, scope_dir: str | None) -> str | None:
    """Auto-detect a subproject scope_dir from *file_path* if not explicitly given."""
    if scope_dir is not None:
        return scope_dir
    p = Path(file_path)
    try:
        rel = p.relative_to(project_root) if p.is_absolute() else p
        if len(rel.parts) > 1 and rel.parts[0] not in (".", "..", "src", "tests"):
            cand = (project_root / rel.parts[0]).resolve()
            cand.relative_to(project_root)
            if cand.is_dir():
                return rel.parts[0]
    except (ValueError, RuntimeError):
        return None
    return None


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


def _build_import_origins(module_tree: ast.Module) -> dict[str, tuple[str, str]]:
    """Map every bound import name to its (source_module, original_symbol_name)."""
    origins: dict[str, tuple[str, str]] = {}
    for node in module_tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                origins[bound] = (alias.name, alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level > 0:
                module = "." * node.level + module
            for alias in node.names:
                bound = alias.asname or alias.name
                origins[bound] = (module, alias.name)
    return origins


def _resolve_module_to_file(
    module_str: str,
    current_file: Path,
    root: Path,
    scope_dir: str | None = None,
) -> tuple[Path | None, bool, bool]:
    """Resolve an import module string to a local project file path.

    Returns:
        (resolved_file_path, is_internal, is_missing_internal)
        - resolved_file_path: Path to the target .py file or __init__.py if found.
        - is_internal: True if the module belongs to this project/scope.
        - is_missing_internal: True if the module is definitely intra-project but
          the target file does not exist on disk (crucial for partial mirrors).
    """
    if not module_str:
        return None, False, False

    root_res = root.resolve()

    # 1. Relative imports (e.g. .snomed, ..services.policy_document_search)
    if module_str.startswith("."):
        level = len(module_str) - len(module_str.lstrip("."))
        remainder = module_str[level:]
        base_dir = current_file.parent
        for _ in range(level - 1):
            if base_dir.parent != base_dir:
                base_dir = base_dir.parent

        parts = remainder.split(".") if remainder else []
        target = base_dir / Path(*parts) if parts else base_dir

        cand_py = target.with_suffix(".py")
        if cand_py.is_file():
            resolved_cand = cand_py.resolve()
            if _is_within_root(resolved_cand, root_res):
                return resolved_cand, True, False
            return None, True, True

        cand_init = target / "__init__.py"
        if cand_init.is_file():
            resolved_cand = cand_init.resolve()
            if _is_within_root(resolved_cand, root_res):
                return resolved_cand, True, False
            return None, True, True

        return None, True, True

    # 2. Absolute intra-project imports (e.g. server.mcp_tools..., claimcare_mirror...)
    parts = module_str.split(".")

    if scope_dir:
        scope_root = (root / scope_dir).resolve()
        if not _is_within_root(scope_root, root_res) or not scope_root.is_dir():
            return None, False, False
        # When scope_dir is explicitly specified, search ONLY within that scope!
        search_roots = [scope_root, scope_root / "src"]
    else:
        search_roots = [current_file.parent]
        try:
            rel_parts = current_file.resolve().relative_to(root_res).parts
            if len(rel_parts) > 1:
                subproject_root = root_res / rel_parts[0]
                if subproject_root.is_dir() and subproject_root not in search_roots:
                    search_roots.extend([subproject_root, subproject_root / "src"])
        except ValueError:
            pass
        search_roots.extend([root_res, root_res / "src"])

    for s_root in search_roots:
        if not s_root.is_dir():
            continue
        candidate = s_root / Path(*parts)
        cand_py = candidate.with_suffix(".py")
        if cand_py.is_file():
            resolved_cand = cand_py.resolve()
            if _is_within_root(resolved_cand, root_res):
                return resolved_cand, True, False
        cand_init = candidate / "__init__.py"
        if cand_init.is_file():
            resolved_cand = cand_init.resolve()
            if _is_within_root(resolved_cand, root_res):
                return resolved_cand, True, False

    # Check if first component corresponds to an existing directory in any search root
    first_part = parts[0]
    for s_root in search_roots:
        if not s_root.is_dir():
            continue
        if (s_root / first_part).is_dir():
            return None, True, True

    return None, False, False


def _resolve_call_source(func: ast.expr, imports: dict[str, str]) -> str | None:
    """Resolve the module an imported name comes from, for a Call's func."""
    if isinstance(func, ast.Name):
        return imports.get(func.id)
    if isinstance(func, ast.Attribute):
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
    ast.ExceptHandler: "except_handler",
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


def _statement_type(node: ast.AST) -> str:
    return _STMT_TYPE_MAP.get(type(node), "other")


def _has_await(node: ast.AST | None) -> bool:
    """Return True if node contains an await/async-for/async-with expression."""
    if node is None:
        return False
    for child in ast.walk(node):
        if isinstance(child, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
            return True
    return False


def _collect_calls(node: ast.AST | None, imports: dict[str, str]) -> list[CallInfo]:
    """Find all Call nodes inside *node* (not recursing into nested defs)."""
    if node is None:
        return []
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


def _collect_references(node: ast.AST | None) -> list[str]:
    """Names referenced on this statement (variables, attributes, imports)."""
    if node is None:
        return []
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


def _describe_statement(node: ast.AST, source: str) -> str:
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
    if isinstance(node, ast.ExceptHandler):
        exc_type = _unparse(node.type) if node.type else "all exceptions"
        if node.name:
            return f"catches {exc_type} as {node.name}"
        return f"catches {exc_type}"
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
    statements are accurately described with their block context and nesting
    depth, but skips nested function/class bodies.
    """
    lines: list[LineBreakdown] = []

    def handle_statement(stmt: ast.AST, depth: int, context: str | None) -> None:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            lines.append(LineBreakdown(
                line=stmt.lineno,
                statement_type=_statement_type(stmt),
                description=_describe_statement(stmt, source),
                calls=[],
                references=[stmt.name] if hasattr(stmt, "name") else [],
                block_context=context,
                block_depth=depth,
                is_await=False,
            ))
            return

        if isinstance(stmt, ast.If):
            header_calls = _collect_calls(stmt.test, imports)
            header_refs = _collect_references(stmt.test)
            lines.append(LineBreakdown(
                line=stmt.lineno,
                statement_type="if",
                description=_describe_statement(stmt, source),
                calls=header_calls,
                references=header_refs,
                block_context=context,
                block_depth=depth,
                is_await=_has_await(stmt.test),
            ))
            for child in stmt.body:
                handle_statement(child, depth + 1, "if")
            for child in stmt.orelse:
                handle_statement(child, depth + 1, "else")
            return

        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            header_calls = _collect_calls(stmt.iter, imports)
            header_refs = _collect_references(stmt.iter)
            lines.append(LineBreakdown(
                line=stmt.lineno,
                statement_type="for",
                description=_describe_statement(stmt, source),
                calls=header_calls,
                references=header_refs,
                block_context=context,
                block_depth=depth,
                is_await=isinstance(stmt, ast.AsyncFor) or _has_await(stmt.iter),
            ))
            for child in stmt.body:
                handle_statement(child, depth + 1, "loop")
            for child in stmt.orelse:
                handle_statement(child, depth + 1, "else")
            return

        if isinstance(stmt, ast.While):
            header_calls = _collect_calls(stmt.test, imports)
            header_refs = _collect_references(stmt.test)
            lines.append(LineBreakdown(
                line=stmt.lineno,
                statement_type="while",
                description=_describe_statement(stmt, source),
                calls=header_calls,
                references=header_refs,
                block_context=context,
                block_depth=depth,
                is_await=_has_await(stmt.test),
            ))
            for child in stmt.body:
                handle_statement(child, depth + 1, "loop")
            for child in stmt.orelse:
                handle_statement(child, depth + 1, "else")
            return

        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            header_calls = []
            header_refs = []
            for item in stmt.items:
                header_calls.extend(_collect_calls(item.context_expr, imports))
                header_refs.extend(_collect_references(item.context_expr))
                if item.optional_vars:
                    header_refs.extend(_collect_references(item.optional_vars))
            lines.append(LineBreakdown(
                line=stmt.lineno,
                statement_type="with",
                description=_describe_statement(stmt, source),
                calls=header_calls,
                references=sorted(set(header_refs)),
                block_context=context,
                block_depth=depth,
                is_await=isinstance(stmt, ast.AsyncWith) or any(_has_await(item.context_expr) for item in stmt.items),
            ))
            for child in stmt.body:
                handle_statement(child, depth + 1, "with")
            return

        if isinstance(stmt, ast.Try):
            lines.append(LineBreakdown(
                line=stmt.lineno,
                statement_type="try",
                description=_describe_statement(stmt, source),
                calls=[],
                references=[],
                block_context=context,
                block_depth=depth,
                is_await=False,
            ))
            for child in stmt.body:
                handle_statement(child, depth + 1, "try")
            for handler in stmt.handlers:
                exc_calls = _collect_calls(handler.type, imports) if handler.type else []
                exc_refs = _collect_references(handler.type) if handler.type else []
                if handler.name:
                    exc_refs.append(handler.name)
                lines.append(LineBreakdown(
                    line=handler.lineno,
                    statement_type="except_handler",
                    description=_describe_statement(handler, source),
                    calls=exc_calls,
                    references=sorted(set(exc_refs)),
                    block_context="except",
                    block_depth=depth,
                    is_await=False,
                ))
                for child in handler.body:
                    handle_statement(child, depth + 1, "except")
            for child in stmt.orelse:
                handle_statement(child, depth + 1, "try_else")
            for child in stmt.finalbody:
                handle_statement(child, depth + 1, "finally")
            return

        # Simple or leaf statement (Assign, AnnAssign, Return, Expr, Raise, etc.)
        calls = _collect_calls(stmt, imports)
        refs = _collect_references(stmt)
        lines.append(LineBreakdown(
            line=stmt.lineno,
            statement_type=_statement_type(stmt),
            description=_describe_statement(stmt, source),
            calls=calls,
            references=refs,
            block_context=context,
            block_depth=depth,
            is_await=_has_await(stmt),
        ))

    for stmt in node.body:
        handle_statement(stmt, depth=0, context=None)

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
    scope_dir: str | None = None,
) -> list[CallerInfo]:
    """Search all .py files under *root* (or *scope_dir*) for calls to *target_name*.

    Matches:
      - direct calls: ``target_name(...)`` at module or function level
      - method calls: ``self.target_name(...)`` or ``cls.target_name(...)``
        when the function is a method of *class_name*

    The file that *defines* the function is included too, since a function
    may be recursive or called by a sibling.
    """
    callers: list[CallerInfo] = []
    if scope_dir:
        cand = (root / scope_dir).resolve()
        try:
            cand.relative_to(root)
            search_root = cand if cand.is_dir() else root
        except ValueError:
            search_root = root
    else:
        search_root = root

    for py_file in _iter_python_files(search_root):
        try:
            file_source, tree = _parse_file_cached(py_file)
        except (SyntaxError, OSError):
            continue

        try:
            rel = str(py_file.relative_to(root)).replace("\\", "/")
        except ValueError:
            continue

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
        # When looking for a class method, a bare direct call `target_name(...)`
        # cannot be a call to that method (except inside a classmethod/staticmethod,
        # which is still called via cls./self./ClassName.).
        if class_name is not None:
            return None
        return "direct"
    if isinstance(func, ast.Attribute) and func.attr == target_name:
        # self.method() / cls.method() / instance.method()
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
    scope_dir: str | None = None,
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
        scope_dir: Optional subproject directory (e.g. 'claimcare_mirror') to
            restrict search and resolve imports within.

    Returns:
        A :class:`FunctionExplanation` with all facts, or an
        :class:`AnalyzerError` if the file/function could not be found.
    """
    logger.info("explain_function: file=%s func=%s class=%s scope_dir=%s", file_path, function_name, class_name, scope_dir)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("explain_function: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    # Auto-detect scope_dir from relative file_path if not provided
    scope_dir = _detect_scope_dir(file_path, project_root, scope_dir)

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
            if not filtered:
                logger.warning(
                    "explain_function: method %r not found in class %r in %s",
                    function_name, class_name, file_path,
                )
                return AnalyzerError(
                    error="function_not_found",
                    message=f"No method named {function_name!r} in class {class_name!r} in {file_path}",
                )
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
        callers = _find_callers(function_name, actual_class, project_root, resolved, scope_dir=scope_dir)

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


def _infer_value_kind(val: ast.expr | None) -> str:
    if val is None:
        return "none"
    if isinstance(val, ast.Dict):
        return "dict"
    if isinstance(val, (ast.List, ast.ListComp)):
        return "list"
    if isinstance(val, (ast.Set, ast.SetComp)):
        return "set"
    if isinstance(val, ast.Tuple):
        return "tuple"
    if isinstance(val, ast.Constant):
        if isinstance(val.value, str):
            return "str"
        if isinstance(val.value, bool):
            return "bool"
        if isinstance(val.value, (int, float)):
            return "number"
        if val.value is None:
            return "none"
        return "constant"
    if isinstance(val, ast.Call):
        return "call"
    return "other"


def _extract_constants(tree: ast.Module) -> list[ConstantInfo]:
    """Extract module-level constants and global configuration/caches."""
    constants: list[ConstantInfo] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    name = target.id
                    val_preview = _unparse(node.value)
                    kind = _infer_value_kind(node.value)
                    is_cache = any(k in name.lower() for k in ("cache", "pool", "session", "buffer"))
                    constants.append(ConstantInfo(
                        name=name,
                        line=node.lineno,
                        annotation=None,
                        inferred_kind=kind,
                        value_preview=val_preview[:120] if len(val_preview) > 120 else val_preview,
                        is_mutable_cache=is_cache,
                    ))
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name):
                name = node.target.id
                ann = _unparse(node.annotation)
                val_preview = _unparse(node.value) if node.value else None
                kind = _infer_value_kind(node.value) if node.value else "annotation_only"
                is_cache = any(k in name.lower() for k in ("cache", "pool", "session", "buffer"))
                constants.append(ConstantInfo(
                    name=name,
                    line=node.lineno,
                    annotation=ann,
                    inferred_kind=kind,
                    value_preview=val_preview[:120] if val_preview and len(val_preview) > 120 else val_preview,
                    is_mutable_cache=is_cache,
                ))
    return constants


def _classify_file(tree: ast.Module, imports: list[ImportInfo], file_name: str, rel_path: str = "") -> FileClassification:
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

    norm_rel = rel_path.lower().replace("\\", "/")

    # 1. FastAPI router
    if "APIRouter" in imported_names:
        evidence.append("imports APIRouter from fastapi")
        if any(d.startswith("router.") or ".get(" in d or ".post(" in d for d in all_decorators):
            evidence.append("uses route decorators (e.g. @router.get)")
            return FileClassification(kind="fastapi_router", evidence=evidence)

    # 2. FastAPI app
    if "FastAPI" in imported_names:
        evidence.append("imports FastAPI from fastapi")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "FastAPI":
                evidence.append("instantiates FastAPI()")
                return FileClassification(kind="fastapi_app", evidence=evidence)

    # 3. MCP Tool
    has_mcp_import = any("mcp" in m.lower() for m in imported_names.values()) or "MCPServer" in imported_names
    has_tool_decorator = any("tool" in d.lower() for d in all_decorators)
    is_tool_file = file_name.endswith("_tool.py") or "/tools/" in norm_rel or norm_rel.startswith("tools/")
    if (has_mcp_import and has_tool_decorator) or is_tool_file:
        if has_mcp_import:
            evidence.append("imports MCP server components")
        if has_tool_decorator:
            evidence.append("uses tool registration decorators")
        if is_tool_file:
            evidence.append(f"file path/name indicates MCP tool: {file_name}")
        return FileClassification(kind="mcp_tool", evidence=evidence)

    # 4. Test
    if file_name.startswith("test_") or file_name.endswith("_test.py"):
        evidence.append(f"file name matches test pattern: {file_name}")
        return FileClassification(kind="test", evidence=evidence)
    if "pytest" in imported_names or "unittest" in imported_names:
        evidence.append("imports pytest or unittest")
        return FileClassification(kind="test", evidence=evidence)

    # 5. Script (precedes dataclass since scripts frequently declare helper dataclasses)
    has_main_guard = False
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            test_str = _unparse(node.test)
            if "__main__" in test_str:
                has_main_guard = True
                break
    is_script_dir = "/scripts" in norm_rel or norm_rel.startswith("scripts/")
    if has_main_guard or is_script_dir:
        if has_main_guard:
            evidence.append("contains 'if __name__ == \"__main__\"' execution entrypoint")
        if is_script_dir:
            evidence.append(f"resides in scripts directory: {rel_path or file_name}")
        return FileClassification(kind="script", evidence=evidence)

    # 6. SQLAlchemy Model
    sqlalchemy_modules = {m for m in imported_names.values() if m.startswith("sqlalchemy")}
    if sqlalchemy_modules:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases_text = [_unparse(b) for b in node.bases]
                if any("Base" in b for b in bases_text):
                    evidence.append(f"class {node.name} inherits from a SQLAlchemy Base")
                    return FileClassification(kind="model", evidence=evidence)

    # 7. Pydantic Schema
    pydantic_modules = {m for m in imported_names.values() if m.startswith("pydantic")}
    if pydantic_modules:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases_text = [_unparse(b) for b in node.bases]
                if any("BaseModel" in b for b in bases_text):
                    evidence.append(f"class {node.name} inherits from pydantic BaseModel")
                    return FileClassification(kind="schema", evidence=evidence)

    # 8. Dataclass Model
    if "dataclass" in imported_names or any("dataclass" in d for d in all_decorators):
        evidence.append("defines @dataclass models")
        return FileClassification(kind="dataclass_model", evidence=evidence)

    # 9. Repository
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and ("Repository" in node.name or "Repo" in node.name):
            evidence.append(f"defines class {node.name} (repository pattern by naming)")
            return FileClassification(kind="repository", evidence=evidence)
    if "/repository" in norm_rel:
        evidence.append(f"resides in repository path: {rel_path}")
        return FileClassification(kind="repository", evidence=evidence)

    # 10. Service
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and "Service" in node.name:
            evidence.append(f"defines class {node.name} (service by naming)")
            return FileClassification(kind="service", evidence=evidence)
    if "/services" in norm_rel or "service" in file_name.lower():
        evidence.append(f"resides in services path: {rel_path or file_name}")
        return FileClassification(kind="service", evidence=evidence)

    # 11. Config
    if "config" in file_name.lower() or "settings" in file_name.lower():
        evidence.append(f"file name suggests configuration: {file_name}")
        return FileClassification(kind="config", evidence=evidence)

    # 12. Main
    if file_name in ("main.py", "__main__.py"):
        evidence.append(f"file is named {file_name}")
        return FileClassification(kind="main", evidence=evidence)

    # 13. Utility
    if file_name in ("utils.py", "helpers.py", "util.py") or "/common" in norm_rel:
        evidence.append(f"file path/name suggests utility functions: {file_name}")
        return FileClassification(kind="utility", evidence=evidence)

    return FileClassification(kind="unknown", evidence=evidence or ["no classification rules matched"])


def analyze_file(
    file_path: str,
    *,
    root: Path | None = None,
    scope_dir: str | None = None,
) -> FileAnalysis | AnalyzerError:
    """Extract a structured summary of an entire Python file."""
    logger.info("analyze_file: file=%s scope_dir=%s", file_path, scope_dir)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("analyze_file: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    scope_dir = _detect_scope_dir(file_path, project_root, scope_dir)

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
        rel = str(resolved.relative_to(project_root)).replace("\\", "/")
        imports = _extract_imports(tree)
        constants = _extract_constants(tree)
        classes = _extract_classes(tree)
        functions = _extract_top_level_functions(tree)
        classification = _classify_file(tree, imports, resolved.name, rel_path=rel)
        module_docstring = ast.get_docstring(tree)
        line_count = source.count("\n") + 1

        logger.info(
            "analyze_file: success, %d imports, %d constants, %d classes, %d functions, classified as %s",
            len(imports), len(constants), len(classes), len(functions), classification.kind,
        )
        return FileAnalysis(
            file=rel,
            line_count=line_count,
            imports=imports,
            constants=constants,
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
    scope_dir: str | None = None,
) -> SymbolInfo | AnalyzerError:
    """Determine where a symbol comes from and how it's used in a file."""
    logger.info("explain_symbol: file=%s symbol=%s scope_dir=%s", file_path, symbol_name, scope_dir)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("explain_symbol: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    scope_dir = _detect_scope_dir(file_path, project_root, scope_dir)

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
            resolved_file, is_internal, is_missing = _resolve_module_to_file(
                source_module, resolved, project_root, scope_dir=scope_dir
            )
            is_external = not is_internal
            usage_sites = _find_name_usage(tree, symbol_name)
            summary = None
            if is_missing:
                summary = f"imported from internal module {source_module!r} which is missing from project/mirror"
            elif is_internal and resolved_file:
                summary = f"imported from local project file {resolved_file.name}"

            logger.info("explain_symbol: found import, module=%s external=%s", source_module, is_external)
            return SymbolInfo(
                name=symbol_name,
                kind="import",
                line=_find_import_line(tree, symbol_name),
                source_module=source_module,
                is_external=is_external,
                is_local_definition=False,
                usage_sites=usage_sites,
                definition_summary=summary,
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

        # Case 3: Is it a top-level variable/constant assignment?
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
            elif isinstance(node, ast.AnnAssign):
                if isinstance(node.target, ast.Name) and node.target.id == symbol_name:
                    usage_sites = _find_name_usage(tree, symbol_name)
                    logger.info("explain_symbol: found annotated variable at line %d", node.lineno)
                    val_str = f" = {_unparse(node.value)}" if node.value else ""
                    return SymbolInfo(
                        name=symbol_name,
                        kind="variable",
                        line=node.lineno,
                        source_module=None,
                        is_external=False,
                        is_local_definition=True,
                        usage_sites=usage_sites,
                        definition_summary=f"annotated {_unparse(node.annotation)}{val_str}",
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


def _find_wrapped_call_target(node: ast.AST, line: int) -> str | None:
    """Extract wrapped function name from higher-order wrappers like asyncio.to_thread."""
    for child in ast.walk(node):
        if isinstance(child, ast.Call) and getattr(child, "lineno", None) == line:
            func_name = _unparse(child.func)
            if any(w in func_name for w in ("to_thread", "run_in_executor")):
                idx = 1 if "executor" in func_name and len(child.args) > 1 else 0
                if len(child.args) > idx:
                    return _unparse(child.args[idx])
    return None


def _infer_variable_types(node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, str]:
    """Map local variable names to their instantiated class types."""
    var_types: dict[str, str] = {}
    for stmt in node.body:
        if isinstance(stmt, ast.Assign):
            if isinstance(stmt.value, ast.Call):
                func_name = _unparse(stmt.value.func)
                class_candidate = func_name.rsplit(".", 1)[-1]
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        var_types[target.id] = class_candidate
        elif isinstance(stmt, ast.AnnAssign):
            ann_text = _unparse(stmt.annotation)
            if ann_text:
                class_candidate = ann_text.rsplit(".", 1)[-1]
                if isinstance(stmt.target, ast.Name):
                    var_types[stmt.target.id] = class_candidate
    return var_types


def get_execution_flow(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    root: Path | None = None,
    scope_dir: str | None = None,
) -> ExecutionFlow | AnalyzerError:
    """Heuristically trace a call chain from a function across the project."""
    logger.info("get_execution_flow: file=%s func=%s class=%s scope_dir=%s", file_path, function_name, class_name, scope_dir)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("get_execution_flow: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    scope_dir = _detect_scope_dir(file_path, project_root, scope_dir)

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
            if not filtered:
                logger.warning("get_execution_flow: method %r not found in class %r in %s", function_name, class_name, file_path)
                return AnalyzerError(
                    error="function_not_found",
                    message=f"No method named {function_name!r} in class {class_name!r} in {file_path}",
                )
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
        visited.add(f"{rel}:{hit.class_name or ''}:{function_name}")

        _trace_calls(
            hit.node, rel, resolved, imports, project_root, steps,
            unresolved, visited, depth=1, scope_dir=scope_dir,
            current_class=hit.class_name,
        )

        note = (
            "Heuristic static trace. FastAPI Depends() chains and dynamic DI resolve at runtime "
            "and are tracked statically where inferred. Async thread wrappers (to_thread) are unwrapped."
        )

        logger.info("get_execution_flow: success, %d steps, %d unresolved", len(steps), len(unresolved))
        return ExecutionFlow(entry_point=entry_step, steps=steps, unresolved_calls=unresolved, note=note)
    except Exception as exc:
        logger.exception("get_execution_flow: unexpected error: %s", exc)
        return AnalyzerError(error="read_error", message=f"Unexpected error tracing flow: {exc}")


_BUILTIN_NAMES = frozenset(dir(builtins))

_COMMON_BUILTIN_METHODS = frozenset({
    "append", "extend", "insert", "pop", "remove", "clear", "copy", "count",
    "index", "reverse", "sort", "get", "items", "keys", "values", "setdefault",
    "update", "add", "discard", "union", "intersection", "difference", "strip",
    "lstrip", "rstrip", "split", "rsplit", "splitlines", "join", "replace",
    "format", "encode", "decode", "lower", "upper", "title", "startswith",
    "endswith", "find", "rfind", "isdigit", "isalpha", "isalnum", "isspace",
    "read", "write", "close", "flush", "readline", "readlines", "seek", "tell",
    "info", "debug", "warning", "warn", "error", "exception", "critical", "log",
})


def _trace_calls(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    current_file: str,
    current_path: Path,
    imports: dict[str, str],
    root: Path,
    steps: list[FlowStep],
    unresolved: list[str],
    visited: set[str],
    depth: int,
    scope_dir: str | None = None,
    current_class: str | None = None,
) -> None:
    """Recursively trace calls from *node*, appending FlowSteps."""
    if depth > _MAX_FLOW_DEPTH:
        return

    var_types = _infer_variable_types(node)

    # Collect calls made inside statements
    calls: list[CallInfo] = []
    for stmt in node.body:
        calls.extend(_collect_calls(stmt, imports))

    for call in calls:
        raw_call_name = call.name
        actual_call_name = raw_call_name
        is_thread_wrap = False

        if any(w in raw_call_name for w in ("asyncio.to_thread", "to_thread", "run_in_executor")):
            is_thread_wrap = True
            wrapped = _find_wrapped_call_target(node, call.line)
            if wrapped:
                actual_call_name = wrapped

        preferred_file: Path | None = None
        source_module = call.resolved_source

        # If actual_call_name is a known imported symbol
        if actual_call_name in imports:
            source_module = imports[actual_call_name]

        # Skip Python builtins immediately without scanning the project
        if source_module is None and "." not in actual_call_name and actual_call_name in _BUILTIN_NAMES:
            unresolved.append(f"{actual_call_name} (builtin)")
            steps.append(FlowStep(
                depth=depth,
                file=current_file,
                function_name="",
                class_name=None,
                qualified_name=actual_call_name,
                line=call.line,
                call_target=f"asyncio.to_thread({actual_call_name})" if is_thread_wrap else actual_call_name,
                is_async=False,
                is_external=True,
                resolved=False,
            ))
            continue

        if source_module:
            res_file, is_internal, is_missing = _resolve_module_to_file(
                source_module, current_path, root, scope_dir=scope_dir
            )
            if not is_internal:
                unresolved.append(f"{actual_call_name} (from {source_module})")
                steps.append(FlowStep(
                    depth=depth,
                    file=current_file,
                    function_name="",
                    class_name=None,
                    qualified_name=actual_call_name,
                    line=call.line,
                    call_target=f"asyncio.to_thread({actual_call_name})" if is_thread_wrap else actual_call_name,
                    is_async=False,
                    is_external=True,
                    resolved=False,
                ))
                continue
            elif is_missing:
                unresolved.append(f"{actual_call_name} (from {source_module} - missing from mirror)")
                steps.append(FlowStep(
                    depth=depth,
                    file=current_file,
                    function_name=actual_call_name,
                    class_name=None,
                    qualified_name=actual_call_name,
                    line=call.line,
                    call_target=actual_call_name,
                    is_async=False,
                    is_external=False,
                    resolved=False,
                ))
                continue
            else:
                preferred_file = res_file

        # Disambiguate object methods vs standalone functions
        call_class: str | None = None
        if "." in actual_call_name:
            obj_part, method_part = actual_call_name.rsplit(".", 1)
            target_name = method_part
            if obj_part in ("self", "cls"):
                call_class = current_class
                if preferred_file is None:
                    preferred_file = current_path
            elif obj_part in var_types:
                call_class = var_types[obj_part]
                if call_class in imports:
                    c_file, _, _ = _resolve_module_to_file(imports[call_class], current_path, root, scope_dir=scope_dir)
                    if c_file:
                        preferred_file = c_file
            elif (
                obj_part in ("logger", "log", "self.logger", "self._logger", "self.log")
                or (source_module is None and method_part in _COMMON_BUILTIN_METHODS)
            ):
                unresolved.append(f"{actual_call_name} (builtin/logger method)")
                steps.append(FlowStep(
                    depth=depth,
                    file=current_file,
                    function_name=target_name,
                    class_name=None,
                    qualified_name=actual_call_name,
                    line=call.line,
                    call_target=f"asyncio.to_thread({actual_call_name})" if is_thread_wrap else actual_call_name,
                    is_async=False,
                    is_external=True,
                    resolved=False,
                ))
                continue
        else:
            target_name = actual_call_name
            if preferred_file is None:
                preferred_file = current_path

        found = _find_function_in_project(
            target_name, call_class, root, exclude_visited=visited,
            preferred_file=preferred_file, scope_dir=scope_dir
        )
        if found is None:
            unresolved.append(f"{actual_call_name} (definition not found in project)")
            steps.append(FlowStep(
                depth=depth,
                file=current_file,
                function_name=target_name,
                class_name=call_class,
                qualified_name=f"{call_class}.{target_name}" if call_class else target_name,
                line=call.line,
                call_target=f"asyncio.to_thread({actual_call_name})" if is_thread_wrap else actual_call_name,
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
            call_target=f"asyncio.to_thread({actual_call_name})" if is_thread_wrap else actual_call_name,
            is_async=isinstance(found_node, ast.AsyncFunctionDef),
            is_external=False,
            resolved=True,
        ))

        found_imports = _build_import_map_from_file(found_file)
        _trace_calls(
            found_node, found_rel, found_file, found_imports, root,
            steps, unresolved, visited, depth + 1, scope_dir=scope_dir,
            current_class=found_class,
        )


def _build_import_map_from_file(path: Path) -> dict[str, str]:
    """Build an import map by parsing a file (used during flow tracing)."""
    try:
        _, tree = _parse_file_cached(path)
        return _build_import_map(tree)
    except (OSError, SyntaxError):
        return {}


def _find_function_in_project(
    function_name: str,
    class_name: str | None,
    root: Path,
    exclude_visited: set[str],
    preferred_file: Path | None = None,
    scope_dir: str | None = None,
) -> tuple[Path, ast.FunctionDef | ast.AsyncFunctionDef, str | None] | None:
    """Search all .py files under root for a function definition, prioritizing preferred_file."""
    # 1. Check preferred file first if known
    if preferred_file and preferred_file.is_file():
        try:
            _, tree = _parse_file_cached(preferred_file)
            hits = _find_functions(tree, function_name)
            if hits:
                if class_name:
                    cands = [h for h in hits if h.class_name == class_name]
                else:
                    cands = [h for h in hits if h.class_name is None] or hits
                if cands:
                    hit = cands[0]
                    rel = str(preferred_file.relative_to(root)).replace("\\", "/")
                    visit_key = f"{rel}:{hit.class_name or ''}:{function_name}"
                    if visit_key not in exclude_visited:
                        return (preferred_file, hit.node, hit.class_name)
        except (OSError, SyntaxError):
            pass

    # 2. General search under scope_dir or root
    if scope_dir:
        cand = (root / scope_dir).resolve()
        try:
            cand.relative_to(root)
            search_root = cand if cand.is_dir() else root
        except ValueError:
            search_root = root
    else:
        search_root = root

    for py_file in _iter_python_files(search_root):
        try:
            source, tree = _parse_file_cached(py_file)
        except (OSError, SyntaxError):
            continue

        hits = _find_functions(tree, function_name)
        if not hits:
            continue

        if class_name:
            candidates = [h for h in hits if h.class_name == class_name]
            if not candidates:
                continue
        else:
            candidates = [h for h in hits if h.class_name is None] or hits

        hit = candidates[0]
        try:
            rel = str(py_file.relative_to(root)).replace("\\", "/")
        except ValueError:
            continue
        visit_key = f"{rel}:{hit.class_name or ''}:{function_name}"
        if visit_key in exclude_visited:
            continue
        return (py_file, hit.node, hit.class_name)

    return None


# ===========================================================================
# Tool 6: explain_class
# ===========================================================================


def _extract_class_attributes(node: ast.ClassDef) -> list[ClassAttribute]:
    attributes: list[ClassAttribute] = []
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            ann = _unparse(item.annotation)
            val = _unparse(item.value) if item.value else None
            is_class_var = "ClassVar" in ann
            attributes.append(ClassAttribute(
                name=item.target.id,
                line=item.lineno,
                annotation=ann,
                default=val,
                is_class_var=is_class_var,
            ))
        elif isinstance(item, ast.Assign):
            for t in item.targets:
                if isinstance(t, ast.Name):
                    val = _unparse(item.value)
                    attributes.append(ClassAttribute(
                        name=t.id,
                        line=item.lineno,
                        annotation=None,
                        default=val,
                        is_class_var=True,
                    ))
    return attributes


def explain_class(
    file_path: str,
    class_name: str,
    *,
    root: Path | None = None,
    scope_dir: str | None = None,
) -> ClassExplanation | AnalyzerError:
    """Extract structural facts about a class definition."""
    logger.info("explain_class: file=%s class=%s scope_dir=%s", file_path, class_name, scope_dir)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("explain_class: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    scope_dir = _detect_scope_dir(file_path, project_root, scope_dir)

    try:
        resolved = resolve_within_root(file_path, project_root)
    except PathError as exc:
        logger.warning("explain_class: path outside root: %s", exc)
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved.exists():
        logger.warning("explain_class: file not found: %s", resolved)
        return AnalyzerError(error="file_not_found", message=f"File not found: {file_path}", detail=str(resolved))
    if resolved.suffix != ".py":
        logger.warning("explain_class: not a Python file: %s", resolved)
        return AnalyzerError(error="not_a_python_file", message=f"Not a Python file: {file_path}")

    try:
        source = _read_source(resolved)
        tree = ast.parse(source, filename=str(resolved))
    except SyntaxError as exc:
        return AnalyzerError(error="syntax_error", message=f"Could not parse {file_path}: {exc.msg}", detail=f"line {exc.lineno}")
    except OSError as exc:
        return AnalyzerError(error="read_error", message=str(exc))

    target_class_node: ast.ClassDef | None = None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            target_class_node = node
            break

    if target_class_node is None:
        return AnalyzerError(error="class_not_found", message=f"Class {class_name!r} not found in {file_path}")

    bases = [_unparse(b) for b in target_class_node.bases]
    decorators = [_unparse(d) for d in target_class_node.decorator_list]
    is_dataclass = any("dataclass" in d for d in decorators)
    is_pydantic = any("BaseModel" in b for b in bases)
    is_protocol = any("Protocol" in b for b in bases)

    attributes = _extract_class_attributes(target_class_node)
    methods = [
        _function_summary_entry(child, class_name)
        for child in target_class_node.body
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]

    init_dependencies: list[Parameter] = []
    for child in target_class_node.body:
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == "__init__":
            init_dependencies = [p for p in _extract_parameters(child) if p.name not in ("self", "cls")]
            break

    callers = _find_callers(class_name, None, project_root, resolved, scope_dir=scope_dir)
    end_line = target_class_node.end_lineno or target_class_node.lineno
    class_source = _source_segment(source, target_class_node)

    return ClassExplanation(
        name=class_name,
        qualified_name=class_name,
        line=target_class_node.lineno,
        end_line=end_line,
        docstring=ast.get_docstring(target_class_node),
        bases=bases,
        decorators=decorators,
        is_dataclass=is_dataclass,
        is_pydantic=is_pydantic,
        is_protocol=is_protocol,
        attributes=attributes,
        methods=methods,
        init_dependencies=init_dependencies,
        instantiations_or_callers=callers,
        source=class_source,
    )


# ===========================================================================
# Tool 7: get_project_map
# ===========================================================================


def get_project_map(
    directory: str = ".",
    *,
    root: Path | None = None,
    scope_dir: str | None = None,
) -> ProjectMap | AnalyzerError:
    """Generate an architectural map of files, classes, and missing internal dependencies."""
    logger.info("get_project_map: directory=%s scope_dir=%s", directory, scope_dir)
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("get_project_map: failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    target_dir_str = directory
    if directory == "." and scope_dir:
        target_dir_str = scope_dir

    try:
        resolved_dir = resolve_within_root(target_dir_str, project_root)
    except PathError as exc:
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved_dir.is_dir():
        return AnalyzerError(error="file_not_found", message=f"Directory not found: {directory}")

    files: list[FileMapEntry] = []
    missing_imports: list[MissingImportInfo] = []
    arch_summary: dict[str, int] = {}

    for py_file in _iter_python_files(resolved_dir):
        try:
            source, tree = _parse_file_cached(py_file)
        except (SyntaxError, OSError):
            continue

        rel_path = str(py_file.relative_to(project_root)).replace("\\", "/")
        line_count = source.count("\n") + 1
        imports = _extract_imports(tree)
        classes = _extract_classes(tree)
        functions = _extract_top_level_functions(tree)
        classification = _classify_file(tree, imports, py_file.name, rel_path=rel_path)

        arch_summary[classification.kind] = arch_summary.get(classification.kind, 0) + 1

        internal_modules: set[str] = set()
        external_modules: set[str] = set()

        for imp in imports:
            res_path, is_internal, is_missing = _resolve_module_to_file(
                imp.module, py_file, project_root, scope_dir=scope_dir
            )
            if is_internal:
                internal_modules.add(imp.module)
                if is_missing:
                    for name in imp.names:
                        missing_imports.append(MissingImportInfo(
                            imported_name=name,
                            module=imp.module,
                            imported_by_file=rel_path,
                            line=imp.line,
                            potential_target=f"{imp.module}.{name}",
                        ))
            else:
                external_modules.add(imp.module)

        files.append(FileMapEntry(
            file=rel_path,
            classification=classification.kind,
            line_count=line_count,
            classes_count=len(classes),
            functions_count=len(functions),
            internal_imports=sorted(internal_modules),
            external_imports=sorted(external_modules),
        ))

    files.sort(key=lambda f: f.file)

    return ProjectMap(
        root_path=str(resolved_dir.relative_to(project_root)).replace("\\", "/"),
        scope_dir=scope_dir,
        total_files=len(files),
        files=files,
        missing_internal_imports=missing_imports,
        architecture_summary=arch_summary,
    )


# ===========================================================================
# Shared AST loader for new tools
# ===========================================================================


def _load_python_ast(
    file_path: str,
    *,
    root: Path | None = None,
    project_root_override: str | None = None,
) -> tuple[Path, Path, str, ast.Module] | AnalyzerError:
    """Resolve, validate, read, and parse a Python file inside the project root."""
    try:
        project_root = root or get_project_root(override=project_root_override)
    except PathError as exc:
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        resolved = resolve_within_root(file_path, project_root)
    except PathError as exc:
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved.exists():
        return AnalyzerError(error="file_not_found", message=f"File not found: {file_path}", detail=str(resolved))
    if resolved.suffix != ".py":
        return AnalyzerError(error="not_a_python_file", message=f"Not a Python file: {file_path}")

    try:
        source, tree = _parse_file_cached(resolved)
    except SyntaxError as exc:
        return AnalyzerError(
            error="syntax_error",
            message=f"Could not parse {file_path}: {exc.msg}",
            detail=f"line {exc.lineno}",
        )
    except OSError as exc:
        return AnalyzerError(error="read_error", message=str(exc))

    return project_root, resolved, source, tree


# ===========================================================================
# Tool 8: analyze_data_flow
# ===========================================================================

_MUTATING_METHODS: dict[str, str | None] = {
    "append": "list",
    "extend": "list",
    "insert": "list",
    "sort": "list",
    "reverse": "list",
    "pop": None,
    "remove": None,
    "clear": None,
    "setdefault": "dict",
    "update": "dict",
    "add": "set",
    "discard": "set",
}


def _infer_expr_type(expr: ast.expr | None) -> str:
    """Best-effort static type inference for an expression."""
    if expr is None:
        return "unknown"
    if isinstance(expr, ast.List | ast.ListComp):
        return "list"
    if isinstance(expr, ast.Dict | ast.DictComp):
        return "dict"
    if isinstance(expr, ast.Set | ast.SetComp):
        return "set"
    if isinstance(expr, ast.Tuple):
        return "tuple"
    if isinstance(expr, ast.JoinedStr):
        return "str"
    if isinstance(expr, ast.Constant):
        if expr.value is None:
            return "None"
        return type(expr.value).__name__
    if isinstance(expr, ast.Compare):
        return "bool"
    if isinstance(expr, ast.Call):
        callee = _unparse(expr.func)
        if callee in ("list", "sorted", "reversed"):
            return "list"
        if callee in ("dict",):
            return "dict"
        if callee in ("set", "frozenset"):
            return "set"
        if callee in ("tuple",):
            return "tuple"
        if callee in ("str",):
            return "str"
        if callee in ("int", "len"):
            return "int"
        if callee in ("float",):
            return "float"
        if callee in ("bool", "any", "all", "isinstance", "hasattr"):
            return "bool"
        if callee in ("re.search", "re.match", "re.fullmatch"):
            return "re.Match | None"
        if callee in ("re.findall", "re.split"):
            return "list[str]"
        if callee == "re.compile":
            return "re.Pattern"
        leaf = callee.rsplit(".", 1)[-1]
        if leaf and leaf[0].isupper():
            return leaf
        if callee.endswith((".split", ".splitlines")):
            return "list[str]"
        if callee.endswith((".join", ".strip", ".lstrip", ".rstrip", ".lower", ".upper", ".replace")):
            return "str"
        if callee.endswith((".keys", ".values", ".items")):
            return "dict_view"
    if isinstance(expr, ast.Subscript):
        # Slice returns same container type when slicing a slice, else unknown
        if isinstance(expr.slice, ast.Slice):
            return _infer_expr_type(expr.value)
    return "unknown"


def _collection_info(type_str: str) -> tuple[bool, str | None]:
    t = type_str.lower()
    for kind in ("list", "dict", "set", "tuple"):
        if t == kind or t.startswith(f"{kind}["):
            return True, kind
    return False, None


def _analyze_function_data_flow(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    rel_file: str,
    class_name: str | None,
) -> DataFlowAnalysis:
    """Build variable lifecycle & type inference for a function AST node."""
    params = _extract_parameters(func_node)
    flows: dict[str, VariableFlow] = {}

    def _ensure_var(name: str, line: int, inferred: str = "unknown") -> VariableFlow:
        if name not in flows:
            is_col, col_kind = _collection_info(inferred)
            flows[name] = VariableFlow(
                name=name,
                inferred_type=inferred,
                is_collection=is_col,
                collection_kind=col_kind,
                first_line=line,
                events=[],
            )
        elif inferred != "unknown" and flows[name].inferred_type == "unknown":
            flows[name].inferred_type = inferred
            is_col, col_kind = _collection_info(inferred)
            if is_col:
                flows[name].is_collection = True
                flows[name].collection_kind = col_kind
        return flows[name]

    for p in params:
        if p.name in ("self", "cls"):
            continue
        inferred = p.annotation or (_infer_expr_type(ast.parse(p.default, mode="eval").body) if p.default else "unknown")
        vf = _ensure_var(p.name, func_node.lineno, inferred)
        vf.events.append(VariableEvent(
            line=func_node.lineno,
            action="parameter",
            detail=f"parameter{f': {p.annotation}' if p.annotation else ''}",
        ))

    def _extract_target_names(target: ast.AST) -> list[str]:
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, (ast.Tuple, ast.List)):
            out: list[str] = []
            for elt in target.elts:
                out.extend(_extract_target_names(elt))
            return out
        if isinstance(target, ast.Starred):
            return _extract_target_names(target.value)
        return []

    def _walk_stmt(stmt: ast.AST) -> None:
        if isinstance(stmt, ast.Assign):
            rhs_type = _infer_expr_type(stmt.value)
            rhs_src = _unparse(stmt.value)
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Subscript) and isinstance(tgt.value, ast.Name):
                    vf = _ensure_var(tgt.value.id, stmt.lineno, "dict")
                    vf.events.append(VariableEvent(
                        line=stmt.lineno,
                        action="mutated",
                        detail=f"subscript assignment {_unparse(tgt)} = {rhs_src}",
                    ))
                    continue
                for name in _extract_target_names(tgt):
                    already = name in flows
                    inferred = rhs_type if len(_extract_target_names(tgt)) == 1 else "unknown"
                    vf = _ensure_var(name, stmt.lineno, inferred)
                    vf.events.append(VariableEvent(
                        line=stmt.lineno,
                        action="reassigned" if already else "assigned",
                        detail=f"= {rhs_src}",
                    ))
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            ann = _unparse(stmt.annotation)
            vf = _ensure_var(stmt.target.id, stmt.lineno, ann)
            detail = f": {ann}" + (f" = {_unparse(stmt.value)}" if stmt.value else "")
            vf.events.append(VariableEvent(line=stmt.lineno, action="annotated", detail=detail))
        elif isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name):
                vf = _ensure_var(stmt.target.id, stmt.lineno, _infer_expr_type(stmt.value))
                vf.events.append(VariableEvent(
                    line=stmt.lineno,
                    action="mutated",
                    detail=f"augmented assignment with {_unparse(stmt.value)}",
                ))
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            for name in _extract_target_names(stmt.target):
                vf = _ensure_var(name, stmt.lineno)
                vf.events.append(VariableEvent(
                    line=stmt.lineno,
                    action="loop_target",
                    detail=f"iterates over {_unparse(stmt.iter)}",
                ))
        elif isinstance(stmt, ast.Return) and stmt.value is not None:
            for sub in ast.walk(stmt.value):
                if isinstance(sub, ast.Name) and sub.id in flows:
                    flows[sub.id].events.append(VariableEvent(
                        line=stmt.lineno,
                        action="returned",
                        detail=f"returned in `{_unparse(stmt.value)}`",
                    ))

        # Check for mutating method calls on local variables inside this statement
        for sub in ast.walk(stmt):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                if isinstance(sub.func.value, ast.Name):
                    var_name = sub.func.value.id
                    m_name = sub.func.attr
                    if m_name in _MUTATING_METHODS:
                        hint_kind = _MUTATING_METHODS[m_name] or "unknown"
                        vf = _ensure_var(var_name, sub.lineno, hint_kind)
                        vf.events.append(VariableEvent(
                            line=sub.lineno,
                            action="mutated",
                            detail=f"called .{m_name}({_unparse(sub.args[0]) if sub.args else ''})",
                        ))

        # Recurse into child statements (without crossing into nested defs)
        for field in ("body", "orelse", "handlers", "finalbody"):
            children = getattr(stmt, field, None)
            if isinstance(children, list):
                for ch in children:
                    if not isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        _walk_stmt(ch)
        if isinstance(stmt, ast.ExceptHandler):
            if stmt.name:
                vf = _ensure_var(stmt.name, stmt.lineno, _unparse(stmt.type) if stmt.type else "Exception")
                vf.events.append(VariableEvent(line=stmt.lineno, action="assigned", detail="caught exception"))
            for ch in stmt.body:
                if not isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    _walk_stmt(ch)

    for s in func_node.body:
        _walk_stmt(s)

    return DataFlowAnalysis(
        file=rel_file,
        function_name=func_node.name,
        class_name=class_name,
        parameters=params,
        variables=list(flows.values()),
        return_expressions=_extract_returns(func_node),
    )


def analyze_data_flow(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> DataFlowAnalysis | AnalyzerError:
    """Trace variable definitions, mutations, and inferred types inside a function."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, _, tree = loaded

    hits = _find_functions(tree, function_name)
    if not hits:
        return AnalyzerError(error="function_not_found", message=f"No function named {function_name!r} in {file_path}")
    if class_name:
        filtered = [h for h in hits if h.class_name == class_name]
        if not filtered:
            return AnalyzerError(
                error="function_not_found",
                message=f"No method named {function_name!r} in class {class_name!r} in {file_path}",
            )
        hits = filtered
    else:
        top = [h for h in hits if h.class_name is None]
        if len(top) == 1:
            hits = top

    hit = hits[0]
    rel = str(resolved.relative_to(project_root)).replace("\\", "/")
    return _analyze_function_data_flow(hit.node, rel, hit.class_name)


# ===========================================================================
# Tool 9: explain_line
# ===========================================================================


def _extract_expression_parts(node: ast.AST) -> list[ExpressionPart]:
    """Break down sub-expressions on a line into human-readable parts."""
    parts: list[ExpressionPart] = []
    seen: set[tuple[str, str]] = set()

    for sub in ast.walk(node):
        if isinstance(sub, ast.ListComp):
            src = _unparse(sub)
            key = ("list_comprehension", src)
            if key not in seen:
                seen.add(key)
                gens = "; ".join(
                    f"for {_unparse(g.target)} in {_unparse(g.iter)}"
                    + (f" if {' and '.join(_unparse(c) for c in g.ifs)}" if g.ifs else "")
                    for g in sub.generators
                )
                parts.append(ExpressionPart(
                    kind="list_comprehension",
                    source=src,
                    explanation=f"builds a list of {_unparse(sub.elt)} ({gens})",
                ))
        elif isinstance(sub, ast.DictComp):
            src = _unparse(sub)
            key = ("dict_comprehension", src)
            if key not in seen:
                seen.add(key)
                parts.append(ExpressionPart(
                    kind="dict_comprehension",
                    source=src,
                    explanation=f"builds a dict mapping {_unparse(sub.key)} -> {_unparse(sub.value)}",
                ))
        elif isinstance(sub, ast.IfExp):
            src = _unparse(sub)
            key = ("ternary", src)
            if key not in seen:
                seen.add(key)
                parts.append(ExpressionPart(
                    kind="ternary",
                    source=src,
                    explanation=f"evaluates {_unparse(sub.body)} if {_unparse(sub.test)} else {_unparse(sub.orelse)}",
                ))
        elif isinstance(sub, ast.Subscript):
            src = _unparse(sub)
            key = ("subscript", src)
            if key not in seen:
                seen.add(key)
                kind = "slice" if isinstance(sub.slice, ast.Slice) else "index_or_key"
                parts.append(ExpressionPart(
                    kind=kind,
                    source=src,
                    explanation=f"accesses {_unparse(sub.slice)} from {_unparse(sub.value)}",
                ))
        elif isinstance(sub, ast.JoinedStr):
            src = _unparse(sub)
            key = ("fstring", src)
            if key not in seen:
                seen.add(key)
                exprs = [_unparse(v.value) for v in sub.values if isinstance(v, ast.FormattedValue)]
                parts.append(ExpressionPart(
                    kind="fstring",
                    source=src,
                    explanation=f"formats string interpolating: {', '.join(exprs) if exprs else 'none'}",
                ))
        elif isinstance(sub, ast.Call):
            src = _unparse(sub)
            key = ("call", src)
            if key not in seen:
                seen.add(key)
                parts.append(ExpressionPart(
                    kind="call",
                    source=src,
                    explanation=f"calls {_unparse(sub.func)} with {len(sub.args)} positional and {len(sub.keywords)} keyword args",
                ))

    return parts


def explain_line(
    file_path: str,
    line_number: int,
    *,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> LineExplanation | AnalyzerError:
    """Provide a minute-level breakdown of a single line (or statement) in a file."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, source, tree = loaded

    raw_lines = source.splitlines()
    if line_number < 1 or line_number > len(raw_lines):
        return AnalyzerError(
            error="line_out_of_range",
            message=f"Line {line_number} is out of range (file has {len(raw_lines)} lines).",
        )

    rel = str(resolved.relative_to(project_root)).replace("\\", "/")
    imports = _build_import_map(tree)

    # Locate enclosing class / function
    enclosing_class: str | None = None
    enclosing_func: ast.FunctionDef | ast.AsyncFunctionDef | None = None

    def _find_enclosing(stmts: list[ast.stmt], cls_name: str | None) -> None:
        nonlocal enclosing_class, enclosing_func
        for s in stmts:
            start = s.lineno
            end = s.end_lineno or s.lineno
            if not (start <= line_number <= end):
                continue
            if isinstance(s, ast.ClassDef):
                enclosing_class = s.name
                _find_enclosing(s.body, s.name)
            elif isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                enclosing_func = s
                _find_enclosing(s.body, cls_name)

    _find_enclosing(tree.body, None)

    if enclosing_func is not None:
        scope_label = f"{enclosing_class}.{enclosing_func.name}" if enclosing_class else enclosing_func.name
    elif enclosing_class is not None:
        scope_label = enclosing_class
    else:
        scope_label = "module"

    # Find deepest statement covering line_number and collect block_stack
    block_stack: list[str] = []
    target_stmt: ast.stmt | None = None

    def _descend_stmt(stmts: list[ast.stmt]) -> None:
        nonlocal target_stmt
        for s in stmts:
            start = s.lineno
            end = s.end_lineno or s.lineno
            if not (start <= line_number <= end):
                continue
            target_stmt = s
            if isinstance(s, (ast.For, ast.AsyncFor)):
                block_stack.append("for")
                _descend_stmt(s.body)
                _descend_stmt(s.orelse)
            elif isinstance(s, ast.While):
                block_stack.append("while")
                _descend_stmt(s.body)
                _descend_stmt(s.orelse)
            elif isinstance(s, ast.If):
                if s.orelse and any((o.lineno <= line_number <= (o.end_lineno or o.lineno)) for o in s.orelse):
                    block_stack.append("else")
                    _descend_stmt(s.orelse)
                else:
                    block_stack.append("if")
                    _descend_stmt(s.body)
            elif isinstance(s, ast.Try):
                if any((h.lineno <= line_number <= (h.end_lineno or h.lineno)) for h in s.handlers):
                    block_stack.append("except")
                    for h in s.handlers:
                        if h.lineno <= line_number <= (h.end_lineno or h.lineno):
                            target_stmt = h  # type: ignore[assignment]
                            _descend_stmt(h.body)
                elif s.finalbody and any((f.lineno <= line_number <= (f.end_lineno or f.lineno)) for f in s.finalbody):
                    block_stack.append("finally")
                    _descend_stmt(s.finalbody)
                else:
                    block_stack.append("try")
                    _descend_stmt(s.body)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                block_stack.append("with")
                _descend_stmt(s.body)
            break

    search_body = enclosing_func.body if enclosing_func is not None else tree.body
    _descend_stmt(search_body)
    # Remove the statement's own block tag if it IS a compound block header line
    if (
        target_stmt is not None
        and target_stmt.lineno == line_number
        and isinstance(target_stmt, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith))
        and block_stack
    ):
        block_stack.pop()

    if target_stmt is None:
        line_text = raw_lines[line_number - 1].strip()
        return LineExplanation(
            file=rel,
            line=line_number,
            end_line=line_number,
            source=raw_lines[line_number - 1],
            enclosing_scope=scope_label,
            block_stack=block_stack,
            statement_type="comment_or_blank" if (not line_text or line_text.startswith("#")) else "other",
            description="blank line or comment" if (not line_text or line_text.startswith("#")) else f"source line: {line_text}",
        )

    stmt_type = _statement_type(target_stmt)
    desc = _describe_statement(target_stmt, source)
    stmt_calls = _collect_calls(target_stmt, imports)
    expr_parts = _extract_expression_parts(target_stmt)
    stmt_source = _source_segment(source, target_stmt)

    # Variable lineage from enclosing function data flow
    df_map: dict[str, VariableFlow] = {}
    if enclosing_func is not None:
        df = _analyze_function_data_flow(enclosing_func, rel, enclosing_class)
        df_map = {v.name: v for v in df.variables}

    written_names: set[str] = set()
    mutated_names: set[str] = set()
    read_names: set[str] = set()
    side_effects: list[str] = []

    for sub in ast.walk(target_stmt):
        if isinstance(sub, ast.Name):
            if isinstance(sub.ctx, ast.Store):
                written_names.add(sub.id)
            else:
                read_names.add(sub.id)
        elif isinstance(sub, ast.Subscript) and isinstance(sub.ctx, ast.Store) and isinstance(sub.value, ast.Name):
            mutated_names.add(sub.value.id)
            side_effects.append(f"mutates subscript on '{sub.value.id}'")
        elif isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and isinstance(sub.func.value, ast.Name):
            if sub.func.attr in _MUTATING_METHODS:
                mutated_names.add(sub.func.value.id)
                side_effects.append(f"mutates '{sub.func.value.id}' in place via .{sub.func.attr}()")
        elif isinstance(sub, ast.Await):
            side_effects.append(f"awaits async expression `{_unparse(sub.value)}`")
        elif isinstance(sub, ast.Raise):
            side_effects.append(f"raises exception `{_unparse(sub.exc) if sub.exc else 'current exception'}`")

    all_var_names = sorted(written_names | mutated_names | read_names)
    var_lineages: list[VariableLineage] = []
    for vname in all_var_names:
        if vname in imports and vname not in df_map:
            continue
        is_w = vname in written_names
        is_m = vname in mutated_names
        is_r = vname in read_names
        if is_w and is_r:
            role: str = "read_and_written"
        elif is_m:
            role = "mutated"
        elif is_w:
            role = "written"
        else:
            role = "read"

        vf = df_map.get(vname)
        var_lineages.append(VariableLineage(
            name=vname,
            role=role,  # type: ignore[arg-type]
            inferred_type=vf.inferred_type if vf else "unknown",
            initialized_at_line=vf.first_line if vf else None,
            mutated_at_lines=[e.line for e in vf.events if e.action == "mutated"] if vf else [],
        ))

    return LineExplanation(
        file=rel,
        line=target_stmt.lineno,
        end_line=target_stmt.end_lineno or target_stmt.lineno,
        source=stmt_source,
        enclosing_scope=scope_label,
        block_stack=block_stack,
        statement_type=stmt_type,
        description=desc,
        expression_parts=expr_parts,
        variables=var_lineages,
        calls=stmt_calls,
        side_effects=side_effects,
    )


# ===========================================================================
# Tool 10: find_code_reductions
# ===========================================================================


def _max_nesting_depth(node: ast.AST, depth: int = 0) -> int:
    """Return the maximum compound-statement nesting depth inside *node*."""
    max_d = depth
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)):
            max_d = max(max_d, _max_nesting_depth(child, depth + 1))
        else:
            max_d = max(max_d, _max_nesting_depth(child, depth))
    return max_d


def _normalize_stmt_seq(stmts: list[ast.stmt]) -> str:
    """Normalize a statement sequence into a structural fingerprint for duplicate detection."""
    return "|".join(ast.dump(s, annotate_fields=False, include_attributes=False) for s in stmts)


def find_code_reductions(
    target: str = ".",
    *,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> CodeReductionReport | AnalyzerError:
    """Scan a file or directory for duplicate logic, dead code, long functions, and reuse opportunities."""
    try:
        project_root = root or get_project_root(override=project_root_override)
    except PathError as exc:
        return AnalyzerError(error="read_error", message=str(exc))

    target_str = scope_dir if (target == "." and scope_dir) else target
    try:
        resolved = resolve_within_root(target_str, project_root)
    except PathError as exc:
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved.exists():
        return AnalyzerError(error="file_not_found", message=f"Target not found: {target}")

    if resolved.is_file():
        if resolved.suffix != ".py":
            return AnalyzerError(error="not_a_python_file", message=f"Not a Python file: {target}")
        py_files = [resolved]
    else:
        py_files = list(_iter_python_files(resolved))

    findings: list[CodeReductionFinding] = []
    # For duplicate block detection across all scanned functions:
    # hash -> list of (rel_file, func_qual_name, start_line, end_line)
    block_hashes: dict[str, list[tuple[str, str, int, int]]] = {}

    for py_file in py_files:
        try:
            _, tree = _parse_file_cached(py_file)
        except (OSError, SyntaxError):
            continue

        rel = str(py_file.relative_to(project_root)).replace("\\", "/")

        # Collect all referenced Name/Attribute ids outside import statements
        used_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(node, ast.Name):
                used_names.add(node.id)
            elif isinstance(node, ast.Attribute):
                used_names.add(node.attr)

        # 1. Unused imports (skip __init__.py re-exports)
        if py_file.name != "__init__.py":
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        bound = alias.asname or alias.name.split(".")[0]
                        if bound not in used_names:
                            findings.append(CodeReductionFinding(
                                kind="unused_import",
                                severity="suggestion",
                                file=rel,
                                lines=[node.lineno],
                                symbol=bound,
                                message=f"Imported name {bound!r} is never referenced in {rel}.",
                                suggestion=f"Remove unused import '{alias.name}'.",
                            ))
                elif isinstance(node, ast.ImportFrom) and node.module != "__future__":
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        bound = alias.asname or alias.name
                        if bound not in used_names:
                            findings.append(CodeReductionFinding(
                                kind="unused_import",
                                severity="suggestion",
                                file=rel,
                                lines=[node.lineno],
                                symbol=bound,
                                message=f"Imported symbol {bound!r} from {node.module!r} is never used.",
                                suggestion=f"Remove unused import '{bound}'.",
                            ))

        # 2. Unused private module-level functions
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("_") and not node.name.startswith("__"):
                if node.name not in used_names:
                    findings.append(CodeReductionFinding(
                        kind="unused_private_symbol",
                        severity="info",
                        file=rel,
                        lines=[node.lineno],
                        symbol=node.name,
                        message=f"Private function {node.name!r} has no references in {rel}.",
                        suggestion="Verify if it is dead code or imported externally; remove if obsolete.",
                    ))

        # 3. Long functions, deep nesting, and duplicate statement windows
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            end_ln = node.end_lineno or node.lineno
            span = end_ln - node.lineno + 1
            if span > 60:
                findings.append(CodeReductionFinding(
                    kind="long_function",
                    severity="suggestion",
                    file=rel,
                    lines=[node.lineno, end_ln],
                    symbol=node.name,
                    message=f"Function {node.name!r} is {span} lines long.",
                    suggestion="Consider splitting cohesive sub-steps into focused helper functions.",
                ))
            nest = _max_nesting_depth(node)
            if nest >= 4:
                findings.append(CodeReductionFinding(
                    kind="deep_nesting",
                    severity="suggestion",
                    file=rel,
                    lines=[node.lineno, end_ln],
                    symbol=node.name,
                    message=f"Function {node.name!r} has nesting depth {nest}.",
                    suggestion="Use early returns (`if not ...: return`) or extract inner loops/branches into helpers.",
                ))

            # Window of 4 consecutive statements for duplicate detection
            body = [s for s in node.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str))]
            if len(body) >= 4:
                for i in range(len(body) - 3):
                    win = body[i : i + 4]
                    fp = _normalize_stmt_seq(win)
                    h = hashlib.sha1(fp.encode("utf-8")).hexdigest()[:12]
                    block_hashes.setdefault(h, []).append(
                        (rel, node.name, win[0].lineno, win[-1].end_lineno or win[-1].lineno)
                    )

        # 4. Repeated non-trivial string literals
        str_lines: dict[str, list[int]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) >= 12:
                # Skip docstrings/newlines
                if "\n" in node.value:
                    continue
                str_lines.setdefault(node.value, []).append(getattr(node, "lineno", 0))
        for val, lns in str_lines.items():
            if len(lns) >= 3:
                preview = val[:40] + ("..." if len(val) > 40 else "")
                findings.append(CodeReductionFinding(
                    kind="repeated_literal",
                    severity="info",
                    file=rel,
                    lines=sorted(set(lns)),
                    symbol=None,
                    message=f"String literal {preview!r} appears {len(lns)} times.",
                    suggestion="Hoist into a module-level constant to avoid drift.",
                ))

    # Emit duplicate logic findings
    for _, occs in block_hashes.items():
        # Deduplicate overlapping occurrences in the same function
        distinct_funcs = {(f, fn): (f, fn, s, e) for f, fn, s, e in occs}
        if len(distinct_funcs) >= 2:
            entries = list(distinct_funcs.values())
            first = entries[0]
            others = ", ".join(f"{f}:{fn} (L{s}-{e})" for f, fn, s, e in entries[1:4])
            findings.append(CodeReductionFinding(
                kind="duplicate_logic",
                severity="suggestion",
                file=first[0],
                lines=[first[2], first[3]],
                symbol=first[1],
                message=f"4-statement block in {first[1]} (L{first[2]}-{first[3]}) matches structure in: {others}.",
                suggestion="Extract the shared sequence into a reusable helper function.",
            ))

    summary: dict[str, int] = {}
    for f in findings:
        summary[f.kind] = summary.get(f.kind, 0) + 1

    rel_target = str(resolved.relative_to(project_root)).replace("\\", "/") if resolved != project_root else "."
    return CodeReductionReport(
        target=rel_target,
        files_scanned=len(py_files),
        total_findings=len(findings),
        findings=findings,
        summary_by_kind=summary,
    )
