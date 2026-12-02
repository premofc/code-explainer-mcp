"""Cross-file deterministic symbol, route, decorator, and pattern search."""

from __future__ import annotations

import ast
from pathlib import Path

from ..analyzer import _iter_python_files, _parse_file_cached, _unparse
from ..common.security import PathError, get_project_root, resolve_within_root
from ..models import AnalyzerError, CodebaseSearchResult, SearchMatch


def search_codebase_concept(
    query: str,
    *,
    directory: str = ".",
    max_results: int = 30,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> CodebaseSearchResult | AnalyzerError:
    """Search Python files across the project for symbols, routes, decorators, or text patterns."""
    if not query or not query.strip():
        return AnalyzerError(error="symbol_not_found", message="Search query must not be empty.")

    try:
        project_root = root or get_project_root(override=project_root_override)
    except PathError as exc:
        return AnalyzerError(error="read_error", message=str(exc))

    target_dir = scope_dir if (directory == "." and scope_dir) else directory
    try:
        resolved_dir = resolve_within_root(target_dir, project_root)
    except PathError as exc:
        return AnalyzerError(error="outside_project_root", message=str(exc))

    if not resolved_dir.is_dir():
        return AnalyzerError(error="file_not_found", message=f"Directory not found: {directory}")

    q_low = query.strip().lower()
    matches: list[SearchMatch] = []
    files_scanned = 0
    cap = max(1, min(max_results, 100))

    for py_file in _iter_python_files(resolved_dir):
        files_scanned += 1
        try:
            source, tree = _parse_file_cached(py_file)
        except (OSError, SyntaxError):
            continue

        rel = str(py_file.relative_to(project_root)).replace("\\", "/")

        for node in ast.walk(tree):
            if len(matches) >= cap:
                break
            if isinstance(node, ast.ClassDef):
                if q_low in node.name.lower():
                    doc = ast.get_docstring(node)
                    matches.append(SearchMatch(
                        file=rel,
                        line=node.lineno,
                        kind="class",
                        name=node.name,
                        summary=doc.splitlines()[0] if doc else f"Class {node.name}",
                    ))
                for b in node.bases:
                    b_txt = _unparse(b)
                    if q_low in b_txt.lower():
                        matches.append(SearchMatch(
                            file=rel,
                            line=node.lineno,
                            kind="base_class",
                            name=node.name,
                            summary=f"Class {node.name} inherits from {b_txt}",
                        ))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if q_low in node.name.lower():
                    doc = ast.get_docstring(node)
                    matches.append(SearchMatch(
                        file=rel,
                        line=node.lineno,
                        kind="function",
                        name=node.name,
                        summary=doc.splitlines()[0] if doc else f"Function {node.name}()",
                    ))
                for dec in node.decorator_list:
                    dec_txt = _unparse(dec)
                    if q_low in dec_txt.lower():
                        kind = "route" if any(m in dec_txt.lower() for m in (".get(", ".post(", ".put(", ".delete(", ".patch(")) else "decorator"
                        matches.append(SearchMatch(
                            file=rel,
                            line=node.lineno,
                            kind=kind,  # type: ignore[arg-type]
                            name=node.name,
                            summary=f"@{dec_txt} on {node.name}()",
                        ))

        if len(matches) < cap:
            for idx, line_txt in enumerate(source.splitlines(), start=1):
                if q_low in line_txt.lower():
                    # Avoid duplicating lines already matched as AST symbols
                    if not any(m.file == rel and m.line == idx for m in matches):
                        matches.append(SearchMatch(
                            file=rel,
                            line=idx,
                            kind="pattern",
                            name=query.strip(),
                            summary=line_txt.strip()[:100],
                        ))
                        if len(matches) >= cap:
                            break

    return CodebaseSearchResult(
        query=query,
        files_scanned=files_scanned,
        total_matches=len(matches),
        matches=matches,
    )
