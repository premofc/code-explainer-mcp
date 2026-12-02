"""trace_function_with_sample tool — subprocess trace with mocked deps and line-by-line data state."""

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

from ..analyzer import _load_python_ast, _resolve_target_function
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
from unittest.mock import AsyncMock, MagicMock

payload = json.loads(sys.stdin.read())
file_path = Path(payload["file_path"])
func_name = payload["function_name"]
class_name = payload.get("class_name")
sample_args = payload.get("sample_args") or []
sample_kwargs = payload.get("sample_kwargs") or {}
mock_modules = payload.get("mock_modules") or []
mock_behaviors = payload.get("mock_behaviors") or {}
max_steps = int(payload.get("max_steps", 100))
sys_paths = payload.get("sys_paths") or []

for p in reversed(sys_paths):
    if p not in sys.path:
        sys.path.insert(0, p)

mocked_used = []
mock_modules_used = []
automatically_mocked = []
mock_behavior_summaries = []
configured_mock_targets = []

def _configure_mock_module(module_name, module_mock):
    for target_path, behavior in mock_behaviors.items():
        prefix = module_name + "."
        if not target_path.startswith(prefix) or not isinstance(behavior, dict):
            continue
        path_parts = target_path[len(prefix):].split(".")
        target_parent = module_mock
        for part in path_parts[:-1]:
            target_parent = getattr(target_parent, part)
        mock_class = AsyncMock if behavior.get("async", False) else MagicMock
        target = mock_class()
        if "return_value" in behavior:
            target.return_value = behavior["return_value"]
            if target_path not in configured_mock_targets:
                configured_mock_targets.append(target_path)
                mock_behavior_summaries.append(
                    f"{target_path} returns {repr(behavior['return_value'])[:120]}"
                )
        elif "return_values" in behavior:
            target.side_effect = behavior["return_values"]
            if target_path not in configured_mock_targets:
                configured_mock_targets.append(target_path)
                mock_behavior_summaries.append(
                    f"{target_path} returns the configured sequence {repr(behavior['return_values'])[:120]}"
                )
        elif "raise" in behavior:
            spec = behavior["raise"]
            exception_types = {
                "ValueError": ValueError,
                "TypeError": TypeError,
                "RuntimeError": RuntimeError,
                "TimeoutError": TimeoutError,
                "PermissionError": PermissionError,
            }
            exception_type = exception_types[spec["type"]]
            target.side_effect = exception_type(spec.get("message", "mocked failure"))
            if target_path not in configured_mock_targets:
                configured_mock_targets.append(target_path)
                mock_behavior_summaries.append(
                    f"{target_path} raises {spec['type']}: {spec.get('message', 'mocked failure')}"
                )
        setattr(target_parent, path_parts[-1], target)

# Pre-mock requested modules
for mod_name in mock_modules:
    parent = None
    path_parts = []
    module_mock = None
    for part in mod_name.split("."):
        path_parts.append(part)
        module_path = ".".join(path_parts)
        module_mock = MagicMock(name=module_path)
        sys.modules[module_path] = module_mock
        if parent is not None:
            setattr(parent, part, module_mock)
        parent = module_mock
    if mod_name not in mocked_used:
        mocked_used.append(mod_name)
    _configure_mock_module(mod_name, module_mock)

