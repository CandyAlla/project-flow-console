"""Exercise external-revision adoption against a real isolated Git checkout."""
import copy
import hashlib
import json
import os
import unittest
from unittest import mock

import reviewed_worktree_adoption as adoption
import test_controller as controller


server = controller.server


class ReviewedWorktreeAdoptionTests(unittest.TestCase):
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    checker = "Tools/audit.py"
    anchor = "Tools/fixtures/reward/cases.json"
    evidence = "Tools/fixtures/reward/reward_sheet.json"
    config = "config.json"
    log = "Doc/logs/task.md"

    def write(self, path, data):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data)

    def setUp(self):
        controller.ControllerTests.setUp(self)
        self.task_id = self.seed_execution_task()
        self.task = server.TASKS[self.task_id]
        self.task["worktree"]["branch"] = server.git_status(self.repo)["branch"]
        self.task["plan"]["markdown"] = f"Verify the reward using {self.checker} and {self.anchor}."
        for path, body in [(self.checker, "check()"), (self.anchor, "[]"), (self.config, "[]"),
                           (self.log, "original log"), ("plan.md", "approved plan with later notes")]:
            self.write(path, body)
        original = server.worktree_change_snapshot(self.repo)
        owned = sorted([self.checker, self.anchor, self.config, self.log])
        self.task["execution"].update(
            status="interrupted", phase="stopping", flowMode="standard", mode="standard",
            taskChangedFiles=owned, taskMixedChangedFiles=["plan.md"], taskUnattributedChangedFiles=[],
            taskChangedFileFingerprints={path: original[path] for path in owned},
            implementationAttempt={"id": "original-execution", "worktree": str(self.repo),
                                   "status": "completed", "beforeSnapshot": {}, "afterSnapshot": original},
            result={"verification": [{"status": "failed"}]},
            completionBlockers=["device scan"], review={"verdict": "needs_fix"})
        self.original = copy.deepcopy(self.task)
        self.write(self.config, '["A","B"]')
        self.write(self.checker, "FIX = 'Tools/fixtures/reward/'\nrows = read(FIX + 'reward_sheet.json')\n")
        self.write(self.evidence, '[{"row":1,"id":"A"}]')
        self.write(self.log, "new log and row evidence")

    def view(self):
        return adoption.candidate(server.DEVICE_CONTROLLER, self.task)

    def payload(self, paths=None):
        view = self.view()
        rows = view["files"] if paths is None else [r for r in view["files"] if r["path"] in paths]
        return {"digest": view["digest"], "confirmCandidateScope": True,
                "files": [{k: row[k] for k in ("path", "sha256")} for row in rows],
                "reason": "Task owner authorized the listed changes.",
                "evidence": "I compared source workbook r152, the candidate bytes and the test scope."}

    def apply(self, payload):
        return adoption.adopt(server.DEVICE_CONTROLLER, self.task_id, payload)

    def test_selects_explicit_scope_persists_provenance_and_preserves_gates(self):
        payload = self.payload()
        self.assertEqual({r["path"] for r in payload["files"]}, {self.config, self.checker, self.evidence, self.log})
        for r in payload["files"]:
            self.assertEqual(r["sha256"], hashlib.sha256((self.repo / r["path"]).read_bytes()).hexdigest())
        before = server.worktree_change_snapshot(self.repo)
        result = self.apply(payload)
        execution = result["execution"]
        receipt = execution["reviewedWorktreeAdoptions"][-1]
        self.assertEqual(receipt["digest"], payload["digest"])
        self.assertEqual(receipt["sourceAttemptId"], "original-execution")
        self.assertTrue(receipt["confirmCandidateScope"])
        self.assertEqual(receipt["reason"], payload["reason"])
        for row in receipt["files"]:
            self.assertEqual(row["previousFingerprint"], self.original["execution"]["taskChangedFileFingerprints"].get(row["path"]))
            self.assertEqual(row["fingerprint"], before[row["path"]])
        new = next(row for row in receipt["files"] if row["path"] == self.evidence)
        self.assertEqual(new["anchors"], [self.anchor])
        self.assertEqual(new["references"][0]["path"], self.checker)
        self.assertEqual(set(execution["taskChangedFiles"]), set(self.original["execution"]["taskChangedFiles"]) | {self.evidence})
        self.assertEqual(execution["taskChangedFileFingerprints"][self.evidence], before[self.evidence])
        for key in ("review", "result", "completionBlockers", "phase", "status",
                    "taskMixedChangedFiles", "taskUnattributedChangedFiles", "implementationAttempt"):
            self.assertEqual(execution[key], self.original["execution"][key])
        for key in ("verification", "git", "stage"):
            self.assertEqual(result[key], self.original[key])
        self.assertEqual(server.worktree_change_snapshot(self.repo), before)
        self.assertEqual(json.loads(server.task_file(self.task_id).read_text())["execution"]["reviewedWorktreeAdoptions"], [receipt])
        self.assertIsNone(self.view())
        self.assertEqual(self.apply(payload)["execution"]["reviewedWorktreeAdoptions"], [receipt])
        self.write(self.config, "a later change")
        with self.assertRaises(server.WorkflowError):
            self.apply(payload)
        self.assertEqual(len(execution["reviewedWorktreeAdoptions"]), 1)

    def test_selective_registration_and_separate_confirmations(self):
        self.apply(self.payload([self.config]))
        self.assertEqual({r["path"] for r in self.view()["files"]}, {self.checker, self.log, self.evidence})
        with self.assertRaisesRegex(server.WorkflowError, "同时"):
            self.apply(self.payload([self.evidence]))
        self.apply(self.payload([self.checker]))
        self.apply(self.payload([self.evidence]))
        self.assertEqual([r["path"] for r in self.view()["files"]], [self.log])

    def test_registration_publishes_current_checks_once_without_requiring_review(self):
        self.task["execution"]["baselineSkillAssessment"] = {"obsolete": True}
        payload = self.payload()
        with mock.patch.object(server, "blocking_verification_checks", wraps=server.blocking_verification_checks) as scan:
            result = self.apply(payload)
            self.apply(payload)
            scan.assert_called_once()
        execution = result["execution"]
        self.assertNotIn("baselineSkillAssessment", execution)
        self.assertEqual(execution["checkResults"]["basis"]["code_digest"], server.git_status(self.repo)["digest"])
        self.assertEqual(execution["result"]["verification"], self.original["execution"]["result"]["verification"])
        self.assertFalse(result["verification"]["approved"])

    def test_drift_during_projection_preserves_registration_and_newer_state(self):
        payload = self.payload()
        refresh = server.blocking_verification_checks

        def change_during_scan(staged, result):
            refresh(staged, result)
            with server.mutate_task(self.task_id) as live:
                live.setdefault("userInputHistory", []).append({"note": "new instructions during scan"})
                live["execution"]["checkResults"] = {"revision": "newer"}

        with mock.patch.object(server, "blocking_verification_checks", side_effect=change_during_scan):
            task = self.apply(payload)
        self.assertEqual(task["execution"]["checkResults"], {"revision": "newer"})
        receipt, = task["execution"]["reviewedWorktreeAdoptions"]
        self.assertEqual(receipt["digest"], payload["digest"])
        self.assertNotIn("checkProjectionDigest", receipt)

    def test_plan_file_drift_during_scan_with_same_task_state_keeps_ownership(self):
        payload = self.payload()
        refresh = server.blocking_verification_checks

        def change_after_scan(staged, result):
            refresh(staged, result)
            self.write("plan.md", "A newer candidate")

        with mock.patch.object(server, "blocking_verification_checks", side_effect=change_after_scan):
            task = self.apply(payload)
        self.assertNotIn("checkResults", task["execution"])
        receipt, = task["execution"]["reviewedWorktreeAdoptions"]
        self.assertEqual(receipt["digest"], payload["digest"])

    def test_scan_failure_keeps_registration_retryable_and_removes_obsolete_projection(self):
        self.task["execution"]["checkResults"] = {"basis": "old candidate"}
        self.task["execution"]["baselineSkillAssessment"] = {"obsolete": True}
        payload = self.payload()
        with mock.patch.object(server, "blocking_verification_checks", side_effect=OSError("checkout busy")):
            registered = self.apply(payload)
        self.assertNotIn("checkResults", registered["execution"])
        self.assertNotIn("baselineSkillAssessment", registered["execution"])
        self.assertEqual(registered["execution"]["result"], self.original["execution"]["result"])
        retried = self.apply(payload)
        self.assertEqual(len(retried["execution"]["reviewedWorktreeAdoptions"]), 1)
        self.assertTrue(retried["execution"]["checkResults"]["basis"]["code_digest"])

    def test_stale_bytes_scope_and_plan_and_unselected_files(self):
        for mutate in (
            lambda: self.write(self.config, '["C"]'),
            lambda: self.write("unrelated.txt", "parallel change"),
            lambda: self.task["plan"].update(markdown="changed approved body"),
            lambda: self.task["execution"]["taskMixedChangedFiles"].append(self.log),
            lambda: self.task.setdefault("userInputHistory", []).append({"note": "new instructions"}),
            lambda: self.task["execution"]["completionBlockers"].append("new failure"),
        ):
            payload = self.payload()
            mutate()
            with self.assertRaises(server.WorkflowError):
                self.apply(payload)
            self.assertNotIn("reviewedWorktreeAdoptions", self.task["execution"])

    def test_rejects_forged_or_ambiguous_selections(self):
        for update in (
            {"confirmCandidateScope": 1}, {"evidence": " "}, {"files": []},
            {"files": [{"path": self.config, "sha256": "0" * 64}]},
            {"files": [{"path": "plan.md", "sha256": "f" * 64}]},
            {"files": [{"path": "../scope", "sha256": "f" * 64}]},
        ):
            with self.assertRaises(server.WorkflowError):
                self.apply({**self.payload(), **update})
        payload = self.payload()
        with self.assertRaises(server.WorkflowError):
            self.apply({**payload, "files": payload["files"] * 2})
        self.assertEqual(self.task["execution"]["taskChangedFileFingerprints"],
                         self.original["execution"]["taskChangedFileFingerprints"])

    def test_evidence_must_be_supported_by_the_approved_task_consumer(self):
        self.write(self.checker, "# read('Tools/fixtures/reward/reward_sheet.json')\n"
                   "print('Tools/fixtures/reward/reward_sheet.json')\n"
                   "read('Tools/fixtures/other/reward_sheet.json')\n")
        self.assertNotIn(self.evidence, [row["path"] for row in self.view()["files"]])
        self.write(self.checker, f"read('{self.evidence}')")
        self.write(self.evidence, "invalid JSON")
        self.assertNotIn(self.evidence, [row["path"] for row in self.view()["files"]])
        self.write(self.evidence, "[]")
        os.chmod(self.repo / self.evidence, 0o755)
        self.assertNotIn(self.evidence, [row["path"] for row in self.view()["files"]])
        (self.repo / self.evidence).unlink()
        (self.repo / self.evidence).symlink_to(self.repo / self.config)
        self.assertNotIn(self.evidence, [row["path"] for row in self.view()["files"]])

    def test_existing_unowned_file_or_unknown_baseline_cannot_become_new_evidence(self):
        attempt = self.task["execution"]["implementationAttempt"]
        for key in ["beforeSnapshot", "afterSnapshot"]:
            with self.subTest(key=key), mock.patch.dict(attempt[key], {self.evidence: "f" * 64}):
                self.assertNotIn(self.evidence, [r["path"] for r in self.view()["files"]])
        with mock.patch.dict(attempt, {"beforeSnapshot": None}):
            self.assertNotIn(self.evidence, [r["path"] for r in self.view()["files"]])
        history = self.task["execution"].setdefault("implementationAttemptHistory", [])
        history.append({**attempt, "id": "prior", "afterSnapshot": {self.evidence: "a" * 64}})
        self.assertNotIn(self.evidence, [r["path"] for r in self.view()["files"]])

    def test_rejects_busy_final_or_wrong_branch(self):
        for group, update in [
            ("execution", {"flowMode": "fast"}), ("execution", {"status": "running"}),
            ("git", {"committed": True}), ("verification", {"approved": True}),
            ("worktree", {"branch": "other"}), ("plan", {"approved": False}),
        ]:
            with self.subTest(update=update), mock.patch.dict(self.task[group], update):
                self.assertIsNone(self.view())
        for update in [{"stage": "verify"}, {"activeJob": "execution"}, {"jobState": "queued"}]:
            with self.subTest(update=update), mock.patch.dict(self.task, update):
                self.assertIsNone(self.view())

    def test_rejects_drift_during_adoption(self):
        payload = self.payload()
        snapshot = server.worktree_change_snapshot
        calls = []
        def drift(root):
            calls.append(True)
            if len(calls) == 2:
                self.write(self.config, "changed during registration")
            return snapshot(root)
        with mock.patch.object(server, "worktree_change_snapshot", side_effect=drift):
            with self.assertRaisesRegex(server.WorkflowError, "登记期间"):
                self.apply(payload)
        self.assertNotIn("reviewedWorktreeAdoptions", self.task["execution"])


if __name__ == "__main__":
    unittest.main()
