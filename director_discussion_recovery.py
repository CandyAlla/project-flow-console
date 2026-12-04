"""Retry a rejected rule amendment against the accepted discussion and original inputs."""
from __future__ import annotations

import json
import re
from datetime import datetime

import blocker_recovery
import discussion_handoffs
import task_rules


_REJECTION = "规则调整仍缺少可核对的依据，原规则及具体缺口已保留："
_RESTART = "本地服务在操作期间重启，请点击对应按钮重试。"


def _legacy_request_bases(c, task, context):
    """Earlier rejection files stored the hash only. Reconstruct known historical inputs."""
    discussion = task["discussion"]
    original_context = discussion.get("codeContext") or context
    bases = {c.discussion_input_basis(task, original_context)}
    message = "discussion 失败：" + discussion["error"]
    timestamp = next((e.get("time") for e in reversed(task.get("events") or [])
                      if e.get("kind") == "error" and e.get("message") == message), None)
    if timestamp:
        try:
            cutoff = datetime.fromisoformat(timestamp)

            def original_messages(messages):
                return [m for m in messages or []
                        if not m.get("time") or datetime.fromisoformat(m["time"]) <= cutoff]

            previous = {**task, "discussion": {**discussion, "messages": original_messages(discussion.get("messages"))},
                        "userInputHistory": original_messages(task.get("userInputHistory"))}
            bases.add(c.discussion_input_basis(previous, original_context))
            if context != original_context:
                bases.add(c.discussion_input_basis(previous, context))
        except (TypeError, ValueError):
            pass
    return bases


def _rejected_rules(c, task, context):
    """Match a controller-written rejection to the failed generation and current rules."""
    error = task["discussion"]["error"]
    directory = c.task_dir(task["id"])
    origin = {"taskId": task["id"], "generation": task["discussion"].get("generation"),
              "ruleDigest": task_rules.current_digest(task)}
    basis = c.discussion_input_basis(task, context)
    for path in directory.glob("discussion*.provenance-rejected.json"):
        if not re.fullmatch(r"discussion(?:-followup)?-\d{12}\.provenance-rejected\.json", path.name):
            continue
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 4_000_000:
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("basis") or "")):
                continue
            if "origin" in record and record["origin"] != origin:
                continue
            if record["basis"] != basis and not ("origin" in record and origin["generation"]):
                if record["basis"] not in _legacy_request_bases(c, task, context):
                    continue
            conflicts = task_rules.provenance_conflicts(task, record["payload"])
            if conflicts and conflicts == record.get("conflicts"):
                ids = [row["rule_id"] for row in conflicts]
                if any(error.startswith(_REJECTION + identity + "；") for identity in ids):
                    return ids
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return []


def unanswered_questions(task):
    """Open questions without a submitted answer in either supported input store."""
    discussion = task.get("discussion") or {}
    limit = len(discussion.get("messages") or []) + len(task.get("userInputHistory") or []) + 1
    answered = {key for item in blocker_recovery.latest_user_inputs(task, limit=limit)
                for key in item.get("answers") or {}}
    answered = discussion_handoffs.answered_ids(discussion, answered)
    return [q for q in (discussion.get("result") or {}).get("questions") or []
            if isinstance(q, dict) and q.get("question") and q.get("id") not in answered]


def handle(c, task, authorized, launch):
    discussion = task.get("discussion") or {}
    result = discussion.get("result") or {}
    retry = task.get("directorDiscussionRecovery") or {}
    status = discussion.get("status")
    error = discussion.get("error") or ""
    rejected = status == "error" and error.startswith(_REJECTION)
    interrupted = status == "interrupted" and error == _RESTART
    if not rejected and not (retry and (status == "ready" or interrupted)):
        return None
    if not (discussion.get("threadId") and result and task_rules.current_digest(task)):
        return None
    context = c.planning_code_context(task)
    # Every dispatch gets a new generation. Deduplicate on actual inputs while
    # retaining the generation in the separate rejection/publication checks.
    inputs = c.discussion_input_basis({**task, "discussion": {**discussion, "generation": None}}, context)
    attempted = retry.get("inputs") == inputs
    if status == "ready" and (not attempted or not retry.get("restoredGeneration")
                              or retry["restoredGeneration"] != discussion.get("generation")):
        return None
    generation = discussion.get("generation")
    resume = (interrupted and retry.get("inputs") and generation
              and retry.get("runningGeneration") in {None, generation} and retry.get("resumedAfter") != generation)
    if (rejected and not attempted) or resume:
        ids = retry["rules"] if resume else _rejected_rules(c, task, context)
        if not ids:
            return None
        note = ("重新生成完整只读讨论报告。依据是原始需求、当前已采纳的讨论和契约、真实用户回答及指定代码基线。"
                "上次未获采纳的规则改写不能作为事实。逐项核对这些规则：" + "、".join(ids) + "。"
                "没有新依据改变的规则沿用原规则逐字表述，不给其他独立规则增加限定。用户已经选择的事项按真实回答更新，"
                "涉及多个依据时分别在对应规则来源写明原文、回答与作用，不拼接伪引文。沿实际入口说明哪些操作满足原始条件。"
                "若仍有多个可能且玩家结果不同，保留具体问题和可选项；不要代选或将推荐项当作用户回答。")

        def record():
            with c.mutate_task(task["id"]) as live:
                live["directorDiscussionRecovery"] = {"inputs": inputs, "rules": ids,
                    "rejection": retry["rejection"] if resume else error, "resumedAfter": generation if resume else None}
                c.add_event(live, "服务重启后续接未完成的只读规则核实。" if resume else
                            "总监保留已采纳的讨论、规则和用户回答，重新派发一次只读核实。")

        def read():
            with c.mutate_task(task["id"]) as live:
                live["directorDiscussionRecovery"]["runningGeneration"] = live["discussion"].get("generation")
            c.continue_discussion_job(task["id"], {}, note, user_note="", fresh_session=True)

        launch(c, task, authorized, "discussion", read, record)
        return "preparing", "正在按原始需求和已有回答重新核对规则适用范围。"
    if interrupted:
        return None
    if not attempted:
        return None

    # Restore the answer form only from the last accepted report. In particular
    # a previous question whose answer is already on record is not a new decision.
    questions = unanswered_questions(task)
    if not questions:
        return None if status == "ready" else ("blocked", error)
    if status != "ready":
        with c.LOCK:
            if c.TASKS.get(task["id"]) != task or not authorized():
                return "waiting", "讨论或托管状态已更新，等待重新核对。"
            with c.mutate_task(task["id"]) as live:
                pending_ids = [q.get("id") for q in questions]
                live["directorDiscussionRecovery"].update(lastError=error, restoredGeneration=discussion.get("generation"),
                                                         pendingQuestionIds=pending_ids if all(pending_ids) else None)
                live["discussion"].update(status="ready", error="")
                c.add_event(live, "本轮规则核实未完成。已保留原规则和拒绝记录，恢复上次讨论的待答问题。", "warning")
    return "blocked", "等待产品决定：" + " / ".join(q["question"] for q in questions)
