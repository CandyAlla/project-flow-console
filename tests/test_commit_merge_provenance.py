"""Read-only rechecks preserve origins without reviving a prior implementation."""
import copy
import unittest
from unittest import mock

import test_commit_merge_context as base
import test_commit_working_recheck as flow

context = base.context
repair_scope = base.repair_scope
server = flow.server


class ProvenanceReferenceTests(unittest.TestCase):
    for _name in ("setUp", "git", "commit", "task_for", "committed_sibling_repair"):
        locals()[_name] = getattr(base.MergeContextTests, _name)

    def adopted(self):
        packet = self.committed_sibling_repair()
        execution = self.sibling["execution"]
        record = execution.pop("commitBusinessRecheckHistory")[0]
        record["runId"] = "source-working-recheck"
        execution["commitBusinessRecheck"] = record
        self.sibling.update(stage="commit", git={"committed": False, "commitId": ""})
        return packet

    def carry(self):
        execution = self.sibling["execution"]
        reference = context.capture_provenance(self.sibling)
        self.assertTrue(reference)
        execution.setdefault("commitBusinessRecheckHistory", []).append(execution["commitBusinessRecheck"])
        execution["commitBusinessRecheck"] = {"runId": "new-clean-check", "status": "queued",
                                               "provenanceSource": reference}
        return reference

    def test_repeated_readonly_rechecks_preserve_origins_but_not_real_inputs(self):
        packet = self.adopted()
        reference = self.carry()
        execution = self.sibling["execution"]
        for status in ("queued", "running", "complete", "needs_attention", "error"):
            execution["commitBusinessRecheck"]["status"] = status
            execution["lastCodexRun"] = {"runId": "new-independent-review-" + status}
            self.assertEqual(context.revision(self.c, self.task), packet["digest"])
            self.assertEqual(self.carry(), reference)
        self.sibling["userInputHistory"].append({"source": "execution", "role": "user", "note": "真实新要求"})
        changed = context.revision(self.c, self.task)
        self.assertNotEqual(changed, packet["digest"])
        self.sibling["plan"]["markdown"] += " 新的批准Plan"
        self.assertNotEqual(context.revision(self.c, self.task), changed)

    def test_missing_conflicting_or_corrupt_provenance_never_hides_ownership(self):
        packet = self.adopted()
        self.carry()
        original = copy.deepcopy(self.sibling)
        cases = ("run", "scope", "digest", "source_digest", "missing", "duplicate", "status", "verdict",
                 "findings", "review_run", "no_adoption", "before", "after", "duplicate_adoption",
                 "mixed", "fingerprint", "task", "worktree", "epoch", "malformed_review",
                 "malformed_reviewRun", "malformed_repairScope", "malformed_fingerprints")
        for case in cases:
            with self.subTest(case=case):
                self.sibling.clear()
                self.sibling.update(copy.deepcopy(original))
                execution = self.sibling["execution"]
                source = execution["commitBusinessRecheckHistory"][0]
                ref = execution["commitBusinessRecheck"]["provenanceSource"]
                scope = source["repairScope"]
                if case in {"run", "scope", "digest", "source_digest", "epoch"}:
                    ref[{"run": "sourceRunId", "scope": "scopeId", "digest": "scopeDigest",
                         "source_digest": "sourceDigest", "epoch": "epoch"}[case]] = "wrong"
                elif case == "missing":
                    execution["commitBusinessRecheckHistory"] = []
                elif case == "duplicate":
                    duplicate = copy.deepcopy(source)
                    duplicate["review"]["summary"] = "different report with same ID"
                    execution["commitBusinessRecheckHistory"].append(duplicate)
                elif case == "status":
                    source["status"] = "needs_attention"
                elif case == "verdict":
                    source["review"]["verdict"] = "needs_fix"
                elif case == "findings":
                    source["review"]["findings"] = [{"title": "actual defect"}]
                elif case == "review_run":
                    source["reviewRun"] = {}
                elif case == "no_adoption":
                    execution["repairScopeOwnershipHistory"] = []
                elif case in {"before", "after"}:
                    execution["repairScopeOwnershipHistory"][0][case]["Shared.cs"]["owned"] = False
                elif case == "duplicate_adoption":
                    duplicate = copy.deepcopy(execution["repairScopeOwnershipHistory"][0])
                    duplicate["before"]["Doc/sibling.md"]["owned"] = True
                    execution["repairScopeOwnershipHistory"].append(duplicate)
                elif case == "mixed":
                    execution["taskMixedChangedFiles"] = ["Shared.cs"]
                elif case == "fingerprint":
                    execution["taskChangedFileFingerprints"]["Shared.cs"] = "a" * 64
                elif case == "task":
                    scope["taskId"] = "another"
                elif case == "worktree":
                    scope["worktree"] = str(self.root)
                elif case == "malformed_fingerprints":
                    scope["fingerprints"] = ["bad"]
                elif case.startswith("malformed_"):
                    source[case.removeprefix("malformed_")] = ["bad"]
                self.assertIsNone(context.capture_provenance(self.sibling))
                self.assertIn("Doc/sibling.md", context._owned(self.sibling))
                self.assertNotEqual(context.revision(self.c, self.task), packet["digest"])

    def test_new_implementation_revokes_failed_readonly_chain_without_erasing_reports(self):
        self.adopted()
        self.carry()
        execution = self.sibling["execution"]
        execution["commitBusinessRecheck"].update(status="needs_attention", checksReport={"failed": "real defect"})
        saved = copy.deepcopy(execution["commitBusinessRecheck"])
        scope_history = copy.deepcopy(execution["repairScopeOwnershipHistory"])
        context.begin_implementation(self.sibling)
        self.assertEqual(execution["commitBusinessRecheck"]["checksReport"], saved["checksReport"])
        self.assertEqual(execution["repairScopeOwnershipHistory"], scope_history)
        self.assertNotIn("provenanceSource", execution["commitBusinessRecheck"])
        self.assertIsNone(context.capture_provenance(self.sibling))
        self.assertIn("Doc/sibling.md", context._owned(self.sibling))
        # A stale copied reference cannot survive even with identical bytes.
        execution["commitBusinessRecheck"]["provenanceSource"] = saved["provenanceSource"]
        self.assertIsNone(context.capture_provenance(self.sibling))

    def test_same_head_new_implementation_ownership_cannot_be_undone_by_old_scope(self):
        (self.root / "Doc/own.md").write_text("first adopted repair\n")
        first = repair_scope.capture(repair_scope._ReadOnlyGitContext, self.task, ["Doc/own.md"])
        self.task["execution"]["commitBusinessRecheck"] = {"mode": "working_tree", "repairScope": first}
        repair_scope.adopt(self.task, first, "first-review")
        self.assertNotIn("Doc/own.md", context._owned(self.task))
        context.begin_implementation(self.task)
        self.assertIn("Doc/own.md", context._owned(self.task))
        # No new commit, no byte/fingerprint change, but new implementation now
        # owns the old path. A later explicit repair must retain that ownership.
        second = repair_scope.capture(repair_scope._ReadOnlyGitContext, self.task, ["Doc/own.md"])
        self.task["execution"]["commitBusinessRecheck"] = {"mode": "working_tree", "repairScope": second}
        repair_scope.adopt(self.task, second, "second-review")
        self.assertIn("Doc/own.md", context._owned(self.task))

    def test_reference_is_never_recovered_from_unbound_history(self):
        self.adopted()
        self.carry()
        self.sibling["execution"]["commitBusinessRecheck"].pop("provenanceSource")
        self.assertIsNone(context.capture_provenance(self.sibling))
        self.assertIn("Doc/sibling.md", context._owned(self.sibling))


