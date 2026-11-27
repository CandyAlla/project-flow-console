"""Dispatch selected version requirements from the project worker, independently of open browsers."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import subprocess
import time
from datetime import datetime

import director_device_acceptance
import director_handoff
from director_execution import overlap_commit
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


def _planning(service, profile, catalog, version, authorized):
    profile, current_commit = dispatch_baseline(profile, version)
    analysis = service.get(profile["id"], version, catalog, profile)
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
        return {**analysis["report"], "_dispatchCommit": code["dispatchCommit"]}, "", ""
    if analysis["status"] in {"error", "cancelled"}:
        return None, analysis.get("error") or "版本分析已停止，可在版本分析中重试。", analysis.get("runId", "")
    return None, "正在核对版本需求的依赖与代码交叉。", analysis.get("runId", "")


def _dispatch_order(requirements, report):
    order = {key: pos for pos, key in enumerate(key for batch in report.get("executionBatches", []) for key in batch)}
    return sorted(requirements, key=lambda key: order.get(key, len(order)))


def _after(other, requirements, items, prerequisites, wait):
    """Hold until ``other`` is done, or return "" and remember the task whose output must be visible."""
    row = requirements[other]
    item = items.get(other, {})
    task_id = (row.get("binding") or {}).get("taskId") or item.get("taskId")
    if item.get("selected") and item["status"] != "completed":
        return wait + "「" + row["title"] + "」完成验收。"
    if task_id:
        if task_id not in prerequisites:
            prerequisites.append(task_id)
        return ""
    progress = row.get("progress") or {}
    if progress.get("status") != "completed" or not (progress.get("evidence") or "").strip():
        return wait + "「" + row["title"] + "」的完成依据。"
    return ""


def _overlap_wait(peer):
    reason = peer.get("reason") or ""
    if peer.get("status") == "waiting":
        if reason.startswith("等待核对并提交当前实现"):
            return "核对并提交当前实现。"
        if reason.startswith("等待提交后绑定的目标平台真机验收结果"):
            return "核对可交接的实现提交和独立审查结果。"
        if reason == "独立审查后等待实际人工验收记录。":
            return "完成人工验收。"
    if peer.get("status") == "blocked":
        # Detailed errors and question bodies belong to the original task.
        if reason.startswith("等待产品决定："):
            return "确认待定的产品问题。"
        if reason.startswith("方案仍有实施前阻塞："):
            return "解决方案中的实施前阻塞。"
        if reason == "缺少测试用例，请先补齐提交后的真机验收范围。":
            return "补齐真机验收用例。"
        return "解决当前阻塞，详情见该需求的执行记录。"
    return "结束当前开发。"


def _saved_order(key, choice, requirements, items, prerequisites, title):
    if choice.get("choice") == "hold":
        return "你选择了暂不派发：" + title
    order = choice.get("orderIds", [])
    if choice.get("choice") == "serial" and key in order:
        for other in order[:order.index(key)]:
            if other in requirements:
                reason = _after(other, requirements, items, prerequisites, "按你选定的顺序，等待")
                if reason:
                    return reason
    return ""


def _conditions(key, requirements, items, report, resolutions=None, *, first_dispatch=False, overlap_commits=None):
    """Return a hold or the prerequisite tasks and overlap commits the worker must check."""
    if key in report.get("cycleIds", []):
        return "需求存在循环依赖，请在版本分析中核对前置关系。", []
    prerequisites = []
    for edge in report.get("dependencies", []):
        if (edge["dependentId"] != key or edge["strength"] != "hard" or edge["certainty"] != "confirmed"):
            continue
        other = edge["prerequisiteId"]
        peer = items.get(other, {})
        release = (items[key].get("commitReleases") or {}).get(other)
        if (release and peer.get("started") and peer.get("status") in {"waiting", "running"}
                and peer.get("taskId") == release["taskId"]
                and (overlap_commits or {}).get(peer["taskId"]) == release["commitId"]):
            receipt = {"taskId": peer["taskId"], "commitId": release["commitId"]}
            if receipt not in prerequisites:
                prerequisites.append(receipt)
            continue
        reason = _after(other, requirements, items, prerequisites, "等待前置需求")
        if reason:
            return reason, []
    for finding in report.get("findings", []):
        ids = finding["requirementIds"]
        if key not in ids or finding["certainty"] != "confirmed" or finding["kind"] not in {"rule_conflict", "code_overlap"}:
            continue
        # The user's saved choice for this exact set of requirements overrides the default handling.
        choice = (resolutions or {}).get("|".join(sorted(ids))) or {}
        if choice:
            reason = _saved_order(key, choice, requirements, items, prerequisites, finding.get("title", "需求之间有交叉"))
            if reason:
                return reason, []
            continue
        if finding["kind"] == "rule_conflict":
            return "版本规则有冲突，请在版本分析页选择怎么排：" + finding["title"], []
        for other in ids:
            peer = items.get(other, {})
            if other != key and peer.get("started") and (first_dispatch or not items[key].get("started")):
                task_id = peer.get("taskId")
                commit = (overlap_commits or {}).get(task_id)
                if peer.get("status") in {"waiting", "running"} and commit:
                    receipt = {"taskId": task_id, "commitId": commit}
                    if task_id not in prerequisites and receipt not in prerequisites:
                        prerequisites.append(receipt)
                elif peer.get("status") != "completed":
                    return f"等待涉及同一段代码的需求「{requirements[other]['title']}」" + _overlap_wait(peer), []
                elif task_id and task_id not in prerequisites:
                    prerequisites.append(task_id)
    return "", prerequisites


def dispatch_version(controller, store, manager, project, version, analysis_service, advance, observations=None):
    snapshot = store.state(project, version, include_prerequisites=True)
    if not snapshot["enabled"]:
        return
    items = {row["requirementId"]: row for row in snapshot["items"]}
    candidates = []
    for key, item in items.items():
        if not item["selected"]:
            continue
        if item["status"] == "completed":
            with controller.LOCK:
                task = controller.TASKS.get(item["taskId"]) or {}
                updated = task.get("updatedAt")
                pending_mode = director_device_acceptance.pending(controller, {"id": key}, task)
            if not pending_mode and not _updated_since(updated, item["updatedAt"]):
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
    admissions = {key for key in candidates if not items[key]["started"]}
    # Before predecessor receipts were stored, recover the gates for an existing
    # checkout from a validated report. Post-implementation acceptance is local to its task.
    legacy = set()
    unconfirmed_bindings = set()
    with controller.LOCK:
        for key in candidates:
            item = items[key]
            if item["started"] and item["prerequisites"] is None:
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
    overlap_commits = {}
    if (any(items[key].get("commitReleases") for key in admissions | legacy)
            or any(f.get("kind") == "code_overlap" for plan in (report, previous_report or {})
                   for f in plan.get("findings", []))):
        with controller.LOCK:
            for item in items.values():
                task_id = item["taskId"]
                if item["started"] and task_id:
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
        receipt = None
        if key in admissions:
            reason, prerequisites = _conditions(key, requirements, items, report, resolutions,
                                                first_dispatch=key in unconfirmed_bindings, overlap_commits=overlap_commits)
            if planning_reason:
                reason, analysis_run_id = planning_reason, planning_run_id
            elif not reason:
                receipt = prerequisites
        else:
            reason = ""
            prerequisites = list(item["prerequisites"] or [])
            if key in legacy:
                reason, prerequisites = _conditions(key, requirements, items, previous_report or {}, resolutions,
                                                    overlap_commits=overlap_commits)
                if not reason:
                    receipt = prerequisites
        if not reason:
            for choice in resolutions.values():
                if key in choice["requirementIds"]:
                    reason = _saved_order(key, choice, requirements, items, prerequisites, requirement["title"])
                    if reason:
                        break
        live_activity = None
        pending_mode = False
        if reason and item.get("taskId"):
            from director_execution import active_job_status
            with controller.LOCK:
                live = controller.TASKS.get(item["taskId"]) or {}
                if live.get("activeJob") or live.get("jobState") in {"running", "queued"}:
                    live_activity = active_job_status(live)
                else:
                    pending_mode = director_device_acceptance.pending(controller, requirement, live)
            if live_activity:
                reason, analysis_run_id = "", ""
        if (reason and not pending_mode and item["status"] == "waiting"
                and item["reason"] == reason and item["analysisRunId"] == analysis_run_id):
            continue
        lease = store.claim(project, version, key, revisit_completed=item["status"] == "completed",
                            expected_revision=revision)
        if not lease:
            continue
        task_id = ""
        try:
            def authorized():
                return (not controller.SERVER_SHUTTING_DOWN.is_set()
                        and store.still_authorized(project, version, key, lease["token"], expected_revision=revision))

            if live_activity:
                # A manually linked running job can be observed before its first
                # director dispatch. Observation alone does not admit its next step.
                status, reason = live_activity
            elif reason:
                status = "waiting"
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
                    result = advance(controller, requirement, lease["taskId"], create=not lease["bound"],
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
                        task_id=task_id, analysis_run_id=analysis_run_id, prerequisites=receipt):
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
