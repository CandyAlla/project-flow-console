"""Dispatch selected version requirements from the project worker, independently of open browsers."""
from __future__ import annotations

import copy
import logging
import os
from pathlib import Path
import re
import subprocess
import time
from datetime import datetime

import director_device_acceptance
import device_acceptance
import director_decision_revision
import director_handoff
import manager_delivery
from director_decisions import answered_dependency, covers_finding
from director_execution import ARCHIVED_DECISION_CHANGE, DISCUSSION_RULE_REVIEW, delivery_hold, overlap_commit
from task_manager import Manager, ManagerError, manager_root


def analysis_profile(profile, version):
    """Use the actual version checkout for dependency and overlap evidence when available."""
    repo = profile.get("repoRoot")
    if not repo:
        return profile
    try:
        result = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), "worktree", "list", "--porcelain", "-z"],
                                capture_output=True, timeout=15, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ManagerError("无法核对版本的代码工作树，等待 Git 仓库可用。") from exc
    branches = {f"refs/heads/{name}" for name in (version, "feature/" + version, "worktree/feature-" + version, "release/" + version)}
    matches = []
    for entry in os.fsdecode(result.stdout).split("\0\0"):
        fields = dict(field.split(" ", 1) for field in entry.split("\0") if " " in field)
        if "prunable" in entry.split("\0"):
            continue
        if fields.get("branch") in branches and "prunable" not in fields and Path(fields["worktree"]).is_dir():
            matches.append(fields)
    if len(matches) > 1:
        raise ManagerError("版本对应多个工作树，请先核对派发基准。")
    if matches:
        return {**profile, "repoRoot": matches[0]["worktree"],
                "dispatchBranch": matches[0]["branch"].removeprefix("refs/heads/")}
    return profile


def dispatch_baseline(profile, version):
    """Resolve a local version ref once. All workers admitted by the report use its saved commit."""
    profile = analysis_profile(profile, version)
    repo = profile.get("repoRoot")
    if not repo:
        raise ManagerError("项目代码目录不可用，无法确定派发版本。")
    branch = profile.get("dispatchBranch")
    try:
        if not branch:
            names = subprocess.run(["git", "-C", str(repo), "for-each-ref", "--format=%(refname:strip=2)", "refs/heads"],
                                   capture_output=True, check=True, text=True, timeout=15).stdout.splitlines()
            matches = set(names).intersection({version, f"feature/{version}", f"release/{version}", f"worktree/feature-{version}"})
            default = profile.get("defaultBaseBranch")
            if not matches and default in names and not any(
                    re.fullmatch(r"(?:(?:feature/|worktree/feature-|release/))?v?\d+\.\d+(?:[.-].*)?", name)
                    for name in names):
                matches = {default}
            if len(matches) != 1:
                raise ManagerError(f"无法唯一确定版本 {version} 的本地分支，请核对派发基准。")
            branch = matches.pop()
        commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"],
                                capture_output=True, text=True, check=True, timeout=15).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ManagerError("无法读取版本分支的提交，等待 Git 仓库可用。") from exc
    return {**profile, "dispatchBranch": branch}, commit


def _updated_since(timestamp, previous):
    try:
        # Controller task timestamps have second precision; include actions made
        # in the same second as the queue's millisecond-resolution receipt.
        task_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        recorded_time = datetime.fromisoformat(previous.replace("Z", "+00:00"))
        return task_time >= recorded_time.replace(microsecond=0)
    except (AttributeError, TypeError, ValueError):
        return False


def _device_result_due(task, item, observations):
    if not device_acceptance.enabled(task) or (task.get("verification") or {}).get("source") != "device_acceptance":
        return False
    if observations is None:
        return True
    # A busy peer may wake the version every five seconds. Keep the interval
    # for each stable receipt even while other requirements change.
    try:
        checked = datetime.fromisoformat(item["updatedAt"].replace("Z", "+00:00"))
        return (datetime.now(checked.tzinfo) - checked).total_seconds() >= 30
    except (KeyError, TypeError, ValueError):
        return True