# Auto-stub only when the requested module itself is missing. A missing
# transitive dependency or other import-time failure must remain visible.
_orig_import = builtins.__import__
def _mocking_import(name, globals=None, locals=None, fromlist=(), level=0):
    try:
        imported = _orig_import(name, globals, locals, fromlist, level)
        for mock_name in mocked_used:
            if name == mock_name or name.startswith(mock_name + "."):
                if mock_name not in mock_modules_used:
                    mock_modules_used.append(mock_name)
        return imported
    except ModuleNotFoundError as exc:
        missing_name = exc.name or ""
        importer_name = (globals or {}).get("__name__")
        # Only auto-stub an import written in the analyzed module. A missing
        # dependency raised while another package initializes is a real
        # package failure and must not be hidden by a MagicMock.
        if importer_name != "_trace_target_mod":
            raise
        if not (missing_name == name or name.startswith(missing_name + ".")):
            raise
        parts = missing_name.split(".")
        top = parts[0]
        parent = None
        path_parts = []
        for part in parts:
            path_parts.append(part)
            module_name = ".".join(path_parts)
            module_mock = sys.modules.get(module_name)
            if module_mock is None:
                module_mock = MagicMock(name=module_name)
                sys.modules[module_name] = module_mock
                if parent is not None:
                    setattr(parent, part, module_mock)
                if module_name not in mocked_used:
                    mocked_used.append(module_name)
                    automatically_mocked.append(module_name)
                    _configure_mock_module(module_name, module_mock)
            parent = module_mock
        if missing_name not in mock_modules_used:
            mock_modules_used.append(missing_name)
        return sys.modules[top]

builtins.__import__ = _mocking_import

spec = importlib.util.spec_from_file_location("_trace_target_mod", str(file_path))
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
try:
    spec.loader.exec_module(mod)
finally:
    builtins.__import__ = _orig_import

unconfigured_targets = [target for target in mock_behaviors if target not in configured_mock_targets]
if unconfigured_targets:
    print(json.dumps({
        "mock_config_error": "No mocked module matched these behavior targets: " + ", ".join(unconfigured_targets),
    }))
    sys.exit(0)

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

class _BoundedCapture:
    def __init__(self, limit):
        self.limit = limit
        self.parts = []
        self.size = 0
        self.truncated = False
    def write(self, value):
        text = str(value)
        available = self.limit - self.size
        if available > 0:
            self.parts.append(text[:available])
            self.size += min(len(text), available)
        if len(text) > available:
            self.truncated = True
        return len(text)
    def flush(self):
        pass
    def isatty(self):
        return False
    def getvalue(self):
        return "".join(self.parts)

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

_original_stdout = sys.stdout
_original_stderr = sys.stderr
_program_output = _BoundedCapture(8192)
sys.stdout = _program_output
sys.stderr = _program_output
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
    sys.stdout = _original_stdout
    sys.stderr = _original_stderr

mocked_calls = []
for module_name in mocked_used:
    module_mock = sys.modules.get(module_name)
    for call in getattr(module_mock, "mock_calls", [])[:100]:
        mocked_calls.append(f"{module_name}: {call!s}"[:300])

uninvoked_mock_behaviors = []
for target_path in dict.fromkeys(configured_mock_targets):
    matching_modules = [name for name in mocked_used if target_path.startswith(name + ".")]
    if not matching_modules:
        uninvoked_mock_behaviors.append(target_path)
        continue
    module_name = max(matching_modules, key=len)
    call_target = target_path[len(module_name) + 1:]
    expected_call = f"{module_name}: call.{call_target}("
    if not any(expected_call in call for call in mocked_calls):
        uninvoked_mock_behaviors.append(target_path)

mocking_notes = []
if mocked_used:
    mocking_notes.append(
        "Mock modules replace external dependencies for this sample only; no real service call or side effect was verified."
    )
unused_requested_mocks = [name for name in mocked_used if name not in automatically_mocked and name not in mock_modules_used]
if unused_requested_mocks:
    mocking_notes.append(
        "These requested mock modules were not imported by the target: " + ", ".join(unused_requested_mocks) + "."
    )
if automatically_mocked:
    mocking_notes.append(
        "Some missing imports were replaced automatically. Results involving those imports are simulated."
    )
if mock_behavior_summaries:
    mocking_notes.append(
        "Configured mock behaviors are test values supplied by the caller, not responses from a real service."
    )
if uninvoked_mock_behaviors:
    mocking_notes.append(
        "These mock behaviors were configured but their targets were not called: "
        + ", ".join(uninvoked_mock_behaviors) + "."
    )

