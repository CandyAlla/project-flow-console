"""Real controller gates with isolated Git, task files and recorded mock transport."""
from __future__ import annotations

import contextlib
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest import mock
import uuid

import evidence_reuse
import test_commit_business_recheck as base

server = base.server


class BusinessEvidenceReuseTests(unittest.TestCase):
    for _name in ("setUp", "ready", "report"):
        locals()[_name] = getattr(base.CommitBusinessRecheckTests, _name)

    @contextlib.contextmanager
    def recorded_models(self, replies):
        with self.fixture.models(replies) as state, mock.patch.object(server, "CODEX_BIN", sys.executable):
            respond = server.run_codex_structured.side_effect

            def completed(task_id, operation, command, cwd, output, kind, **kwargs):
                result = respond(task_id, operation, command, cwd, output, kind, **kwargs)
                run_id = str(uuid.uuid4())
                output.write_text(json.dumps(result[0], ensure_ascii=False))
                run = {"runId": run_id, "sessionSlot": kind, "outputPath": str(output),
                       "toolCompletions": 1, "finishedAt": server.now_iso(),
                       "commandExecutions": [{"command": row["command"], "exitCode": 0}
                           for row in result[0].get("verification", []) if row.get("command")]}
                with server.mutate_task(task_id) as task:
                    task.setdefault("knowledgeUsage", {}).setdefault("runs", []).append({
                        "id": run_id, "status": "completed", "outputApplied": True,
                        "transport": "cli", "cwd": str(cwd)})
                    if kind == "commitBusinessChecks":
                        task["execution"]["commitBusinessRecheck"]["checksRun"] = run
                    else:
                        task["execution"]["lastCodexRun"] = run
                return result

            server.run_codex_structured.side_effect = completed
            yield state

    def recheck(self, task_id, *, checks=None, review=None):
        with self.recorded_models({"commitBusinessChecks": checks or self.report,
                                   "review": review or self.fixture.review_result}) as calls:
            status = server.git_status(self.repo)
            response = self.fixture.post(task_id, "commit/recheck-business", {
                "head": status["head"], "digest": status["digest"]})
            self.fixture.assert_post_ok(response)
            self.fixture.drain(calls)
        return server.get_task_copy(task_id), calls

    def certificate(self):
        task_id = self.ready()
        task, calls = self.recheck(task_id)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "complete",
                         task["execution"]["commitBusinessRecheck"].get("error"))
        self.assertEqual([row["phase"] for row in calls["calls"]], ["commitBusinessChecks", "review"])
        self.assertTrue(task["execution"].get(evidence_reuse.CHECKS))
        self.assertTrue(task["execution"].get(evidence_reuse.REVIEW))
        return task_id, task

    def select(self, task, *, targets=None, context=None):
        with mock.patch.object(server, "CODEX_BIN", sys.executable):
            return evidence_reuse.select_checks(server.DEVICE_CONTROLLER, task,
                server.commit_business_recheck._targets(task) if targets is None else targets,
                task["execution"]["commitBusinessRecheck"]["basis"] if context is None else context)

    def test_identical_recheck_skips_both_models_and_keeps_original_provenance_and_manual_gates(self):
        task_id, before = self.certificate()
        task, calls = self.recheck(task_id)
        record = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(record["status"], "complete", record.get("error"))
        self.assertEqual(calls["calls"], [])
        self.assertTrue(record["reusedReview"])
        self.assertEqual(task["execution"]["result"]["verification"], before["execution"]["result"]["verification"])
        self.assertEqual(task["execution"]["result"]["manual_cases"], before["execution"]["result"]["manual_cases"])
        self.assertEqual(task["verification"], before["verification"])
        self.assertFalse(task["git"]["committed"])
        server.require_commit_readiness(task)

    def test_legacy_passes_without_certificates_still_run_both_models(self):
        task_id, _ = self.certificate()
        server.TASKS[task_id]["execution"].pop(evidence_reuse.CHECKS)
        server.TASKS[task_id]["execution"].pop(evidence_reuse.REVIEW)
        server.TASKS[task_id]["execution"]["commitBusinessRecheck"].pop("checksEvidence")
        _, calls = self.recheck(task_id)
        self.assertEqual([row["phase"] for row in calls["calls"]], ["commitBusinessChecks", "review"])

    def test_source_plan_rule_external_context_and_scope_changes_cannot_reuse(self):
        _, task = self.certificate()
        self.assertEqual(len(self.select(task)[0]), 1)
        original = task["execution"]["commitBusinessRecheck"]["basis"]
        for field in ("source_revision", "plan_revision", "rule_contract_digest", "reuse_context_revision", "worktree"):
            with self.subTest(field=field):
                context = {**original, field: "changed"}
                self.assertEqual(self.select(task, context=context)[0], [])
        targets = server.commit_business_recheck._targets(task)
        for field in ("scope", "check_id", "pass_criteria"):
            with self.subTest(field=field):
                changed = copy.deepcopy(targets)
                changed[0][field] += " changed"
                self.assertEqual(self.select(task, targets=changed)[0], [])

    def test_real_source_and_external_requirement_bytes_invalidate_checks(self):
        task_id, task = self.certificate()
        (self.repo / self.fixture.code_path).write_text("// different current source\n")
        current = server.commit_business_recheck.basis(server.DEVICE_CONTROLLER, task, include_merge=True)
        self.assertEqual(self.select(task, context=current)[0], [])
        # No source/Plan edit is needed for original material to invalidate reuse.
        external = self.fixture.root / "external-requirement.txt"
        external.write_text("Original requirement")
        task["source"] = {"type": "existing_file", "filePath": str(external)}
        first = server.verification_evidence_context(task)
        external.write_text("New externally edited requirement")
        second = server.verification_evidence_context(task)
        self.assertEqual(first["source_revision"], second["source_revision"])
        self.assertNotEqual(first["reuse_context_revision"], second["reuse_context_revision"])

    def test_failed_duplicate_and_mutated_evidence_never_hide_behind_old_pass(self):
        _, original = self.certificate()
        for kind in ("failed", "duplicate", "evidence", "run_id", "missing_receipt"):
            with self.subTest(kind=kind):
                task = copy.deepcopy(original)
                rows = task["execution"]["result"]["verification"]
                row = next(item for item in rows if item["check_id"] == "experiment.counter")
                if kind == "failed":
                    rows.append({**copy.deepcopy(row), "status": "failed"})
                elif kind == "duplicate":
                    rows.append(copy.deepcopy(row))
                elif kind == "evidence":
                    row["evidence"] = "Agent claims this passed"
                elif kind == "run_id":
                    row["verification_context"]["run_id"] = "invented"
                else:
                    task["execution"].pop(evidence_reuse.CHECKS)
                task["execution"]["commitBusinessRecheck"].pop("checksEvidence", None)
                self.assertEqual(self.select(task)[0], [])

    def test_completed_transport_and_original_artifact_are_required(self):
        _, original = self.certificate()
        for kind in ("no_tools", "unapplied", "interrupted", "unknown_run", "executor",
                     "no_command", "failed_command", "composite_command", "multiline_command", "writing_run"):
            with self.subTest(kind=kind):
                task = copy.deepcopy(original)
                task["execution"]["commitBusinessRecheck"].pop("checksEvidence", None)
                receipt = next(iter(task["execution"][evidence_reuse.CHECKS].values()))
                run = next(row for row in task["knowledgeUsage"]["runs"] if row["id"] == receipt["run"]["runId"])
                if kind == "no_tools": receipt["run"]["toolCompletions"] = 0
                elif kind == "unapplied": run["outputApplied"] = False
                elif kind == "interrupted": run["status"] = "interrupted"
                elif kind == "unknown_run": run["id"] = "unknown"
                elif kind == "no_command": receipt["run"].pop("commandExecutions")
                elif kind == "failed_command": receipt["run"]["commandExecutions"][0]["exitCode"] = 2
                elif kind == "composite_command": receipt["run"]["commandExecutions"][0]["command"] += " && echo done"
                elif kind == "multiline_command": receipt["run"]["commandExecutions"][0]["command"] += "\necho done"
                elif kind == "writing_run": receipt["run"]["sessionSlot"] = "execution"
                else: receipt["executor"] = "old runner"
                self.assertEqual(self.select(task)[0], [])
        task = copy.deepcopy(original)
        receipt = next(iter(task["execution"][evidence_reuse.CHECKS].values()))
        Path(receipt["run"]["outputPath"]).write_text('{}')
        self.assertEqual(self.select(task)[0], [])

    def test_review_requires_exact_scope_current_basis_result_and_no_new_finding(self):
        _, original = self.certificate()
        receipt = original["execution"][evidence_reuse.REVIEW]
        def reusable(task=original, paths=None, basis=None, result=None):
            with mock.patch.object(server, "CODEX_BIN", sys.executable):
                return evidence_reuse.reusable_review(server.DEVICE_CONTROLLER, task,
                    receipt["paths"] if paths is None else paths, receipt["basis"] if basis is None else basis,
                    original["execution"]["result"] if result is None else result)
        self.assertTrue(reusable())
        self.assertTrue(reusable(paths=receipt["paths"][:1]))
        self.assertIsNone(reusable(paths=[*receipt["paths"], "Doc/new-plan.md"]))
        for key in receipt["basis"]:
            with self.subTest(key=key):
                self.assertIsNone(reusable(basis={**receipt["basis"], key: "new"}))
        task = copy.deepcopy(original)
        task["execution"]["review"]["findings"] = [{"title": "new actual failure"}]
        self.assertIsNone(reusable(task=task))
        for field, value in (("reviewMethod", "challenge"), ("requiresFreshReviewSession", True),
                             ("reviewBindingErrors", ["changed policy"])):
            task = copy.deepcopy(original)
            task["execution"][field] = value
            self.assertIsNone(reusable(task=task))
        result = copy.deepcopy(original["execution"]["result"])
        result["verification"][0]["status"] = "failed"
        self.assertIsNone(reusable(result=result))
        for kind in ("skipped", "identity", "new_check", "issue", "blocker"):
            result = copy.deepcopy(original["execution"]["result"])
            row = next(row for row in result["verification"] if row["status"] == "passed")
            if kind == "skipped": row["status"] = "skipped"
            elif kind == "identity": row["scope"] += " changed"
            elif kind == "new_check": result["verification"].append(copy.deepcopy(row))
            elif kind == "issue": result["issues"] = [{"id": "new", "status": "open"}]
            else: result["blockers"] = ["new actual failure"]
            self.assertIsNone(reusable(result=result), kind)
        result = copy.deepcopy(original["execution"]["result"])
        row = next(row for row in result["verification"] if row["status"] == "passed")
        row["verification_context"]["run_id"] = "another-completed-readonly-run"
        row["evidence"] = "Fresh same-input successful command evidence"
        comparison = reusable(result=result)
        self.assertTrue(comparison)
        self.assertNotEqual(comparison["reuseComparison"]["reviewedEvidenceDigest"],
                            comparison["reuseComparison"]["currentEvidenceDigest"])

    def test_review_failure_retries_review_without_repeating_completed_checks(self):
        task_id = self.ready()
        failed = {**self.fixture.review_result(task_id), "verdict": "needs_fix",
                  "findings": [{"severity": "P2", "title": "real failure", "detail": "must inspect",
                                "file": self.fixture.code_path, "line": 1}]}
        task, first = self.recheck(task_id, review=failed)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "needs_attention")
        before = copy.deepcopy(task["execution"]["result"])
        task, second = self.recheck(task_id)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "complete",
                         task["execution"]["commitBusinessRecheck"].get("error"))
        self.assertEqual([row["phase"] for row in first["calls"]], ["commitBusinessChecks", "review"])
        self.assertEqual([row["phase"] for row in second["calls"]], ["review"])
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"][-1]["review"], failed)
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"][-1]["previousReviewFindings"], [])
        self.assertEqual(task["execution"]["result"]["manual_cases"], before["manual_cases"])

    def test_partly_failed_batch_reruns_only_failed_identity(self):
        proposal = self.fixture.proposal()
        second = {**proposal["checks"][0], "check_id": "experiment.second", "scope": "second independent boundary"}
        proposal["checks"].append(second)
        task_id = self.fixture.ready_contract(proposal)

        def two_rows(identity, prompt=""):
            result = self.fixture.result(identity)
            row = copy.deepcopy(result["verification"][0])
            row.update(check_id=second["check_id"], scope=second["scope"])
            result["verification"].append(row)
            return result

        with self.fixture.models({"execution": two_rows, "review": self.fixture.review_result}) as calls:
            self.fixture.run_execution(task_id, calls)
        server.TASKS[task_id].update(stage="commit", acceptanceMode="device_after_commit")
        base.controller.run(["git", "add", "-A"], self.repo)
        base.controller.run(["git", "commit", "-m", "isolated initial implementation"], self.repo)
        failed = two_rows(task_id)
        failed = {key: failed[key] for key in ("summary", "rule_contract_digest", "verification")}
        failed["verification"] = [row for row in failed["verification"] if row["status"] == "passed"]
        failed["verification"][-1].update(status="failed", result="second boundary still fails")
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        task, first = self.recheck(task_id, checks=failed)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "needs_attention")
        self.assertEqual(task["execution"]["result"], before)

        def only_failed(identity, prompt):
            schema = json.loads(sorted(server.task_dir(identity).glob("commit-business-checks-*.schema.json"))[-1].read_text())
            self.assertEqual(schema["properties"]["verification"]["items"]["properties"]["check_id"]["enum"],
                             [second["check_id"]])
            row = copy.deepcopy(failed["verification"][-1])
            row.update(status="passed", result="actual new boundary evidence")
            return {"summary": "failed boundary now checked", "rule_contract_digest": failed["rule_contract_digest"],
                    "verification": [row]}

        task, second_calls = self.recheck(task_id, checks=only_failed)
        record = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(record["status"], "complete", record.get("error"))
        self.assertEqual(len(record["reusedChecks"]), 1)
        self.assertEqual([row["phase"] for row in first["calls"]], ["commitBusinessChecks"])
        self.assertEqual([row["phase"] for row in second_calls["calls"]], ["commitBusinessChecks", "review"])
        current = {row["check_id"]: row for row in task["execution"]["result"]["verification"]}
        self.assertNotEqual(current["experiment.counter"]["verification_context"]["run_id"],
                            current["experiment.second"]["verification_context"]["run_id"])
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"][-1]["checksReport"], failed)

    def test_normal_execution_is_not_rebound_and_fresh_six_file_business_receipt_is_reusable(self):
        task_id = self.fixture.ready_contract()
        task = server.TASKS[task_id]
        plan = self.repo / "Doc/plans/active/review-reuse-fixture.md"
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text("Previously committed Plan\n")
        task["plan"]["finalPath"] = str(plan)
        plan_relative = plan.relative_to(self.repo).as_posix()
        task.setdefault("paths", {})["planRelative"] = plan_relative
        extras = ["Doc/reuse-fixture-one.md", "Doc/reuse-fixture-two.md", "Doc/reuse-fixture-three.md"]
        five = [self.fixture.code_path, self.fixture.own_log, *extras]
        for name in extras:
            (self.repo / name).write_text("Existing documentation\n")
        base.controller.run(["git", "add", "-A"], self.repo)
        base.controller.run(["git", "commit", "-m", "isolated six tracked input files"], self.repo)
        # A pre-existing unowned Plan edit, not one of the five execution writes.
        plan.write_text(task["plan"]["markdown"])

        def implement(identity, prompt):
            for name in five:
                path = self.repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text((path.read_text() if path.exists() else "") + "\nScoped implementation evidence\n")
            payload = self.fixture.result(identity)
            payload["changed_files"] = five
            return payload

        with self.recorded_models({"execution": implement, "review": self.fixture.review_result}) as first:
            self.fixture.run_execution(task_id, first)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["status"], "complete", task["execution"].get("error"))
        receipt = task["execution"].get(evidence_reuse.REVIEW) or {}
        six = sorted([*five, plan_relative])
        self.assertEqual(receipt.get("paths"), six)
        self.assertFalse(task["execution"].get(evidence_reuse.CHECKS))
        self.assertNotIn(plan_relative, task["execution"].get("taskChangedFiles") or [])
        self.assertEqual([row["phase"] for row in first["calls"]], ["execution", "review"])
        before = copy.deepcopy(task["execution"]["result"])
        server.TASKS[task_id].update(stage="commit", acceptanceMode="device_after_commit")
        with self.recorded_models({"commitBusinessChecks": self.report}) as second:
            status = server.git_status(self.repo)
            response = self.fixture.post(task_id, "commit/recheck-working-tree", {
                "head": status["head"], "digest": status["digest"], "repairPaths": six})
            self.fixture.assert_post_ok(response)
            self.fixture.drain(second)
        task = server.get_task_copy(task_id)
        record = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(record["status"], "complete", record.get("error"))
        self.assertEqual([row["phase"] for row in second["calls"]], ["commitBusinessChecks"])
        self.assertTrue(record["reusedReview"])
        comparison = record["reviewReuseComparison"]
        self.assertNotEqual(comparison["reviewedEvidenceDigest"], comparison["currentEvidenceDigest"])
        self.assertEqual(task["execution"][evidence_reuse.REVIEW]["paths"], six)
        self.assertEqual(task["execution"]["result"]["manual_cases"], before["manual_cases"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertIn(plan_relative, task["execution"]["taskChangedFiles"])
        current_verification = copy.deepcopy(task["execution"]["result"]["verification"])
        with self.recorded_models({}) as third:
            status = server.git_status(self.repo)
            response = self.fixture.post(task_id, "commit/recheck-working-tree", {
                "head": status["head"], "digest": status["digest"], "repairPaths": six})
            self.fixture.assert_post_ok(response)
            self.fixture.drain(third)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "complete",
                         task["execution"]["commitBusinessRecheck"].get("error"))
        self.assertEqual(third["calls"], [])
        self.assertEqual(task["execution"]["result"]["verification"], current_verification)


if __name__ == "__main__":
    unittest.main()