class RecheckProvenanceFlowTests(unittest.TestCase):
    for _name in ("setUp", "ready", "report", "start", "dirty", "working"):
        locals()[_name] = getattr(flow.WorkingRecheckTests, _name)

    def test_only_real_implementation_entrypoints_revoke_the_delivery_origin(self):
        class TransportBoundary(BaseException):
            pass

        identity = self.ready()
        original = copy.deepcopy(server.TASKS[identity])
        for mode in ("standard", "quick", "bugfix", "review_only"):
            with self.subTest(mode=mode):
                server.TASKS[identity] = copy.deepcopy(original)
                task = server.TASKS[identity]
                execution = task["execution"]
                epoch = execution.get("mergeProvenanceEpoch")
                execution["repairScopeOwnershipHistory"] = [{"scopeId": "prior-delivery-scope"}]
                execution["commitBusinessRecheck"] = {"status": "error", "error": "real old failure",
                                                       "provenanceSource": {"version": 1}}
                if mode == "bugfix":
                    task.update(stage="bugfix", bugfix={"status": "running", "description": "actual new fix"})
                with mock.patch.object(server, "recheck_execution_blockers", return_value=True), \
                        mock.patch.object(server, "resume_rechecked_verification", return_value=False), \
                        mock.patch.object(server, "hold_incomplete_execution", return_value=False), \
                        mock.patch.object(server, "run_implementation", side_effect=TransportBoundary), \
                        mock.patch.object(server, "run_app_server_structured", side_effect=TransportBoundary), \
                        mock.patch.object(server, "run_review", side_effect=TransportBoundary):
                    with self.assertRaises(TransportBoundary):
                        if mode == "quick":
                            server.quick_execution_job(identity, "")
                        else:
                            server.execution_job(identity, "", retry_review_only=mode == "review_only")
                latest = server.TASKS[identity]["execution"]
                self.assertEqual(latest["commitBusinessRecheck"]["error"], "real old failure")
                if mode == "review_only":
                    self.assertEqual(latest.get("mergeProvenanceEpoch"), epoch)
                    self.assertIn("provenanceSource", latest["commitBusinessRecheck"])
                else:
                    self.assertNotEqual(latest.get("mergeProvenanceEpoch"), epoch)
                    self.assertEqual(latest["mergeProvenancePriorScopes"], ["prior-delivery-scope"])
                    self.assertNotIn("provenanceSource", latest["commitBusinessRecheck"])

    def test_external_commit_then_repeated_readonly_review_preserves_approved_origins(self):
        identity = self.dirty()
        review_runs = []
        def review(task_id, prompt):
            review_runs.append("review-" + str(len(review_runs)))
            # The fixture replaces run_codex_structured, which normally records
            # this independent run identity before returning the model output.
            server.TASKS[task_id]["execution"]["lastCodexRun"] = {"runId": review_runs[-1], "sessionSlot": "review"}
            return self.fixture.review_result(task_id, prompt)
        # Adopt an actual repair path previously attributed to another task.
        server.TASKS[identity]["execution"]["taskChangedFiles"] = []
        task, _ = self.working(identity, review=review)
        source = copy.deepcopy(server.TASKS[identity]["execution"]["commitBusinessRecheck"])
        self.assertEqual(source["status"], "complete", source.get("error"))
        context_before = context.build(server.DEVICE_CONTROLLER, task)
        flow.base.controller.run(["git", "add", "-A"], self.repo)
        flow.base.controller.run(["git", "commit", "-m", "external reviewed repair"], self.repo)
        epoch = task["execution"].get("mergeProvenanceEpoch")
        for _ in range(2):
            with mock.patch.object(server, "run_implementation", side_effect=AssertionError("read only")):
                current, calls = self.start(identity, review=review)
            record = current["execution"]["commitBusinessRecheck"]
            self.assertEqual(record["status"], "complete", record.get("error"))
            self.assertEqual(record["provenanceSource"]["sourceRunId"], source["runId"])
            self.assertEqual(current["execution"].get("mergeProvenanceEpoch"), epoch)
            self.assertEqual([row["phase"] for row in calls["calls"]], ["commitBusinessChecks", "review"])
            self.assertEqual(context.build(server.DEVICE_CONTROLLER, current)["ownApprovedPlan"],
                             context_before["ownApprovedPlan"])
        server.confirm_manual_commit(identity, server.git_status(self.repo)["digest"])
        self.assertFalse(server.TASKS[identity]["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
