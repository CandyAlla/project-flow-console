"""Use a real temporary Git worktree; only the model transport is simulated."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import unittest
from unittest import mock

import test_external_chain_review as fixtures


server = fixtures.server


class HandoffTests(unittest.TestCase):
    for name in ("setUp", "transport", "git", "ready", "report", "recorded_models"):
        locals()[name] = getattr(fixtures.ExternalChainTests, name)

    def seed(self, *, registered=False):
        tid = self.ready()
        task = server.TASKS[tid]
        base = server.command_ok(["git", "rev-parse", "HEAD~2"], self.repo)
        task["worktree"]["preparedCommit"] = base
        task["stage"] = "verify" if registered else "execute"
        task["execution"].update(status="interrupted", phase="stopping", review=None,
                                 automaticRecovery={"enabled": False, "status": "paused"},
                                 completionBlockers=["原规则核对中断"])
        if registered:
            previous = server.command_ok(["git", "rev-parse", "HEAD~1"], self.repo)
            task["git"].update(committed=True, commitSource="controller", commitId=previous)
            task["userCommitOverride"] = {"id": "original", "status": "active"}
            task["deviceAcceptance"] = {"status": "waiting_build", "runs": []}
            task["execution"]["previousReview"] = {"verdict": "needs_fix", "findings": [{
                "severity": "P2", "title": "Old implementation defect", "file": str(self.repo / self.fixture.code_path),
                "line": 1, "detail": "Verify the earlier branch is safe."}]}
        return tid

    def preview(self, tid):
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.path = f"/api/tasks/{tid}/handoff-review"
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.do_GET()
        self.fixture.assert_post_ok(handler)
        return handler.send_json.call_args[0][0]["candidate"]

    def run_review(self, tid, packet, *, tweak=None, checks=None, action="review"):
        def reviewed(task_id, prompt):
            r = server.TASKS[task_id]["execution"]["commitBusinessRecheck"]
            output = self.fixture.review_result(task_id, prompt)
            output["external_chain_review"] = {
                "request_id": r["runId"], "digest": r["externalChain"]["digest"], "chain_impact": "Task paths verified",
                "impacts": [{"path": p, "impact": "approved change", "evidence": f"{p}:1"} for p in packet["paths"]],
                "resolutions": [{"id": row["id"], "resolved": True, "evidence": "Feature.cs:1, verified"}
                                for row in r["externalChain"]["handoffBlockers"]]}
            if tweak:
                tweak(output)
            return output

        with self.transport({"commitBusinessChecks": checks or self.report, "review": reviewed}) as state:
            response = self.fixture.post(tid, "handoff-review", {"action": action, "digest": packet["digest"],
                                                                 "head": packet["head"]})
            self.fixture.assert_post_ok(response)
            # This worker re-observes the checkout, rules and command
            # receipts at both model boundaries, as in the chain fixtures.
            for worker in state["threads"]:
                worker.join(timeout=90)
                self.assertFalse(worker.is_alive(), "Handoff review did not finish")
        return server.TASKS[tid]["execution"]["commitBusinessRecheck"]

    def register(self, tid, candidate, **extra):
        return self.fixture.post(tid, "handoff-review", {"action": "register", "head": candidate["head"],
                                                         "digest": candidate["digest"],
                                                         "reviewRunId": candidate["reviewRunId"], **extra})

    def test_retry_invalid_review_only_keeps_verified_checks_on_identical_inputs(self):
        tid = self.seed()
        failed = self.run_review(tid, self.preview(tid), tweak=lambda output:
                                 output["external_chain_review"].update(request_id="wrong-id"))
        self.assertEqual((failed["status"], failed["phase"]), ("error", "review"))
        packet = self.preview(tid)
        self.assertFalse(packet["canRegister"])
        schema = server.external_chain_review.schema({"properties": {}, "required": []},
                                                    failed["externalChain"], request_id=failed["runId"])
        binding = schema["properties"]["external_chain_review"]["properties"]
        self.assertEqual(binding["request_id"]["enum"], [failed["runId"]])
        self.assertEqual(binding["digest"]["enum"], [failed["externalChain"]["digest"]])
        for target, change in [(failed["checksRun"], {"commandExecutions": []}),
                               (failed, {"basis": {}}), (failed, {"status": "needs_attention"}),
                               (failed["review"], {"findings": [{"severity": "P1"}]})]:
            with mock.patch.dict(target, change):
                body = {"action": "retryReview", "head": packet["head"], "digest": self.preview(tid)["digest"]}
                self.assertTrue(self.fixture.post(tid, "handoff-review", body).send_error_json.called)
        result = self.run_review(tid, packet, action="retryReview",
                                 checks=lambda *_: self.fail("unexpected second business run"))
        self.assertTrue(result.get("pendingRegistration"), result.get("error"))
        self.assertEqual(result["retryOf"], failed["runId"])
        self.assertEqual(result["checksRun"], failed["checksRun"])
        self.assertNotEqual(result["runId"], failed["runId"])
        self.assertNotEqual(result["reviewRun"]["threadId"], failed["reviewRun"]["threadId"])
        self.fixture.assert_post_ok(self.register(tid, self.preview(tid)))
        self.assertFalse(server.TASKS[tid]["verification"]["approved"])

    def exercise(self, registered):
        tid = self.seed(registered=registered)
        before = copy.deepcopy(server.TASKS[tid])
        packet = self.preview(tid)
        self.assertEqual(before, server.TASKS[tid])
        self.assertEqual(packet["registered"], registered)
        self.assertFalse(packet["canRegister"])
        self.assertTrue(self.register(tid, packet, reviewRunId="invented").send_error_json.called)
        record = self.run_review(tid, packet)
        self.assertEqual(record["status"], "complete", record.get("error"))
        self.assertTrue(record["pendingRegistration"])
        for key in ["stage", "git", "verification"]:
            self.assertEqual(server.TASKS[tid][key], before[key])
        self.assertEqual(server.TASKS[tid]["execution"]["completionBlockers"], ["原规则核对中断"])
        preview = self.preview(tid)
        self.assertTrue(preview["canRegister"])
        with mock.patch.dict(record["checksRun"], {"commandExecutions": []}):
            self.assertTrue(self.register(tid, preview).send_error_json.called)
        with mock.patch.dict(record["reviewRun"], {"externalPatchReads": []}):
            self.assertFalse(server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)["canRegister"])
        self.assertTrue(self.fixture.post(tid, "handoff-review", {"action": "review", **packet}).send_error_json.called)
        self.assertTrue(self.register(tid, preview, reviewRunId="expired").send_error_json.called)
        self.fixture.assert_post_ok(self.register(tid, preview))
        task = server.get_task_state_copy(tid)
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["execution"]["status"], "complete")
        self.assertEqual(task["execution"]["automaticRecovery"], before["execution"]["automaticRecovery"])
        receipt = task["execution"]["commitBusinessRecheck"]
        self.assertFalse(receipt["pendingRegistration"])
        self.assertEqual(receipt["previousExecution"]["completionBlockers"], ["原规则核对中断"])
        self.assertEqual(receipt["previousGit"], before["git"])
        self.assertEqual(task["git"]["commitId"], packet["head"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["deviceAcceptance"]["runs"])
        self.assertEqual(task["deviceAcceptance"]["status"], "waiting_build")
        self.assertTrue(self.register(tid, preview).send_error_json.called)
        server.device_acceptance.require_startable(server.DEVICE_CONTROLLER, task, {"commitId": packet["head"]})
        self.assertFalse(server.task_queue.has_execution_blockers(task))
        self.assertTrue(server.commit_business_recheck.current(server.DEVICE_CONTROLLER, server.get_task_copy(tid)))
        if registered:
            self.assertEqual(task["userCommitOverride"], before["userCommitOverride"])
            self.assertEqual(len(task["execution"]["review"]["finding_resolutions"]), 1)
            self.assertEqual(task["deviceAcceptance"]["commitHistory"][-1]["from"], before["git"]["commitId"])

    def test_interrupted_unregistered_worktree(self):
        self.exercise(False)

    def test_post_commit_override_stale_head_requires_new_review(self):
        self.exercise(True)

    def test_manual_handoff_keeps_approval_separate_and_requires_the_reviewed_checkout(self):
        tid = self.seed()
        task = server.TASKS[tid]
        task["acceptanceMode"] = server.device_acceptance.MANUAL
        task["verification"].update(checks=[True], note="earlier checks")
        previous = copy.deepcopy(task["verification"])
        with mock.patch.dict(task, {"stage": "verify"}):
            self.assertFalse(self.preview(tid)["registered"])
        reviewed = self.run_review(tid, self.preview(tid))
        self.assertTrue(reviewed.get("pendingRegistration"), reviewed.get("error"))
        self.assertEqual(task["verification"], previous)
        self.fixture.assert_post_ok(self.register(tid, self.preview(tid)))
        saved = server.get_task_state_copy(tid)
        self.assertEqual(saved["stage"], "verify")
        self.assertEqual(saved["acceptanceMode"], server.device_acceptance.MANUAL)
        self.assertEqual(saved["git"]["commitSource"], "manual")
        self.assertEqual(saved["execution"]["commitBusinessRecheck"]["previousVerification"], previous)
        self.assertFalse(saved["verification"]["approved"])
        self.assertFalse(saved["verification"]["checks"])
        self.assertEqual(server.task_queue.queue_state(saved), "pendingTesting")
        self.assertTrue(self.preview(tid)["registered"])
        count = len(saved["execution"]["result"]["manual_cases"])
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(tid, [False] * count, "unchecked")
        path = self.repo / self.fixture.code_path
        original = path.read_bytes()
        path.write_text("dirty after independent review")
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(tid, [True] * count, "stale")
        self.assertFalse(server.TASKS[tid]["verification"]["approved"])
        path.write_bytes(original)
        server.approve_manual_verification(tid, [True] * count, "each required case confirmed")
        accepted = server.get_task_state_copy(tid)
        self.assertTrue(accepted["verification"]["approved"])
        self.assertEqual(accepted["stage"], "bugfix")
        self.assertTrue(server.commit_business_recheck.current(server.DEVICE_CONTROLLER, accepted))
        with self.assertRaises(server.WorkflowError):
            server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)

    def test_manual_handoff_records_only_the_target_branch_merge_of_the_reviewed_head(self):
        tid = self.seed()
        task = server.TASKS[tid]
        task.update(stage="verify", acceptanceMode=server.device_acceptance.MANUAL)
        cases = copy.deepcopy(task["execution"]["result"]["manual_cases"])
        packet = self.preview(tid)
        head = packet["head"]

        def target_git(*args):
            return server.command_ok(["git", *args], self.fixture.root / "repo")

        def merge(commit, message):
            target_git("merge", "--no-ff", "-m", message, commit)
            return target_git("rev-parse", "HEAD")

        # Both branches merge the task. The staging merge is reachable from main
        # only via a second parent, so an ancestry check alone would accept it.
        target_git("switch", "-c", "staging")
        staging = merge(head, "Merge task into staging")
        target_git("switch", "main")
        earlier = merge(head + "^", "Merge earlier task revision")
        merged = merge(head, "Merge final task revision")
        merge("staging", "Bring staging history into main")

        reviewed = self.run_review(tid, packet)
        self.assertTrue(reviewed.get("pendingRegistration"), reviewed.get("error"))
        preview = self.preview(tid)
        self.assertTrue(preview["canRegister"])
        before = server.get_task_state_copy(tid)
        for branch, commit in (("staging", merged), ("main", staging), ("main", earlier)):
            with self.subTest(branch=branch, commit=commit):
                refused = self.register(tid, preview, localMerge={"branch": branch, "commitId": commit})
                self.assertTrue(refused.send_error_json.called)
                self.assertEqual(server.get_task_state_copy(tid), before)

        self.fixture.assert_post_ok(self.register(tid, preview, localMerge={"branch": "main", "commitId": merged}))
        saved = server.get_task_state_copy(tid)
        receipt = saved["execution"]["commitBusinessRecheck"]["localMerge"]
        self.assertEqual(receipt["branch"], "main")
        self.assertEqual(receipt["commitId"], merged)
        self.assertEqual(receipt["taskCommitId"], head)
        self.assertEqual(receipt["firstParent"], earlier)
        self.assertTrue(any(merged in row["message"] and "main" in row["message"] for row in saved["events"]))
        self.assertEqual(saved["git"]["commitId"], head)
        self.assertEqual(saved["git"]["commitSource"], "manual")
        self.assertEqual(saved["stage"], "verify")
        self.assertEqual(saved["acceptanceMode"], server.device_acceptance.MANUAL)
        self.assertEqual(saved["execution"]["result"]["manual_cases"], cases)
        self.assertFalse(saved["verification"]["approved"])
        self.assertFalse(any(saved["verification"]["checks"]))
        self.assertEqual(server.task_queue.queue_state(saved), "pendingTesting")
        self.assertTrue(server.commit_business_recheck.current(server.DEVICE_CONTROLLER, saved))

    def test_multi_command_check_needs_one_matching_execution(self):
        tid = self.seed()
        command = "python3 Tools/verify_counter.py\npython3 Tools/verify_cases.py"
        original = server.TASKS[tid]["execution"]["result"]["verification"]
        next(row for row in original if row["check_id"] == "experiment.counter")["command"] = command

        def checks(task_id, prompt):
            self.assertIn("保留原换行、参数和顺序", prompt)
            self.assertIn("一次工具调用完整执行", prompt)
            report = self.report(task_id)
            report["verification"][0]["command"] = command
            return report

        record = self.run_review(tid, self.preview(tid), checks=checks)
        self.assertTrue(record.get("pendingRegistration"), record.get("error"))
        run = record["checksRun"]
        split = [{"command": part, "exitCode": 0} for part in command.splitlines()]
        for receipts in (split, [{"command": command, "exitCode": 1}]):
            with mock.patch.dict(run, commandExecutions=receipts):
                self.assertFalse(self.preview(tid)["canRegister"])
        self.assertTrue(self.preview(tid)["canRegister"])

    def test_unresolved_or_incomplete_evidence_keeps_pause_and_old_review(self):
        tid = self.seed()
        task = server.TASKS[tid]
        packet = self.preview(tid)
        before = copy.deepcopy(task["execution"])
        failed = self.run_review(tid, packet, tweak=lambda r: r["external_chain_review"].pop("resolutions"))
        self.assertNotEqual(failed["status"], "complete")
        self.assertFalse(self.preview(tid)["canRegister"])
        for key in ("status", "result", "review", "completionBlockers", "automaticRecovery"):
            self.assertEqual(task["execution"][key], before[key])

    def reviewer_scope(self, tid, *, mixed):
        task = server.TASKS[tid]
        local = self.fixture.proposal()["checks"][0]
        audit = {**local, "executor": "independent_review"}
        checks = [audit]
        if mixed:
            audit.update(check_id="counter.review", scope="Independent source check")
            checks.append({**local, "pass_criteria": local["pass_criteria"] + "；完成独立审查。"})
        server.task_rules.update_from_discussion(task, {"rule_contract": {"rules": [], "checks": checks}},
                                                 server.now_iso())
        task["plan"]["ruleContractDigest"] = server.task_rules.current_digest(task)
        server.task_rules.confirm(task, server.now_iso())
        task["execution"]["pendingReviewChecks"] = [{k: audit[k] for k in ("check_id", "scope", "pass_criteria")}]
        return checks

    def test_required_independent_and_mixed_checks_use_actual_review_receipts(self):
        tid = self.seed()
        checks = self.reviewer_scope(tid, mixed=True)
        pending = copy.deepcopy(server.TASKS[tid]["execution"]["pendingReviewChecks"])

        def check_refs(report):
            active = server.review_evidence_dispatch.active_checks(tid)
            self.assertEqual({row["check_id"]: row["review_only"] for row in active},
                             {"counter.review": True, "experiment.counter": False})
            report["check_reviews"] = [
                {"check_id": row["check_id"], "scope": row["scope"], "status": "passed",
                 "result": "Counter excludes Daily/PvP", "evidence_refs": [self.fixture.code_path + ":1"]}
                for row in checks]

        result = self.run_review(tid, self.preview(tid), tweak=check_refs)
        self.assertTrue(result.get("pendingRegistration"), result.get("error"))
        chain = server.external_chain_review
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/review.schema.json").read_text())
        packet = result["externalChain"]
        rows = chain.schema(schema, packet)["properties"]["check_reviews"]
        self.assertEqual((rows["minItems"], rows["maxItems"]), (2, 2))
        self.assertEqual(rows["items"]["properties"]["check_id"]["enum"], ["counter.review", "experiment.counter"])
        self.assertIn("check_reviews 只填写本轮独立审查的 2 项", chain.prompt(packet, result["runId"]))
        self.assertEqual(chain.schema(schema, dict(packet, handoff=False))["properties"]["check_reviews"],
                         schema["properties"]["check_reviews"])
        self.assertEqual(server.TASKS[tid]["execution"]["pendingReviewChecks"], pending)
        self.fixture.assert_post_ok(self.register(tid, self.preview(tid)))
        current = server.get_task_state_copy(tid)
        execution = current["execution"]
        self.assertNotIn("pendingReviewChecks", execution)
        self.assertEqual(execution["commitBusinessRecheck"]["previousExecution"]["pendingReviewChecks"], pending)
        ledger = {row["check_id"]: row["verification_context"] for row in execution["result"]["verification"]}
        self.assertEqual(ledger["counter.review"]["executor"], "independent_review")
        self.assertEqual(ledger["counter.review"]["run_id"], result["reviewRun"]["runId"])
        self.assertEqual(ledger["experiment.counter"]["run_id"], result["checksRun"]["runId"])
        server.device_acceptance.require_startable(server.DEVICE_CONTROLLER, current, {"commitId": current["git"]["commitId"]})

    def test_reviewer_only_rule_rejects_a_pass_with_missing_source_ref(self):
        tid = self.seed()
        audit = self.reviewer_scope(tid, mixed=False)[0]

        def invalid(report):
            report["check_reviews"] = [{"check_id": audit["check_id"], "scope": audit["scope"],
                "status": "passed", "result": "No real reference", "evidence_refs": ["missing.cs:1"]}]

        result = self.run_review(tid, self.preview(tid), tweak=invalid)
        self.assertNotIn("checksRun", result)
        self.assertIn("reviewRun", result)
        self.assertIn("源码引用", result.get("error"))
        self.assertTrue(server.TASKS[tid]["execution"]["pendingReviewChecks"])
        self.assertFalse(self.preview(tid)["canRegister"])

    def test_guard_scope_and_reject_stale_inputs(self):
        tid = self.seed()
        task = server.TASKS[tid]
        preview = self.preview(tid)
        for edits in [dict(archivedAt="now"), dict(activeJob="execution"),
                      dict(deviceAcceptance={"runs": [{"status": "failed"}]}), dict(verification={"approved": True}),
                      dict(acceptanceMode="manual"), dict(stage="commit"), dict(worktree={**task["worktree"], "branch": "another"})]:
            with self.subTest(fields=list(edits)), mock.patch.dict(task, edits), self.assertRaises(server.WorkflowError):
                server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)
        (self.repo / self.fixture.code_path).write_text("uncommitted")
        with self.assertRaises(server.WorkflowError):
            server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)
        self.git("commit", "-am", "fix: changed after preview")
        with mock.patch.object(server, "launch_job", side_effect=AssertionError("stale preview")):
            response = self.fixture.post(tid, "handoff-review", {"action": "review", **preview})
            self.assertTrue(response.send_error_json.called)

    def test_pre_execution_sync_does_not_become_successor_work(self):
        tid = self.seed()
        execution = server.TASKS[tid]["execution"]
        execution["initialCheckHead"] = server.command_ok(["git", "rev-parse", "HEAD"], self.repo)
        with self.assertRaises(server.WorkflowError):
            server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)
        (self.repo / self.fixture.code_path).write_text("actual successor contribution")
        self.git("commit", "-am", "feat: successor implementation")
        packet = self.preview(tid)
        self.assertEqual(packet["base"], execution["initialCheckHead"])
        self.assertEqual(len(packet["commits"]), 1)
        self.assertEqual(packet["paths"], [self.fixture.code_path])

    def test_bound_plan_can_be_retained_but_links_changed_bytes_and_other_files_are_rejected(self):
        import hashlib
        tid = self.seed(registered=True)
        task = server.TASKS[tid]
        path = "notes/approved.md"
        document = self.repo / path
        document.parent.mkdir()
        document.write_text("Local notes accompanying the original approval")
        task.setdefault("paths", {})["planRelative"] = path
        task["plan"]["finalPath"] = str(document)
        digest = hashlib.sha256(str(document.lstat().st_mode).encode("ascii") + document.read_bytes()).hexdigest()
        attempt = task["execution"].setdefault("implementationAttempt", {})
        with self.assertRaises(server.WorkflowError):
            server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)
        attempt.update(beforeSnapshot={path: digest}, afterSnapshot={path: digest})
        preview = self.preview(tid)
        self.assertEqual(preview["retainedPlan"], path)
        self.assertNotIn(path, preview["paths"])
        backup = document.read_bytes()
        document.write_text("changed after observation")
        with self.assertRaises(server.WorkflowError):
            server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)
        document.write_bytes(backup)
        other = self.repo / "untracked.cs"
        other.write_text("untracked")
        with self.assertRaises(server.WorkflowError):
            server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)
        other.unlink()
        ignore = self.repo / ".gitignore"
        original = ignore.read_bytes() if ignore.exists() else None
        ignore.write_text("*.cs\n")
        with self.assertRaises(server.WorkflowError):
            server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)
        if original is None:
            ignore.unlink()
        else:
            ignore.write_bytes(original)
        document.unlink()
        document.symlink_to(self.repo / "plan.md")
        with self.assertRaises(server.WorkflowError):
            server.handoff_review.preview(server.DEVICE_CONTROLLER, tid)
        document.unlink()
        document.write_bytes(backup)
        result = self.run_review(tid, self.preview(tid))
        self.assertTrue(result.get("pendingRegistration"), result.get("error"))
        self.fixture.assert_post_ok(self.register(tid, self.preview(tid)))
        self.assertEqual(document.read_bytes(), backup)
        self.assertEqual(server.git_status(self.repo)["entries"], [{"code": "??", "path": path}])
        saved = server.get_task_state_copy(tid)
        server.device_acceptance.require_startable(server.DEVICE_CONTROLLER, saved, {"commitId": preview["head"]})
        document.write_text("changed after registration")
        with self.assertRaises(server.WorkflowError):
            server.device_acceptance.require_startable(server.DEVICE_CONTROLLER, saved, {"commitId": preview["head"]})

    def test_late_head_change_refuses_registration(self):
        tid = self.seed()
        preview = self.preview(tid)
        result = self.run_review(tid, preview)
        self.assertTrue(result.get("pendingRegistration"), result.get("error"))
        candidate = self.preview(tid)
        (self.repo / self.fixture.code_path).write_text("new content after review")
        self.git("commit", "-am", "fix: change after review")
        self.assertTrue(self.register(tid, candidate).send_error_json.called)
        self.assertFalse(self.preview(tid)["canRegister"])
        self.assertEqual(server.TASKS[tid]["execution"]["status"], "interrupted")
        self.assertFalse(server.TASKS[tid]["git"].get("committed"))

    def test_only_complete_patch_hunks_count_towards_each_path(self):
        chain = server.external_chain_review
        paths = ["data.bin", "empty.md", "file.txt", "mode.txt"]
        text = self.repo / "file.txt"
        mode = self.repo / "mode.txt"
        source = "\n".join(str(i) for i in range(50))
        text.write_text(source)
        mode.write_text("same bytes")
        self.git("add", "--", "file.txt", "mode.txt")
        self.git("commit", "-m", "test: create original files")
        before = server.command_ok(["git", "rev-parse", "HEAD"], self.repo)
        text.write_text("first change\n" + source.partition("\n")[2] + "\nlast change")
        mode.chmod(mode.stat().st_mode | 0o111)
        (self.repo / "data.bin").write_bytes(b"\0binary")
        (self.repo / "empty.md").touch()
        self.git("add", "--", *paths)
        self.git("commit", "-m", "test: two distant changes, mode, empty file and binary")
        after = server.command_ok(["git", "rev-parse", "HEAD"], self.repo)
        commit = {"sha": after, "parent": before, "reviewPaths": paths, "paths": paths,
                  "entries": chain._entries(self.repo, before, after),
                  "patchStats": chain.patch_stats(self.repo, before, after)}
        packet = {"commits": [commit]}
        def observe(command, data, **extra):
            return chain.observed_patch({"type": "command_execution", "exit_code": 0,
                                         "command": command, "aggregated_output": data, **extra}, packet)

        command = chain.inspection_command(after, paths)
        data = subprocess.check_output(shlex.split(command), cwd=self.repo, text=True)
        full = observe(command, data)
        self.assertEqual(full["paths"], paths)
        self.assertTrue(chain._patch_coverage({"externalPatchReads": [full]}, packet))
        full["patchStats"]["file.txt"] = [1, 1]
        self.assertFalse(chain._patch_coverage({"externalPatchReads": [full]}, packet))
        command = chain.inspection_command(after, ["file.txt"])
        patch = subprocess.check_output(shlex.split(command), cwd=self.repo, text=True)
        first = patch.index("\n@@")
        second = patch.index("\n@@", first + 1)
        self.assertIsNotNone(observe(command, patch))
        self.assertIsNone(observe(command, patch, truncated=True))
        for invalid in [patch[:first] + "\n@@ -1,30 +1,40 @@\n", patch[:second + 1],
                        patch.rsplit("+last change", 1)[0], patch + "… 901 tokens truncated …\n",
                        patch.replace("+first change\n", "+first change\n+surplus\n")]:
            self.assertIsNone(observe(command, invalid))

    def test_large_patch_requires_all_controller_bound_segments(self):
        chain = server.external_chain_review
        path = "large file.cs"
        before = server.command_ok(["git", "rev-parse", "HEAD"], self.repo)
        (self.repo / path).write_text("".join(f"// non-ASCII 核对 {line:04}\n" for line in range(1500)))
        self.git("add", "--", path)
        self.git("commit", "-m", "test: large file with independent slices")
        after = server.command_ok(["git", "rev-parse", "HEAD"], self.repo)
        commit = {"sha": after, "parent": before, "reviewPaths": [path], "paths": [path],
                  "entries": chain._entries(self.repo, before, after),
                  "patchStats": chain.patch_stats(self.repo, before, after)}
        commit["patchSegments"] = chain.patch_segments(self.repo, commit)
        areas = commit["patchSegments"][path]
        self.assertGreater(len(areas), 2)
        packet = {"commits": [commit]}
        prompt = chain.prompt(dict(packet, handoff=True, digest="fixture", originalRun="run",
                                   base=before, head=after, reviewPaths=[path], files=[{"path": path}]), "id")
        self.assertIn(f"共 {len(areas)} 条必读命令", prompt)
        self.assertIn(f"{path} 共 {len(areas)} 段", prompt)
        warning = ("git: warning: confstr() failed with code 5: couldn't get path of DARWIN_USER_TEMP_DIR; using /tmp instead\n"
                   "git: error: couldn't create cache file '/tmp/xcrun_db-abcD1234' (errno=Operation not permitted)\n")
        reads = []
        for area in areas:
            command = chain.segment_command(after, path, area)
            self.assertEqual(prompt.splitlines().count(command), 1)
            args = shlex.split(command)
            data = subprocess.check_output(args[:-4], cwd=self.repo)
            output = subprocess.check_output(args[-3:], cwd=self.repo, input=data).decode()
            event = {"type": "command_execution", "exit_code": 0, "command": "/bin/zsh -lc " + shlex.quote(command)}
            self.assertIsNone(chain.observed_patch(dict(event, aggregated_output=output[:-2]), packet))
            clean = chain.observed_patch(dict(event, aggregated_output=output), packet)
            combined = warning + output
            read = chain.observed_patch(dict(event, aggregated_output=combined), packet)
            self.assertEqual(read, dict(clean, transportSha256=hashlib.sha256(combined.encode()).hexdigest(),
                                        transportBytes=len(combined.encode())))
            for invalid in (warning + output[:-2], warning + "x" + output[1:], "other\n" + output,
                            warning.splitlines(keepends=True)[0] + output, output + warning):
                self.assertIsNone(chain.observed_patch(dict(event, aggregated_output=invalid), packet))
            for flags in (dict(truncated=True), dict(exit_code=1)):
                self.assertIsNone(chain.observed_patch(dict(event, aggregated_output=combined, **flags), packet))
            reads.append(read)
        self.assertTrue(chain._patch_coverage({"externalPatchReads": reads}, packet))
        self.assertFalse(chain._patch_coverage({"externalPatchReads": [reads[0], *reads[:-1]]}, packet))
        reads[0]["outputSha256"] = reads[1]["outputSha256"]
        self.assertFalse(chain._patch_coverage({"externalPatchReads": reads}, packet))

    def test_failed_check_cannot_discard_earlier_status(self):
        tid = self.seed()
        preview = self.preview(tid)

        def fail(task_id, prompt):
            row = self.report(task_id, prompt)
            row["verification"][0]["status"] = "failed"
            return row

        result = self.run_review(tid, preview, checks=fail)
        self.assertEqual(result["status"], "needs_attention")
        self.assertFalse(result.get("review"))
        self.assertFalse(self.preview(tid)["canRegister"])
        self.assertEqual(server.TASKS[tid]["execution"]["completionBlockers"], ["原规则核对中断"])
