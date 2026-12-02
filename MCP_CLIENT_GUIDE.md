# Use Codeanalyser with any MCP client

This server supplies analysis facts. The connected LLM turns those facts into a lesson. For the most consistent teaching behavior, configure the client to read `codeanalyser://teaching-guide` and use the `explain_simply` and `teach_code_change` prompts when supported.

## Explain existing code

- For a function, call `walkthrough_function` and explain its purpose, inputs, variable glossary, source steps, helper methods, loop iterations, sample observations, and output.
- For a class, call `explain_class`; explain each method's role and how the class is used.
- For a file or architecture question, call `analyze_file`, `get_project_map`, or `get_repo_map_compact` as appropriate.
- For one line or symbol, use `explain_line`, `explain_symbol`, or `resolve_symbol_semantically`.
- Translate types and methods into plain language. Treat unresolved call paths as uncertain, and distinguish static analysis from runtime observations.
- A sample trace executes project code. `walkthrough_function` defaults to `run_sample=false`; only set it to true for code the user trusts. The trace gets a reduced environment by default. Set `inherit_environment=true` only when trusted sample code needs server environment variables. The trace is still not an OS sandbox: it can access files and network resources available to its user.
- The trace captures stdout/stderr from the called function up to 8 KiB and marks when output is truncated. Explain relevant printed output to learners; do not treat a print statement as proof of an external side effect.
- Mock modules are simulations. Explain which modules were substituted, whether the target imported them, the recorded arguments, any configured mock result, and whether the configured mock was actually called. State that a mocked run does not verify a real API or service.
- Use `mock_behaviors` to supply deterministic JSON return values, a sequence, or a controlled exception for a dotted target; its top-level module is mocked automatically. For example, `{"billing.client.charge": {"return_values": [{"status": "approved"}, {"status": "declined"}]}}`. Add `"async": true` for an awaited dependency. Explain that these are simulated responses chosen for the walkthrough, not real service behavior.

## Teach code written or changed by the LLM

After implementing a requested change, inspect the actual diff and the checks actually run. Use the `teach_code_change` prompt when available, then explain:

Call `explain_code_change` with the actual unified diff and checks you observed. Its file counts and excerpts come from the supplied diff; checks are caller-reported and are not verified by the tool. Read the changed source and test output before explaining what problem the change solved.

1. **Goal and plan** — the user problem and chosen approach.
2. **Implementation** — changed files and the important behavior in small steps.
3. **Cause and result** — what was wrong or missing and how the change addresses it.
4. **Verification** — actual tests/checks and results; clearly identify anything not verified.
5. **SDLC stage** — planning, design, implementation, verification, or maintenance, plus the natural next step.
6. **Learning** — define new terms, give a small example, and offer one optional check-for-understanding question.

Do not claim that the code works merely because it was written, or that a test passed if it was not run. Keep the lesson proportional to the user's request. MCP clients differ: the server exposes this workflow, but a host LLM must support and follow MCP prompts/resources for the guidance to affect its behavior.