def _planning(service, profile, catalog, version, authorized):
    profile, current_commit = dispatch_baseline(profile, version)
    analysis = service.get(profile["id"], version, catalog, profile)
    if analysis and analysis["status"] == "waiting_materials" and not analysis.get("stale"):
        return None, analysis["error"], analysis["runId"]
    pin = (analysis.get("codeContext") or {}).get("dispatchCommit") if analysis else None
    # A mutable checkout report may have included uncommitted files. It cannot
    # establish what a new task will see at an immutable Git commit.
    active = analysis and analysis["status"] in {"queued", "reading", "analyzing"}
    if not analysis or (not active and analysis["status"] != "cancelled" and (not pin or analysis.get("stale"))):
        if not authorized():
            return None, "版本托管已暂停或需求已移出队列。", (analysis or {}).get("runId", "")
        analysis = service.start(profile, catalog, version, dispatch_commit=current_commit)
    elif analysis.get("canRetryRejectedReport") and authorized():
        analysis = service.start(profile, catalog, version, rejected_run_id=analysis["runId"], authorized=authorized,
                                 dispatch_commit=pin)
    code = analysis.get("codeContext") or {}
    if analysis["status"] in {"completed", "partial"} and not analysis.get("stale"):
        if (not analysis.get("report") or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", code.get("dispatchCommit") or "")
                or code["dispatchCommit"] != code.get("commit")):
            return None, "派发报告缺少可核实的固定提交，请重新分析。", ""
        from director_analysis_evidence import requirement_handoffs
        return {**analysis["report"], "_dispatchCommit": code["dispatchCommit"],
                "_documentOwners": {row["id"]: row["requirementIds"] for row in analysis.get("documents", [])
                                    if row.get("id") and row.get("requirementIds") and not row.get("error")},
                "_requirementEvidence": requirement_handoffs(analysis)}, "", ""
    if analysis["status"] in {"error", "cancelled"}:
        return None, analysis.get("error") or "版本分析已停止，可在版本分析中重试。", analysis.get("runId", "")
    return None, "正在核对版本需求的依赖与代码交叉。", analysis.get("runId", "")


def _dispatch_order(requirements, report):
    order = {key: pos for pos, key in enumerate(key for batch in report.get("executionBatches", []) for key in batch)}
    return sorted(requirements, key=lambda key: order.get(key, len(order)))


def _external_commit(row):
    progress = row.get("progress") or {}
    if progress.get("status") == "completed":
        matches = re.findall(r"^交接提交[：:][ \t]*([a-f0-9]{40}|[a-f0-9]{64})[ \t]*$",
                             (progress.get("evidence") or "").strip(), re.MULTILINE)
        if len(matches) == 1:
            return matches[0]
    return ""


def _after(other, requirements, items, prerequisites, wait, *, require_code=False):
    """Hold until ``other`` is done, or return "" and remember the task whose output must be visible."""
    row = requirements[other]
    item = items.get(other, {})
    if item.get("deliveryHeld"):
        return wait + "「" + row["title"] + "」核对交付依据并完成验收。"
    shared = row.get("sharedDelivery") or {}
    if shared and shared.get("status") != "revoked":
        if shared.get("status") != "confirmed" or shared.get("accepted") is not True:
            return wait + "「" + row["title"] + "」单独核对共同交付的验收范围。"
        if shared["taskId"] not in prerequisites:
            prerequisites.append(shared["taskId"])
        return ""
    task_id = (row.get("binding") or {}).get("taskId") or item.get("taskId")
    if item.get("selected") and item["status"] != "completed":
        if item["status"] == "archived_unverified":
            return wait + "「" + row["title"] + "」补齐验收依据。该前置任务已归档。"
        return wait + "「" + row["title"] + "」完成验收。"
    if task_id:
        if task_id not in prerequisites:
            prerequisites.append(task_id)
        return ""
    if require_code:
        commit = _external_commit(row)
        if not commit:
            return wait + "「" + row["title"] + "」的代码成果。请关联已验收的执行任务，或将进度登记为已完成并在依据中单列“交接提交：完整 Git SHA”。"
        receipt = {"requirementId": other, "externalCommit": commit}
        if receipt not in prerequisites:
            prerequisites.append(receipt)
    else:
        progress = row.get("progress") or {}
        if progress.get("status") != "completed" or not (progress.get("evidence") or "").strip():
            return wait + "「" + row["title"] + "」的完成依据。"
    return ""


def _overlap_wait(peer):
    if peer.get("deliveryHeld"):
        return "核对当前提交与审查依据。"
    reason = peer.get("reason") or ""
    if peer.get("status") == "waiting":
        if reason.startswith("验收负责人处理仍未解决的真机失败项"):
            return "复测失败的真机用例，详情见该需求的验收记录。"
        if reason.startswith(("等待核对并提交当前实现", "受审改动待提交", "等待明确授权或手动提交当前实现", "提交负责人")):
            return "核对并提交当前实现。"
        if reason.startswith(("等待提交后绑定的目标平台真机验收结果", "整合负责人", "出包负责人", "验收负责人")):
            return "核对可交接的实现提交和独立审查结果。"
        if reason == "独立审查后等待实际人工验收记录。":
            return "完成人工验收。"
    if peer.get("status") == "blocked":
        # Detailed errors and question bodies belong to the original task.
        if reason == DISCUSSION_RULE_REVIEW:
            return "核对原规则或补充变更依据。"
        if reason.startswith("子模块") and "准备失败" in reason:
            return "核对子模块并重试创建工作树。"
        if reason.startswith("等待产品决定："):
            return "确认待定的产品问题。"
        if reason.startswith("方案仍有实施前阻塞："):
            return "解决方案中的实施前阻塞。"
        if reason == "缺少测试用例，请先补齐提交后的真机验收范围。":
            return "补齐真机验收用例。"
        return "解决当前阻塞，详情见该需求的执行记录。"
    return "结束当前开发。"


