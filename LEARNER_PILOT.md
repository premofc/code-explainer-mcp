# Beginner learner pilot

This protocol evaluates whether codeanalyser helps beginner Python learners explain and make small changes to code. It is a proposed evaluation plan; no learner outcomes have been collected yet.

## Questions to answer

1. Can learners describe a function's purpose, inputs, and output in their own words?
2. Can they trace how a value changes through branches and loops?
3. Can they explain a code change and why it addresses a stated problem?
4. Can they make a small related change without copying the explanation verbatim?

## Small first pilot

- Recruit 5–10 consenting learners who self-identify as beginners. Do not collect names, school details, or other personal information in study notes.
- Prepare two short Python tasks of similar difficulty. One uses a list and loop; the other uses a small class or helper function. Include one simple bug-fix task with a clear expected behavior.
- Randomly assign task order. For each learner, teach one task with the MCP workflow and one with the learner's usual explanation source. Keep task time and difficulty similar.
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

The total is 0–12 per task. Have a second reviewer independently score a sample of responses and discuss disagreements. Compare per-item scores and completion time between the two conditions; with this small sample, treat the results as directional rather than proof of effectiveness.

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
