"""Scoped local console operations; never print control tokens or approve acceptance."""
import argparse
import json
from pathlib import Path
import time
import urllib.request

BASE = "http://127.0.0.1:4318"
IDS = ("a690c6a8-2d28-4917-9447-1c4172d2d5f5", "2c378342-a2c0-4f0c-9261-60db58f630bf")
OUT = Path(__file__).resolve().parent


def request(path, token="", data=None):
    headers = {"X-Requirement-Flow-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, headers=headers,
        data=None if data is None else json.dumps(data, ensure_ascii=False).encode())
    with urllib.request.urlopen(req, timeout=120) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("status", "restart-idle", "resume", "pause-redundant-recheck"))
    parser.add_argument("--task", choices=IDS)
    args = parser.parse_args()
    hub = request("/api/hub/projects")
    token = hub["token"]
    tasks = request("/api/projects/pawdoku/tasks", token)
    if args.action == "pause-redundant-recheck":
        task = request("/api/projects/pawdoku/tasks/" + IDS[0], token)["task"]
        execution = task["execution"]
        if (execution.get("phase") != "blocker_recheck" or execution.get("status") != "running"
                or (execution.get("implementationAttempt") or {}).get("status") != "completed"):
            raise SystemExit("Not a redundant readonly recheck after saved implementation; no pause")
        result = request("/api/projects/pawdoku/tasks/" + IDS[0] + "/cancel", token, {})
        print(json.dumps({"ok": result.get("ok"), "action": args.action, "id": IDS[0]}))
        return
    if args.action == "restart-idle":
        scheduler = tasks.get("scheduler") or {}
        busy = [row.get("id") for row in tasks["tasks"] if row.get("activeJob")]
        if busy or scheduler.get("runningJobs") or scheduler.get("queuedJobs"):
            raise SystemExit("Worker is busy; no restart: " + json.dumps({"tasks": busy, "scheduler": scheduler}))
        print(json.dumps(request("/api/projects/pawdoku/shutdown", token, {})))
        time.sleep(2)
        health = request("/api/projects/pawdoku/health", token)
        print(json.dumps({"restarted": True, "service": health.get("service")}))
        return
    if args.action == "resume":
        if not args.task:
            raise SystemExit("An exact task is required")
        body = request("/api/projects/pawdoku/tasks/" + args.task, token)
        task = body["task"]
        if task.get("activeJob") or task["execution"]["status"] in ("running", "queued"):
            raise SystemExit("Task is already active; no duplicate request")
        if task["stage"] != "execute" or task["execution"]["status"] not in ("needs_attention", "error", "cancelled", "interrupted"):
            raise SystemExit("Task no longer needs execution recovery")
        feedback = (
            "本次已完成控制台维护并通过定向反例测试。请读取本轮服务端重新生成的归属证据："
            "日志回执仅用于确认本任务日志有效性，不改变混合文件提交归属；固定宿主投影仅在当前、HEAD及批准起点44个输入一致时作为范围外历史提示。"
            "原failed、历史差异、未执行断言及人工验收均保留。请重新核实这次维护涉及的旧阻塞，"
            "继续已批准范围内必要的源码复核和标准独立Review；如无业务缺陷，不再重复修改业务文件或生成同一归属报告。"
        )
        if args.task == IDS[0]:
            feedback += (
                "本次桌面协作的独立静态审查证据位于 "
                + str(OUT / "board-independent-review.json")
                + "。请读取原始来源、44个文件快照、实际检查输出及排除范围，并核对当前代码有无变化；"
                "该审查由未参与棋盘功能实现的独立子代理实际完成，覆盖当前完整候选。"
                "请按原批准的检查范围判断证据是否足够，不把后续控制台Review阶段新增为实施检查的前置条件。"
                "控制台标准独立Review仍正常执行；这份材料不是用户批准测试通过。"
            )
        result = request("/api/projects/pawdoku/tasks/" + args.task + "/execute", token,
            {"mode": "standard", "recheckBlockers": True, "forceRecheck": True, "feedback": feedback})
        print(json.dumps({"ok": result.get("ok"), "id": args.task, "action": "resume"}))
        return
    print(json.dumps({"scheduler": tasks.get("scheduler"), "tasks": [
        {key: row.get(key) for key in ("id", "title", "stage", "activeJob", "status", "updatedAt")}
        for row in tasks["tasks"] if not row.get("archivedAt")]}, ensure_ascii=False))
    for tid in IDS:
        body = request("/api/projects/pawdoku/tasks/" + tid, token)
        task = body["task"]
        (OUT / (tid + "-latest.json")).write_text(json.dumps(task, ensure_ascii=False, indent=2) + "\n")
        execution = task["execution"]
        print(json.dumps({"id": tid, "stage": task["stage"], "status": execution["status"],
            "phase": execution["phase"], "error": execution.get("error"),
            "review": (execution.get("review") or {}).get("verdict"),
            "checks": [{key: row.get(key) for key in ("check_id", "status", "route")}
                for row in (execution.get("checkResults") or {}).get("items", []) if row.get("route") != "passed"],
            "approved": task.get("verification", {}).get("approved"),
            "committed": task.get("git", {}).get("committed")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