class _WaitTarget:
    """Track the gate that actually stopped dispatch. Titles need not be unique."""

    requirement_id = ""

    def on(self, key, reason):
        self.requirement_id = key
        return reason


def _saved_order(key, choice, requirements, items, prerequisites, title, wait):
    if choice.get("choice") == "hold":
        return "你选择了暂不派发：" + title
    order = choice.get("orderIds", [])
    if choice.get("choice") == "serial" and key in order:
        require_code = any(row.get("kind") == "code_overlap" for row in choice.get("findings", []))
        for other in order[:order.index(key)]:
            if other in requirements:
                reason = _after(other, requirements, items, prerequisites, "按你选定的顺序，等待", require_code=require_code)
                if reason:
                    return wait.on(other, reason)
    return ""


def _task_guidance(key, requirements, resolutions, publication, prerequisites=()):
    """Hand the worker only the decisions that apply to its own requirement."""
    scheduling = []
    for resolution in resolutions.values():
        ids = resolution["requirementIds"]
        if key not in ids:
            continue
        findings = resolution.get("findings", [])
        scheduling.append({"choice": resolution["choice"], "requirementIds": ids, "runId": resolution.get("runId", ""),
                           "orderIds": resolution["orderIds"], "note": resolution["note"],
                           "findings": findings})
    decisions = []
    for answer in publication["answers"].values():
        if key in answer["requirementIds"]:
            decisions.append({field: answer.get(field, "") for field in (
                "title", "scenario", "question", "choice", "answer", "consequence", "requirementIds")})
    materials = [row for row in prerequisites if isinstance(row, dict) and row.get("material")]
    share = requirements[key].get("sharedDelivery") or {}
    gaps = share.get("status") == "partial" and share.get("dispatchGaps")
    if not scheduling and not decisions and not materials and not gaps:
        requirement = requirements[key]
        # Keep the actual assignment even without a conflict agenda or usable code citations.
        version = requirement.get("version")
        if (requirement.get("projectId") == "jambus" and requirement.get("id") == key
                and isinstance(version, str) and version.strip() and version != "__unassigned__"):
            return {"requirementId": key, "version": version}
        return {}
    related = {i for row in [*scheduling, *decisions] for i in row["requirementIds"]}
    related.update(row["requirementId"] for row in materials)
    return {"requirementId": key, "version": requirements[key]["version"],
            "sourcePriority": requirements[key].get("priority", ""),
            "relatedRequirements": {i: requirements[i]["title"] for i in sorted(related) if i in requirements},
            "scheduling": scheduling, "decisions": decisions, **({"materials": materials} if materials else {}),
            **({"sharedDelivery": {field: share[field] for field in
               ("sourceRequirementId", "taskId", "ruleIds", "cases", "platforms", "scope", "gaps", "basis")}}
               if gaps else {}),
            "decisionRunId": publication["runId"] if decisions else ""}


def _shared_handoff(requirement, source):
    """The source still owns its commit and tests. Only start explicit gaps."""
    shared = requirement.get("sharedDelivery") or {}
    status = shared.get("status")
    if not status or status == "revoked":
        return "", None
    if status == "confirmed":
        return ("共同交付已单独核验，保留原任务关联。" if shared.get("accepted")
                else "已确认共同实现，等待本需求的逐项验收。"), None
    if status == "partial" and shared.get("dispatchGaps") and shared.get("gaps"):
        if (source.get("verification") or {}).get("approved") and not device_acceptance.unresolved_device_failures(source):
            return "", shared["taskId"]
        commit = overlap_commit(source)
        if commit and commit == shared["candidate"]["commit"]:
            return "", {"taskId": shared["taskId"], "commitId": commit}
        return "共同实现尚未满足代码交接条件，请核对审查、提交与真机失败项。", None
    return {"stale": "共同交付的材料或代码已变化，请重新核对范围。",
            "partial": "部分实现已覆盖，请确认剩余规则和派发范围。"}.get(status, "请核对共同交付关系后再派发。"), None


