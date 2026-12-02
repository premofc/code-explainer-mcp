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
        "except_handler",
        "finally",
        "raise",
        "expr_call",
        "import",
        "pass",
        "break",
        "continue",
        "function_def",
        "class_def",
        "assert",
        "match",
        "case",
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
    block_context: str | None = Field(
        default=None,
        description="Enclosing block type e.g. 'try', 'except', 'finally', 'loop', 'if', 'else'.",
    )
    block_depth: int = Field(
        default=0,
        description="Nesting depth within compound statements in the function body.",
    )
    is_await: bool = Field(
        default=False,
        description="True if this line awaits an async expression.",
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
        "class_not_found",
        "symbol_not_found",
        "not_a_python_file",
        "read_error",
        "max_depth_exceeded",
        "line_out_of_range",
        "execution_error",
        "invalid_mock_config",
        "invalid_sample_input",
    ]
    message: str
    detail: str | None = None


class ChangedFileSummary(BaseModel):
    """A file-level, diff-derived summary that a host LLM can turn into a lesson."""

    path: str
    change_kind: Literal["added", "modified", "deleted", "renamed", "unknown"] = "unknown"
    added_lines: int = 0
    removed_lines: int = 0
    excerpts: list[str] = Field(default_factory=list)


class CodeChangeBrief(BaseModel):
    """Evidence for teaching an LLM-written code change without claiming unverified facts."""

    problem_statement: str
    files: list[ChangedFileSummary] = Field(default_factory=list)
    total_added_lines: int = 0
    total_removed_lines: int = 0
    checks_reported_by_caller: list[str] = Field(default_factory=list)
    verification_note: str = "Checks are caller-reported; this tool does not run or verify them."
    teaching_cycle: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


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


class ConstantInfo(BaseModel):
    """A module-level constant or global variable."""

    name: str
    line: int
    annotation: str | None = None
    inferred_kind: str = Field(description="e.g. 'dict', 'list', 'set', 'tuple', 'int', 'str', 'float', 'call', 'other'")
    value_preview: str | None = None
    is_mutable_cache: bool = Field(default=False, description="True if name or type suggests an in-memory cache/buffer.")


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
        "dataclass_model",
        "mcp_tool",
        "script",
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
    constants: list[ConstantInfo] = Field(default_factory=list, description="Module-level constants and global variables.")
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


# ---------------------------------------------------------------------------
# explain_class
# ---------------------------------------------------------------------------


class ClassAttribute(BaseModel):
    """An attribute or field defined on a class."""

    name: str
    line: int
    annotation: str | None = None
    default: str | None = None
    is_class_var: bool = False


class ClassExplanation(BaseModel):
    """Detailed structural facts about a class definition."""

    name: str
    qualified_name: str
    line: int
    end_line: int
    docstring: str | None = None
    bases: list[str] = Field(default_factory=list)
    decorators: list[str] = Field(default_factory=list)
    is_dataclass: bool = False
    is_pydantic: bool = False
    is_protocol: bool = False
    attributes: list[ClassAttribute] = Field(default_factory=list)
    methods: list[FunctionSummaryEntry] = Field(default_factory=list)
    init_dependencies: list[Parameter] = Field(
        default_factory=list,
        description="Parameters to __init__, revealing DI/injected services or repositories.",
    )
    instantiations_or_callers: list[CallerInfo] = Field(
        default_factory=list,
        description="Places in the project that instantiate or reference this class.",
    )
    source: str = Field(description="The exact source text of the class definition.")
    teaching_guidelines: str = Field(
        default=(
            "For a beginner, explain the class as a role in the program, using its docstring and callers as evidence. "
            "Describe each method by its job, inputs, and returned result; translate types and framework terms into everyday language. "
            "Explain how this class collaborates with its callers and dependencies. Distinguish static facts from behavior that was not executed."
        )
    )


# ---------------------------------------------------------------------------
# get_project_map
# ---------------------------------------------------------------------------


class FileMapEntry(BaseModel):
    """Architectural overview of one file in the project."""

    file: str
    classification: str
    line_count: int
    classes_count: int
    functions_count: int
    internal_imports: list[str] = Field(default_factory=list)
    external_imports: list[str] = Field(default_factory=list)


class MissingImportInfo(BaseModel):
    """An internal project import that does not exist on disk."""

    imported_name: str
    module: str
    imported_by_file: str
    line: int
    potential_target: str | None = None


