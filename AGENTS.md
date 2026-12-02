# Codeanalyser MCP guidance

This repository's MCP server exists to help beginners and freshers understand Python code. When answering a question about code in the configured project:

- For a beginner asking how a function works, call `walkthrough_function` first. Explain the real purpose, inputs, variables, step-by-step behavior, helper calls, and sample run in plain language. Define unavoidable programming terms. For unfamiliar or untrusted code, pass `run_sample=false`; the trace runs project code in a subprocess with a timeout, but that is not a security sandbox. By default, the trace receives a reduced environment. Set `inherit_environment=true` only for trusted code that needs those variables.
- For a class, use `explain_class`; for a whole file or project architecture, use `analyze_file`, `get_project_map`, or `get_repo_map_compact` as appropriate.
- For a specific line, use `explain_line`. For a symbol's origin or usage, use `explain_symbol` or `resolve_symbol_semantically`.
- Treat analyzer output and sample traces as evidence, not infallible truth. Label heuristic or unresolved call paths, verify surprising results against the source, and say when dynamic behavior cannot be determined statically.
- Keep explanations interactive: answer the question asked, use a small concrete example when useful, and offer one practical next concept or follow-up question rather than dumping every available tool result.
- Do not claim that a generated test or rewritten function was executed or saved unless that actually happened.

The server analyzes Python source. It does not generate the explanation itself; Codex interprets the returned structured facts and teaches the user.