def _conditions(key, requirements, items, report, resolutions=None, *, first_dispatch=False, overlap_commits=None,
                publication=None, wait=None):
    """Return a hold or the prerequisite tasks and overlap commits the worker must check."""
    wait = wait or _WaitTarget()
    if key in report.get("cycleIds", []):
        return "需求存在循环依赖，请在版本分析中核对前置关系。", []
    prerequisites = []
    for edge in report.get("dependencies", []):
        if (edge["dependentId"] != key or edge["strength"] != "hard" or edge["certainty"] != "confirmed"):
            continue
        other = edge["prerequisiteId"]
        kind = edge.get("handoffKind", "implementation")
        if kind == "decision":
            question = (edge.get("handoffReference") or "").strip()
            if answered_dependency(report, edge, publication or {}):
                continue
            return f"等待产品在版本议题中确认并同步答案：{question or edge['reason']}", []
        if kind == "material":
            row = requirements[other]
            quote = edge.get("handoffReference")
            reference = next((ref for ref in edge.get("evidence", []) if quote and ref["quote"] == quote and (
                    ref["kind"] == "requirement" and ref["sourceId"] == other
                    or ref["kind"] == "document" and other in report.get("_documentOwners", {}).get(ref["sourceId"], []))), None)
            if reference:
                prerequisites.append({"requirementId": other, "material": quote, "source": reference["sourceId"],
                                      "url": row.get("prdUrl", "") if reference["kind"] == "document" else ""})
                continue
            return wait.on(other, f"等待「{row['title']}」的材料交接。请在前置需求或其 PRD 补齐所需正文，再重新分析版本。"), []
        peer = items.get(other, {})
        release = (items[key].get("commitReleases") or {}).get(other)
        if (release and peer.get("started") and peer.get("status") in {"waiting", "running"}
                and peer.get("taskId") == release["taskId"]):
            if (overlap_commits or {}).get(peer["taskId"]) == release["commitId"]:
                receipt = {"taskId": peer["taskId"], "commitId": release["commitId"]}
                if receipt not in prerequisites:
                    prerequisites.append(receipt)
                continue
            if (peer.get("reason") or "").startswith("验收负责人处理仍未解决的真机失败项"):
                return wait.on(other, f"等待前置需求「{requirements[other]['title']}」" + _overlap_wait(peer)), []
        reason = _after(other, requirements, items, prerequisites, "等待前置需求", require_code=True)
        if reason:
            return wait.on(other, reason), []
    for finding in report.get("findings", []):
        ids = finding["requirementIds"]
        if key not in ids or finding["certainty"] != "confirmed" or finding["kind"] not in {"rule_conflict", "code_overlap"}:
            continue
        choice = (resolutions or {}).get("|".join(sorted(ids))) or {}
        if choice:
            reason = _saved_order(key, choice, requirements, items, prerequisites, finding.get("title", "需求之间有交叉"), wait)
            if reason:
                return reason, []
            if not covers_finding(choice, finding):
                return "该排期尚未确认本次冲突或代码交叉，请在版本分析页重新选择：" + finding["title"], []
            continue
        if finding["kind"] == "rule_conflict":
            return "版本规则有冲突，请在版本分析页选择怎么排：" + finding["title"], []
        for other in ids:
            peer = items.get(other, {})
            if other != key and peer.get("deliveryHeld") and (first_dispatch or not items[key].get("started")):
                return wait.on(other, f"等待涉及同一段代码的需求「{requirements[other]['title']}」" + _overlap_wait(peer)), []
            if other != key and peer.get("started") and (first_dispatch or not items[key].get("started")):
                task_id = peer.get("taskId")
                commit = (overlap_commits or {}).get(task_id)
                if peer.get("status") in {"waiting", "running"} and commit:
                    receipt = {"taskId": task_id, "commitId": commit}
                    if task_id not in prerequisites and receipt not in prerequisites:
                        prerequisites.append(receipt)
                elif peer.get("status") != "completed":
                    return wait.on(other, f"等待涉及同一段代码的需求「{requirements[other]['title']}」" + _overlap_wait(peer)), []
                elif task_id and task_id not in prerequisites:
                    prerequisites.append(task_id)
    return "", prerequisites


def _refresh_external_receipts(prerequisites, requirements, items, wait):
    current = []
    for receipt in prerequisites:
        if isinstance(receipt, dict) and "externalCommit" in receipt:
            key = receipt["requirementId"]
            if key not in requirements:
                return "登记外部交接提交的前置需求已移出本版本，请核对交接范围。", []
            reason = _after(key, requirements, items, current, "等待前置需求", require_code=True)
            if reason:
                return wait.on(key, reason), []
        elif receipt not in current:
            current.append(receipt)
    return "", current


