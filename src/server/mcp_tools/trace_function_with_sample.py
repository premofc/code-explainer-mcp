"""trace_function_with_sample tool — sandboxed dry-run with mocked deps & line-by-line data state."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ..analyzer import _find_functions, _load_python_ast
from ..common.logger import get_logger
from ..models import (
    AnalyzerError,
    FunctionTraceResult,
    TraceLineEvent,
    VariableSnapshot,
)

logger = get_logger(__name__)

_RUNNER_SCRIPT = r'''
import builtins
import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

payload = json.loads(sys.stdin.read())
file_path = Path(payload["file_path"])
func_name = payload["function_name"]
class_name = payload.get("class_name")
sample_args = payload.get("sample_args") or []
sample_kwargs = payload.get("sample_kwargs") or {}
mock_modules = payload.get("mock_modules") or []
max_steps = int(payload.get("max_steps", 100))
sys_paths = payload.get("sys_paths") or []

for p in reversed(sys_paths):
    if p not in sys.path:
        sys.path.insert(0, p)

mocked_used = []

# Pre-mock requested modules
for mod_name in mock_modules:
    if mod_name not in sys.modules:
        sys.modules[mod_name] = MagicMock()
        mocked_used.append(mod_name)

# Auto-stub missing imports on ImportError
_orig_import = builtins.__import__
def _mocking_import(name, globals=None, locals=None, fromlist=(), level=0):
    try:
        return _orig_import(name, globals, locals, fromlist, level)
    except Exception:
        top = name.split(".")[0]
        if top not in sys.modules:
            sys.modules[top] = MagicMock()
            if top not in mocked_used:
                mocked_used.append(top)
        return sys.modules[top]

builtins.__import__ = _mocking_import

spec = importlib.util.spec_from_file_location("_trace_target_mod", str(file_path))
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
try:
    spec.loader.exec_module(mod)
finally:
    builtins.__import__ = _orig_import

if class_name:
    cls = getattr(mod, class_name)
    try:
        instance = cls()
    except Exception:
        instance = cls.__new__(cls)
    target_fn = getattr(instance, func_name)
else:
    target_fn = getattr(mod, func_name)

raw_fn = getattr(target_fn, "__func__", target_fn)
target_code = raw_fn.__code__
source_lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()

def _preview(val):
    try:
        r = repr(val)
    except Exception:
        r = f"<{type(val).__name__}>"
    if len(r) > 120:
        r = r[:117] + "..."
    return r

def _length(val):
    if isinstance(val, (list, dict, set, tuple, str, bytes)):
        return len(val)
    return None

steps = []
prev_locals = {}
total_steps = 0
truncated = False
ret_val = None
ret_type = None
exc_text = None

def _record_step(frame, event_name, arg=None):
    global total_steps, truncated, prev_locals
    total_steps += 1
    if len(steps) >= max_steps:
        truncated = True
        return
    ln = frame.f_lineno
    src = source_lines[ln - 1].rstrip() if 1 <= ln <= len(source_lines) else ""
    cur_locals = {}
    snaps = []
    changed = []
    for k, v in frame.f_locals.items():
        if k == "self" or k.startswith("__"):
            continue
        p = _preview(v)
        t = type(v).__name__
        ln_val = _length(v)
        is_changed = (k not in prev_locals) or (prev_locals[k] != (t, p))
        if is_changed:
            changed.append(k)
        cur_locals[k] = (t, p)
        snaps.append({
            "name": k,
            "type_name": t,
            "value_preview": p,
            "length": ln_val,
            "changed": is_changed,
        })
    prev_locals = cur_locals
    note = None
    if event_name == "return":
        note = f"returns {_preview(arg)} ({type(arg).__name__})"
    elif event_name == "exception" and arg is not None:
        note = f"raises {arg[0].__name__}: {arg[1]}"
    steps.append({
        "step_index": len(steps) + 1,
        "line": ln,
        "source": src,
        "event": event_name,
        "variables": snaps,
        "changed_vars": changed,
        "note": note,
    })

def _tracer(frame, event, arg):
    if frame.f_code is target_code:
        if event in ("line", "return", "exception"):
            _record_step(frame, event, arg)
        return _tracer
    return None

import asyncio
import inspect

sys.settrace(_tracer)
try:
    res = target_fn(*sample_args, **sample_kwargs)
    if inspect.isawaitable(res):
        res = asyncio.run(res)
    ret_val = _preview(res)
    ret_type = type(res).__name__
except Exception as exc:
    exc_text = f"{type(exc).__name__}: {exc}"
finally:
    sys.settrace(None)

print(json.dumps({
    "mocked_modules": mocked_used,
    "steps": steps,
    "return_type": ret_type,
    "return_value_preview": ret_val,
    "exception": exc_text,
    "truncated": truncated,
    "total_steps_executed": total_steps,
}))
'''


def _synthesize_sample_value(annotation: str | None, default: str | None) -> Any:
    """Synthesize a safe sample Python value from a parameter's annotation/default."""
    if default is not None:
        try:
            return ast.literal_eval(default)
        except Exception:
            pass
    if not annotation:
        return "sample"
    ann = annotation.lower()
    if "int" in ann:
        return 1
    if "float" in ann:
        return 1.0
    if "bool" in ann:
        return True
    if "str" in ann:
        return "sample"
    if "list" in ann:
        return []
    if "dict" in ann:
        return {}
    if "set" in ann:
        return set()
    return None


