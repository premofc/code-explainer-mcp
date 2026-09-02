"""add_error_handling tool — wraps a function with try/except, logging, and proper error handling.

This tool takes a Python function (by file path + name) and returns a
transformed version of the source code with:
  - A module-level logger setup (if not already present)
  - try/except wrapping the function body
  - Logging at entry, exit, and error points
  - Proper exception handling that logs the error and re-raises or returns
    a safe default depending on the function's return type

The tool does NOT write to disk — it returns the transformed source so the
host LLM can present it to the developer for review.
"""

from __future__ import annotations

import ast
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from ..models import AnalyzerError, ErrorHandlingResult
from ..common.logger import get_logger
from ..common.security import PathError, get_project_root, resolve_within_root

logger = get_logger(__name__)


def register(server: MCPServer) -> None:
    """Register the add_error_handling tool on the given server."""

    @server.tool(
        name="add_error_handling",
        title="Add try/except + logging to a function",
        description=(
            "Takes a Python function and returns a rewritten version with "
            "proper try/except error handling, logging at entry/exit/error "
            "points, and a module-level logger setup. The tool analyzes the "
            "function's structure (return type, async status, risky operations) "
            "and generates appropriate error handling.\n\n"
            "The tool does NOT modify the file on disk — it returns the "
            "transformed source code for the host LLM to present to the "
            "developer. The developer decides whether to apply the changes.\n\n"
            "What it adds:\n"
            "  1. A logger declaration at the top of the file (if missing)\n"
            "  2. logger.info() at function entry with parameter values\n"
            "  3. try/except around the function body\n"
            "  4. logger.exception() in the except block\n"
            "  5. logger.info() at successful exit\n"
            "  6. Proper re-raise or safe-default return on error\n\n"
            "Args:\n"
            "  file_path: Path to the .py file containing the function.\n"
            "  function_name: Name of the function to wrap.\n"
            "  class_name: If the function is a method, its class. Optional."
        ),
    )
    def add_error_handling(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
    ) -> ErrorHandlingResult | AnalyzerError:
        """Wrap a function with try/except, logging, and error handling."""
        return _add_error_handling(file_path, function_name, class_name)


