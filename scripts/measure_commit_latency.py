#!/usr/bin/env python3
"""Measure real Commit gates/Git on isolated test repositories, never live tasks.

Run separately against a frozen checkout and the new checkout, on the same
machine. Model transport is replaced only while seeding the reviewed fixture;
the measured Commit uses the actual controller, gates, Git and background job.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.checkout.resolve()
    if not 1 <= args.runs <= 10:
        parser.error("--runs must be between 1 and 10")
    sys.path[:0] = [str(root), str(root / "tests")]
    import test_commit_working_recheck as fixture_module
    controller = fixture_module.server
    results = []
    for index in range(args.runs):
        fixture = fixture_module.WorkingRecheckTests(methodName="runTest")
        fixture.setUp()
        try:
            task_id = fixture.dirty()
            fixture.working(task_id)
            status = controller.git_status(fixture.repo)
            start = time.perf_counter()
            handler = fixture.fixture.post(task_id, "commit", {
                "message": "fix: measured reviewed content", "digest": status["digest"],
                "paths": [fixture.fixture.code_path], "requestId": "measurement-" + str(index)})
            responded = time.perf_counter()
            fixture.fixture.assert_post_ok(handler)
            deadline = time.monotonic() + 60
            while controller.TASKS[task_id].get("activeJob") and time.monotonic() < deadline:
                time.sleep(.01)
            finished = time.perf_counter()
            task = controller.get_task_state_copy(task_id)
            assert task["git"]["committed"], task.get("commitOperation")
            assert not task["verification"]["approved"]
            assert task["stage"] == "verify"
            response = handler.send_json.call_args
            row = {"response_seconds": round(responded - start, 6),
                   "completion_seconds": round(finished - start, 6),
                   "status": int(response.args[1]) if len(response.args) > 1 else 200,
                   "stages": task.get("commitOperation", {}).get("stages", []),
                   "manual_approved": False}
            results.append(row)
            print(json.dumps({"run": index + 1, **row}, ensure_ascii=False), flush=True)
        finally:
            fixture.doCleanups()
    report = {"checkout": str(root), "scenario": "isolated real Git and gates; fixture model outputs before timing",
              "runs": results, "median": {key: statistics.median(row[key] for row in results)
                  for key in ("response_seconds", "completion_seconds")}}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report["median"], ensure_ascii=False))


if __name__ == "__main__":
    main()
