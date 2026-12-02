"""Persistent, incremental SQLite symbol & call-graph index.

Stored in the system temp directory (keyed by a hash of the project root)
so it never pollutes the analyzed repository with untracked files.
"""

from __future__ import annotations

import ast
import hashlib
import sqlite3
import tempfile
from pathlib import Path

from ..analyzer import _iter_python_files, _parse_file_cached, _unparse


def _db_path_for_root(project_root: Path) -> Path:
    digest = hashlib.sha1(str(project_root.resolve()).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"codeanalyser_idx_{digest}.db"


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            line_count INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS symbols (
            file TEXT NOT NULL,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            line INTEGER NOT NULL,
            class_name TEXT,
            signature TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS calls (
            caller_file TEXT NOT NULL,
            caller_enclosing TEXT,
            target_name TEXT NOT NULL,
            call_kind TEXT NOT NULL,
            line INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
        CREATE INDEX IF NOT EXISTS idx_calls_target ON calls(target_name);
        """
    )


def sync_index(project_root: Path, scope_dir: str | None = None) -> sqlite3.Connection:
    """Incrementally sync the SQLite index for *project_root* and return an open connection."""
    db_path = _db_path_for_root(project_root)
    conn = sqlite3.connect(str(db_path))
    _init_schema(conn)

    search_root = (project_root / scope_dir).resolve() if scope_dir else project_root
    if not search_root.is_dir():
        search_root = project_root

    existing: dict[str, tuple[int, int]] = {
        row[0]: (row[1], row[2])
        for row in conn.execute("SELECT path, mtime_ns, size FROM files")
    }
    seen_paths: set[str] = set()

    for py_file in _iter_python_files(search_root):
        try:
            rel = str(py_file.relative_to(project_root)).replace("\\", "/")
            st = py_file.stat()
        except (OSError, ValueError):
            continue
        seen_paths.add(rel)

        prev = existing.get(rel)
        if prev is not None and prev == (st.st_mtime_ns, st.st_size):
            continue

        try:
            source, tree = _parse_file_cached(py_file)
        except (OSError, SyntaxError):
            continue

        line_count = source.count("\n") + 1
        conn.execute("DELETE FROM symbols WHERE file = ?", (rel,))
        conn.execute("DELETE FROM calls WHERE caller_file = ?", (rel,))
        conn.execute(
            "INSERT OR REPLACE INTO files(path, mtime_ns, size, line_count) VALUES (?, ?, ?, ?)",
            (rel, st.st_mtime_ns, st.st_size, line_count),
        )

        sym_rows: list[tuple[str, str, str, int, str | None, str]] = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                bases = f"({', '.join(_unparse(b) for b in node.bases)})" if node.bases else ""
                sym_rows.append((rel, node.name, "class", node.lineno, None, f"class {node.name}{bases}"))
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        args = ", ".join(a.arg for a in child.args.args)
                        sym_rows.append((rel, child.name, "method", child.lineno, node.name, f"def {child.name}({args})"))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = ", ".join(a.arg for a in node.args.args)
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                sym_rows.append((rel, node.name, "function", node.lineno, None, f"{prefix} {node.name}({args})"))

        if sym_rows:
            conn.executemany(
                "INSERT INTO symbols(file, name, kind, line, class_name, signature) VALUES (?, ?, ?, ?, ?, ?)",
                sym_rows,
            )

        call_rows: list[tuple[str, str | None, str, str, int]] = []

        def _walk_calls(n: ast.AST, enclosing: str | None) -> None:
            for ch in ast.iter_child_nodes(n):
                if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    _walk_calls(ch, ch.name)
                    continue
                if isinstance(ch, ast.Call):
                    if isinstance(ch.func, ast.Name):
                        call_rows.append((rel, enclosing, ch.func.id, "direct", ch.lineno))
                    elif isinstance(ch.func, ast.Attribute):
                        call_rows.append((rel, enclosing, ch.func.attr, "attribute", ch.lineno))
                _walk_calls(ch, enclosing)

        _walk_calls(tree, None)
        if call_rows:
            conn.executemany(
                "INSERT INTO calls(caller_file, caller_enclosing, target_name, call_kind, line) VALUES (?, ?, ?, ?, ?)",
                call_rows,
            )

    # Prune deleted files only when scanning full project_root
    if scope_dir is None:
        stale = [p for p in existing if p not in seen_paths]
        for p in stale:
            conn.execute("DELETE FROM files WHERE path = ?", (p,))
            conn.execute("DELETE FROM symbols WHERE file = ?", (p,))
            conn.execute("DELETE FROM calls WHERE caller_file = ?", (p,))

    conn.commit()
    return conn
