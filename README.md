# codeanalyser-mcp

An MCP server that extracts **deterministic facts** about Python code using the
`ast` module, so a host LLM (Devin, Claude, etc.) can teach you what the code
does — line by line, why each line is there, where the function is called from,
and how it could be simplified.

## Architecture

```
Your code → MCP (ast parsing) → structured facts → LLM (Devin) → explanation
```

The MCP server does **not** call any LLM. It only parses Python source code and
returns structured facts (function signatures, line-by-line statement
classification, calls, callers, simplification hints). The host LLM receives
these facts and turns them into a plain-English explanation at whatever level
you ask for.

This split keeps the fact extraction accurate and testable, while letting the
LLM do what it's good at — teaching.

## Tools

### `explain_function`

Extracts everything the LLM needs to explain a function:

- **Signature**: name, parameters (with type annotations and defaults), return
  type, decorators, async status, docstring
- **Line-by-line breakdown**: every statement in the body, classified by type
  (assignment, if, for, return, raise, except_handler, etc.) with a factual description, the
  calls made on that line, names referenced, `block_context` ('try', 'except', 'loop', 'if', 'else'),
  `block_depth`, and `is_await`
- **External calls**: all function/method calls in the body, with import
  sources resolved (e.g. `HTTPException` → `fastapi`)
- **Callers**: every place in the project or scope that calls this function
- **Simplification hints**: patterns that could be written more simply, with
  concrete replacement code (list comprehension, `enumerate`, `sum()`,
  `str.join()`)
- **Summary**: loop/conditional/try usage, generator status, external
  libraries, estimated complexity

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the `.py` file |
| `function_name` | string | yes | Name of the function or method |
| `class_name` | string | no | Class name if the function is a method |
| `scope_dir` | string | no | Subproject directory (e.g. 'claimcare_mirror') to focus search |

### `explain_class`

Extracts structural facts about a Python class definition:

- **Bases and decorators**: base classes, decorators (e.g. `@dataclass`, `@router`), and flags for `is_dataclass`, `is_pydantic`, `is_protocol`
- **Class attributes**: field names, line numbers, type annotations, default values, `is_class_var`
- **Methods**: all defined methods with signatures, parameters, annotations, and docstrings
- **Dependency injection**: extracted `__init__` parameters revealing injected repositories/services
- **Instantiations / callers**: all places across the project or scope where this class is instantiated or referenced
- **Exact source**: full class source definition

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the `.py` file containing the class |
| `class_name` | string | yes | Name of the class to analyze |
| `scope_dir` | string | no | Subproject directory (e.g. 'claimcare_mirror') to focus search |

### `analyze_file`

Extracts a structured summary of an entire file:

- **Imports**: all import statements with modules and names
- **Constants & globals**: module-level constants, inferred kinds (`dict`, `set`, `str`, etc.), value previews, and mutable cache flags
- **Classes**: all classes with their methods, bases, decorators, docstrings
- **Functions**: all top-level functions with signatures
- **Classification**: rule-based file type detection (`fastapi_router`, `fastapi_app`, `service`, `repository`, `mcp_tool`, `script`, `model`, `schema`, `dataclass_model`, `test`, `config`, `utility`, `main`, `unknown`) with concrete evidence
- **Module docstring**

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the `.py` file |
| `scope_dir` | string | no | Subproject directory (e.g. 'claimcare_mirror') to focus search |

### `explain_symbol`

Determines where a symbol comes from in a file:

- **Kind**: import, function, class, variable, parameter, or not_found
- **Source module**: if imported, where it comes from (e.g. `fastapi` or internal project path)
- **External vs local**: whether it's from an external 3rd-party library or defined inside the project
- **Usage sites**: every line number where the symbol is referenced
- **Definition summary**: for locally defined symbols, a one-line description; for internal imports, notes whether the module is found or missing from mirror

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the `.py` file |
| `symbol_name` | string | yes | The name to look up |
| `scope_dir` | string | no | Subproject directory (e.g. 'claimcare_mirror') |

### `get_execution_flow`

Heuristically traces a call chain across files in the project:

