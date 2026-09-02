"""Pydantic schemas for the structured facts returned by the analyzer.

These shapes are the contract between this MCP server (deterministic fact
extractor) and the host LLM (teacher). Every field is a *fact* derived from
`ast` parsing -- no interpretation, no guessing. The host LLM turns these
facts into a plain-English explanation at whatever level the caller wants.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Parameter(BaseModel):
    """A single function parameter."""

    name: str
    annotation: str | None = Field(
        default=None,
        description="Type annotation as source text, e.g. 'int', 'list[str]', 'User | None'.",
    )
    default: str | None = Field(
        default=None,
        description="Default value as source text, e.g. '10', 'None', \"'active'\".",
    )
    kind: Literal["positional", "args", "kwargs"] = Field(
        default="positional",
        description="Whether this is a normal param, *args, or **kwargs.",
    )


class ReturnInfo(BaseModel):
    """One `return` statement found in the function body."""

    line: int
    value: str | None = Field(
        default=None,
        description="Source text of the returned expression, or None for a bare `return`.",
    )
    value_kind: Literal["call", "literal", "name", "binop", "compare", "none", "other"] = Field(
        description="What kind of expression is being returned, so the LLM can describe it.",
    )


class CallInfo(BaseModel):
    """A function or method call found inside the function body."""

    name: str = Field(description="Call target as text, e.g. 'get_user', 'self.save', 'Depends'.")
    is_method: bool = Field(description="True if this is an attribute/method call (obj.method).")
    arg_count: int = Field(description="Number of positional + keyword arguments passed.")
    line: int = Field(description="Line number where the call occurs.")
    resolved_source: str | None = Field(
        default=None,
        description="If the call target is a name imported in this file, the module it came from "
        "(e.g. 'fastapi'). None for local/unknown names.",
    )


class LineBreakdown(BaseModel):
    """A single source line of the function body, classified."""

    line: int
    statement_type: Literal[
        "assignment",
        "aug_assignment",
        "ann_assignment",
        "return",
        "if",
        "for",
        "while",
        "with",
        "try",
        "raise",
        "expr_call",
        "import",
        "pass",
        "break",
        "continue",
        "function_def",
        "class_def",
        "assert",
        "global",
        "nonlocal",
        "delete",
        "other",
    ] = Field(description="What kind of statement this line is.")
    description: str = Field(
        description="A short factual description of what the line does, e.g. "
        "\"assigns the result of calling get_user(id) to the variable 'user'\".",
    )
    calls: list[CallInfo] = Field(
        default_factory=list,
        description="Function/method calls made directly on this line.",
    )
    references: list[str] = Field(
        default_factory=list,
        description="Names referenced on this line (variables, attributes, imported names).",
    )


class CallerInfo(BaseModel):
    """A place in the project that calls the analyzed function."""

    file: str = Field(description="File containing the call, relative to the project root.")
    line: int = Field(description="Line number of the call.")
    enclosing: str | None = Field(
        default=None,
        description="The function/method that contains the call, or None if module-level.",
    )
    call_kind: Literal["direct", "attribute"] = Field(
        description="'direct' for name(args); 'attribute' for obj.name(args).",
    )


class SimplificationHint(BaseModel):
    """A pattern in the function that could be written more simply."""

    pattern: str = Field(description="Identifier for the detected pattern, e.g. 'manual_list_append_loop'.")
    lines: list[int] = Field(description="Line numbers involved in the pattern.")
    current: str = Field(description="What the code currently does, in plain terms.")
    suggestion: str = Field(description="The simpler alternative, in plain terms.")
    example: str = Field(description="A concrete example of the replacement code.")


class FunctionSignature(BaseModel):
    """The function's signature facts."""

    name: str
    qualified_name: str = Field(
        description="Name with class context, e.g. 'UserRepository.get_by_id' or 'create_user'.",
    )
    is_async: bool
    is_method: bool
    class_name: str | None = Field(default=None, description="Enclosing class name, if a method.")
    decorators: list[str] = Field(default_factory=list, description="Decorator expressions as source text.")
    docstring: str | None = Field(default=None)
    parameters: list[Parameter] = Field(default_factory=list)
    return_annotation: str | None = Field(default=None)
    return_statements: list[ReturnInfo] = Field(default_factory=list)
    line_range: tuple[int, int] = Field(description="First and last line of the function definition.")


