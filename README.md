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
  (assignment, if, for, return, raise, etc.) with a factual description, the
  calls made on that line, and the names referenced
- **External calls**: all function/method calls in the body, with import
  sources resolved (e.g. `HTTPException` → `fastapi`)
- **Callers**: every place in the project that calls this function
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

### `analyze_file`

Extracts a structured summary of an entire file:

- **Imports**: all import statements with modules and names
- **Classes**: all classes with their methods, bases, decorators, docstrings
- **Functions**: all top-level functions with signatures
- **Classification**: rule-based file type detection (FastAPI router, FastAPI
  app, SQLAlchemy model, Pydantic schema, test, service, repository, config,
  utility, main) with the evidence that drove the classification
- **Module docstring**

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the `.py` file |

### `explain_symbol`

Determines where a symbol comes from in a file:

- **Kind**: import, function, class, variable, parameter, or not_found
- **Source module**: if imported, where it comes from (e.g. `fastapi`)
- **External vs local**: whether it's from an external library or defined in
  the file
- **Usage sites**: every line number where the symbol is referenced
- **Definition summary**: for locally defined symbols, a one-line description

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the `.py` file |
| `symbol_name` | string | yes | The name to look up |

### `get_execution_flow`

Heuristically traces a call chain across files in the project:

- **Steps**: ordered list showing the file, function, line, and call target at
  each hop
- **Unresolved calls**: external library calls and dynamic dispatch that
  couldn't be resolved statically
- **Note**: caveats about the heuristic nature of the trace

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the entry function's file |
| `function_name` | string | yes | Function to start tracing from |
| `class_name` | string | no | Class name if the entry function is a method |

### `add_error_handling`

Takes a Python function and returns a rewritten version with proper try/except,
logging, and error handling. Does NOT modify the file — returns the transformed
source for the developer to review.

- **Wrapped source**: the function with `try/except`, `logger.info()` at entry,
  `logger.exception()` on error, and `logger.info()` on success
- **Logger import**: lines to add at the top of the file if no logger exists
- **Notes**: guidance about the transformation (async concerns, return type
  handling, etc.)

For functions with `Optional`/`None` return types, the except block returns
`None` on error. For all others, it re-raises after logging.

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `file_path` | string | yes | Path to the .py file |
| `function_name` | string | yes | Function to wrap |
| `class_name` | string | no | Class name if the function is a method |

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
uv run pytest tests/ -v     # run tests (50 tests)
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
    analyze_file.py         # analyze_file tool
    explain_symbol.py       # explain_symbol tool
    get_execution_flow.py   # get_execution_flow tool
    add_error_handling.py   # add_error_handling tool
tests/
  fixtures/                 # sample Python files for testing
  test_analyzer.py          # tests for explain_function
  test_tools.py             # tests for analyze_file, explain_symbol, get_execution_flow
  test_error_handling.py    # tests for add_error_handling
.dev/
  mcp_config.json           # Devin CLI MCP server config
```
