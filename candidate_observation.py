"""Non-authoritative snapshot and diagnostic probes at call boundaries."""
from __future__ import annotations

import candidate_snapshot
import run_observation


def observe(directory, project, cwd, run_id, slot, phase, task):
    """No edits, runner inputs, prompts, ownership grants or gate mutations."""
    if slot not in {"execution", "review", "blockerRecheck", "commitBusinessChecks"}:
        return
    try:
        with run_observation.span("candidateSnapshot"):
            result = candidate_snapshot.capture(directory, cwd, task=task, run_id=run_id,
                                                stage=slot + "." + phase)
    except Exception:
        # Optional diagnostics must not terminate a running writer or transform
        # an initial runner failure into a different error. Never log raw input.
        result = {"status": "unknown", "reason": "snapshot_error"}
    run_observation.snapshot(phase, result)