class FunctionSummary(BaseModel):
    """High-level structural facts about the function."""

    returns_count: int = Field(description="Number of return statements.")
    has_loops: bool
    has_conditionals: bool
    has_try_except: bool
    has_with: bool
    is_generator: bool = Field(description="True if the function uses `yield`.")
    external_libraries: list[str] = Field(
        default_factory=list,
        description="Imported modules whose names are called inside the function, e.g. ['fastapi', 'sqlalchemy'].",
    )
    estimated_complexity: Literal["low", "medium", "high"] = Field(
        description="Rough complexity from nesting depth and branch count -- a hint, not a metric.",
    )


class FunctionExplanation(BaseModel):
    """Full structured output of the `explain_function` tool.

    Hand this entire object to the host LLM. It contains every deterministic
    fact needed to teach the function line-by-line, explain its overall
    purpose, show where it is called from, and suggest simplifications.
    """

    function: FunctionSignature
    lines: list[LineBreakdown] = Field(
        description="Line-by-line classification of the function body, in source order.",
    )
    external_calls: list[CallInfo] = Field(
        default_factory=list,
        description="All distinct calls made anywhere in the body, with import source resolved where possible.",
    )
    callers: list[CallerInfo] = Field(
        default_factory=list,
        description="Places in the project that call this function.",
    )
    simplifications: list[SimplificationHint] = Field(
        default_factory=list,
        description="Patterns that could be simplified, with concrete replacement examples.",
    )
    summary: FunctionSummary
    source: str = Field(description="The exact source text of the function, for reference.")


class AnalyzerError(BaseModel):
    """Structured error returned instead of throwing, so the LLM can react."""

    error: Literal[
        "file_not_found",
        "outside_project_root",
        "syntax_error",
        "function_not_found",
        "symbol_not_found",
        "not_a_python_file",
        "read_error",
        "max_depth_exceeded",
    ]
    message: str
    detail: str | None = None


# ---------------------------------------------------------------------------
# analyze_file
# ---------------------------------------------------------------------------


class ImportInfo(BaseModel):
    """A single import statement in the file."""

    line: int
    module: str = Field(description="The module being imported from, e.g. 'fastapi', 'sqlalchemy.orm'.")
    names: list[str] = Field(description="Names imported, e.g. ['Depends', 'HTTPException'].")
    is_from_import: bool = Field(description="True for 'from m import x', False for 'import m'.")


class FunctionSummaryEntry(BaseModel):
    """A function or method defined in the file, with minimal info for a file overview."""

    name: str
    qualified_name: str
    is_async: bool
    is_method: bool
    class_name: str | None = None
    line: int
    parameters: list[Parameter] = Field(default_factory=list)
    return_annotation: str | None = None
    decorators: list[str] = Field(default_factory=list)
    docstring: str | None = None


class ClassInfo(BaseModel):
    """A class defined in the file."""

    name: str
    line: int
    bases: list[str] = Field(default_factory=list, description="Base classes as source text.")
    decorators: list[str] = Field(default_factory=list)
    docstring: str | None = None
    methods: list[FunctionSummaryEntry] = Field(default_factory=list)
    nested_classes: list[str] = Field(default_factory=list)


class FileClassification(BaseModel):
    """Rule-based classification of what kind of file this is."""

    kind: Literal[
        "fastapi_router",
        "fastapi_app",
        "service",
        "repository",
        "model",
        "schema",
        "test",
        "config",
        "utility",
        "main",
        "unknown",
    ] = Field(description="Best-guess classification based on imports and content.")
    evidence: list[str] = Field(
        default_factory=list,
        description="Facts that support the classification, e.g. 'imports APIRouter from fastapi'.",
    )


