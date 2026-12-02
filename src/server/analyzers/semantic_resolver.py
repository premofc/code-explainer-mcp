"""Semantic type & definition resolution using Jedi."""

from __future__ import annotations

from pathlib import Path

import jedi

from ..analyzer import _load_python_ast
from ..models import AnalyzerError, SemanticDefinition, SemanticResolution


def resolve_symbol_semantically(
    file_path: str,
    line: int,
    column: int | None = None,
    *,
    symbol_name: str | None = None,
    root: Path | None = None,
    project_root_override: str | None = None,
) -> SemanticResolution | AnalyzerError:
    """Resolve exact types and go-to-definition at *(line, column)* using Jedi."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, source, _ = loaded

    lines = source.splitlines()
    if line < 1 or line > len(lines):
        return AnalyzerError(
            error="line_out_of_range",
            message=f"Line {line} is out of range (file has {len(lines)} lines).",
        )

    line_text = lines[line - 1]
    col = column
    if col is None:
        if symbol_name and symbol_name in line_text:
            col = line_text.index(symbol_name) + len(symbol_name) // 2
        else:
            stripped = line_text.lstrip()
            col = len(line_text) - len(stripped)
    col = max(0, min(col, len(line_text)))

    rel = str(resolved.relative_to(project_root)).replace("\\", "/")
    proj = jedi.Project(path=str(project_root))
    script = jedi.Script(code=source, path=str(resolved), project=proj)

    inferred = [n.full_name or n.name for n in script.infer(line=line, column=col)]
    defs_raw = script.goto(line=line, column=col, follow_imports=True)
    refs_raw = script.get_references(line=line, column=col)

    definitions: list[SemanticDefinition] = []
    for d in defs_raw:
        d_file: str | None = None
        if d.module_path:
            try:
                d_file = str(Path(d.module_path).resolve().relative_to(project_root)).replace("\\", "/")
            except ValueError:
                d_file = str(d.module_path)
        doc = d.docstring(raw=True) or None
        if doc and len(doc) > 200:
            doc = doc[:197] + "..."
        definitions.append(SemanticDefinition(
            name=d.name,
            full_name=d.full_name,
            type=d.type,
            module_name=d.module_name,
            file=d_file,
            line=d.line,
            docstring=doc,
        ))

    sym_txt = symbol_name or (defs_raw[0].name if defs_raw else line_text.strip()[:40])
    return SemanticResolution(
        file=rel,
        line=line,
        column=col,
        symbol_text=sym_txt,
        inferred_types=inferred,
        definitions=definitions,
        references_count=len(refs_raw),
    )
