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


def get_allowed_roots() -> list[Path]:
    """Return all configured allowed root directories (primary root first)."""
    primary = get_project_root()
    roots: list[Path] = [primary]
    raw = os.environ.get(ALLOWED_ROOTS_ENV_VAR, "")
    if raw.strip():
        sep = ";" if os.name == "nt" else ":"
        # Also allow comma-separated paths
        parts = [p.strip() for chunk in raw.split(sep) for p in chunk.split(",") if p.strip()]
        for part in parts:
            cand = Path(part).expanduser().resolve()
            if cand.is_dir() and cand not in roots:
                roots.append(cand)
    return roots


def get_project_root(override: str | None = None) -> Path:
    """Return the configured project root as an absolute, resolved path.

    Priority:
      1. ``override`` (if provided, must be inside ``CODEANALYSER_ROOT`` or
         ``CODEANALYSER_ALLOWED_ROOTS``).
      2. ``CODEANALYSER_ROOT`` env var (if set and points to an existing dir).
      3. The current working directory.
    """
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

    # Verify override is within base_root or one of CODEANALYSER_ALLOWED_ROOTS
    allowed = [base_root]
    raw = os.environ.get(ALLOWED_ROOTS_ENV_VAR, "")
    if raw.strip():
        sep = ";" if os.name == "nt" else ":"
        for chunk in raw.split(sep):
            for p in chunk.split(","):
                p = p.strip()
                if p:
                    r = Path(p).expanduser().resolve()
                    if r.is_dir() and r not in allowed:
                        allowed.append(r)

    for root in allowed:
        try:
            cand.relative_to(root)
            return cand
        except ValueError:
            continue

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