class FileAnalysis(BaseModel):
    """Full output of the `analyze_file` tool."""

    file: str = Field(description="File path relative to the project root.")
    line_count: int
    imports: list[ImportInfo] = Field(default_factory=list)
    classes: list[ClassInfo] = Field(default_factory=list)
    functions: list[FunctionSummaryEntry] = Field(
        default_factory=list,
        description="Top-level functions only (methods are listed under their class).",
    )
    classification: FileClassification
    docstring: str | None = Field(default=None, description="Module-level docstring, if any.")


# ---------------------------------------------------------------------------
# explain_symbol
# ---------------------------------------------------------------------------


class SymbolInfo(BaseModel):
    """Facts about a single symbol name in a file."""

    name: str
    kind: Literal["import", "function", "class", "variable", "parameter", "not_found"] = Field(
        description="What the symbol is in this file."
    )
    line: int | None = Field(default=None, description="Line where the symbol is defined or imported.")
    source_module: str | None = Field(
        default=None,
        description="If imported, the module it comes from, e.g. 'fastapi'. None for local symbols."
    )
    is_external: bool = Field(description="True if the symbol comes from an external library.")
    is_local_definition: bool = Field(description="True if the symbol is defined in this file.")
    usage_sites: list[int] = Field(
        default_factory=list,
        description="Line numbers where the symbol is referenced (used) in the file."
    )
    definition_summary: str | None = Field(
        default=None,
        description="If locally defined, a one-line factual summary of the definition."
    )


# ---------------------------------------------------------------------------
# get_execution_flow
# ---------------------------------------------------------------------------


class FlowStep(BaseModel):
    """One hop in an execution flow trace."""

    depth: int = Field(description="0 = entry point, 1 = first call, etc.")
    file: str
    function_name: str
    class_name: str | None = None
    qualified_name: str
    line: int = Field(description="Line where the call to the next step originates.")
    call_target: str = Field(description="The call expression that leads to the next step, e.g. 'repo.get_by_id'.")
    is_async: bool
    is_external: bool = Field(description="True if the called function is from an external library (unresolved).")
    resolved: bool = Field(description="True if the next step's definition was found in the project.")


class ExecutionFlow(BaseModel):
    """Heuristic trace of a function call chain across files."""

    entry_point: FlowStep = Field(description="The function the trace starts from.")
    steps: list[FlowStep] = Field(description="The call chain, in order. Each step calls the next.")
    unresolved_calls: list[str] = Field(
        default_factory=list,
        description="Calls that could not be resolved to a project function (external libs, dynamic dispatch)."
    )
    note: str = Field(
        description="Caveats about the trace, e.g. 'FastAPI Depends() chains resolve at runtime and are not followed.'"
    )


# ---------------------------------------------------------------------------
# add_error_handling
# ---------------------------------------------------------------------------


class ErrorHandlingResult(BaseModel):
    """Output of the add_error_handling tool.

    Contains the original function source and a rewritten version with
    try/except, logging, and proper error handling. The tool does NOT
    write to disk — the host LLM presents the changes for the developer
    to review and apply.
    """

    function_name: str
    class_name: str | None = Field(default=None, description="Class name if the function is a method.")
    original_source: str = Field(description="The exact source text of the original function.")
    wrapped_source: str = Field(
        description="The rewritten function with try/except, logging at entry/exit/error, and proper error handling."
    )
    logger_import: str | None = Field(
        default=None,
        description="Logger setup lines to add at the top of the file, if the file doesn't already have a logger. None if a logger already exists.",
    )
    has_existing_logger: bool = Field(description="True if the file already has a logger set up.")
    notes: list[str] = Field(
        default_factory=list,
        description="Helpful notes about the transformation, e.g. async-specific concerns, return type handling, etc.",
    )
