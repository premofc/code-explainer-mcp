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
ALLOWED_ROOTS_ENV_VAR = "CODEANALYSER_ALLOWED_ROOTS"


class PathError(Exception):
    """Raised when a requested path is outside the project root or invalid."""


def _parse_allowed_roots(base_root: Path) -> list[Path]:
    """Return *base_root* plus any valid directories from ``CODEANALYSER_ALLOWED_ROOTS``."""
    roots: list[Path] = [base_root]
    raw = os.environ.get(ALLOWED_ROOTS_ENV_VAR, "").strip()
    if not raw:
        return roots

    sep = ";" if os.name == "nt" else ":"
    for chunk in raw.split(sep):
        for part in chunk.split(","):
            part = part.strip()
            if not part:
                continue
            cand = Path(part).expanduser().resolve()
            if cand.is_dir() and cand not in roots:
                roots.append(cand)
    return roots


def get_allowed_roots() -> list[Path]:
    """Return all configured allowed root directories (primary root first)."""
    return _parse_allowed_roots(get_project_root())


def get_project_root(override: str | None = None) -> Path:
    """Return the configured project root as an absolute, resolved path."""
    env_root = os.environ.get(ROOT_ENV_VAR)
    if env_root:
        base_root = Path(env_root).expanduser().resolve()
        if not base_root.is_dir():
            raise PathError(f"{ROOT_ENV_VAR}={env_root!r} is not an existing directory")
    else:
        base_root = Path.cwd().resolve()

    if not override:
        return base_root

    cand = Path(override).expanduser().resolve()
    if not cand.is_dir():
        raise PathError(f"project_root {override!r} is not an existing directory")

    allowed = _parse_allowed_roots(base_root)
    if any(cand.is_relative_to(r) for r in allowed):
        return cand

    raise PathError(
        f"project_root {override!r} is outside allowed roots: "
        + ", ".join(str(r) for r in allowed)
    )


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
