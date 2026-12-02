# codeanalyser-mcp

An MCP server that extracts **deterministic facts, semantic types, execution traces, and visual diagrams** about Python code so a host LLM can teach it clearly — from high-level architecture down to a single line's runtime data state.

## Architecture

```
Your code → MCP (ast + Jedi + tree-sitter + SQLite + sandboxed tracer) → structured facts → LLM → plain-English explanation
```

The MCP server does **not** call any LLM. It extracts deterministic facts, type/definition resolution, and sandboxed sample traces, and exposes them via **21 MCP tools**, **2 MCP resources**, and the **`explain_simply` prompt**.

---

## Tools (21)

### Core Code Understanding
| Tool | Purpose |
|------|---------|
| `walkthrough_function` | Beginner-friendly end-to-end story: business use case, callers, plain-English variable glossary, full sub-function journey, and live sample dry-run |
| `explain_function` | Signature, line-by-line AST breakdown (`block_context`, `block_depth`, `is_await`), external calls, callers, and simplification hints |
| `explain_line` | Minute-level single-line breakdown: enclosing scope, sub-expression anatomy, variable lineage, and side effects |
| `explain_class` | Bases, decorators (`@dataclass`, Pydantic, `Protocol`), attributes, methods, `__init__` DI dependencies, and callers |
| `explain_symbol` | Origin and usage sites of any imported or locally defined symbol in a file |
| `analyze_file` | Imports, constants/caches, classes, top-level functions, and rule-based file classification |

### Data Flow, Execution & Diagrams
| Tool | Purpose |
|------|---------|
| `analyze_data_flow` | Tracks every variable inside a function from initialization through mutations (`.append`, `.insert`, subscript writes) to `return` |
| `trace_function_with_sample` | Runs a function in an isolated 5s-timeout subprocess with `sys.settrace`, auto-synthesized/custom sample args, and `MagicMock` stubs for missing deps |
| `get_execution_flow` | Heuristic cross-file call chain tracer (unwraps `asyncio.to_thread` / `run_in_executor` and tracks local variable types) |
| `explain_api_endpoint` | Traces FastAPI/APIRouter endpoints, unwraps `Depends(...)` chains, and extracts params, response model, and status codes |
| `generate_flow_diagram` | Generates deterministic Mermaid `flowchart TD` (branches/loops/returns) or `sequenceDiagram` (cross-file calls) |

### Precision, Search & Architecture
| Tool | Purpose |
|------|---------|
| `resolve_symbol_semantically` | Jedi-powered exact type inference, cross-file go-to-definition, and reference counting |
| `analyze_broken_file` | Syntax-error-tolerant parsing via `tree-sitter-python` (extracts classes, functions, imports, and syntax error locations mid-edit) |
| `search_codebase_concept` | Cross-file search by class, function, route, decorator, base class, or text pattern |
| `get_project_map` | Full file catalog, architecture summary, internal/external dependency breakdown, and missing internal imports |
| `get_repo_map_compact` | Token-budgeted PageRank skeleton backed by the incremental SQLite symbol & call-graph index |
| `set_project_root` | Dynamically switches the active project root at runtime when moving to a different repository |
| `explain_git_history` | Recent `git log` commits for a file or function paired with caller blast radius |

### Refactoring, Error Handling & Testing
| Tool | Purpose |
|------|---------|
| `find_code_reductions` | Detects duplicate 4-statement blocks, unused imports, unused private helpers, long functions, deep nesting, and repeated literals |
| `add_error_handling` | Rewrites a function (without modifying disk) with `try/except`, `logger` setup, `CancelledError`/`HTTPException` guards, and configurable `error_style` |
| `generate_unit_tests` | Scaffolds a `pytest` unit test from `trace_function_with_sample` output and mocked targets (does not write to disk) |

---

## MCP Resources & Prompts

- **Resources**:
  - `codeanalyser://project-map` — Compact PageRank skeleton of the project
  - `codeanalyser://file/{file_path}` — Structured JSON summary of a Python file
- **Prompt**:
  - `explain_simply` — Guides the host LLM to explain a function or file in beginner-friendly, non-technical language with sample data and full sub-function flow.

---

## Configuration & Transports

### Environment Variables
- `CODEANALYSER_ROOT` — Primary project root (default: current working directory).
- `CODEANALYSER_ALLOWED_ROOTS` — Additional allowed roots (`;`, `:`, or `,`-separated) when passing `project_root` overrides.
- `CODEANALYSER_ALLOW_DYNAMIC_ROOT` — `1` (default, allows `set_project_root` / `project_root` switching) or `0` (strictly locks to `CODEANALYSER_ROOT` / `CODEANALYSER_ALLOWED_ROOTS`).
- `CODEANALYSER_LOG_LEVEL` — `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` (default: `INFO`, logs to `stderr`).
- `CODEANALYSER_TRANSPORT` — `stdio` (default) or `streamable-http`.

### Running the Server
```bash
uv sync --all-groups                 # install dependencies including pytest
uv run pytest -v                     # run full test suite
uv run codeanalyser-mcp              # stdio transport (default)
uv run codeanalyser-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

---

## Project Structure

```
src/server/
  __init__.py                        # create_server(), MCP resources/prompts, main()
  analyzer.py                        # core AST analyzer, caching, data flow, line explain
  models.py                          # Pydantic schemas for all 20 tools
  analyzers/
    sqlite_index.py                  # incremental temp-dir SQLite symbol & call-graph index
    semantic_resolver.py             # Jedi type inference & go-to-definition
    ts_fallback.py                   # tree-sitter-python fault-tolerant parser
    repo_map.py                      # PageRank token-budgeted repo map
    diagram_generator.py             # Mermaid flowchart & sequence diagram generator
    endpoint_analyzer.py             # FastAPI route & Depends() tracer
    search_analyzer.py               # cross-file symbol/route/pattern search
    git_analyzer.py                  # git history & caller blast radius
    test_generator.py                # pytest scaffold generator
  common/
    logger.py                        # stderr logger setup
    security.py                      # path sandboxing & multi-root validation
  mcp_tools/                         # 20 MCP tool registrations
tests/
  fixtures/                          # sample Python fixtures
  test_analyzer.py                   # explain_function tests
  test_tools.py                      # analyze_file, explain_symbol, get_execution_flow tests
  test_error_handling.py             # add_error_handling tests
  test_new_tools.py                  # explain_class, get_project_map, constants/error-style tests
  test_mcp_e2e.py                    # live MCP stdio E2E test for all 20 tools, resources & prompt
.github/workflows/ci.yml             # GitHub Actions pytest workflow
```
