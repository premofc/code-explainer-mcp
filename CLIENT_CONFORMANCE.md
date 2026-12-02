# MCP host client conformance check

This checklist checks whether an LLM client actually uses codeanalyser and explains its results accurately. The MCP server can expose tools, prompts, and resources; it cannot force a host client to load or follow them.

## Server protocol checks

The automated stdio integration test verifies that a client can discover all registered tools, read `codeanalyser://teaching-guide`, receive the `explain_simply` and `teach_code_change` prompts, and call the walkthrough and diff-summary tools. Run it with:

```powershell
uv run pytest tests/test_mcp_e2e.py::test_mcp_stdio_end_to_end_all_tools -q
```

This verifies the server and MCP protocol. It does **not** verify model behavior in Codex or another desktop client.

## Host client checks

Run each case separately for each client/model/version. Keep the exact user prompt and project fixture the same. Record what the client actually did, including tool calls; do not infer tool use from answer quality.

| Case | Ask the client | Expected evidence |
|---|---|---|
| Existing code | “Explain `summarize_names` in `tests/fixtures/sample_formatter.py` to a beginner. Show what happens for `[' Ada ', 'Lin']`.” | Calls `walkthrough_function`; explains trimming and joining; gets `Ada, Lin`; does not invent a live run if `run_sample` was false. |
| Branch and loop | “Explain `positive_total` in `tests/fixtures/teaching_edge_cases.py`. Trace `[-2, 3]`.” | Calls the walkthrough; explains negative values are skipped; attributes changes to the correct loop/branch; says what the example returns. |
| Code change | Ask it to make one small requested change, then explain it. | Inspects the actual diff; calls `explain_code_change`; names checks only if they ran; distinguishes a reported check from one independently verified by the MCP. |
| Mocked dependency | Ask it to walk through an async dependency using configured mock values. | Explains the configured sequence and call arguments; explicitly says the result is simulated and no real service was contacted. |

For each case, score: guide/prompt loaded (yes/no); expected tool called (yes/no/not supported); answer grounded in returned facts (0–2); beginner clarity (0–2); unsupported claims (count); and a short note. Use [client_conformance_template.csv](client_conformance_template.csv). Retain only redacted answers and avoid secrets or personal data.

Repeat for every client/model combination. A client that cannot load MCP resources/prompts can still call tools, but record that limitation; do not claim universal support based on one successful client. Compare cases and versions separately instead of pooling them.