def trace_function_with_sample(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    sample_args: list[Any] | None = None,
    sample_kwargs: dict[str, Any] | None = None,
    mock_modules: list[str] | None = None,
    max_steps: int = 100,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> FunctionTraceResult | AnalyzerError:
    """Execute a function in a sandboxed subprocess with sample/mocked inputs and trace line-by-line state."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, _, tree = loaded

    hits = _find_functions(tree, function_name)
    if not hits:
        return AnalyzerError(error="function_not_found", message=f"No function named {function_name!r} in {file_path}")
    if class_name:
        filtered = [h for h in hits if h.class_name == class_name]
        if not filtered:
            return AnalyzerError(
                error="function_not_found",
                message=f"No method named {function_name!r} in class {class_name!r} in {file_path}",
            )
        hits = filtered
    else:
        top = [h for h in hits if h.class_name is None]
        if len(top) == 1:
            hits = top

    hit = hits[0]
    rel = str(resolved.relative_to(project_root)).replace("\\", "/")

    # Synthesize sample_args / sample_kwargs if caller didn't provide them
    args_to_use = list(sample_args) if sample_args is not None else []
    kwargs_to_use = dict(sample_kwargs) if sample_kwargs is not None else {}
    if sample_args is None and sample_kwargs is None:
        from ..analyzer import _extract_parameters
        params = [p for p in _extract_parameters(hit.node) if p.name not in ("self", "cls") and p.kind == "positional"]
        for p in params:
            if p.default is None:
                args_to_use.append(_synthesize_sample_value(p.annotation, p.default))

    sys_paths = [str(project_root), str(resolved.parent)]
    if scope_dir:
        sc = (project_root / scope_dir).resolve()
        if sc.is_dir():
            sys_paths.insert(0, str(sc))
    if (project_root / "src").is_dir():
        sys_paths.insert(0, str(project_root / "src"))

    clamped_steps = max(1, min(max_steps, 300))
    payload = {
        "file_path": str(resolved),
        "function_name": function_name,
        "class_name": hit.class_name,
        "sample_args": args_to_use,
        "sample_kwargs": kwargs_to_use,
        "mock_modules": mock_modules or [],
        "max_steps": clamped_steps,
        "sys_paths": sys_paths,
    }

    try:
        proc = subprocess.run(
            [sys.executable, "-c", _RUNNER_SCRIPT],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=5,
            cwd=str(project_root),
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except subprocess.TimeoutExpired:
        return AnalyzerError(
            error="execution_error",
            message=f"Tracing {function_name!r} timed out after 5 seconds.",
        )
    except OSError as exc:
        return AnalyzerError(error="execution_error", message=f"Failed to launch sandbox: {exc}")

    if proc.returncode != 0:
        return AnalyzerError(
            error="execution_error",
            message=f"Sandbox execution failed (exit {proc.returncode})",
            detail=proc.stderr.strip()[:500] or proc.stdout.strip()[:500],
        )

    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return AnalyzerError(
            error="execution_error",
            message=f"Invalid tracer output: {exc}",
            detail=proc.stdout[:500],
        )

    steps = [
        TraceLineEvent(
            step_index=s["step_index"],
            line=s["line"],
            source=s["source"],
            event=s["event"],
            variables=[VariableSnapshot(**v) for v in s["variables"]],
            changed_vars=s["changed_vars"],
            note=s["note"],
        )
        for s in out.get("steps", [])
    ]

    return FunctionTraceResult(
        file=rel,
        function_name=function_name,
        class_name=hit.class_name,
        sample_args_used=[repr(a) for a in args_to_use],
        sample_kwargs_used={k: repr(v) for k, v in kwargs_to_use.items()},
        mocked_modules=out.get("mocked_modules", []),
        steps=steps,
        return_type=out.get("return_type"),
        return_value_preview=out.get("return_value_preview"),
        exception=out.get("exception"),
        truncated=out.get("truncated", False),
        total_steps_executed=out.get("total_steps_executed", len(steps)),
    )


def register(server: MCPServer) -> None:
    """Register the trace_function_with_sample tool on the given server."""

    @server.tool(
        name="trace_function_with_sample",
        title="Dry-run a function with sample/mocked data and trace every line",
        description=(
            "Run a Python function in a sandboxed subprocess with sample inputs "
            "(auto-synthesized or caller-provided) and automatic unittest.mock "
            "stubbing for missing/external dependencies. Uses sys.settrace to "
            "capture every executed line along with the exact runtime type, "
            "length, and value preview of every local variable before/after each line.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  function_name: Function or method name to trace.\n"
            "  class_name: Optional class name if tracing a method.\n"
            "  sample_args: Optional JSON list of positional arguments.\n"
            "  sample_kwargs: Optional JSON dict of keyword arguments.\n"
            "  mock_modules: Optional list of module names to stub with MagicMock.\n"
            "  max_steps: Max traced line events to return (default 100, max 300).\n"
            "  scope_dir: Optional subproject directory.\n"
            "  project_root: Optional root override (must be in allowed roots)."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def trace_function_with_sample_tool(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        sample_args: list[Any] | None = None,
        sample_kwargs: dict[str, Any] | None = None,
        mock_modules: list[str] | None = None,
        max_steps: int = 100,
        scope_dir: str | None = None,
        project_root: str | None = None,
    ) -> FunctionTraceResult | AnalyzerError:
        """Trace a function line-by-line with sample/mocked data."""
        logger.info("trace_function_with_sample called: file=%s func=%s", file_path, function_name)
        try:
            return trace_function_with_sample(
                file_path,
                function_name,
                class_name=class_name,
                sample_args=sample_args,
                sample_kwargs=sample_kwargs,
                mock_modules=mock_modules,
                max_steps=max_steps,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("trace_function_with_sample unexpected error: %s", exc)
            return AnalyzerError(error="execution_error", message=f"Unexpected error: {exc}")
