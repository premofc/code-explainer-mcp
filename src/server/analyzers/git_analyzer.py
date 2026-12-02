"""Read-only git history & caller blast-radius analyzer."""

from __future__ import annotations

from pathlib import Path
import subprocess

from ..analyzer import _find_callers, _load_python_ast, _resolve_target_function
from ..models import AnalyzerError, GitCommitEntry, GitHistoryResult


def explain_git_history(
    file_path: str,
    *,
    function_name: str | None = None,
    class_name: str | None = None,
    limit: int = 5,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> GitHistoryResult | AnalyzerError:
    """Return recent git commits for a file/function plus its caller blast radius."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, _, tree = loaded

    rel = str(resolved.relative_to(project_root)).replace("\\", "/")
    cap = max(1, min(limit, 20))

    line_range: tuple[int, int] | None = None
    callers = []
    if function_name:
        hit = _resolve_target_function(tree, file_path, function_name, class_name)
        if isinstance(hit, AnalyzerError):
            return hit
        line_range = (hit.node.lineno, hit.node.end_lineno or hit.node.lineno)
        callers = _find_callers(function_name, hit.class_name, project_root, resolved, scope_dir=scope_dir)

    cmd = ["git", "log", f"-n{cap}", "--pretty=format:%h|%an|%ad|%s", "--date=short"]
    if line_range:
        cmd.extend(["-L", f"{line_range[0]},{line_range[1]}:{rel}"])
    else:
        cmd.extend(["--", rel])

    commits: list[GitCommitEntry] = []
    note = f"Showing up to {cap} recent commit(s) for {rel}."
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(project_root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            # Fallback to file-level log if -L fails on untracked/new file
            note = proc.stderr.strip() or "No git history found (file may be untracked or repo has no commits)."
        else:
            for line in proc.stdout.splitlines():
                if "|" not in line:
                    continue
                parts = line.split("|", 3)
                if len(parts) == 4:
                    commits.append(GitCommitEntry(
                        commit=parts[0].strip(),
                        author=parts[1].strip(),
                        date=parts[2].strip(),
                        message=parts[3].strip(),
                    ))
    except (OSError, subprocess.TimeoutExpired) as exc:
        note = f"Could not run git log: {exc}"

    return GitHistoryResult(
        file=rel,
        function_name=function_name,
        commits=commits,
        callers_blast_radius=callers,
        note=note,
    )
