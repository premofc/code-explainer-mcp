"""Token-budgeted PageRank repository map backed by the SQLite index."""

from __future__ import annotations

from pathlib import Path

from ..common.security import PathError, get_project_root
from ..models import AnalyzerError, CompactRepoMap, RankedFileEntry
from .sqlite_index import sync_index


def _pagerank(nodes: list[str], edges: list[tuple[str, str]], damping: float = 0.85, iters: int = 20) -> dict[str, float]:
    """Compute simple PageRank scores over *nodes* and directed *edges*."""
    n = len(nodes)
    if n == 0:
        return {}
    ranks = {u: 1.0 / n for u in nodes}
    outgoing: dict[str, list[str]] = {u: [] for u in nodes}
    for src, dst in edges:
        if src in outgoing and dst in outgoing and src != dst:
            outgoing[src].append(dst)

    for _ in range(iters):
        new_ranks = {u: (1.0 - damping) / n for u in nodes}
        for u in nodes:
            outs = outgoing[u]
            if not outs:
                share = damping * ranks[u] / n
                for v in nodes:
                    new_ranks[v] += share
            else:
                share = damping * ranks[u] / len(outs)
                for v in outs:
                    new_ranks[v] += share
        ranks = new_ranks
    return ranks


def get_repo_map_compact(
    *,
    max_tokens: int = 1500,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> CompactRepoMap | AnalyzerError:
    """Return a token-budgeted skeleton of the most-referenced files and symbols."""
    try:
        project_root = root or get_project_root(override=project_root_override)
    except PathError as exc:
        return AnalyzerError(error="read_error", message=str(exc))

    conn = sync_index(project_root, scope_dir=scope_dir)
    try:
        file_rows = conn.execute("SELECT path FROM files ORDER BY path").fetchall()
        all_files = [r[0] for r in file_rows]
        if scope_dir:
            prefix = scope_dir.rstrip("/") + "/"
            all_files = [f for f in all_files if f.startswith(prefix)]

        # Map symbol name -> defining file(s)
        sym_to_files: dict[str, list[str]] = {}
        file_syms: dict[str, list[str]] = {f: [] for f in all_files}
        for f_path, name, kind, _, cls_name, sig in conn.execute(
            "SELECT file, name, kind, line, class_name, signature FROM symbols ORDER BY line"
        ):
            if f_path not in file_syms:
                continue
            sym_to_files.setdefault(name, []).append(f_path)
            label = f"{cls_name}.{sig}" if cls_name else sig
            file_syms[f_path].append(label)

        edges: list[tuple[str, str]] = []
        for caller_file, target_name in conn.execute("SELECT caller_file, target_name FROM calls"):
            if caller_file not in file_syms:
                continue
            for target_file in sym_to_files.get(target_name, ()):
                if target_file != caller_file:
                    edges.append((caller_file, target_file))

        scores = _pagerank(all_files, edges)
        sorted_files = sorted(all_files, key=lambda f: (-scores.get(f, 0.0), f))

        char_budget = max(200, max_tokens * 4)
        used_chars = 0
        ranked_entries: list[RankedFileEntry] = []
        text_lines: list[str] = []

        for f_path in sorted_files:
            sigs = file_syms.get(f_path, [])[:8]
            block = f"{f_path}:\n" + "\n".join(f"  {s}" for s in sigs) if sigs else f"{f_path} (no top-level symbols)"
            if used_chars + len(block) + 1 > char_budget and ranked_entries:
                break
            used_chars += len(block) + 1
            text_lines.append(block)
            ranked_entries.append(RankedFileEntry(
                file=f_path,
                rank_score=round(scores.get(f_path, 0.0), 4),
                top_symbols=sigs,
            ))

        compact_text = "\n".join(text_lines)
        return CompactRepoMap(
            root=str(project_root),
            total_files_indexed=len(all_files),
            estimated_tokens=max(1, len(compact_text) // 4),
            ranked_files=ranked_entries,
            compact_text=compact_text,
        )
    finally:
        conn.close()
