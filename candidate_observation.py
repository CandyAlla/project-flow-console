"""Non-authoritative snapshot and diagnostic probes at call boundaries."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile

import candidate_snapshot
import run_observation


def _jambus_review(directory, cwd, run_id, snapshot):
    from scripts import jambus_regression

    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", run_id):
        return "unknown"
    report = {"status": "unknown", "reason": "no_verified_snapshot"}
    snapshot_id = snapshot.get("snapshot_id")
    if snapshot.get("status") == "captured" and snapshot_id:
        with tempfile.TemporaryDirectory(prefix="jambus-review-") as temp:
            target = Path(temp) / "candidate"
            restored = candidate_snapshot.restore(directory, cwd, snapshot_id, target,
                                                  paths=list(jambus_regression.FILES.values()), allow_missing=True)
            if restored.get("status") in {"restored", "partial"}:
                # The probe marks each affected case unknown. One absent file
                # must not hide a failure in another, independent scenario.
                report = jambus_regression.evaluate(target)
            else:
                report["reason"] = restored.get("reason", "restore_failed")
    report.update(runId=run_id, snapshotId=snapshot_id, advisory=True)
    data = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2).encode()
    # One private file per immutable call. Do not expose a partly written
    # report and do not overwrite a previous result on repeated delivery.
    with tempfile.NamedTemporaryFile(dir=directory) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, directory / ("jambus-regression-" + run_id + ".json"))
    return report["status"]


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
    if project == "jambus" and slot == "review" and phase == "before":
        try:
            with run_observation.span("jambusRegression"):
                status = _jambus_review(directory, cwd, run_id, result)
        except Exception:
            status = "unknown"
        run_observation.snapshot("jambusRegression", {"status": status})