def _predecessor_change(controller, prerequisites, bindings, items, publication, wait):
    """A successor may be visited ahead of its predecessor in the same tick."""
    with controller.LOCK:
        for receipt in prerequisites:
            task_id = receipt.get("taskId") if isinstance(receipt, dict) else receipt
            if not task_id:
                continue
            task = controller.TASKS.get(task_id) or {}
            key = bindings.get(task_id) or task.get("directorRequirementId")
            label = task.get("title") or "前置任务"
            if items.get(key, {}).get("deliveryHeld"):
                return wait.on(key, f"前置需求「{label}」仍需核对当前交付依据。")
            if ((items.get(key) or {}).get("status") == "archived_unverified"
                    or task.get("archivedAt") and not (task.get("verification") or {}).get("approved")):
                return wait.on(key, f"前置需求「{label}」已归档，等待补齐验收依据。")
            decisions = [row for row in publication["answers"].values() if key in row["requirementIds"]]
            if "directorDecisionPending" in task or director_decision_revision.changed(
                    task.get("directorGuidance") or {}, {"decisions": decisions}):
                return wait.on(key, f"前置需求「{label}」的业务决定已变更，等待按新决定复核交付。")
    return ""


def dispatch_version(controller, store, manager, project, version, analysis_service, advance, observations=None):
    snapshot = store.state(project, version, include_prerequisites=True)
    if not snapshot["enabled"]:
        return
    items = {row["requirementId"]: row for row in snapshot["items"]}
    candidates = []
    completed_publication = None
    for key, item in items.items():
        if not item["selected"]:
            continue
        if item["status"] == "archived_unverified":
            with controller.LOCK:
                task = controller.TASKS.get(item["taskId"]) or {}
                stable = task.get("archivedAt") and not _updated_since(task.get("updatedAt"), item["updatedAt"])
                saved_guidance = task.get("directorGuidance") or {}
                pending_decision = "directorDecisionPending" in task
                device_recheck = (item["reason"] != ARCHIVED_DECISION_CHANGE
                                  and _device_result_due(task, item, observations))
            if stable and not device_recheck:
                if item["reason"] != ARCHIVED_DECISION_CHANGE:
                    continue
                if completed_publication is None:
                    completed_publication = store.publication(project, version)
                decisions = [row for row in completed_publication["answers"].values() if key in row["requirementIds"]]
                if pending_decision or director_decision_revision.changed(saved_guidance, {"decisions": decisions}):
                    continue
        if item["status"] == "completed":
            if completed_publication is None:
                completed_publication = store.publication(project, version)
            decisions = [row for row in completed_publication["answers"].values() if key in row["requirementIds"]]
            with controller.LOCK:
                task = controller.TASKS.get(item["taskId"]) or {}
                updated = task.get("updatedAt")
                pending_mode = director_device_acceptance.pending(controller, {"id": key}, task)
                changed = director_decision_revision.changed(task.get("directorGuidance") or {}, {"decisions": decisions})
                # Device approvals can depend on worktree evidence changed outside the controller.
                device_receipt = _device_result_due(task, item, observations)
            if not changed and not pending_mode and not device_receipt and not _updated_since(updated, item["updatedAt"]):
                continue
        candidates.append(key)
    if not candidates:
        return
    catalog = manager.state(project)
    revision = catalog["revision"]
    if observations is not None:
        # A stable queue waiting on a person or a model need not hash an entire
        # Unity checkout every five seconds. New selections and stage transitions
        # wake it immediately; disk-only changes are still rechecked periodically.
        with controller.LOCK:
            observed = []
            for key, item in items.items():
                task = controller.TASKS.get(item["taskId"]) or {}
                execution = task.get("execution") or {}
                observed.append((key, item["selected"], item["status"], item["taskId"], item["started"],
                                 task.get("stage"), task.get("activeJob"), execution.get("phase"),
                                 task.get("updatedAt") if not task.get("activeJob") else None))
        stamp = (revision, observed)
        last, checked = observations.get(version, (None, 0))
        now = time.monotonic()
        if stamp == last and now - checked < 30:
            return
        observations[version] = stamp, now
    requirements = {row["id"]: row for row in catalog["requirements"] if row.get("version") == version}
    candidates = [key for key in candidates if key in requirements]
    shared = {key: r["sharedDelivery"]["taskId"] for key, r in requirements.items()
              if r.get("sharedDelivery") and r["sharedDelivery"].get("status") != "revoked"}
    shared_handoffs = {}
    if shared:
        with controller.LOCK:
            sources = {i: copy.deepcopy(controller.TASKS.get(i) or {}) for i in set(shared.values())}
        manager_delivery.resolve(manager, project, requirements, repo_root=controller.PROJECT_PROFILE.get("repoRoot"),
                                 tasks=sources)
        shared_handoffs = {key: _shared_handoff(requirements[key], sources[identity])
                           for key, identity in shared.items()}
    from delivery_intake import pending
    for key in candidates:
        if not items[key]["started"] and not items[key]["taskId"] and pending(manager.root.parent.parent, project, key):
            shared_handoffs[key] = ("已有聊天成果待核对，请先关联任务补审或撤销接入。", None)
    # Check the actual task even when an old queue wait would prevent ever
    # reaching advance(). This lookup must not start a worker or change the
    # checkout. Keep the original dependency receipts for later admission.
    delivery_holds = {}
    for key in candidates:
        task_id = items[key]["taskId"]
        if not task_id:
            continue
        with controller.LOCK:
            task = controller.TASKS.get(task_id) or {}
            if task.get("stage") not in {"execute", "commit", "verify", "bugfix"}:
                continue
            task = copy.deepcopy(task)
        hold = delivery_hold(controller, task, version, items[key]["prerequisites"])
        if hold:
            delivery_holds[key] = hold
            items[key]["deliveryHeld"] = True
    held = {key for key, (reason, _) in shared_handoffs.items() if reason} | set(delivery_holds)
    admissions = {key for key in candidates if not items[key]["started"] and key not in held}
    # Before predecessor receipts were stored, recover the gates for an existing
    # checkout from a validated report. Post-implementation acceptance is local to its task.
    legacy = set()
    unconfirmed_bindings = set()
    with controller.LOCK:
        for key in candidates:
            item = items[key]
            if key not in held and item["started"] and item["prerequisites"] is None:
                task = controller.TASKS.get(item["taskId"]) or {}
                if task.get("stage") in {"discuss", "plan", "worktree", "execute"}:
                    if task.get("directorRequirementId") == key:
                        legacy.add(key)
                    else:
                        # Older workers marked an already-running manual binding
                        # as started even if they had only observed the job.
                        unconfirmed_bindings.add(key)
    admissions.update(unconfirmed_bindings)
    previous_report = None
    if legacy and len(requirements) > 1:
        try:
            previous_report = analysis_service().last_dispatch_report(project, version, catalog)
        except ManagerError:
            # The normal planning path records the current wait or a recoverable error.
            pass
        if previous_report is None:
            admissions.update(legacy)
    report, planning_reason, planning_run_id = {}, "", ""
    if admissions:
        def planning_authorized():
            current = store.state(project, version)
            return (not controller.SERVER_SHUTTING_DOWN.is_set() and current["enabled"]
                    and any(row["selected"] and row["requirementId"] in admissions for row in current["items"]))

        try:
            profile = {**controller.PROJECT_PROFILE, "id": project}
            if len(requirements) == 1:
                _, commit = dispatch_baseline(profile, version)
                report = {"_dispatchCommit": commit}
            else:
                report, planning_reason, planning_run_id = _planning(
                    analysis_service(), profile, catalog, version, planning_authorized)
        except ManagerError as exc:
            planning_reason = str(exc)
        report = report or {}
    resolutions = store.resolutions(project, version)
    publication = store.publication(project, version)
    bindings = {(row.get("binding") or {})["taskId"]: key for key, row in requirements.items()
                if (row.get("binding") or {}).get("taskId")}
    with controller.LOCK:
        in_development = {key for key in candidates if key not in held and items[key]["started"] and
                          (controller.TASKS.get(items[key]["taskId"]) or {}).get("stage") in {"discuss", "plan", "worktree", "execute", "commit"}}
    # Older queues saved [] even when an unbound predecessor with a manual
    # completion note had released a hard dependency. Recover only verifiable
    # relations for an existing checkout; let unrelated work keep its pinned base.
    unbound_completed = {key for key, row in requirements.items() if not row.get("binding")
                         and (row.get("progress") or {}).get("status") == "completed"}
    confirm_scopes = {key for choice in resolutions.values() if choice["choice"] != "hold" for key in choice["requirementIds"]}
    current_relations = report or previous_report or {}
    if (not current_relations and
            (in_development.intersection(confirm_scopes) or in_development and unbound_completed)):
        current_relations = analysis_service().last_dispatch_report(project, version, catalog) or {}
    adopted_gates = {"findings": [finding for finding in current_relations.get("findings", [])
                                  if "|".join(sorted(finding["requirementIds"])) in resolutions],
                     "dependencies": [edge for edge in current_relations.get("dependencies", [])
                                      if edge["prerequisiteId"] in unbound_completed],
                     "decisionBrief": current_relations.get("decisionBrief"),
                     "_documentOwners": current_relations.get("_documentOwners", {})}
    overlap_commits = {}
    if (any(items[key].get("commitReleases") for key in admissions | legacy)
            or any(f.get("kind") == "code_overlap" for plan in (report, previous_report or {})
                   for f in plan.get("findings", []))):
        with controller.LOCK:
            for item in items.values():
                task_id = item["taskId"]
                if item["started"] and task_id and not item.get("deliveryHeld"):
                    commit = overlap_commit(controller.TASKS.get(task_id) or {})
                    if commit:
                        overlap_commits[task_id] = commit
    # Publish real stages before checking whether newly admitted peers may start.
    ordered = [key for key in candidates if key not in admissions]
    ordered += _dispatch_order([key for key in candidates if key in admissions], report)
    for key in ordered:
        if controller.SERVER_SHUTTING_DOWN.is_set():
            break
        item = items[key]
        requirement = requirements[key]
        analysis_run_id = ""
        wait = _WaitTarget()
        receipt = None
        if key in admissions:
            reason, prerequisites = _conditions(key, requirements, items, report, resolutions,
                                                first_dispatch=key in unconfirmed_bindings, overlap_commits=overlap_commits,
                                                publication=publication, wait=wait)
            if planning_reason:
                reason, analysis_run_id = planning_reason, planning_run_id
            elif not reason:
                receipt = prerequisites
        else:
            reason = ""
            prerequisites = list(item["prerequisites"] or [])
            if key in legacy:
                reason, prerequisites = _conditions(key, requirements, items, previous_report or {}, resolutions,
                                                    overlap_commits=overlap_commits, publication=publication, wait=wait)
                if not reason:
                    receipt = prerequisites
            elif key in in_development and (adopted_gates["dependencies"] or adopted_gates["findings"]):
                reason, verified = _conditions(key, requirements, items, adopted_gates, resolutions, publication=publication, wait=wait)
                for predecessor in verified:
                    if predecessor not in prerequisites:
                        prerequisites.append(predecessor)
        shared_reason, shared_receipt = shared_handoffs.get(key, ("", None))
        hold = delivery_holds.get(key)
        if hold:
            reason, analysis_run_id, receipt = hold[1], "", None
        elif shared_reason:
            reason, analysis_run_id, receipt = shared_reason, "", None
        elif shared_receipt and shared_receipt not in prerequisites:
            prerequisites.append(shared_receipt)
        if not reason:
            for choice in resolutions.values():
                if key in choice["requirementIds"]:
                    reason = _saved_order(key, choice, requirements, items, prerequisites, requirement["title"], wait)
                    if reason:
                        break
        if not reason and (key in admissions or key in in_development):
            reason, prerequisites = _refresh_external_receipts(prerequisites, requirements, items, wait)
            if not reason:
                reason = _predecessor_change(controller, prerequisites, bindings, items, publication, wait)
        live_activity = None
        pending_mode = False
        delivery_notice = None
        if reason and item.get("taskId"):
            from director_execution import active_job_status, archived_status
            archived = None
            with controller.LOCK:
                live = controller.TASKS.get(item["taskId"]) or {}
                if live.get("activeJob") or live.get("jobState") in {"running", "queued"}:
                    live_activity = active_job_status(live)
                elif live.get("archivedAt") and item["started"]:
                    archived = controller.get_task_state_copy(item["taskId"])
                elif hold:
                    guidance = _task_guidance(key, requirements, resolutions, publication, prerequisites)
                    if director_decision_revision.needs_delivery_notice(live, guidance):
                        delivery_notice = guidance
                else:
                    pending_mode = director_device_acceptance.pending(controller, requirement, live)
            if archived:
                guidance = _task_guidance(key, requirements, resolutions, publication, prerequisites)
                live_activity = archived_status(controller, archived, guidance)
            if live_activity:
                reason, analysis_run_id = "", ""
        wait_status = hold[0] if hold else "waiting"
        wait_for_id = wait.requirement_id
        if (not reason or hold or shared_reason or key in admissions and planning_reason
                or wait_for_id == key or wait_for_id not in requirements):
            wait_for_id = ""
        if (reason and not pending_mode and delivery_notice is None and item["status"] == wait_status
                and item["reason"] == reason and item["analysisRunId"] == analysis_run_id
                and item.get("waitForRequirementId", "") == wait_for_id):
            continue
        lease = store.claim(project, version, key, revisit_completed=item["status"] == "completed",
                            expected_revision=revision)
        if not lease:
            continue
        task_id = ""
        try:
            def authorized():
                return (not controller.SERVER_SHUTTING_DOWN.is_set()
                        and (lease["bound"] or not pending(manager.root.parent.parent, project, key))
                        and store.still_authorized(project, version, key, lease["token"], expected_revision=revision))

            if live_activity:
                # A manually linked running job can be observed before its first
                # director dispatch. Observation alone does not admit its next step.
                status, reason = live_activity
            elif reason:
                status = wait_status
                if delivery_notice is not None and lease["bound"]:
                    director_decision_revision.notify_delivery(controller, lease["taskId"], key,
                                                               delivery_notice, authorized)
                    status, reason = "waiting", director_decision_revision.DELIVERY_WAIT
                if pending_mode and lease["bound"]:
                    director_device_acceptance.adopt(controller, requirement, lease["taskId"], authorized)
            else:
                with store.keep_claim(project, version, key, lease["token"]):
                    if key in legacy:
                        predecessor = director_handoff.recorded_predecessor(controller, lease["taskId"])
                        if predecessor and predecessor not in prerequisites:
                            prerequisites.append(predecessor)
                    options = {}
                    if (not lease["started"] or key in unconfirmed_bindings) and report.get("_dispatchCommit"):
                        options["dispatch_commit"] = report["_dispatchCommit"]
                    guidance = _task_guidance(key, requirements, resolutions, publication, prerequisites)
                    routed = {**requirement, "directorGuidance": guidance}
                    if shared_receipt:
                        coverage = requirement["sharedDelivery"]
                        routed["description"] = ("本次仅实施剩余工作：" + coverage["gaps"] +
                            "\n以下已覆盖范围仅作交叉回归，不重复实施：" + coverage["scope"] +
                            "\n原需求用于核对上下文：" + (requirement.get("description") or ""))
                    if key in report.get("_requirementEvidence", {}):
                        routed["directorAnalysisEvidence"] = report["_requirementEvidence"][key]
                    result = advance(controller, routed, lease["taskId"], create=not lease["bound"],
                                     version=version, prerequisites=prerequisites, authorized=authorized, **options)
                status, reason = result["status"], result["reason"]
                if result["exists"] and result.get("admitted", True):
                    task_id = result["taskId"]
        except (controller.WorkflowError, OSError, ValueError) as exc:
            status, reason = "blocked", controller.safe_log(str(exc), 1000) or "任务执行暂时不可用。"
        except Exception:
            logging.exception("Director could not advance requirement %s", key)
            status, reason = "blocked", "调度未能读取执行现场，已保留任务并等待重试。"
        if store.finish(project, version, key, lease["token"], status, reason,
                        task_id=task_id, analysis_run_id=analysis_run_id, prerequisites=receipt,
                        wait_for_id=wait_for_id):
            item.update(status=status, reason=reason)
            if task_id:
                item.update(taskId=task_id, started=True)
                if not lease["bound"]:
                    revision += 1