print(json.dumps({
    "mocked_modules": mocked_used,
    "mock_modules_used": mock_modules_used,
    "automatically_mocked_modules": automatically_mocked,
    "mocked_calls": mocked_calls,
    "mock_behavior_summaries": mock_behavior_summaries,
    "uninvoked_mock_behaviors": uninvoked_mock_behaviors,
    "mocking_notes": mocking_notes,
    "steps": steps,
    "return_type": ret_type,
    "return_value_preview": ret_val,
    "exception": exc_text,
    "program_output": _program_output.getvalue(),
    "program_output_truncated": _program_output.truncated,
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


_MOCK_EXCEPTION_TYPES = frozenset({
    "ValueError", "TypeError", "RuntimeError", "TimeoutError", "PermissionError",
})


def _validate_mock_behaviors(behaviors: dict[str, dict[str, Any]]) -> AnalyzerError | None:
    """Reject unsafe or malformed mock behavior configuration before starting Python."""
    if not isinstance(behaviors, dict):
        return AnalyzerError(error="invalid_mock_config", message="Mock behaviors must be a JSON object.")
    if len(behaviors) > 50:
        return AnalyzerError(error="invalid_mock_config", message="At most 50 mock behaviors may be configured.")
    try:
        encoded = json.dumps(behaviors)
    except (TypeError, ValueError) as exc:
        return AnalyzerError(error="invalid_mock_config", message=f"Mock behaviors must contain JSON values: {exc}")
    if len(encoded) > 50_000:
        return AnalyzerError(error="invalid_mock_config", message="Mock behavior configuration exceeds 50 KB.")

    for target, behavior in behaviors.items():
        if (
            not isinstance(target, str)
            or len(target) > 300
            or not target
            or len(target.split(".")) < 2
            or any(not part.isidentifier() for part in target.split("."))
        ):
            return AnalyzerError(
                error="invalid_mock_config",
                message=f"Invalid mock target {target!r}; use a dotted Python name such as 'billing.client.charge'.",
            )
        if not isinstance(behavior, dict):
            return AnalyzerError(
                error="invalid_mock_config",
                message=f"Mock behavior for {target!r} must be a JSON object.",
            )
        action_keys = set(behavior) & {"return_value", "return_values", "raise"}
        if len(action_keys) != 1 or set(behavior) - action_keys - {"async"}:
            return AnalyzerError(
                error="invalid_mock_config",
                message=f"Mock behavior for {target!r} must contain exactly one of 'return_value', 'return_values', or 'raise', with optional 'async': true.",
            )
        if "async" in behavior and not isinstance(behavior["async"], bool):
            return AnalyzerError(error="invalid_mock_config", message=f"The 'async' option for {target!r} must be true or false.")
        if "return_value" in action_keys:
            continue
        if "return_values" in action_keys:
            if not isinstance(behavior["return_values"], list) or not behavior["return_values"]:
                return AnalyzerError(error="invalid_mock_config", message=f"'return_values' for {target!r} must be a non-empty list.")
            continue
        if "raise" not in action_keys or not isinstance(behavior["raise"], dict):
            return AnalyzerError(
                error="invalid_mock_config",
                message=f"Mock behavior for {target!r} must contain 'return_value' or a 'raise' object.",
            )
        raise_spec = behavior["raise"]
        if raise_spec.get("type") not in _MOCK_EXCEPTION_TYPES:
            return AnalyzerError(
                error="invalid_mock_config",
                message=f"Unsupported mock exception for {target!r}; allowed types: {', '.join(sorted(_MOCK_EXCEPTION_TYPES))}.",
            )
        if not isinstance(raise_spec.get("message", "mocked failure"), str):
            return AnalyzerError(error="invalid_mock_config", message=f"Mock exception message for {target!r} must be text.")
    return None


def _validate_mock_modules(modules: list[str]) -> AnalyzerError | None:
    """Validate dotted Python module names before installing them in sys.modules."""
    if not isinstance(modules, list):
        return AnalyzerError(error="invalid_mock_config", message="mock_modules must be a list of module names.")
    if len(modules) > 50:
        return AnalyzerError(error="invalid_mock_config", message="At most 50 mock modules may be configured.")
    for module in modules:
        if (
            not isinstance(module, str)
            or len(module) > 300
            or not module
            or any(not part.isidentifier() for part in module.split("."))
        ):
            return AnalyzerError(
                error="invalid_mock_config",
                message=f"Invalid module name {module!r}; use a dotted Python module name such as 'billing.client'.",
            )
    return None


_MAX_SAMPLE_PAYLOAD_BYTES = 100_000


def _validate_sample_payload(args: list[Any], kwargs: dict[str, Any]) -> AnalyzerError | None:
    """Keep tool-provided sample data bounded before launching the trace process."""
    try:
        encoded = json.dumps({"args": args, "kwargs": kwargs})
    except (TypeError, ValueError) as exc:
        return AnalyzerError(error="invalid_sample_input", message=f"Sample inputs must be JSON values: {exc}")
    if len(encoded.encode("utf-8")) > _MAX_SAMPLE_PAYLOAD_BYTES:
        return AnalyzerError(
            error="invalid_sample_input",
            message=f"Sample inputs exceed {_MAX_SAMPLE_PAYLOAD_BYTES} bytes.",
        )
    return None


def _trace_environment(*, inherit_environment: bool) -> dict[str, str]:
    """Build a predictable child environment, exposing server variables only by explicit opt-in."""
    if inherit_environment:
        environment = dict(os.environ)
    else:
        allowed_names = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR"}
        environment = {
            name: value
            for name, value in os.environ.items()
            if name.upper() in allowed_names
        }
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONNOUSERSITE"] = "1"
    return environment


def trace_function_with_sample(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    sample_args: list[Any] | None = None,
    sample_kwargs: dict[str, Any] | None = None,
    mock_modules: list[str] | None = None,
    mock_behaviors: dict[str, dict[str, Any]] | None = None,
    max_steps: int = 100,
    inherit_environment: bool = False,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> FunctionTraceResult | AnalyzerError:
    """Execute a function in a subprocess with sample/mocked inputs and trace line-by-line state."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, _, tree = loaded

    hit = _resolve_target_function(tree, file_path, function_name, class_name)
    if isinstance(hit, AnalyzerError):
        return hit

    module_error = _validate_mock_modules(mock_modules or [])
    if module_error is not None:
        return module_error
    behavior_error = _validate_mock_behaviors(mock_behaviors or {})
    if behavior_error is not None:
        return behavior_error
    effective_mock_modules = list(dict.fromkeys([
        *(mock_modules or []),
        *(target.split(".", 1)[0] for target in (mock_behaviors or {})),
    ]))
    module_error = _validate_mock_modules(effective_mock_modules)
    if module_error is not None:
        return module_error
    if not isinstance(inherit_environment, bool):
        return AnalyzerError(error="invalid_sample_input", message="inherit_environment must be true or false.")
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

    sample_error = _validate_sample_payload(args_to_use, kwargs_to_use)
    if sample_error is not None:
        return sample_error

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
        "mock_modules": effective_mock_modules,
        "mock_behaviors": mock_behaviors or {},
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
            env=_trace_environment(inherit_environment=inherit_environment),
        )
    except subprocess.TimeoutExpired:
        return AnalyzerError(
            error="execution_error",
            message=f"Tracing {function_name!r} timed out after 5 seconds.",
        )
    except OSError as exc:
        return AnalyzerError(error="execution_error", message=f"Failed to launch trace subprocess: {exc}")

    if proc.returncode != 0:
        stderr = proc.stderr.strip()
        stdout = proc.stdout.strip()
        failure_detail = stderr[-500:] if stderr else stdout[:500]
        return AnalyzerError(
            error="execution_error",
            message=f"Trace subprocess failed (exit {proc.returncode})",
            detail=failure_detail,
        )

    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return AnalyzerError(
            error="execution_error",
            message=f"Invalid tracer output: {exc}",
            detail=proc.stdout[:500],
        )

    if out.get("mock_config_error"):
        return AnalyzerError(error="invalid_mock_config", message=out["mock_config_error"])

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
        mock_modules_used=out.get("mock_modules_used", []),
        automatically_mocked_modules=out.get("automatically_mocked_modules", []),
        mocked_calls=out.get("mocked_calls", []),
        mock_behavior_summaries=out.get("mock_behavior_summaries", []),
        inherits_environment=inherit_environment,
        uninvoked_mock_behaviors=out.get("uninvoked_mock_behaviors", []),
        mocking_notes=out.get("mocking_notes", []),
        steps=steps,
        return_type=out.get("return_type"),
        return_value_preview=out.get("return_value_preview"),
        exception=out.get("exception"),
        program_output=out.get("program_output", ""),
        program_output_truncated=out.get("program_output_truncated", False),
        truncated=out.get("truncated", False),
        total_steps_executed=out.get("total_steps_executed", len(steps)),
    )


def register(server: MCPServer) -> None:
    """Register the trace_function_with_sample tool on the given server."""

    @server.tool(
        name="trace_function_with_sample",
        title="Dry-run a function with sample/mocked data and trace every line",
        description=(
            "Run a Python function in a separate subprocess with sample inputs. By default, the child receives a reduced environment and does not inherit application secrets; set inherit_environment=true only for trusted code that needs them. This has a timeout but is NOT a security sandbox; code may still access files or the network. Only trace code you trust. "
            "(auto-synthesized or caller-provided) and automatic unittest.mock "
            "stubbing for missing/external dependencies. Captures values at line events, which occur before a line runs; walkthrough_function aligns observed changes with the line that caused them.\n\n"
            "Args:\n"
            "  file_path: Path to the .py file.\n"
            "  function_name: Function or method name to trace.\n"
            "  class_name: Optional class name if tracing a method.\n"
            "  sample_args: Optional JSON list of positional arguments.\n"
            "  sample_kwargs: Optional JSON dict of keyword arguments.\n"
            "  mock_modules: Optional list of module names to replace with mocks, even if installed.\n"
            "  mock_behaviors: Optional map from dotted mock target to {return_value: JSON value} or {raise: {type, message}}. Its top-level module is automatically mocked. Example: {'learning_gateway.gateway.charge': {'return_value': {'status': 'approved', 'receipt_id': 'R-42'}}}. Mock results are simulated; imported mocks, calls, arguments, and configured results are reported.\n"
            "  max_steps: Max traced line events to return (default 100, max 300).\n"
            "  inherit_environment: Whether to expose the MCP server's environment variables to the trace (default false; only enable for trusted code).\n"
            "  scope_dir: Optional subproject directory.\n"
            "  project_root: Optional root override (must be in allowed roots)."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
            openWorldHint=True,
        ),
    )
    def trace_function_with_sample_tool(
        file_path: str,
        function_name: str,
        class_name: str | None = None,
        sample_args: list[Any] | None = None,
        sample_kwargs: dict[str, Any] | None = None,
        mock_modules: list[str] | None = None,
        mock_behaviors: dict[str, dict[str, Any]] | None = None,
        max_steps: int = 100,
        inherit_environment: bool = False,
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
                mock_behaviors=mock_behaviors,
                max_steps=max_steps,
                inherit_environment=inherit_environment,
                scope_dir=scope_dir,
                project_root_override=project_root,
            )
        except Exception as exc:
            logger.exception("trace_function_with_sample unexpected error: %s", exc)
            return AnalyzerError(error="execution_error", message=f"Unexpected error: {exc}")
