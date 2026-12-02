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
ALLOW_DYNAMIC_ROOT_ENV_VAR = "CODEANALYSER_ALLOW_DYNAMIC_ROOT"

_ACTIVE_ROOT: Path | None = None


class PathError(Exception):
    """Raised when a requested path is outside the project root or invalid."""


def is_dynamic_root_allowed() -> bool:
    """Return True unless dynamic root switching is explicitly disabled."""
    val = os.environ.get(ALLOW_DYNAMIC_ROOT_ENV_VAR, "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def set_active_root(path: str) -> tuple[Path, Path]:
    """Switch the active project root dynamically and return (previous_root, new_root)."""
    global _ACTIVE_ROOT
    if not is_dynamic_root_allowed():
        raise PathError(
            f"Dynamic root switching is disabled ({ALLOW_DYNAMIC_ROOT_ENV_VAR}=0)"
        )
    if not path or not path.strip():
        raise PathError("project_root path is empty")
    cand = Path(path).expanduser().resolve()
    if not cand.is_dir():
        raise PathError(f"Directory does not exist: {path!r}")
    prev = get_project_root()
    _ACTIVE_ROOT = cand
    return prev, cand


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
    if _ACTIVE_ROOT is not None and _ACTIVE_ROOT.is_dir():
        base_root = _ACTIVE_ROOT
    else:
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

    if is_dynamic_root_allowed():
        return cand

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
