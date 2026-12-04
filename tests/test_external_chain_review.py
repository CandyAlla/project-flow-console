"""Exercise normal HTTP controls with real temporary Git commits and offline model transports."""
import contextlib
import copy
import shlex
import subprocess
from pathlib import Path
import unittest
from unittest import mock

import external_chain_review as chains
from test_device_automation import png
import test_business_evidence_reuse as evidence
import test_controller as controller

server = evidence.server


class ExternalChainTests(unittest.TestCase):
    setUp = evidence.BusinessEvidenceReuseTests.setUp
    report = evidence.BusinessEvidenceReuseTests.report
    recorded_models = evidence.BusinessEvidenceReuseTests.recorded_models

    @contextlib.contextmanager
    def transport(self, callbacks):
        with self.recorded_models(callbacks) as state:
            callback = server.run_codex_structured.side_effect
            def completed(task_id, operation, command, cwd, output, kind, **kwargs):
                command_prompt = command[-1]
                result = callback(task_id, operation, command, cwd, output, kind, **kwargs)
                with server.mutate_task(task_id) as task:
                    run = task["execution"].get("lastCodexRun") or {}
                    if kind == "review":
                        run["threadId"] = "independent-" + run["runId"]
                        task["knowledgeUsage"]["runs"][-1].update(threadId=run["threadId"], stage="review")
                        chain = task["execution"].get("commitBusinessRecheck", {}).get("externalChain")
                        if chain:
                            run["externalPatchReads"] = []
                            for row in chain["commits"]:
                                if not row["reviewPaths"]:
                                    continue
                                command = chains.inspection_command(row["sha"], row["reviewPaths"])
                                self.assertIn(command, command_prompt)
                                data = subprocess.check_output(shlex.split(command), cwd=self.repo, text=True)
                                run["externalPatchReads"].append(chains.observed_patch(
                                    {"type": "command_execution", "command": command, "exit_code": 0, "aggregated_output": data}, chain))
                return result
            server.run_codex_structured.side_effect = completed
            yield state

    def git(self, *args):
        controller.run(["git", *args], self.repo)

    def ready(self, *, split=False):
        tid = self.fixture.ready_contract()
        t = server.TASKS[tid]
        t["acceptanceMode"] = "device_after_commit"
        self.git("add", "--", "plan.md")
        self.git("commit", "-m", "docs: establish fixture plan baseline")
        with self.transport({"execution": lambda identity, _: self.fixture.result(identity),
                             "review": self.fixture.review_result}) as events:
            self.fixture.run_execution(tid, events)
        t = server.TASKS[tid]
        self.assertEqual(t["stage"], "commit", [t["execution"].get("error"), t["execution"].get("completionBlockers")])
        self.assertTrue(t["reviewedCommitCandidate"], "fixture must have a controller-issued original review")
        if split:
            self.git("add", "--", self.fixture.own_log)
            self.git("commit", "-m", "docs: record original reviewed log")
        self.git("add", "-A")
        self.git("commit", "-m", "feat: record reviewed candidate")
        path = self.repo / self.fixture.code_path
        path.write_text(path.read_text() + "\n// candidate fix in the owned file\n")
        self.git("add", "--", self.fixture.code_path)
        self.git("commit", "-m", "fix: same worktree scope")
        return tid

    def submit(self, tid, packet, *, action=None, fail_check=False):
        def reviewed(task_id, prompt):
            t = server.TASKS[task_id]
            r = t["execution"]["commitBusinessRecheck"]
            report = self.fixture.review_result(task_id, prompt)
            self.assertIn(packet["commits"][0]["sha"], prompt)
            self.assertIn(packet["head"], prompt)
            report["external_chain_review"] = {
                "request_id": r["runId"], "digest": packet["digest"], "chain_impact": "Verified both commits and final feature input.",
                "impacts": [{"path": row["path"], "impact": "final feature remains scoped to the required branch",
                             "evidence": row["path"] + ":1, independently compared against first and second Git trees"}
                            for row in packet["files"] if row["change"] != "same" or row["touches"] > 1]}
            if action:
                action(report)
            return report

        def checks(task_id, prompt):
            report = self.report(task_id, prompt)
            if fail_check:
                report["verification"][0]["status"] = "failed"
            return report

        with self.transport({"review": reviewed, "commitBusinessChecks": checks}) as events:
            h = self.fixture.post(tid, "commit/recheck-business",
                                  {"head": packet["head"], "digest": packet["gitDigest"], "chainDigest": packet["digest"]})
            self.fixture.assert_post_ok(h)
            # This path performs the initial business verification and a fresh
            # independent review, with multiple full Git/approval checks.
            for worker in events["threads"]:
                worker.join(timeout=90)
                self.assertFalse(worker.is_alive(), "Commit-chain review did not finish")
        return server.get_task_copy(tid), [r["phase"] for r in events["calls"]]

    def inspect(self, tid):
        return chains.inspect(server.DEVICE_CONTROLLER, server.get_task_state_copy(tid))

    def test_real_http_review_and_separate_registration_keep_manual_acceptance(self):
        tid = self.ready()
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.path = f"/api/tasks/{tid}/external-commit-chain"
        handler.host_allowed = handler.token_allowed = lambda: True
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.do_GET()
        handler.send_error_json.assert_not_called()
        packet = handler.send_json.call_args.args[0]["chain"]
        self.assertEqual(len(packet["commits"]), 2)
        changed = [r["path"] for r in packet["files"] if r["change"] == "modified"]
        self.assertEqual(changed, [self.fixture.code_path])
        t, calls = self.submit(tid, packet)
        r = t["execution"]["commitBusinessRecheck"]
        self.assertEqual(r["status"], "complete", r.get("error"))
        self.assertIn("review", calls)
        self.assertFalse(r.get("reusedReview"))
        self.assertFalse(t["git"].get("committed"))
        self.assertFalse(t["verification"]["approved"])
        inputs = {"digest": packet["gitDigest"], "chainReview": {"digest": packet["digest"], "head": packet["head"],
                                                                 "runId": r["reviewRun"]["runId"]}}
        bad = copy.deepcopy(inputs)
        bad["chainReview"]["runId"] = packet["originalRun"]
        refused = self.fixture.post(tid, "commit/register-reviewed-chain", bad)
        self.assertTrue(refused.send_error_json.called)
        done = self.fixture.post(tid, "commit/register-reviewed-chain", inputs)
        self.fixture.assert_post_ok(done)
        t = server.TASKS[tid]
        self.assertEqual(t["git"]["commitId"], packet["head"])
        self.assertEqual(t["git"]["externalChainReview"]["runId"], inputs["chainReview"]["runId"])
        self.assertEqual(t["git"]["externalChainReview"]["evidenceOnlyPaths"],
                         [row["path"] for row in packet["files"] if row["role"] == "approved_plan_evidence"])
        self.assertEqual(t["stage"], "verify")
        self.assertFalse(t["verification"]["approved"])
        self.assertTrue(t["execution"]["result"]["manual_cases"])
        receipt = copy.deepcopy(t["git"]["externalChainReview"])
        server.refresh_git_task(tid)
        refreshed = server.get_task_state_copy(tid)
        self.assertEqual(refreshed["git"]["externalChainReview"], receipt)
        server.device_acceptance.require_implementation(server.DEVICE_CONTROLLER, refreshed, for_device=True)
        # Physical run and approval bookkeeping change the verification revision, but preserve
        # the registered business review's original signature and full Git/requirement checks.
        delivery = server.TASKS[tid]
        original_signature = r["resultSignature"]
        for platform in server.device_acceptance.required_platforms(delivery):
            run_id = "fixture-" + platform
            run = {"id": run_id, "platform": platform, "deviceKind": "real", "commitId": packet["head"],
                   "caseDigest": server.device_acceptance.case_digest(delivery), "status": "queued", "cases": []}
            delivery["deviceAcceptance"]["runs"].append(run)
            server.device_acceptance.recompute(server.DEVICE_CONTROLLER, delivery)
            screen = Path(server.task_dir(tid)) / "device-acceptance" / run_id / "screen.png"
            screen.parent.mkdir(parents=True, exist_ok=True)
            screen.write_bytes(png())
            run.update(status="passed", finishedAt=server.now_iso(), cases=[
                {"index": i, "status": "passed", "evidence": [{"type": "screenshot", "path": str(screen)}]}
                for i in range(len(server.device_acceptance.cases_for(delivery)))])
            server.device_acceptance.recompute(server.DEVICE_CONTROLLER, delivery)
        self.assertTrue(delivery["verification"]["approved"], delivery["deviceAcceptance"].get("error"))
        self.assertEqual(delivery["execution"]["commitBusinessRecheck"]["resultSignature"], original_signature)
        server.commit_business_recheck.require_current(server.DEVICE_CONTROLLER, delivery)
        delivery["stage"] = "knowledge"
        server.commit_business_recheck.require_current(server.DEVICE_CONTROLLER, delivery)
        self.repo.joinpath(self.fixture.code_path).write_text("changed since registered review")
        with self.assertRaises(server.WorkflowError):
            server.commit_business_recheck.require_current(server.DEVICE_CONTROLLER, delivery)

    def test_outside_paths_even_if_reverted_wrong_branch_and_dirty_flags_rejected(self):
        tid = self.ready()
        task = server.TASKS[tid]
        name = task["worktree"]["branch"]
        self.git("switch", "-c", "unrelated-branch")
        with self.assertRaisesRegex(server.WorkflowError, "分支"):
            self.inspect(tid)
        self.git("switch", name)
        self.git("update-index", "--assume-unchanged", self.fixture.code_path)
        with self.assertRaisesRegex(server.WorkflowError, "索引"):
            self.inspect(tid)
        self.git("update-index", "--no-assume-unchanged", self.fixture.code_path)
        (self.repo / "foreign").write_text("outside the approved scope")
        self.git("add", "--", "foreign")
        self.git("commit", "-m", "test: transient outside file")
        self.git("rm", "foreign")
        self.git("commit", "-m", "test: remove outside file")
        with self.assertRaisesRegex(server.WorkflowError, "未归属"):
            self.inspect(tid)
        preview = chains.inspect(server.DEVICE_CONTROLLER, server.get_task_state_copy(tid), preview=True)
        self.assertEqual(len(preview["unowned"]["foreign"]), 2)

    def test_removed_file_is_visible_merge_is_rejected_and_shell_text_is_not_a_read_receipt(self):
        tid = self.ready()
        path = self.fixture.code_path
        self.git("rm", "--", path)
        self.git("commit", "-m", "fix: removed reviewed implementation")
        packet = self.inspect(tid)
        self.assertEqual(next(r["change"] for r in packet["files"] if r["path"] == path), "removed")
        command = chains.inspection_command(packet["head"], [path])
        data = subprocess.check_output(shlex.split(command), cwd=self.repo, text=True)
        for text, code, output in (("echo " + command, 0, data), (command + " || true", 0, data),
                                   (command, 1, data), (command, 0, "1 file changed"),
                                   (command.replace("--patch", "--stat"), 0, data)):
            self.assertIsNone(chains.observed_patch({"type": "command_execution", "command": text,
                                                      "exit_code": code, "aggregated_output": output}, packet))
        equivalent = ("git --no-replace-objects diff -U0 --no-textconv --no-renames --no-ext-diff "
                      + packet["commits"][-1]["parent"] + " " + packet["head"] + " --")
        for text in ("/bin/zsh -lc " + shlex.quote(command), equivalent):
            result = chains.observed_patch({"type": "command_execution", "command": text,
                                            "exit_code": 0, "aggregated_output": data}, packet)
            self.assertEqual(result["sha"], packet["head"])
            self.assertEqual(result["paths"], [path])
        original = server.TASKS[tid]["worktree"]["branch"]
        self.git("switch", "-c", "parallel")
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).write_text("// restored by parallel branch")
        self.git("add", "--", path)
        self.git("commit", "-m", "fix: parallel edit")
        self.git("switch", original)
        self.git("merge", "--no-ff", "-m", "merge: parallel changes", "parallel")
        with self.assertRaisesRegex(server.WorkflowError, "合并|分叉"):
            self.inspect(tid)

    def test_original_bytes_restored_still_require_each_hop_while_unchanged_log_needs_no_patch(self):
        tid = self.ready(split=True)
        path, own_log = self.fixture.code_path, self.fixture.own_log
        self.git("restore", "--source", "HEAD^", "--", path)
        self.git("add", "--", path)
        self.git("commit", "-m", "fix: restore originally reviewed bytes")
        packet = self.inspect(tid)
        self.assertEqual(packet["reviewPaths"], [path])
        self.assertEqual({row["change"] for row in packet["files"]}, {"same"})
        self.assertEqual([row["reviewPaths"] for row in packet["commits"]], [[], [path], [path], [path]])
        log_hop = packet["commits"][0]
        self.assertIn(own_log, log_hop["entries"])
        self.assertEqual(log_hop["entries"][own_log]["afterMode"], "100644")
        self.assertNotIn(own_log, chains.prompt(packet, "nonce"))
        reads = []
        for hop in packet["commits"][1:]:
            command = chains.inspection_command(hop["sha"], hop["reviewPaths"])
            patch = subprocess.check_output(shlex.split(command), cwd=self.repo, text=True)
            reads.append(chains.observed_patch({"type": "command_execution", "exit_code": 0,
                         "command": command, "aggregated_output": patch}, packet))
        self.assertTrue(chains._patch_coverage({"externalPatchReads": reads}, packet))
        for index in range(len(reads)):
            self.assertFalse(chains._patch_coverage({"externalPatchReads": reads[:index] + reads[index + 1:]}, packet))
        # No content bytes changed, but changing a previously identical log's
        # executable bit is a real reviewed-mode difference.
        log = self.repo / own_log
        log.chmod(log.stat().st_mode | 0o111)
        self.git("add", "--", own_log)
        self.git("commit", "-m", "fix: executable mode only")
        packet = self.inspect(tid)
        self.assertEqual(next(row for row in packet["files"] if row["path"] == own_log)["change"], "modified")
        hop = packet["commits"][-1]
        self.assertEqual(hop["reviewPaths"], [own_log])
        self.assertEqual((hop["entries"][own_log]["beforeMode"], hop["entries"][own_log]["afterMode"]), ("100644", "100755"))
        self.assertEqual(hop["entries"][own_log]["beforeObject"], hop["entries"][own_log]["afterObject"])

    def test_partial_impact_receipt_and_late_head_are_not_adopted(self):
        tid = self.ready()
        packet = self.inspect(tid)
        t, _ = self.submit(tid, packet, action=lambda report: report["external_chain_review"].update(impacts=[]))
        self.assertEqual(t["execution"]["commitBusinessRecheck"]["status"], "error")
        self.assertIn("逐文件", t["execution"]["commitBusinessRecheck"]["error"])
        self.assertFalse(t["git"].get("committed"))
        def drift(_report):
            path = self.repo / self.fixture.code_path
            path.write_text(path.read_text() + "\n// arrived after review start")
            self.git("add", "--", self.fixture.code_path)
            self.git("commit", "-m", "test: later commit")
        t, _ = self.submit(tid, packet, action=drift)
        self.assertEqual(t["execution"]["commitBusinessRecheck"]["status"], "error")
        self.assertFalse(t["git"].get("committed"))

    def test_business_failure_prevents_review_and_registration(self):
        tid = self.ready()
        packet = self.inspect(tid)
        t, calls = self.submit(tid, packet, fail_check=True)
        self.assertEqual(t["execution"]["commitBusinessRecheck"]["status"], "needs_attention")
        self.assertNotIn("review", calls)
        self.assertFalse(t["git"].get("committed"))

    def test_new_original_requires_controller_capture_and_transport_evidence(self):
        tid = self.ready()
        t = server.TASKS[tid]
        c = server.DEVICE_CONTROLLER
        first = chains.origin(c, t)
        t["execution"].setdefault("commitBusinessRecheckHistory", []).append({"externalOrigin": copy.deepcopy(first)})
        self.assertEqual(chains.origin(c, t), first)
        run = t["execution"]["lastCodexRun"]
        run["runId"] = "unobserved-replacement"
        t["reviewedCommitCandidate"] = {**first["proof"], "review": server.commit_handoff._review_key(t)}
        # Mutating both the review-facing fields and the saved candidate
        # cannot manufacture a completed transport event and its raw artifact.
        with self.assertRaisesRegex(server.WorkflowError, "原独立审查"):
            chains.origin(c, t)
        t["reviewedCommitCandidate"] = None
        with self.assertRaisesRegex(server.WorkflowError, "原独立审查"):
            chains.origin(c, t)
        observed = copy.deepcopy(t["knowledgeUsage"]["runs"][-1])
        observed["id"] = run["runId"]
        t["knowledgeUsage"]["runs"].append(observed)
        t["reviewedCommitCandidate"] = {**first["proof"], "review": server.commit_handoff._review_key(t)}
        self.assertEqual(chains.origin(c, t)["run"]["runId"], run["runId"])
