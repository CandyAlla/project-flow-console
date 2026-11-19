# Paired engineering workflow evaluation

## Freeze the batch before either arm runs

Keep a batch manifest with:

| Material | Record |
| --- | --- |
| Task | Stable task ID, original requirement, in-scope behavior, explicit exceptions and unverified boundaries |
| Source | File list, exact content hashes and baseline commit when available; identical copies for both arms |
| Acceptance | Private oracle/version, confirmed defect identities and evidence, clean controls, false-positive traps, applicability and excluded conditions |
| Workflow | Baseline and enhanced prompts/Skills with hashes; declare the one intended difference |
| Execution | Tool/permission set, source access, interpreter/CLI versions, connection, effective model and reasoning setting when observable |
| Schedule | Fresh-session policy, task-pair order, per-run timeout, retry bound and interruption/stop rule |
| Measurement | Timing boundary, usage event fields, scoring definitions and where unknown data is recorded |

Review the oracle independently of the implementation and anticipated model answer. Execute positive and negative controls where appropriate. A deliberately faulty fixture must fail its relevant requirement check; a clean fixture must pass. The model-visible directory must exclude the answer key, test verdicts and comments that reveal which behavior is faulty. Do not expose the private manifest through broad directory access.

Run the baseline as it is actually defined now. If no pre-enhancement snapshot exists, label a newly executed baseline reconstruction and state which conditions are controlled; it is not a historical result. Reuse of an old run requires a verified match of all relevant conditions, not just a similar task title.

Inspect mandatory global instructions before asserting a directory or memory boundary. A temporary checkout does not remove global Agent rules or the connection's Codex home. Record shared context reads, file hashes and any observed scope exceptions separately from report correctness; matching task files alone does not establish full context isolation. Never hide those exceptions or change frozen instructions after seeing the results. A later stricter batch needs its own explicit context boundary.

The local runner accepts repeated `prepare --shared-context /absolute/instruction.md` arguments for explicitly authorized shared instruction files. It freezes their bytes and hashes, generates the same local instructions for both arms, and checks the originals and copies before and after each run. This permits declared global agreements without silently permitting broad memory retrieval. Hashes prove input stability, not that a model read the files or that all ambient context is isolated. Inspect actual tool evidence as well.

If a source, requirement, permission or effective model setting changes, do not combine the old and new halves as a valid pair. Retain the incomplete pair and either rerun the affected pair under the predeclared recovery rule or mark it unmatched. Record residual uncontrolled conditions such as provider load and cache warmth.

## Isolate execution and preserve failures

Use isolated directories and fresh sessions so one arm cannot read the other's result or inherited critique. Neither arm sees the oracle or scoring judgments. Alternate run order across task pairs; changing only the labels after execution does not control order effects.

Keep the same permitted tools, source/Plan material and environment for each pair. Do not fix the fixture between arms. Capture start/end monotonic timing around the declared model workflow, not the later human/agent scoring step. Preserve prompt hash, raw report, observed tool completion, source hashes before/after and runtime completion/failure reason.

Bound retries before the run. Permission or connection failures before useful work may be retried within that bound, with the original attempt retained. Do not rerun a completed arm until it finds the desired defect. Record both successful-attempt time and total attempted time if a retry occurs; include obtainable usage from failed attempts in the total.

Do not start or mutate production tasks, device sessions, accounts or service settings merely to create evaluation material. Use the authority already given for this batch and project. If a run requires a new authority or the frozen isolation boundary cannot be maintained, stop that run and record the specific gap while finishing independent authorized work.

## Blind review, then adjudicate

Create anonymous report IDs and hold the ID-to-arm mapping outside the review packet. Normalize both arms into a common report structure. Remove workflow/model labels, session IDs, timing, usage and process-specific field names such as `challenge`, while retaining the actual defect claim, cited requirement, location, evidence and uncertainty. Preserve original reports separately. Writing style may still reveal clues; describe this limitation instead of claiming perfect blindness.

The reviewer receives the same original task/source snapshot and each anonymous report. Assess whether each claim follows from the requirement and executable evidence. Where private oracle access is needed for scoring, give it only to the scorer, never the tested model. The main agent checks disputed judgments against original material and independently observed oracle output. Record reasons for confirmation, rejection or pending status.

Lock the anonymous judgment file and its hash before revealing the arm mapping. Unblinding may add workflow-specific interpretation, but must not silently change correctness judgments. If a factual error is discovered later, preserve the first judgment and write an explicit correction with evidence.

## Metrics and denominators

| Metric | Rule |
| --- | --- |
| True defect detected | An anonymous claim matches a confirmed, applicable defect and has sufficient supporting evidence; merge duplicate claims about the same defect |
| Omission | A predeclared applicable defect is not supported by the completed report; show defect IDs and denominator, not just a percentage |
| False positive | A claim asserts a defect contradicted by the original requirement, an explicit exception or verified behavior; uncertainty alone is not a false positive |
| Unsupported pass | A required check or runtime-only property is presented as passed without the necessary observation; leaving it pending does not count as failure or pass |
| Human correction | A user actually corrected an output; if no user participated, report “not observed,” not zero effort. Independent scorer corrections are a separate measure |
| Rework | Actual repeat implementation/review or repair rounds after the first result; never invent hypothetical repair time from severity |
| Completion | Count completed, failed, timed-out and unmatched runs separately against the scheduled batch. A failed run is not a clean report with zero defects |
| Wall-clock time | Per-attempt and paired elapsed seconds within the frozen timing boundary; show total attempted time when retries exist |
| Actual usage | Report provider/CLI event source and actual input, cached-input, output and other available fields, with unknowns left explicit |

For completed runs, show per-task defect misses and false-positive claims first. Summarize recall only as detected confirmed defects divided by applicable confirmed defects; precision is supported defect claims divided by all asserted defect claims after duplicate handling. A zero denominator is not 100%. Keep clean-control results and unverified-boundary handling visible.

Failed or invalid reports remain visible in run-level completion coverage. Do not silently exclude them from a favorable aggregate. If a conservative all-scheduled omission count treats their assigned defects as undelivered, label that convention and also show the completed-run quality measure; do not fabricate claim-level false positives from an absent report.

Usage counters must retain their event semantics. If cached input is a subset of input tokens, do not add it again. Sum disjoint per-turn deltas only when the event contract establishes they are deltas; do not sum repeated cumulative snapshots. Keep failed-attempt usage when available. If either arm's usage is unknown, the pair's total-usage comparison is incomplete. Actual reported tokens are not independently verified billable charges; currency cost remains unknown without matching billing evidence.

## Interpret within the measured scope

Use the paired table to explain which defects or false positives changed and the observed time/usage tradeoff. Report ties and regressions as prominently as improvements. Do not rank methods by finding count, Agent self-score or majority agreement.

A small controlled batch supports a scoped pilot conclusion. It does not establish population-level superiority, a production failure rate, savings across projects or a new default. Preserve the ability to stop using an enhancement that has no demonstrated benefit without deleting its findings or historical evidence.

When adding tasks, distinguish new cases from repeated attempts of the same case. Freeze the expanded selection before running, retain clean controls and explicit exceptions, and keep unfavorable results. Display batch-specific denominators, time limits and context rules; differing batches can be summarized descriptively but must not be pooled into an unexplained improvement rate. One run per arm still leaves model variation unmeasured.

For this first DevConductor evaluation, C's ordinary-versus-challenge Review pair does not establish D's parallel scheduling or two-candidate design benefit. F–H remain outside the batch. A later study of those workflows needs its own frozen baseline and matched tasks rather than borrowing C's result.
