"""Syntax-error-tolerant Python parsing via tree-sitter-python."""

from __future__ import annotations

from pathlib import Path

import tree_sitter_python as tspython
from tree_sitter import Language, Parser

from ..common.security import PathError, get_project_root, resolve_within_root
from ..models import AnalyzerError, BrokenFileAnalysis, BrokenFileSymbol, SyntaxIssue

_PY_LANGUAGE = Language(tspython.language())


def analyze_broken_file(
    file_path: str,
    *,
    root: Path | None = None,
    project_root_override: str | None = None,
) -> BrokenFileAnalysis | AnalyzerError:
    """Parse a Python file with tree-sitter even if it contains syntax errors."""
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
        source_bytes = resolved.read_bytes()
    except OSError as exc:
        return AnalyzerError(error="read_error", message=str(exc))

    parser = Parser(_PY_LANGUAGE)
    tree = parser.parse(source_bytes)
    lines = source_bytes.decode("utf-8", errors="replace").splitlines()

    issues: list[SyntaxIssue] = []
    symbols: list[BrokenFileSymbol] = []

    def _walk(node) -> None:
        if node.type == "ERROR" or node.is_missing:
            ln = node.start_point[0] + 1
            col = node.start_point[1]
            snippet = lines[ln - 1].strip()[:80] if 1 <= ln <= len(lines) else ""
            issues.append(SyntaxIssue(
                line=ln,
                column=col,
                kind="missing_token" if node.is_missing else "syntax_error",
                snippet=snippet,
            ))
        elif node.type == "class_definition":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                symbols.append(BrokenFileSymbol(
                    kind="class",
                    name=name_node.text.decode("utf-8", errors="replace"),
                    line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                ))
        elif node.type == "function_definition":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                symbols.append(BrokenFileSymbol(
                    kind="function",
                    name=name_node.text.decode("utf-8", errors="replace"),
                    line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                ))
        elif node.type in ("import_statement", "import_from_statement"):
            symbols.append(BrokenFileSymbol(
                kind="import",
                name=node.text.decode("utf-8", errors="replace").strip()[:80],
                line=node.start_point[0] + 1,
                end_line=node.end_point[0] + 1,
            ))

        for child in node.children:
            _walk(child)

    _walk(tree.root_node)
    rel = str(resolved.relative_to(project_root)).replace("\\", "/")

    return BrokenFileAnalysis(
        file=rel,
        has_syntax_errors=bool(issues),
        syntax_issues=issues,
        symbols=symbols,
    )