def observe(controller, stop):
    from director_execution import advance
    from director_store import DirectorStore, active_versions
    from task_manager_analysis import get_service

    root = manager_root(controller.RUNTIME_BASE)
    store = manager = None
    observations = {}
    def analysis_service():
        return get_service(root, controller.RUNTIME_BASE, slot_dir=controller.GLOBAL_SLOT_DIR,
                           max_jobs=controller.GLOBAL_CONCURRENT_JOBS)

    while not stop.wait(5):
        try:
            versions = active_versions(root, controller.PROJECT_ID)
            for version in observations.keys() - {v for _, v in versions}:
                del observations[version]
            if versions and store is None:
                store, manager = DirectorStore(root), Manager(root)
            for project, version in versions:
                if stop.is_set():
                    return
                try:
                    dispatch_version(controller, store, manager, project, version, analysis_service, advance, observations)
                except Exception:
                    logging.exception("Director could not read queue for %s/%s", project, version)
        except Exception:
            logging.exception("Director could not read enabled versions")


def wake_project_workers(runtime_base, workers, stop):
    """The hub starts only workers with an enabled director, including after a hub restart."""
    from director_store import active_versions

    while not stop.wait(3):
        try:
            for project in {p for p, _ in active_versions(manager_root(runtime_base))}:
                if stop.is_set():
                    return
                try:
                    workers.ensure(project)
                except (ValueError, OSError, RuntimeError) as exc:
                    logging.warning("Director worker %s unavailable: %s", project, exc)
        except Exception:
            logging.exception("Director could not restore enabled project workers")
