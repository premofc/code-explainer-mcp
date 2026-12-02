"""Mermaid flowchart and sequence diagram generator from AST & execution flow."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Literal

from ..analyzer import _load_python_ast, _resolve_target_function, _unparse, get_execution_flow
from ..models import AnalyzerError, ExecutionFlow, FlowDiagramResult


def _sanitize_label(text: str, max_len: int = 52) -> str:
    """Escape quotes and brackets for valid Mermaid node labels."""
    clean = text.replace('"', "'").replace("\n", " ").strip()
    if len(clean) > max_len:
        clean = clean[: max_len - 3] + "..."
    return clean


def _build_flowchart(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, int]:
    """Generate a Mermaid ``flowchart TD`` for branches, loops, and returns inside a function."""
    lines = ["flowchart TD", f'    start(["Start: {func_node.name}()"])']
    counter = 0

    def _next_id(prefix: str) -> str:
        nonlocal counter
        counter += 1
        return f"{prefix}_{counter}"

    def _walk_block(stmts: list[ast.stmt], prev_ids: list[str]) -> list[str]:
        cur = prev_ids
        for stmt in stmts:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                continue
            if isinstance(stmt, ast.If):
                nid = _next_id("if")
                cond = _sanitize_label(_unparse(stmt.test))
                lines.append(f'    {nid}{{"If {cond}?"}}')
                for p in cur:
                    lines.append(f"    {p} --> {nid}")
                yes_exits = _walk_block(stmt.body, [f"{nid} -->|Yes|"])
                if stmt.orelse:
                    no_exits = _walk_block(stmt.orelse, [f"{nid} -->|No|"])
                    cur = yes_exits + no_exits
                else:
                    cur = yes_exits + [f"{nid} -->|No|"]
                # Fix edge labels emitted when connecting to next node
                fixed: list[str] = []
                for idx, item in enumerate(cur):
                    if item.endswith("|"):
                        pass_id = _next_id("cont")
                        lines.append(f'    {pass_id}["continue"]')
                        lines.append(f"    {item} {pass_id}")
                        fixed.append(pass_id)
                    else:
                        fixed.append(item)
                cur = fixed
                continue
            if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                nid = _next_id("loop")
                hdr = f"for {_unparse(stmt.target)} in {_unparse(stmt.iter)}" if isinstance(stmt, (ast.For, ast.AsyncFor)) else f"while {_unparse(stmt.test)}"
                lines.append(f'    {nid}(["Loop: {_sanitize_label(hdr)}"])')
                for p in cur:
                    lines.append(f"    {p} {nid}" if p.endswith("|") else f"    {p} --> {nid}")
                body_exits = _walk_block(stmt.body, [nid])
                for b in body_exits:
                    lines.append(f"    {b} --> {nid}")
                cur = [nid]
                continue
            if isinstance(stmt, ast.Return):
                nid = _next_id("ret")
                val = _sanitize_label(_unparse(stmt.value)) if stmt.value else "None"
                lines.append(f'    {nid}(["Return: {val}"])')
                for p in cur:
                    lines.append(f"    {p} {nid}" if p.endswith("|") else f"    {p} --> {nid}")
                return []
            if isinstance(stmt, ast.Raise):
                nid = _next_id("err")
                exc = _sanitize_label(_unparse(stmt.exc)) if stmt.exc else "re-raise"
                lines.append(f'    {nid}[/"Raise: {exc}"/]')
                for p in cur:
                    lines.append(f"    {p} {nid}" if p.endswith("|") else f"    {p} --> {nid}")
                return []

            nid = _next_id("step")
            label = _sanitize_label(_unparse(stmt))
            lines.append(f'    {nid}["{label}"]')
            for p in cur:
                lines.append(f"    {p} {nid}" if p.endswith("|") else f"    {p} --> {nid}")
            cur = [nid]
        return cur

    exits = _walk_block(func_node.body, ["start"])
    if exits:
        lines.append('    done(["End"])')
        for e in exits:
            lines.append(f"    {e} --> done")

    return "\n".join(lines), counter + 1


def _build_sequence(flow: ExecutionFlow) -> tuple[str, int]:
    """Generate a Mermaid ``sequenceDiagram`` from a cross-file ExecutionFlow."""
    lines = ["sequenceDiagram"]
    entry = flow.entry_point
    participants: dict[str, str] = {}

    def _pid(name: str) -> str:
        if name not in participants:
            alias = f"P{len(participants) + 1}"
            participants[name] = alias
            lines.append(f'    participant {alias} as "{_sanitize_label(name, 36)}"')
        return participants[name]

    caller_stack: list[tuple[int, str]] = [(0, f"{entry.file}:{entry.qualified_name}")]
    _pid(caller_stack[0][1])

    for step in flow.steps:
        if step.depth == 0:
            continue
        while caller_stack and caller_stack[-1][0] >= step.depth:
            caller_stack.pop()
        src_name = caller_stack[-1][1] if caller_stack else f"{entry.file}:{entry.qualified_name}"
        dst_name = step.qualified_name if step.is_external else f"{step.file}:{step.qualified_name}"
        src_id = _pid(src_name)
        dst_id = _pid(dst_name)
        arrow = "-->>" if step.is_external else "->>"
        lines.append(f"    {src_id}{arrow}{dst_id}: {_sanitize_label(step.call_target or step.qualified_name, 40)}")
        if step.resolved and not step.is_external:
            caller_stack.append((step.depth, dst_name))

    return "\n".join(lines), len(participants)


def generate_flow_diagram(
    file_path: str,
    function_name: str,
    *,
    class_name: str | None = None,
    diagram_kind: Literal["flowchart", "sequence"] = "flowchart",
    root: Path | None = None,
    scope_dir: str | None = None,
    project_root_override: str | None = None,
) -> FlowDiagramResult | AnalyzerError:
    """Generate a Mermaid flowchart (inside function) or sequence diagram (cross-file calls)."""
    loaded = _load_python_ast(file_path, root=root, project_root_override=project_root_override)
    if isinstance(loaded, AnalyzerError):
        return loaded
    project_root, resolved, _, tree = loaded

    hit = _resolve_target_function(tree, file_path, function_name, class_name)
    if isinstance(hit, AnalyzerError):
        return hit

    rel = str(resolved.relative_to(project_root)).replace("\\", "/")

    if diagram_kind == "sequence":
        flow = get_execution_flow(
            file_path, function_name, class_name=class_name, root=project_root, scope_dir=scope_dir
        )
        if isinstance(flow, AnalyzerError):
            return flow
        mermaid, count = _build_sequence(flow)
        summary = f"Cross-file sequence diagram for {hit.node.name} across {count} participant(s)."
    else:
        mermaid, count = _build_flowchart(hit.node)
        summary = f"Control-flow diagram for {hit.node.name} with {count} node(s)."

    return FlowDiagramResult(
        file=rel,
        function_name=function_name,
        diagram_kind=diagram_kind,
        mermaid=mermaid,
        node_count=count,
        summary=summary,
    )
