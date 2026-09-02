"""Path sandboxing for the analyzer.

Every tool that takes a file path must resolve it against a project root and
refuse to read anything outside that root. This prevents an MCP client from
pointing the analyzer at files it should not see (e.g. ``../../etc/passwd``
or absolute paths elsewhere on disk).
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT_ENV_VAR = "CODEANALYSER_ROOT"


class PathError(Exception):
    """Raised when a requested path is outside the project root or invalid."""


def get_project_root() -> Path:
    """Return the configured project root as an absolute, resolved path.

    Priority:
      1. ``CODEANALYSER_ROOT`` env var (if set and points to an existing dir).
      2. The current working directory.
    """
    env_root = os.environ.get(ROOT_ENV_VAR)
    if env_root:
        root = Path(env_root).expanduser().resolve()
        if not root.is_dir():
            raise PathError(f"{ROOT_ENV_VAR}={env_root!r} is not an existing directory")
        return root
    return Path.cwd().resolve()


def resolve_within_root(file_path: str, root: Path) -> Path:
    """Resolve ``file_path`` against ``root`` and verify it stays inside.

    Accepts both relative paths (joined to root) and absolute paths (used
    as-is, but must still be under root). Raises :class:`PathError` if the
    resolved path escapes the root.
    """
    if not file_path or not file_path.strip():
        raise PathError("file_path is empty")

    candidate = Path(file_path).expanduser()
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = (root / candidate).resolve()

    try:
        resolved.relative_to(root)
    except ValueError:
        raise PathError(
            f"Path {file_path!r} resolves to {resolved}, which is outside the "
            f"project root {root}"
        ) from None

    return resolved