- **Steps**: ordered list showing the file, function, line, and call target at each hop
- **Higher-order unwrap**: automatically unwraps `asyncio.to_thread(...)` and `run_in_executor(...)` to follow the underlying worker function
- **Variable type inference**: tracks local instance instantiations (`service = SnomedService(...)`) to follow method calls to their classes
- **Unresolved calls**: external library calls and missing mirror imports listed separately
- **Note**: caveats about the heuristic nature of the trace

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the entry function's file |
| `function_name` | string | yes | Function to start tracing from |
| `class_name` | string | no | Class name if the entry function is a method |
| `scope_dir` | string | no | Subproject directory (e.g. 'claimcare_mirror') |

### `get_project_map`

Generates an architectural map of an entire project or subproject (e.g. `claimcare_mirror`):

- **File catalog**: every `.py` file, line counts, class/function counts, classifications
- **Architecture summary**: count of components (`service`, `repository`, `mcp_tool`, `script`, etc.)
- **Dependency graph**: internal modules vs external 3rd-party package imports
- **Missing internal imports**: detects internal module imports referencing code not yet present on disk (crucial for partial mirrors and porting)

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `directory` | string | no | Directory to map relative to project root (default: '.') |
| `scope_dir` | string | no | Subproject directory (e.g. 'claimcare_mirror') |

### `add_error_handling`

Takes a Python function and returns a rewritten version with proper try/except,
logging, and error handling. Does NOT modify the file — returns the transformed
source for the developer to review.

- **Wrapped source**: the function with `try/except`, `logger.info()` at entry with arguments,
  reachable `logger.info()` on success, and `logger.exception()` on error
- **Exception guarding**: automatically guards `asyncio.CancelledError` and `HTTPException` so task cancellation and HTTP responses are not swallowed
- **Error styles**: supports `'auto'`, `'reraise'`, `'return_none'`, `'result_model'`, and `'error_dict'`
- **Logger import**: lines to add at the top of the file if no logger exists
- **Notes**: transformation guidance

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the .py file |
| `function_name` | string | yes | Function to wrap |
| `class_name` | string | no | Class name if the function is a method |
| `error_style` | string | no | 'auto', 'reraise', 'return_none', 'result_model', or 'error_dict' |
| `scope_dir` | string | no | Subproject directory (e.g. 'claimcare_mirror') |

## Setup with Devin CLI

The server config is in `.devin/mcp_config.json`:

```json
{
  "mcpServers": {
    "codeanalyser": {
      "command": "uv",
      "args": ["run", "codeanalyser-mcp"],
      "env": { "CODEANALYSER_ROOT": "." }
    }
  }
}
```

Devin CLI auto-discovers this config. Tools appear as
`mcp__codeanalyser__<tool_name>` (e.g. `mcp__codeanalyser__explain_function`).

To set the project root (which files the analyzer is allowed to read and where
it searches for callers), set `CODEANALYSER_ROOT` in the env section. It
defaults to the current working directory.

To control log verbosity, set `CODEANALYSER_LOG_LEVEL` (DEBUG, INFO, WARNING,
ERROR, CRITICAL; default INFO). Logs go to stderr so they don't interfere with
the stdio MCP protocol.

## Development

```bash
uv sync --all-groups        # install deps including pytest
uv run pytest -v            # run full test suite (63 tests passing)
uv run codeanalyser-mcp     # start the server (stdio)
```

## Project structure

```
src/server/
  __init__.py               # create_server() + main() entry point
  analyzer.py               # ast-based fact extraction (the core)
  models.py                 # pydantic schemas for structured output
  common/
    __init__.py             # re-exports logger + security
    logger.py               # global logger setup (stderr, env-configurable level)
    security.py             # path sandboxing (project root enforcement)
  mcp_tools/
    __init__.py             # re-exports all register() functions
    explain_function.py     # explain_function tool
    explain_class.py        # explain_class tool
    analyze_file.py         # analyze_file tool
    explain_symbol.py       # explain_symbol tool
    get_execution_flow.py   # get_execution_flow tool
    get_project_map.py      # get_project_map tool
    add_error_handling.py   # add_error_handling tool
tests/
  fixtures/                 # sample Python files for testing
  test_analyzer.py          # tests for explain_function
  test_tools.py             # tests for analyze_file, explain_symbol, get_execution_flow
  test_error_handling.py    # tests for add_error_handling
  test_new_tools.py         # tests for explain_class, get_project_map, and claimcare_mirror integration
.devin/
  mcp_config.json           # Devin CLI MCP server config
```