class ProjectMap(BaseModel):
    """Project-wide architectural map and dependency breakdown."""

    root_path: str
    scope_dir: str | None = None
    total_files: int
    files: list[FileMapEntry] = Field(default_factory=list)
    missing_internal_imports: list[MissingImportInfo] = Field(
        default_factory=list,
        description="Internal project imports that do not exist on disk (crucial for mirrors/partial clones).",
    )
    architecture_summary: dict[str, int] = Field(
        default_factory=dict,
        description="Count of files per classification kind (e.g. {'service': 3, 'mcp_tool': 2, 'script': 1}).",
    )


# ---------------------------------------------------------------------------
# explain_line
# ---------------------------------------------------------------------------


class VariableLineage(BaseModel):
    """Data-flow summary for one variable referenced or written on a single line."""

    name: str
    role: Literal["read", "written", "mutated", "read_and_written"]
    inferred_type: str = Field(default="unknown", description="Inferred type from annotations, literals, or calls.")
    initialized_at_line: int | None = None
    mutated_at_lines: list[int] = Field(default_factory=list)


class ExpressionPart(BaseModel):
    """One sub-expression inside a line, broken down for minute-level explanation."""

    kind: str = Field(description="e.g. 'call', 'comprehension', 'subscript', 'ternary', 'fstring', 'attribute'.")
    source: str
    explanation: str


class LineExplanation(BaseModel):
    """Minute-level breakdown of a single source line (or multi-line statement)."""

    file: str
    line: int
    end_line: int
    source: str
    enclosing_scope: str = Field(description="e.g. 'module', 'MyClass.my_method', or 'my_func'.")
    block_stack: list[str] = Field(default_factory=list, description="Enclosing blocks, e.g. ['for', 'if'].")
    statement_type: str
    description: str
    expression_parts: list[ExpressionPart] = Field(default_factory=list)
    variables: list[VariableLineage] = Field(default_factory=list)
    calls: list[CallInfo] = Field(default_factory=list)
    side_effects: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# analyze_data_flow
# ---------------------------------------------------------------------------


class VariableEvent(BaseModel):
    """One lifecycle event for a variable inside a function."""

    line: int
    action: Literal["parameter", "assigned", "annotated", "reassigned", "mutated", "loop_target", "returned"]
    detail: str


class VariableFlow(BaseModel):
    """Complete lifecycle and type/shape inference for one variable in a function."""

    name: str
    inferred_type: str = "unknown"
    is_collection: bool = False
    collection_kind: str | None = None
    first_line: int
    events: list[VariableEvent] = Field(default_factory=list)


class DataFlowAnalysis(BaseModel):
    """Full variable lineage and state-tracking report for a function."""

    file: str
    function_name: str
    class_name: str | None = None
    parameters: list[Parameter] = Field(default_factory=list)
    variables: list[VariableFlow] = Field(default_factory=list)
    return_expressions: list[ReturnInfo] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# trace_function_with_sample
# ---------------------------------------------------------------------------


class VariableSnapshot(BaseModel):
    """Runtime snapshot of a local variable after executing a line."""

    name: str
    type_name: str
    value_preview: str
    length: int | None = None
    changed: bool = False


class TraceLineEvent(BaseModel):
    """One line event recorded by the sample tracer; Python reports it before the line executes."""

    step_index: int
    line: int
    source: str
    event: Literal["line", "call", "return", "exception"] = "line"
    variables: list[VariableSnapshot] = Field(default_factory=list)
    changed_vars: list[str] = Field(default_factory=list)
    note: str | None = None


class FunctionTraceResult(BaseModel):
    """Output of trace_function_with_sample: line-by-line runtime state with mocked deps."""

    file: str
    function_name: str
    class_name: str | None = None
    sample_args_used: list[str] = Field(default_factory=list)
    sample_kwargs_used: dict[str, str] = Field(default_factory=dict)
    mocked_modules: list[str] = Field(
        default_factory=list,
        description="Modules replaced or made available as mocks during this sample run.",
    )
    inherits_environment: bool = Field(
        default=False,
        description="Whether the sample subprocess inherited the MCP server's environment variables.",
    )
    mock_modules_used: list[str] = Field(
        default_factory=list,
        description="Mocked module names that the target actually imported during this run.",
    )
    automatically_mocked_modules: list[str] = Field(
        default_factory=list,
        description="Missing modules substituted automatically after a ModuleNotFoundError in the analyzed module.",
    )
    mocked_calls: list[str] = Field(
        default_factory=list,
        description="Recorded calls made to mock modules, including their arguments.",
    )
    mock_behavior_summaries: list[str] = Field(
        default_factory=list,
        description="Configured return values or exceptions applied to mock targets.",
    )
    uninvoked_mock_behaviors: list[str] = Field(
        default_factory=list,
        description="Configured mock targets that were not called during this sample.",
    )
    mocking_notes: list[str] = Field(
        default_factory=list,
        description="Plain-language limits and interpretation notes for mocked execution.",
    )
    steps: list[TraceLineEvent] = Field(default_factory=list)
    return_type: str | None = None
    return_value_preview: str | None = None
    program_output: str = Field(default="", description="Captured stdout/stderr from the sample, capped at 8 KiB.")
    program_output_truncated: bool = False
    exception: str | None = None
    truncated: bool = False
    total_steps_executed: int = 0


