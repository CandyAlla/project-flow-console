---
name: workflow-evaluation
description: Compare engineering workflows on the same frozen tasks with blind evidence review, measuring omissions, false positives, elapsed time and available actual usage. Use when the user asks whether a workflow, Skill or review method improves outcomes, requests a baseline comparison or asks to evaluate an enhancement. This is behavioral evaluation, separate from Skill installation or structural health checks.
---

# Workflow Evaluation

Determine what a workflow change improves, what it misses and what it costs on a declared task set. Use the current project's requirements and authorization; the Skill's installation path does not identify the project to evaluate.

## Scope the comparison

1. Inspect existing task results, Review reports, verification records and runtime usage events. Reuse evidence that actually exists; do not invent historical baselines or treat Agent self-ratings as outcomes.
2. Name the exact baseline, enhancement and changed variable. Keep task inputs, source snapshot, permissions, tools, connection, model, reasoning setting and environment equal where observable. Record unknown effective settings and changes instead of assuming equality.
3. Choose a small representative batch with known defects, correct behavior and explicit unverified boundaries. Freeze the requirements, source hashes and independently checked acceptance oracle before running either arm. Put the oracle and answer key outside model-visible inputs.
4. Read [the paired evaluation protocol](references/protocol.md) before starting model runs or scoring results. Fix the number of runs, order, retry limits and stop conditions in the batch record; the user's existing authorization continues to apply.
5. For an expansion, select and independently verify the additional tasks before seeing either workflow's new outputs. Preserve the earlier batch; show each batch's conditions and results separately when shared context, time limits or other conditions differ.

## Run and judge

- Use fresh isolated sessions and the same task copy for each arm. Alternate which arm runs first across task pairs. Record failure, interruption and unavailable evidence; do not silently replace an unfavorable run.
- Keep raw results and tool observations. Give an independent reviewer anonymous task/report packets in a common format, without workflow or model labels. Lock evidence-based judgments before revealing the mapping.
- The main agent checks judgments against original requirements, actual code and executed oracle results. Count supported omissions and unsupported defect claims, not the number of findings or reviewers who agree. Unverified requirements remain unverified.
- Record wall-clock time and actual reported usage separately. Missing usage is unknown; do not estimate tokens from text, screenshots or reasoning settings, or equate token counts with billable money.

The local pilot runner is [scripts/evaluate_workflow.py](../../scripts/evaluate_workflow.py). Inspect its current `--help` and supported inputs before use; the file may be reached through a Skill symlink, so resolve its real location. Its artifacts reuse existing task/Review/check results rather than adding a service or dashboard. The runner's success is not itself a quality verdict.

## Deliver

Report per-task paired results, coverage and exclusions, adjudicated omissions/false positives, unsupported pass claims, corrections or rework actually observed, elapsed time, usage availability and additional cost in measured units. Preserve failed runs and disputed judgments with their reasons.

State a proportionate recommendation: retain for this scope, narrow or revise the rule, or continue measuring. A single controlled batch does not justify a new default. For the initial DevConductor pilot, ordinary independent Review versus C's explicitly enabled challenge method measures C only; D's full parallel/candidate workflow benefit remains unmeasured unless separately exercised under a matched protocol. Do not represent this evaluation as implementing model routing, experience rewriting or the other F–H proposals.
