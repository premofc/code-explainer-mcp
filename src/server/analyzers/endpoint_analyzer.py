"""FastAPI / APIRouter endpoint tracer that unwraps Depends() chains."""

from __future__ import annotations

import ast
from pathlib import Path

from ..analyzer import (
    _extract_parameters,
    _iter_python_files,
    _load_python_ast,
    _parse_file_cached,
    _unparse,
    get_execution_flow,
)
from ..models import AnalyzerError, DependsNode, EndpointExplanation, ExecutionFlow

_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "options", "head"})


def _extract_route_decorator(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[str, str, str | None] | None:
    """Return (HTTP_METHOD, path, response_model) if *func_node* has a route decorator."""
    for dec in func_node.decorator_list:
        if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
            continue
        method = dec.func.attr.lower()
        if method not in _HTTP_METHODS:
            continue
        path = ""
        if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
            path = dec.args[0].value
        resp_model = None
        for kw in dec.keywords:
            if kw.arg == "path" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                path = kw.value.value
            elif kw.arg == "response_model":
                resp_model = _unparse(kw.value)
        return method.upper(), path, resp_model
    return None


def _extract_depends_from_func(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    tree: ast.Module,
    project_root: Path,
    search_root: Path,
) -> list[DependsNode]:
    """Find ``Depends(fn)`` defaults on parameters and unwrap one level of sub-dependencies."""
    deps: list[DependsNode] = []
    all_args = func_node.args.posonlyargs + func_node.args.args + func_node.args.kwonlyargs
    defaults = [None] * (len(func_node.args.posonlyargs) + len(func_node.args.args) - len(func_node.args.defaults)) + list(func_node.args.defaults)
    defaults += list(func_node.args.kw_defaults)

    for arg, default in zip(all_args, defaults):
        if not isinstance(default, ast.Call):
            continue
        callee = _unparse(default.func)
        if not (callee == "Depends" or callee.endswith(".Depends")):
            continue
        dep_name = _unparse(default.args[0]) if default.args else "<callable>"

        # Try to locate dep_name in current file or project
        resolved_file: str | None = None
        sub_deps: list[str] = []
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == dep_name:
                sub_deps = [
                    _unparse(d.args[0])
                    for d in n.args.defaults
                    if isinstance(d, ast.Call) and d.args and "Depends" in _unparse(d.func)
                ]
                break
        else:
            for py_file in _iter_python_files(search_root):
                try:
                    _, p_tree = _parse_file_cached(py_file)
                except (OSError, SyntaxError):
                    continue
                for n in ast.walk(p_tree):
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == dep_name:
                        resolved_file = str(py_file.relative_to(project_root)).replace("\\", "/")
                        sub_deps = [
                            _unparse(d.args[0])
                            for d in n.args.defaults
                            if isinstance(d, ast.Call) and d.args and "Depends" in _unparse(d.func)
                        ]
                        break
                if resolved_file:
                    break

        deps.append(DependsNode(
            param_name=arg.arg,
            dependency_name=dep_name,
            resolved_file=resolved_file,
            sub_dependencies=sub_deps,
        ))
    return deps


def _extract_status_codes(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[int]:
    """Find explicit HTTP status codes raised via HTTPException or returned."""
    codes: set[int] = set()
    for n in ast.walk(func_node):
        if isinstance(n, ast.Call) and "HTTPException" in _unparse(n.func):
            for kw in n.keywords:
                if kw.arg == "status_code" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int):
                    codes.add(kw.value.value)
            if n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, int):
                codes.add(n.args[0].value)
    return sorted(codes)


def explain_api_endpoint(
    file_path: str,
    route_or_function: str,
    *,
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> EndpointExplanation | AnalyzerError:
    """Trace a FastAPI/APIRouter endpoint including Depends() chains and service calls."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, _, tree = loaded

    target_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    route_meta: tuple[str, str, str | None] | None = None

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        meta = _extract_route_decorator(node)
        if node.name == route_or_function or (meta and route_or_function in meta[1]):
            target_node = node
            route_meta = meta
            break

    if target_node is None:
        return AnalyzerError(
            error="function_not_found",
            message=f"No endpoint matching {route_or_function!r} found in {file_path}",
        )

    method, path, resp_model = route_meta or ("HANDLER", "", None)
    rel = str(resolved.relative_to(project_root)).replace("\\", "/")
    search_root = (project_root / scope_dir).resolve() if scope_dir else project_root
    if not search_root.is_dir():
        search_root = project_root

    depends_chain = _extract_depends_from_func(target_node, tree, project_root, search_root)
    status_codes = _extract_status_codes(target_node)
    params = _extract_parameters(target_node)

    flow = get_execution_flow(
        file_path, target_node.name, root=project_root, scope_dir=scope_dir
    )
    steps = flow.steps if isinstance(flow, ExecutionFlow) else []

    dep_names = ", ".join(f"{d.param_name}={d.dependency_name}" for d in depends_chain) or "none"
    summary = (
        f"Handles `{method} {path or target_node.name}` via `{target_node.name}`. "
        f"Injected dependencies: {dep_names}. "
        f"Traced {len(steps)} execution step(s)."
    )

    return EndpointExplanation(
        file=rel,
        method=method,
        path=path,
        handler_name=target_node.name,
        line=target_node.lineno,
        request_params=params,
        response_model=resp_model,
        status_codes=status_codes,
        depends_chain=depends_chain,
        execution_steps=steps,
        plain_english_summary=summary,
    )
