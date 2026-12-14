"""Durable, explicit Commit operations. Never replay Git after a restart."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import datetime
from pathlib import Path

FIELD = JOB = "commitOperation"
ACTIVE = {"queued", "running"}
LABELS = {"queued": "等待提交", "validating": "核对提交依据", "staging": "暂存受审文件",
          "committing": "创建 Git 提交", "verifying": "核对提交内容", "registering": "登记提交结果",
          "complete": "提交完成"}
WRITE_PHASES = {"committing", "verifying", "registering", "complete"}


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def state(task):
    return task.get(FIELD) or {}


def task_binding(task):
    """Actual gate inputs, excluding operation progress and derived read views."""
    fields = ("stage", "worktree", "source", "sourceRead", "discussion", "plan", "ruleContract",
              "execution", "verification", "acceptanceMode", "acceptancePlatforms", "userInputHistory",
              "bugfix", "knowledgeUsage", "archivedAt", "completion", "commitAuthorization", "reviewedCommitCandidate", "userCommitOverride")
    binding = {name: task.get(name) for name in fields}
    if "directorDecisionPending" in task:
        binding["directorDecisionPending"] = task["directorDecisionPending"]
    return _hash({**binding, "git": {name: (task.get("git") or {}).get(name) for name in ("committed", "commitId")}})


def owns(task, operation_id):
    record = state(task)
    return bool(operation_id and record.get("id") == operation_id
                and record.get("status") in ACTIVE and task.get("activeJob") == JOB)


def private_task(c, task, operation_id=None):
    result = copy.deepcopy(task)
    if operation_id:
        if not owns(task, operation_id):
            raise c.WorkflowError("提交操作已停止或被替换，未执行旧请求。")
        # Only this proven job's occupancy is removed from its private gate
        # snapshot. Live state and every other job remain protected.
        result["activeJob"] = None
        result["jobState"] = "idle"
    return result


def assert_current(c, task_id, binding, operation_id=None):
    task = c.get_task_state_copy(task_id)
    c.require_current_director_decision(task)
    if task_binding(task) != binding or (operation_id and not owns(task, operation_id)):
        raise c.WorkflowError("提交期间任务、反馈或检查依据已变化；未批准旧请求。")
    if (task_id in c.CANCEL_REQUESTED or c.SERVER_SHUTTING_DOWN.is_set()
            or task.get("archivedAt") or (task.get("activeJob") and not owns(task, operation_id))):
        raise c.WorkflowError("提交操作已停止或任务正在执行其他工作。")
    return task


def _seconds(start, end):
    try:
        return max(0.0, (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())
    except (TypeError, ValueError):
        return 0.0


def _view(record, now):
    result = copy.deepcopy(record)
    result.pop("request", None)
    result["elapsedSeconds"] = _seconds(record.get("startedAt") or record.get("createdAt"),
                                        record.get("finishedAt") or now)
    return result


def _new_review(task, record):
    """An explicitly completed new repair round can supersede an uncertain one.

    This only permits queuing: the background transaction still rechecks every
    actual gate against the new source. It never claims the old request failed.
    """
    execution = task.get("execution") or {}
    business = execution.get("commitBusinessRecheck") or {}
    run = execution.get("lastCodexRun") or {}
    return bool((business.get("status") == "complete" and business.get("runId")
                 and business["runId"] != record.get("businessReviewRunId"))
                or (execution.get("status") == "complete" and (execution.get("review") or {}).get("verdict") == "pass"
                    and run.get("sessionSlot") == "review" and run.get("runId")
                    and run["runId"] != record.get("reviewRunId")))


def view(c, task_id, operation_id=None):
    task = c.get_task_state_copy(task_id)
    records = [state(task), *(task.get(FIELD + "History") or [])]
    record = next((row for row in records if row and (operation_id is None or row.get("id") == operation_id)), None)
    if record is None:
        if operation_id:
            raise c.WorkflowError("提交操作不存在，请刷新当前任务状态。")
        return None
    return _view(record, c.now_iso())


def progress(c, task_id, operation_id, phase, **values):
    if not operation_id:
        return
    with c.mutate_task(task_id) as task:
        if not owns(task, operation_id):
            raise c.WorkflowError("提交操作已变化，不能继续写入旧操作。")
        if phase in {"staging", "committing"}:
            c.require_current_director_decision(task)
        record = state(task)
        now = c.now_iso()
        if phase != record.get("phase"):
            stages = record.setdefault("stages", [])
            if stages and not stages[-1].get("finishedAt"):
                stages[-1].update(finishedAt=now, elapsedSeconds=_seconds(stages[-1]["startedAt"], now))
            stages.append({"phase": phase, "label": LABELS[phase], "startedAt": now})
        record.update(status="running", phase=phase, phaseLabel=LABELS[phase], summary=LABELS[phase], updatedAt=now)
        record.setdefault("startedAt", now)
        record.update(values)
        if phase in WRITE_PHASES:
            record["mayHaveCreatedCommit"] = True


def _finish(c, task_id, operation_id, *, commit_id="", error=""):
    with c.mutate_task(task_id) as task:
        record = state(task)
        if record.get("id") != operation_id:
            return
        now = c.now_iso()
        created = record.get("createdCommitId") or (task.get("git") or {}).get("createdCommitId") or ""
        registered = (task.get("git") or {}).get("committed") and (task.get("git") or {}).get("commitId")
        if commit_id and registered == commit_id:
            record.update(status="succeeded", phase="complete", phaseLabel=LABELS["complete"],
                          summary="提交已完成；运行验收仍按原任务要求继续。", commitId=commit_id, error="")
        else:
            uncertain = bool(created or record.get("mayHaveCreatedCommit"))
            record.update(status="needs_attention" if uncertain else "failed", error=c.safe_log(error, 2400),
                          summary="Git 写入可能已完成，请先核对提交结果；不会自动重试。" if uncertain
                          else "提交未完成，请查看具体门禁或错误。")
            if created:
                record["createdCommitId"] = created
        if record.get("stages") and not record["stages"][-1].get("finishedAt"):
            record["stages"][-1].update(finishedAt=now,
                elapsedSeconds=_seconds(record["stages"][-1]["startedAt"], now))
        record.update(updatedAt=now, finishedAt=now)


def run(c, task_id, operation_id):
    try:
        record = state(c.get_task_state_copy(task_id))
        if record.get("id") != operation_id:
            raise c.WorkflowError("提交操作已被替换。")
        progress(c, task_id, operation_id, "validating")
        request = record["request"]
        commit_id = c.commit_task(task_id, request["message"], request["digest"], request["paths"],
                                  operation_id=operation_id)
        _finish(c, task_id, operation_id, commit_id=commit_id)
    except Exception as exc:
        _finish(c, task_id, operation_id, error=str(exc))


def start(c, task_id, payload, *, authorization=None):
    if not isinstance(payload, dict):
        raise c.WorkflowError("提交请求格式无效。")
    message, digest, paths = payload.get("message"), payload.get("digest"), payload.get("paths")
    request_id = payload.get("requestId")
    if (not isinstance(message, str) or not 1 <= len(message.strip()) <= 120 or "\n" in message
            or not isinstance(digest, str) or not digest
            or paths is not None and (not isinstance(paths, list) or not paths
                or any(not isinstance(p, str) or not p for p in paths) or len(set(paths)) != len(paths))
            or request_id is not None and (not isinstance(request_id, str)
                or not re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", request_id))):
        raise c.WorkflowError("提交消息、文件选择或请求标识无效，请刷新后核对。")
    request = {"message": message.strip(), "digest": digest, "paths": sorted(paths) if paths is not None else None}
    fingerprint = _hash(request)
    request_id = request_id or "payload-" + fingerprint
    with c.LOCK:
        task = c.get_task_state_copy(task_id)
        if authorization and ((task.get('commitAuthorization') or {}).get('id') != authorization
                              or not (task.get('commitAuthorization') or {}).get('enabled')):
            raise c.WorkflowError('本轮提交授权已变化。')
        records = [state(task), *(task.get(FIELD + "History") or [])]
        for record in records:
            if record.get("requestId") == request_id:
                if record.get("payloadFingerprint") != fingerprint:
                    raise c.WorkflowError("同一提交请求标识不能用于不同的文件或消息。")
                return _view(record, c.now_iso())
        current = state(task)
        if current.get("status") in ACTIVE:
            if current.get("payloadFingerprint") == fingerprint:
                return _view(current, c.now_iso())
            raise c.WorkflowError("已有提交正在执行，请等待并核对该操作结果。")
        no_write_interruption = (current.get("status") == "interrupted"
            and current.get("phase") in {"queued", "validating"} and not current.get("mayHaveCreatedCommit")
            and not current.get("createdCommitId"))
        if (current.get("status") in {"interrupted", "needs_attention"}
                and not no_write_interruption and not _new_review(task, current)):
            raise c.WorkflowError("上次提交结果需要人工核对，不能自动再次执行 Git 提交。")
        c.ensure_task_open(task)
        c.ensure_flow_action_allowed(task, "commit")
        if (task.get("activeJob") or (task.get("git") or {}).get("committed")
                or c.SERVER_SHUTTING_DOWN.is_set() or c.checkout_execution_owner(task)):
            raise c.WorkflowError("任务正在执行、已提交或服务正在停止，不能启动提交。")
        now = c.now_iso()
        record = {"id": str(uuid.uuid4()), "requestId": request_id, "payloadFingerprint": fingerprint,
                  "request": request, "status": "queued", "phase": "queued", "phaseLabel": LABELS["queued"],
                  "summary": LABELS["queued"], "createdAt": now, "updatedAt": now, "error": "",
                  "commitId": "", "createdCommitId": "", "mayHaveCreatedCommit": False,
                  "businessReviewRunId": ((task.get("execution") or {}).get("commitBusinessRecheck") or {}).get("runId"),
                  "reviewRunId": ((task.get("execution") or {}).get("lastCodexRun") or {}).get("runId"),
                  "stages": [{"phase": "queued", "label": LABELS["queued"], "startedAt": now}]}
        if authorization:
            record['authorization'] = authorization
        with c.mutate_task(task_id) as live:
            if state(live):
                live.setdefault(FIELD + "History", []).append(copy.deepcopy(state(live)))
            live[FIELD] = record
        try:
            c.launch_job(task_id, JOB, lambda: run(c, task_id, record["id"]))
        except Exception as exc:
            _finish(c, task_id, record["id"], error=str(exc))
            with c.mutate_task(task_id) as live:
                thread = c.ACTIVE_THREADS.get(task_id)
                if (live.get("activeJob") == JOB and state(live).get("id") == record["id"]
                        and (thread is None or not thread.is_alive())):
                    live["activeJob"], live["jobState"] = None, "idle"
                    c.ACTIVE_THREADS.pop(task_id, None)
            raise
        return view(c, task_id, record["id"])


def reconcile(c, task_id, operation_id):
    """Explicit read-only Git observation; never commits or approves a gate."""
    with c.GIT_WRITE_LOCK, c.checkout_git_operation(task_id):
        task = c.get_task_state_copy(task_id)
        record = state(task)
        if (record.get("id") != operation_id or task.get("activeJob") or task.get("archivedAt")
                or record.get("status") not in {"interrupted", "needs_attention", "failed"}):
            raise c.WorkflowError("仅能核对当前空闲的失败或中断提交操作。")
        root = Path(task["worktree"]["path"])
        status = c.git_status(root)
        if c.unfinished_git_operation(root):
            raise c.WorkflowError("Git 操作尚未结束，请先处理工作区状态。")
        source = c.verification_results.source_fingerprint(root)
        proof = {"at": c.now_iso(), "head": status["head"], "digest": status["digest"], "sourceRevision": source}
        no_commit_phase = (record.get("phase") in {"queued", "validating", "staging"}
                           and not record.get("mayHaveCreatedCommit") and not record.get("createdCommitId"))
        known_created = record.get("createdCommitId") == status["head"]
        matches = False
        if (record.get("beforeHead") and record.get("sourceRevision") == source and not status["entries"]):
            parent = c.command_ok(["git", "rev-list", "--parents", "-n", "1", status["head"]], root).split()
            message = c.command_ok(["git", "show", "-s", "--format=%s", status["head"]], root)
            paths = c.command_ok(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "--no-renames",
                                  status["head"]], root).splitlines()
            matches = (parent == [status["head"], record["beforeHead"]]
                       and message.strip() == record["request"]["message"]
                       and set(paths) == set(record.get("reviewedPaths") or []))
        binding = task_binding(task)
        with c.mutate_task(task_id) as live:
            if state(live) != record or live.get("activeJob") or task_binding(live) != binding:
                raise c.WorkflowError("核对期间任务状态变化，未更新旧操作。")
            latest = c.git_status(root)
            if (any(latest.get(key) != status.get(key) for key in ("digest", "head", "branch", "entries"))
                    or c.verification_results.source_fingerprint(root) != source):
                raise c.WorkflowError("核对期间 Git 内容变化，未采用旧观察。")
            current = state(live)
            current.setdefault("reconciliationHistory", []).append(proof)
            current["updatedAt"] = c.now_iso()
            if no_commit_phase:
                # The durable phase proves this worker never entered commit;
                # HEAD equality alone would not prove that (external reset).
                current.update(status="failed", summary="已核对该操作尚未进入 Git 提交阶段；请刷新改动后显式重新提交。")
                proof["disposition"] = "before_commit_phase"
            elif matches or known_created:
                current.update(createdCommitId=status["head"], mayHaveCreatedCommit=True,
                    summary="已找到该操作的提交候选；请通过现有业务复核及确认提交入口完成登记，未批准验收。")
                proof["disposition"] = "commit_candidate"
                close_confirmed(live, status["head"], c.now_iso())
            else:
                current.update(status="needs_attention", summary="无法证明该写入操作的最终结果；保留原记录。请先核对 Git，或完成新一轮业务复核后显式提交。")
                proof["disposition"] = "unresolved"
            c.add_event(live, "已只读核对上次提交操作；未执行 Git 写入或批准人工验收。", "info")
    return view(c, task_id, operation_id)


def close_confirmed(task, commit_id, now):
    """A real confirmation may close only this operation's proven candidate."""
    record = state(task)
    if (record and record.get("createdCommitId") == commit_id and (task.get("git") or {}).get("committed")
            and (task.get("git") or {}).get("commitId") == commit_id):
        if record.get("error"):
            record.setdefault("errorHistory", []).append({"at": now, "error": record["error"]})
        record.update(status="succeeded", phase="complete", phaseLabel=LABELS["complete"], commitId=commit_id,
                      summary="已通过现有提交确认门禁登记该候选；未重新执行 Git 提交。", error="", updatedAt=now, finishedAt=now)


def recover(task, now):
    record = state(task)
    if record.get("status") not in ACTIVE:
        return False
    registered = (task.get("git") or {}).get("committed") and (task.get("git") or {}).get("commitId")
    if registered and registered == record.get("createdCommitId"):
        record.update(status="succeeded", phase="complete", phaseLabel=LABELS["complete"],
                      commitId=registered, summary="提交已登记；已恢复操作回执，未再次执行 Git。", error="")
    else:
        record.update(status="interrupted", summary="服务重启中断了提交；请核对当前 Git 及任务记录，不会自动重试。",
                      error="服务在提交操作期间重启；已有进度保留，未推断 Git 成功或失败。",
                      mayHaveCreatedCommit=bool(record.get("mayHaveCreatedCommit") or record.get("phase") in WRITE_PHASES))
    record.update(updatedAt=now, finishedAt=now)
    return True
