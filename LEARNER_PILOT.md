# Beginner learner pilot

This protocol evaluates whether codeanalyser helps beginner Python learners explain and make small changes to code. It is a proposed evaluation plan; no learner outcomes have been collected yet.

## Questions to answer

1. Can learners describe a function's purpose, inputs, and output in their own words?
2. Can they trace how a value changes through branches and loops?
3. Can they explain a code change and why it addresses a stated problem?
4. Can they make a small related change without copying the explanation verbatim?

## Small first pilot

- Recruit 5–10 consenting learners who self-identify as beginners. Do not collect names, school details, or other personal information in study notes.
- Use the ready-made, matched list-and-loop tasks in [LEARNER_TASKS.md](LEARNER_TASKS.md), including its facilitator answer key. Generate balanced anonymous assignments with `python tools/create_learner_pilot_assignments.py 10 --seed 42 > assignments.csv` (replace 10 with the participant count). Store the assignment file separately from consent records.
- Compare the same model in the same MCP client with the MCP disconnected (baseline) and connected (MCP). Keep the learner prompt, model settings, task time, and facilitator script the same. The MCP condition should use the teaching guide and relevant tools. This isolates MCP access better than comparing against an unrelated explanation source.
- Give learners 10 minutes per task, then ask for a short teach-back and one small code modification. Do not coach during the scored portion.
- Record task, condition, time, and rubric scores using anonymous learner IDs. Keep raw code only with learner consent and remove identifying content.

## Scoring rubric

Score each item 0 (missing/incorrect), 1 (partly correct), or 2 (clear and correct):

- States what the code is for.
- Identifies inputs and resulting output.
- Correctly traces a value through the important steps.
- Connects the bug or requested behavior to the actual code change.
- Names what a test checks and does not overstate what it proves.
- Completes a small related modification with minimal help.

The total is 0–12 per task. Have a second reviewer independently score a sample of responses without seeing the condition labels, then discuss disagreements. Compare per-item scores and completion time between conditions; with this small sample, treat results as directional rather than proof of effectiveness.

Enter one row per learner and condition in [learner_pilot_scores_template.csv](learner_pilot_scores_template.csv), using anonymous IDs such as `anon-01`. Record the model/client version, whether the prompt was actually used, and tool names observed in the MCP session log. Use one score file per model/client version. Run `python tools/score_learner_pilot.py learner_pilot_scores.csv` to calculate paired summaries and report MCP prompt/tool use. The script rejects incomplete pairs, mixed model/client versions, and invalid rubric values. Keep raw answers separately and only with consent; remove names and identifying details before review.

To check portability across LLMs, repeat the same protocol separately for each model/client combination and record the exact model, client version, date, and whether the prompt/resource was loaded. Do not pool results across models without reporting each group. A compatible server cannot force every host to load its guide or call its tools; record tool use as part of each session.

## Proposed decision rule

Before collecting results, use this initial product threshold: at least 80% of learners using the MCP workflow score 9/12 or higher and can complete the related modification, with no recurring misconception caused by the tool. Review learner comments and item-level failures before treating the threshold as a success. This is a proposed bar, not a measured result; revise it only before the pilot starts and record why.

## Report template

- Participants completing both tasks:
- Task order and any incomplete sessions:
- Median rubric score by condition:
- Related-change completion by condition:
- Median time by condition:
- Most frequent misconception:
- Tool explanations that were confusing or misleading:
- Changes to try before the next pilot:

Do not claim the MCP improves learning from tool tests or anecdotal reactions alone. Use pilot findings to improve examples, terminology, pacing, and the distinction between static analysis, simulated mocks, and verified runtime behavior.