# ---------------------------------------------------------------------------
# find_code_reductions
# ---------------------------------------------------------------------------


class CodeReductionFinding(BaseModel):
    """One actionable code reduction, reuse, or cleanup opportunity."""

    kind: Literal[
        "duplicate_logic",
        "long_function",
        "deep_nesting",
        "unused_import",
        "unused_private_symbol",
        "repeated_literal",
    ]
    severity: Literal["info", "suggestion"] = "suggestion"
    file: str
    lines: list[int] = Field(default_factory=list)
    symbol: str | None = None
    message: str
    suggestion: str


class CodeReductionReport(BaseModel):
    """Project-wide or file-level code reduction and reuse report."""

    target: str
    files_scanned: int
    total_findings: int
    findings: list[CodeReductionFinding] = Field(default_factory=list)
    summary_by_kind: dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# walkthrough_function (beginner-friendly end-to-end explanation)
# ---------------------------------------------------------------------------


class PlainVariableSummary(BaseModel):
    """Plain-English explanation of what a variable holds."""

    name: str
    plain_type: str = Field(description="e.g. 'a list (ordered collection)', 'text (string)', 'a whole number'.")
    role_in_function: str


class SubfunctionStep(BaseModel):
    """One sub-function called during the execution flow, with its plain-English purpose."""

    depth: int
    file: str
    qualified_name: str
    line: int
    purpose: str = Field(description="Docstring or factual summary of what this helper does.")
    is_external: bool = False


class WalkthroughStep(BaseModel):
    """One step in the plain-English story of how the function runs."""

    line: int
    plain_english: str
    data_change: str | None = None
    data_changes: list[str] = Field(
        default_factory=list,
        description="All observed value changes caused by this source line, including repeated loop iterations.",
    )


class FunctionWalkthrough(BaseModel):
    """Complete beginner-friendly, end-to-end walkthrough of a function.

    Combines static structure, callers/use-case, plain-English variable
    glossary, full sub-function call journey, and a live sample dry-run.
    """

    file: str
    function_name: str
    class_name: str | None = None
    use_case_summary: str
    called_from: list[CallerInfo] = Field(default_factory=list)
    inputs_summary: list[str] = Field(default_factory=list)
    variables_glossary: list[PlainVariableSummary] = Field(default_factory=list)
    steps: list[WalkthroughStep] = Field(default_factory=list)
    subfunction_journey: list[SubfunctionStep] = Field(default_factory=list)
    sample_run_summary: str | None = None
    sample_trace: FunctionTraceResult | None = None
    sample_observations: list[str] = Field(
        default_factory=list,
        description="Notable edge cases present in the sample input and observed sample result.",
    )
    teaching_guidelines: str = Field(
        default=(
            "Teach this to someone with basic or no coding background. Define programming terms in plain language. "
            "Use sample_trace as an execution timeline: a line event records values before that line runs, and "
            "data_changes are attributed to the line that caused them. Show repeated loop changes in order. "
            "Explain helper methods, follow project sub-functions, show the final output, and mention important "
            "sample_observations and uncertainty. When mocks appear, name the mocked dependency, explain its configured behavior and recorded calls, flag any uninvoked mock target, and state that no real service behavior was verified. If code was changed, explain the goal, plan, files and behavior changed, "
            "the problem solved, checks run, and what the learner should remember. Explain captured program output when present and state if it was capped."
        )
    )


# ---------------------------------------------------------------------------
# generate_flow_diagram
# ---------------------------------------------------------------------------


class FlowDiagramResult(BaseModel):
    """Mermaid flowchart or sequence diagram generated from AST/flow analysis."""

    file: str
    function_name: str
    diagram_kind: Literal["flowchart", "sequence"]
    mermaid: str
    node_count: int
    summary: str


