"""Bounded read-only observation; live API remains the completion authority."""
import json
from pathlib import Path
import time

from control import IDS

ROOT = Path(__file__).resolve().parents[2]


def snapshot():
    rows = []
    for tid in IDS:
        task = json.loads((ROOT / ".runtime/pawdoku/tasks" / tid / "task.json").read_text())
        execution = task["execution"]
        business = execution.get("commitBusinessRecheck") or {}
        rows.append({"id": tid, "job": task.get("activeJob"),
                     "status": execution["status"], "phase": execution["phase"],
                     "review": (execution.get("review") or {}).get("verdict"),
                     "business": business.get("status"), "businessPhase": business.get("phase")})
    return rows


before = snapshot()
for _ in range(11):
    time.sleep(5)
    after = snapshot()
    if after != before:
        break
print(json.dumps({"changed": after != before, "tasks": after}, ensure_ascii=False))
