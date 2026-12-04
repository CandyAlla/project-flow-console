"""Monitor the five agreed tasks; recover only the remaining hard-return task."""
import argparse
import json
from pathlib import Path
import time
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:4318"
OUT = Path(__file__).resolve().parent
TARGET = "345691c6-413c-41f5-9ec0-3bb7c82b3004"
IDS = ("a690c6a8-2d28-4917-9447-1c4172d2d5f5", TARGET,
       "977cb893-3594-4f24-ad30-3204139de59d", "460d4124-9a83-4f5f-b8c9-33119d32c78e",
       "2c378342-a2c0-4f0c-9261-60db58f630bf")


def request(path, token="", data=None):
    headers = {"X-Requirement-Flow-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, headers=headers,
        data=None if data is None else json.dumps(data, ensure_ascii=False).encode())
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise SystemExit("Controller response " + str(error.code) + ": " + error.read().decode()[:3000])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("status", "restart-idle", "resume", "review-current-commits", "pause-repeated-recheck", "repair-committed", "resume-feedback", "cancel-extra-work", "pause-hrx-evidence-handoff"))
    parser.add_argument("--task", choices=IDS)
    parser.add_argument("--feedback-file", type=Path)
    args = parser.parse_args()
    token = request("/api/hub/projects")["token"]
    queue = request("/api/projects/pawdoku/tasks", token)
    if args.action == "pause-hrx-evidence-handoff":
        import hashlib
        task = request("/api/projects/pawdoku/tasks/" + TARGET, token)["task"]
        report = json.loads((OUT / "hrx-f03-independent-review.json").read_text())
        root = Path(task["worktree"]["path"])
        hashes = report["snapshot"]["file_sha256"]
        if report["verdict"] != "pass" or report["findings"] or len(hashes) != 78:
            raise SystemExit("Missing completed independent review")
        if any(not (root / path).is_file() or hashlib.sha256((root / path).read_bytes()).hexdigest() != digest
               for path, digest in hashes.items()):
            raise SystemExit("Candidate changed; preserve active worker")
        e = task["execution"]
        if e["phase"] not in ("implementation", "blocker_recheck"):
            raise SystemExit("Do not interrupt normal final Review")
        if not task.get("activeJob"):
            print(json.dumps({"already_idle": True}))
            return
        result = request("/api/projects/pawdoku/tasks/" + TARGET + "/cancel", token, {})
        print(json.dumps({"ok": result.get("ok"), "unchanged_reviewed_files": len(hashes), "handoff_paused": True}))
        return
    if args.action == "cancel-extra-work":
        if args.task not in (IDS[0], IDS[2], IDS[3], IDS[4]):
            raise SystemExit("Only the four extra reopened tasks may be stopped here")
        task = request("/api/projects/pawdoku/tasks/" + args.task, token)["task"]
        if not task.get("activeJob"):
            print(json.dumps({"task": args.task, "already_idle": True}))
            return
        result = request("/api/projects/pawdoku/tasks/" + args.task + "/cancel", token, {})
        print(json.dumps({"task": args.task, "ok": result.get("ok"), "extra_work_stop_requested": True}))
        return
    if args.action == "resume-feedback":
        if not args.task or not args.feedback_file:
            raise SystemExit("Exact task and feedback file are required")
        task = request("/api/projects/pawdoku/tasks/" + args.task, token)["task"]
        execution = task["execution"]
        if (task.get("activeJob") or task["stage"] not in ("execute", "bugfix")
                or task.get("git", {}).get("committed")
                or execution["status"] not in ("needs_attention", "error", "interrupted", "partial")):
            raise SystemExit("Task is not idle and eligible for standard recovery")
        feedback = args.feedback_file.read_text()
        if len(feedback) > 4000:
            raise SystemExit("Feedback exceeds controller limit")
        recheck = bool(execution.get("completionBlockers") or (execution.get("recovery") or {}).get("issues"))
        if execution.get("phase") == "stopping" and (execution.get("blockerRecheck") or {}).get("status") == "complete":
            recheck = False
        result = request("/api/projects/pawdoku/tasks/" + args.task + "/execute", token,
            {"mode": "standard", "recheckBlockers": recheck, "forceRecheck": recheck, "feedback": feedback})
        print(json.dumps({"task": args.task, "ok": result.get("ok"), "standard_recovery_started": True}))
        return
    if args.action == "repair-committed":
        if not args.task:
            raise SystemExit("An exact task is required")
        task = request("/api/projects/pawdoku/tasks/" + args.task + "/git-status", token)["task"]
        record = task["execution"].get("commitBusinessRecheck") or {}
        if task.get("activeJob") or record.get("status") != "needs_attention":
            raise SystemExit("Task does not have an idle actionable business recheck")
        result = request("/api/projects/pawdoku/tasks/" + args.task + "/commit/repair", token,
            {"digest": task["git"]["digest"], "runId": record["runId"]})
        print(json.dumps({"task": args.task, "ok": result.get("ok"), "repair_started": True}))
        return
    if args.action == "pause-repeated-recheck":
        task = request("/api/projects/pawdoku/tasks/" + TARGET, token)["task"]
        if not task.get("activeJob"):
            print(json.dumps({"already_idle": True}))
            return
        if task["execution"].get("phase") != "blocker_recheck":
            raise SystemExit("Not a readonly blocker recheck; do not interrupt")
        result = request("/api/projects/pawdoku/tasks/" + TARGET + "/cancel", token, {})
        print(json.dumps({"ok": result.get("ok"), "paused_repeated_recheck": TARGET}))
        return
    if args.action == "review-current-commits":
        for tid in ([args.task] if args.task else IDS[2:4]):
            task = request("/api/projects/pawdoku/tasks/" + tid + "/git-status", token)["task"]
            record = task["execution"].get("commitBusinessRecheck") or {}
            if task.get("activeJob") or record.get("status") in ("queued", "running"):
                print(json.dumps({"task": tid, "already_active": True}))
                continue
            if record.get("status") == "complete" and record.get("current"):
                print(json.dumps({"task": tid, "already_current": True}))
                continue
            result = request("/api/projects/pawdoku/tasks/" + tid + "/commit/recheck-business", token,
                {"digest": task["git"]["digest"], "head": task["git"]["head"]})
            print(json.dumps({"task": tid, "ok": result.get("ok"), "head": task["git"]["head"]}))
        return
    if args.action == "restart-idle":
        scheduler = queue.get("scheduler") or {}
        busy = [row["id"] for row in queue["tasks"] if row.get("activeJob")]
        if busy or scheduler.get("runningJobs") or scheduler.get("queuedJobs"):
            raise SystemExit("Worker busy; no restart: " + json.dumps(busy))
        print(json.dumps(request("/api/projects/pawdoku/shutdown", token, {})))
        time.sleep(2)
        health = request("/api/projects/pawdoku/health", token)
        print(json.dumps({"restarted": True, "service": health.get("service")}))
        return
    if args.action == "resume":
        task = request("/api/projects/pawdoku/tasks/" + TARGET, token)["task"]
        execution = task["execution"]
        if task.get("activeJob") or execution["status"] in ("running", "queued"):
            raise SystemExit("Task already active; no duplicate request")
        if task["stage"] != "execute" or execution["status"] not in ("needs_attention", "error", "interrupted"):
            raise SystemExit("Task is not waiting for execution recovery")
        evidence = OUT.parent / "20261119-two-task-blockers" / "hrx-independent-review.json"
        if not evidence.is_file():
            raise SystemExit("Independent review evidence not yet ready")
        feedback = (
            "用户本轮明确要求持续处理这五条任务，直到实施和Review通过；人工验收由用户执行。"
            "本次控制台已补齐历史p12结构失败的服务端归属核验，请先读取本轮实际提供的评估，"
            "仅对证据明确覆盖的精确检查解除当前任务阻塞，保留原failed和未执行的历史断言。"
            "独立源码审查材料位于 " + str(evidence) + "。"
            "审查者未参与功能实施，已发现两项需要修复的P1：HRX-IR-F01失败复活后回流永久输入锁；"
            "HRX-IR-F02回流自动改盘清除已消费Hint却留下Apply和遮罩。请实际读取源码核实，"
            "将真实缺陷列为actionable，沿标准流程修复后对HRX-C07完整范围重新独立复核。"
            "必须覆盖主线和Daily的fail→revive→background→foreground，以及Hint预览、资源消耗、"
            "Apply成功、遮罩关闭、回流清理与等待输入锁的互斥路径。该材料不是通过证明或用户验收。"
            "不要把后续控制台Review阶段新增为独立静态检查的前置条件；标准独立Review仍需正常执行。"
            "如有真实源码缺陷按批准范围定向修复；如无业务缺陷，不重复修改业务源码或生成相同归属报告。"
            "编译、Unity、真机、升级及后台验收保留待用户执行，不伪造通过，不Commit/Push/Merge。"
        )
        result = request("/api/projects/pawdoku/tasks/" + TARGET + "/execute", token,
            {"mode": "standard", "recheckBlockers": True, "forceRecheck": True, "feedback": feedback})
        print(json.dumps({"ok": result.get("ok"), "resumed": TARGET}))
        return
    snapshots = []
    for tid in IDS:
        task = request("/api/projects/pawdoku/tasks/" + tid, token)["task"]
        execution = task["execution"]
        review = execution.get("review") or {}
        checks = (execution.get("checkResults") or {}).get("items") or []
        row = {"id": tid, "title": task["title"], "stage": task["stage"],
            "status": execution["status"], "phase": execution["phase"],
            "review": review.get("verdict"), "review_findings": review.get("findings") or [],
            "activeJob": task.get("activeJob"), "updatedAt": task.get("updatedAt"),
            "error": execution.get("error"),
            "blocking": [{k: x.get(k) for k in ("check_id", "scope", "status", "reason")}
                         for x in checks if x.get("route") == "blocking"],
            "manual_approved": task.get("verification", {}).get("approved"),
            "committed": task.get("git", {}).get("committed")}
        business = execution.get("commitBusinessRecheck") or {}
        row["business_recheck"] = {k: business.get(k) for k in ("status", "phase", "current", "head", "summary", "error")}
        row["agreed_endpoint_met"] = (not task.get("activeJob") and execution["status"] == "complete"
            and review.get("verdict") == "pass" and not review.get("findings") and not row["blocking"])
        repair = execution.get("commitBusinessRepair") or {}
        if business or repair or task.get("git", {}).get("committed"):
            row["business_repair"] = {k: repair.get(k) for k in ("status", "sourceRunId", "finishedAt")}
            row["agreed_endpoint_met"] = row["agreed_endpoint_met"] and (
                business.get("status") == "complete" and business.get("current") is True
                or repair.get("status") == "complete")
        snapshots.append(row)
        if tid == TARGET:
            (OUT / "hard-return-latest.json").write_text(json.dumps(task, ensure_ascii=False, indent=2) + "\n")
    result = {"scheduler": queue.get("scheduler"), "tasks": snapshots,
              "all_implementation_and_review_complete": all(row["agreed_endpoint_met"] for row in snapshots)}
    (OUT / "status-latest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