# ---------------------------------------------------------------------------
# explain_api_endpoint
# ---------------------------------------------------------------------------


class DependsNode(BaseModel):
    """One FastAPI Depends(...) dependency unwrapped statically."""

    param_name: str
    dependency_name: str
    resolved_file: str | None = None
    sub_dependencies: list[str] = Field(default_factory=list)


class EndpointExplanation(BaseModel):
    """Full-stack trace of a FastAPI/APIRouter endpoint from route to DB/service."""

    file: str
    method: str
    path: str
    handler_name: str
    line: int
    request_params: list[Parameter] = Field(default_factory=list)
    response_model: str | None = None
    status_codes: list[int] = Field(default_factory=list)
    depends_chain: list[DependsNode] = Field(default_factory=list)
    execution_steps: list[FlowStep] = Field(default_factory=list)
    plain_english_summary: str


# ---------------------------------------------------------------------------
# search_codebase_concept
# ---------------------------------------------------------------------------


class SearchMatch(BaseModel):
    """One matching symbol, route, decorator, or pattern in the codebase."""

    file: str
    line: int
    kind: Literal["function", "class", "constant", "route", "decorator", "base_class", "pattern"]
    name: str
    summary: str


class CodebaseSearchResult(BaseModel):
    """Cross-file search results across the project."""

    query: str
    files_scanned: int
    total_matches: int
    matches: list[SearchMatch] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# explain_git_history
# ---------------------------------------------------------------------------


class GitCommitEntry(BaseModel):
    """One git commit touching the file or function."""

    commit: str
    author: str
    date: str
    message: str


class GitHistoryResult(BaseModel):
    """Recent git history and caller blast radius for a file or function."""

    file: str
    function_name: str | None = None
    commits: list[GitCommitEntry] = Field(default_factory=list)
    callers_blast_radius: list[CallerInfo] = Field(default_factory=list)
    note: str


# ---------------------------------------------------------------------------
# generate_unit_tests
# ---------------------------------------------------------------------------


class GeneratedTestResult(BaseModel):
    """Scaffolded pytest unit test using observed sample data and mocks."""

    file: str
    function_name: str
    class_name: str | None = None
    test_file_suggestion: str
    test_code: str
    mocked_targets: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# resolve_symbol_semantically (jedi)
# ---------------------------------------------------------------------------


class SemanticDefinition(BaseModel):
    """One resolved definition or inferred type from Jedi."""

    name: str
    full_name: str | None = None
    type: str
    module_name: str | None = None
    file: str | None = None
    line: int | None = None
    docstring: str | None = None


class SemanticResolution(BaseModel):
    """Compiler-grade semantic resolution of a symbol at a specific line/column."""

    file: str
    line: int
    column: int
    symbol_text: str
    inferred_types: list[str] = Field(default_factory=list)
    definitions: list[SemanticDefinition] = Field(default_factory=list)
    references_count: int = 0


# ---------------------------------------------------------------------------
# analyze_broken_file (tree-sitter-python)
# ---------------------------------------------------------------------------


class SyntaxIssue(BaseModel):
    """One syntax error or missing token located by tree-sitter."""

    line: int
    column: int
    kind: str
    snippet: str


class BrokenFileSymbol(BaseModel):
    """A class or function extracted from a file even when it has syntax errors."""

    kind: Literal["class", "function", "import"]
    name: str
    line: int
    end_line: int


class BrokenFileAnalysis(BaseModel):
    """Fault-tolerant structural analysis via tree-sitter-python."""

    file: str
    has_syntax_errors: bool
    syntax_issues: list[SyntaxIssue] = Field(default_factory=list)
    symbols: list[BrokenFileSymbol] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# get_repo_map_compact (PageRank token-budgeted repo map)
# ---------------------------------------------------------------------------


class RankedFileEntry(BaseModel):
    """One file ranked by PageRank centrality in the cross-file call graph."""

    file: str
    rank_score: float
    top_symbols: list[str] = Field(default_factory=list)


class CompactRepoMap(BaseModel):
    """Token-budgeted architectural skeleton ranked by reference centrality."""

    root: str
    total_files_indexed: int
    estimated_tokens: int
    ranked_files: list[RankedFileEntry] = Field(default_factory=list)
    compact_text: str


# ---------------------------------------------------------------------------
# set_project_root
# ---------------------------------------------------------------------------


class ProjectRootStatus(BaseModel):
    """Result of dynamically switching the active project root."""

    previous_root: str
    active_root: str
    message: str