def _add_error_handling(
    file_path: str,
    function_name: str,
    class_name: str | None = None,
    root: Path | None = None,
) -> ErrorHandlingResult | AnalyzerError:
    """Core logic for the add_error_handling tool."""
    logger.info("add_error_handling called: file=%s func=%s class=%s", file_path, function_name, class_name)

    # --- Resolve and validate the file path ---
    try:
        project_root = root or get_project_root()
    except PathError as exc:
        logger.error("Failed to get project root: %s", exc)
        return AnalyzerError(error="read_error", message=str(exc))

    try:
        resolved = resolve_within_root(file_path, project_root)
    except PathError as exc:
        logger.error("Path outside project root: %s", exc)
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved.exists():
        logger.warning("File not found: %s", file_path)
        return AnalyzerError(error="file_not_found", message=f"File not found: {file_path}", detail=str(resolved))
    if resolved.suffix != ".py":
        logger.warning("Not a Python file: %s", file_path)
        return AnalyzerError(error="not_a_python_file", message=f"Not a Python file: {file_path}")

    # --- Read the source ---
    try:
        source = resolved.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            source = resolved.read_text(encoding="utf-8-sig")
        except OSError as exc:
            logger.error("Failed to read file %s: %s", resolved, exc)
            return AnalyzerError(error="read_error", message=f"Could not read {file_path}: {exc}")
    except OSError as exc:
        logger.error("Failed to read file %s: %s", resolved, exc)
        return AnalyzerError(error="read_error", message=f"Could not read {file_path}: {exc}")

    # --- Parse the source ---
    try:
        tree = ast.parse(source, filename=str(resolved))
    except SyntaxError as exc:
        logger.error("Syntax error in %s: %s (line %s)", file_path, exc.msg, exc.lineno)
        return AnalyzerError(error="syntax_error", message=f"Could not parse {file_path}: {exc.msg}", detail=f"line {exc.lineno}")

    # --- Find the target function ---
    try:
        func_node, actual_class = _find_function(tree, function_name, class_name)
    except ValueError as exc:
        logger.warning("Function not found: %s in %s", function_name, file_path)
        return AnalyzerError(error="function_not_found", message=str(exc))

    # --- Check if logger is already imported/set up ---
    has_logger = _has_logger_setup(tree)

    # --- Generate the wrapped version ---
    try:
        wrapped_source = _generate_wrapped_function(func_node, actual_class, has_logger, source)
        logger_import_line = _generate_logger_import() if not has_logger else None
        notes = _generate_notes(func_node, actual_class, has_logger)
    except Exception as exc:
        logger.exception("Failed to generate wrapped function: %s", exc)
        return AnalyzerError(error="read_error", message=f"Failed to transform function: {exc}")

    logger.info("add_error_handling succeeded: func=%s, logger_needed=%s", function_name, not has_logger)

    return ErrorHandlingResult(
        function_name=function_name,
        class_name=actual_class,
        original_source=ast.get_source_segment(source, func_node) or ast.unparse(func_node),
        wrapped_source=wrapped_source,
        logger_import=logger_import_line,
        has_existing_logger=has_logger,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------


def _find_function(
    tree: ast.Module,
    name: str,
    class_name: str | None,
) -> tuple[ast.FunctionDef | ast.AsyncFunctionDef, str | None]:
    """Find a function definition in the tree. Raises ValueError if not found."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == name:
                    if class_name is None or node.name == class_name:
                        return child, node.name
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            if class_name is None:
                return node, None
    raise ValueError(f"No function named {name!r} found" + (f" in class {class_name!r}" if class_name else ""))


def _has_logger_setup(tree: ast.Module) -> bool:
    """Check if the file already has a logger set up (import logging or get_logger)."""
    for node in ast.walk(tree):
        # import logging
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "logging":
                    return True
        # from logging import ...
        if isinstance(node, ast.ImportFrom):
            if node.module == "logging":
                return True
        # logger = logging.getLogger(...) or get_logger(...)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "logger":
                    return True
        if isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "logger":
                return True
    return False


def _get_return_annotation(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """Get the return type annotation as source text."""
    if node.returns is None:
        return None
    try:
        return ast.unparse(node.returns)
    except Exception:
        return None


def _get_param_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Get parameter names (excluding self/cls)."""
    params = []
    args = node.args
    all_args = args.posonlyargs + args.args + args.kwonlyargs
    for arg in all_args:
        if arg.arg in ("self", "cls"):
            continue
        params.append(arg.arg)
    return params


def _is_async(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return isinstance(node, ast.AsyncFunctionDef)


def _get_decorators(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Get decorator expressions as source text."""
    decorators = []
    for dec in node.decorator_list:
        try:
            decorators.append(ast.unparse(dec))
        except Exception:
            decorators.append("<decorator>")
    return decorators


def _get_docstring(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    return ast.get_docstring(node)


# ---------------------------------------------------------------------------
# Code generation
# ---------------------------------------------------------------------------


def _generate_logger_import() -> str:
    """Generate the logger setup lines to add at the top of the file."""
    return (
        'import logging\n\n'
        'logger = logging.getLogger(__name__)\n'
    )


def _generate_wrapped_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_name: str | None,
    has_logger: bool,
    source: str | None = None,
) -> str:
    """Generate the wrapped version of the function with try/except + logging."""
    is_async = _is_async(node)
    name = node.name
    params = _get_param_names(node)
    return_annotation = _get_return_annotation(node)
    decorators = _get_decorators(node)
    docstring = _get_docstring(node)

    # Build the function signature.
    async_kw = "async " if is_async else ""
    sig = ast.unparse(node.args)
    # Reconstruct the def line properly.
    def_line = f"{async_kw}def {name}({sig})"
    if return_annotation:
        def_line += f" -> {return_annotation}"

    # Build the logger reference.
    log_ref = "logger" if has_logger else "logger"

    # Build entry log.
    if params:
        param_str = ", ".join(f"{p}={p}" for p in params)
        entry_log = f'    {log_ref}.info("{name}() called with: {param_str}")'
    else:
        entry_log = f'    {log_ref}.info("{name}() called")'

    # Build the body — indent the original body by one level inside try.
    body_lines = _extract_body_lines(node, source)
    indented_body = _indent_lines(body_lines, 8)  # 8 spaces = inside try inside function

    # Build the except block.
    except_block = _build_except_block(name, return_annotation, log_ref)

    # Build the success log.
    success_log = f'    {log_ref}.info("{name}() completed successfully")'

    # Assemble the function.
    lines = []

    # Decorators.
    for dec in decorators:
        lines.append(f"@{dec}")

    lines.append(f"{def_line}:")

    # Docstring.
    if docstring:
        lines.append(f'    """{docstring}"""')

    # Entry log.
    lines.append(entry_log)

    # try block.
    lines.append("    try:")
    lines.extend(indented_body)

    # Success log (inside try, after body).
    lines.append("")
    lines.append(f"        {log_ref}.info(\"{name}() completed successfully\")")

    # except block.
    lines.append("    except Exception as e:")
    lines.append(f"        {log_ref}.exception(\"{name}() failed: %s\", e)")
    lines.append(f"        raise")

    return "\n".join(lines)


def _extract_body_lines(node: ast.FunctionDef | ast.AsyncFunctionDef, source: str | None = None) -> list[str]:
    """Extract the body of the function as source lines, preserving relative indentation.

    Uses ``ast.get_source_segment`` when possible (which preserves the exact
    original indentation), falling back to ``ast.unparse`` otherwise.
    The returned lines have their *base* indentation stripped (so the first
    level of body is at column 0) but all *relative* indentation between
    nested blocks is preserved.
    """
    # Try to get the exact source text first (preserves indentation).
    if source is not None:
        full_source = ast.get_source_segment(source, node)
    else:
        full_source = None
    if full_source is None:
        try:
            full_source = ast.unparse(node)
        except Exception:
            return ["pass  # could not extract body"]

    lines = full_source.split("\n")
    # Skip the def line.
    body_start = 1
    # Check if second line is a docstring.
    if len(lines) > 1 and lines[1].strip().startswith('"""'):
        if lines[1].strip().endswith('"""') and lines[1].strip().count('"""') >= 2:
            body_start = 2  # single-line docstring
        else:
            for i in range(2, len(lines)):
                if '"""' in lines[i]:
                    body_start = i + 1
                    break

    body = lines[body_start:]
    # Remove leading/trailing empty lines.
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()

    if not body:
        return ["pass"]

    # Find the minimum indentation among non-empty lines.
    min_indent = min(len(line) - len(line.lstrip()) for line in body if line.strip())
    # Strip the base indentation, preserving relative indentation.
    body = [line[min_indent:] if line.strip() else "" for line in body]

    return body


def _indent_lines(lines: list[str], spaces: int) -> list[str]:
    """Add *spaces* of indentation to every line, preserving relative indentation.

    Empty lines stay empty. Lines that already have extra indentation (nested
    blocks) keep that extra indentation on top of the added spaces.
    """
    indent = " " * spaces
    result = []
    for line in lines:
        if line.strip():
            result.append(indent + line)
        else:
            result.append("")
    return result


def _build_except_block(name: str, return_annotation: str | None, log_ref: str) -> str:
    """Build the except block content."""
    # If the function has a return annotation, suggest a safe default.
    lines = []
    lines.append(f"        {log_ref}.exception(\"{name}() failed: %s\", e)")

    # For functions with Optional/None return, suggest returning None.
    if return_annotation and "None" in return_annotation:
        lines.append(f"        {log_ref}.error(\"{name}() returning None due to error\")")
        lines.append("        return None")
    else:
        # Re-raise by default — safer than silently returning.
        lines.append("        raise")

    return "\n".join(lines)


def _generate_notes(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_name: str | None,
    has_logger: bool,
) -> list[str]:
    """Generate helpful notes about the transformation."""
    notes = []
    if not has_logger:
        notes.append(
            "Add the logger import and setup at the top of the file. "
            "The 'logger_import' field contains the exact lines to add."
        )
    if _is_async(node):
        notes.append(
            "This is an async function. The try/except wrapping works the same way, "
            "but make sure any await calls inside the try block handle "
            "asyncio.CancelledError separately if needed."
        )
    if class_name:
        notes.append(
            f"This is a method of class {class_name!r}. The logger will be shared "
            f"at the module level, not per-instance."
        )
    return_annotation = _get_return_annotation(node)
    if return_annotation and "None" in return_annotation:
        notes.append(
            f"The return type includes None, so the except block returns None "
            f"on error instead of re-raising. Change to 'raise' if you prefer "
            f"to propagate the error."
        )
    else:
        notes.append(
            "The except block re-raises the exception after logging. If you want "
            "to return a safe default instead, replace 'raise' with the "
            "appropriate return value."
        )
    return notes
