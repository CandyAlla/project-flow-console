from __future__ import annotations

import copy
import json
import unittest
from unittest import mock

import test_controller as controller_helpers


server = controller_helpers.server


class ExecutionCompletionGateTests(unittest.TestCase):
    setUp = controller_helpers.ControllerTests.setUp
    tearDown = controller_helpers.ControllerTests.tearDown
    seed_execution_task = controller_helpers.ControllerTests.seed_execution_task
    quick_result = controller_helpers.ControllerTests.quick_result

    def execute(self, task_id, mode, payload=None, writes=None, **kwargs):
        payload = copy.deepcopy(payload if payload is not None else self.quick_result())
        if writes is not None:
            # A real agent must declare its own writes in changed_files; the
            # ownership gate only attributes declared or receipted deltas.
            payload["changed_files"] = list(writes)

        def implementation(*_args, **_kwargs):
            for path, content in (writes or {}).items():
                destination = self.repo / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(content, encoding="utf-8")
            return payload, "execution-thread"

        runner = "run_app_server_structured" if mode == "fast" else "run_implementation"
        with mock.patch.object(server, runner, side_effect=implementation), mock.patch.object(
            server, "run_review", return_value={"verdict": "pass", "summary": "Passed", "findings": []}
        ) as review:
            if mode == "fast":
                server.quick_execution_job(task_id, "", **kwargs)
            else:
                server.execution_job(task_id, "", **kwargs)
        return server.get_task_copy(task_id), review

    def assert_incomplete(self, task, review):
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertEqual(task["execution"]["phase"], "implementation")
        self.assertTrue(task["execution"]["completionBlockers"])
        self.assertIsNotNone(task["execution"]["result"])
        self.assertIsNone(task["execution"]["review"])
        review.assert_not_called()

    def test_empty_and_document_only_delivery_never_reaches_review_or_verify(self):
        for mode in ("standard", "fast"):
            for writes in ({}, {f"docs/{mode}.md": "Implementation still blocked\n"}):
                with self.subTest(mode=mode, writes=writes):
                    task, review = self.execute(self.seed_execution_task(), mode, writes=writes)
                    self.assert_incomplete(task, review)
                    self.assertEqual(task["execution"]["result"]["changed_files"], list(writes))
                    self.assertEqual(task["execution"]["taskChangedFiles"], list(writes))

    def test_explicit_blocked_partial_and_blockers_preserve_real_implementation(self):
        for mode in ("standard", "fast"):
            for index, update in enumerate((
                {"outcome": "blocked", "blockers": ["SDK access unavailable"]},
                {"outcome": "partial", "blockers": ["One behavior still missing"]},
                {"outcome": "completed", "blockers": ["Unresolved decision"]},
            )):
                with self.subTest(mode=mode, update=update):
                    payload = {**self.quick_result(), **update}
                    path = f"{mode}-{index}.cs"
                    task, review = self.execute(self.seed_execution_task(), mode, payload, {path: "class Feature {}\n"})
                    self.assert_incomplete(task, review)
                    self.assertIn(path, task["execution"]["taskChangedFiles"])
                    self.assertEqual(task["execution"]["result"]["outcome"], update["outcome"])

    def test_failed_check_blocks_but_skipped_check_remains_manual_verification(self):
        for mode in ("standard", "fast"):
            for check_status in ("failed", "skipped"):
                with self.subTest(mode=mode, check_status=check_status):
                    payload = self.quick_result()
                    payload["verification"] = [{"check": "Device check", "status": check_status, "result": check_status}]
                    task, review = self.execute(self.seed_execution_task(), mode, payload, {f"{mode}-{check_status}.cs": "class Feature {}"})
                    if check_status == "failed":
                        self.assert_incomplete(task, review)
                    else:
                        self.assertEqual(task["stage"], "verify")
                        self.assertEqual(task["execution"]["status"], "complete")

    def test_approved_documentation_task_allows_real_document_delivery(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id = self.seed_execution_task()
                server.TASKS[task_id]["plan"]["result"] = {"delivery_kind": "documentation"}
                task, _ = self.execute(task_id, mode, writes={f"docs/delivery-{mode}.md": "Requested guide"})
                self.assertEqual(task["stage"], "verify")

    def test_documentation_type_cannot_be_selected_by_execution_payload(self):
        task_id = self.seed_execution_task()
        payload = {**self.quick_result(), "delivery_kind": "documentation"}
        task, review = self.execute(task_id, "fast", payload, {"docs/backfill.md": "Only a plan"})
        self.assert_incomplete(task, review)

    def test_existing_unrelated_code_or_checkpoint_claim_does_not_count(self):
        (self.repo / "unrelated.cs").write_text("class Existing {}")
        task_id = self.seed_execution_task()
        server.TASKS[task_id]["execution"].update({
            "flowMode": "fast", "status": "partial", "checkpoint": {"changedFiles": ["unrelated.cs"]},
        })
        task, review = self.execute(task_id, "fast")
        self.assert_incomplete(task, review)

    def test_legacy_outcome_does_not_bypass_actual_change_requirement(self):
        payload = self.quick_result()
        payload.pop("outcome")
        payload.pop("blockers")
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task, review = self.execute(self.seed_execution_task(), mode, payload)
                self.assert_incomplete(task, review)

    def test_retry_can_finish_validation_of_own_unchanged_implementation(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id = self.seed_execution_task()
                first, _ = self.execute(task_id, mode, {**self.quick_result(), "outcome": "partial"}, {f"{mode}-owned.cs": "class Feature {}"})
                self.assertEqual(first["execution"]["status"], "needs_attention")
                completed, review = self.execute(task_id, mode)
                self.assertEqual(completed["stage"], "verify")
                self.assertEqual(completed["execution"]["status"], "complete")
                if mode == "standard":
                    self.assertEqual(review.call_args.kwargs["changed_files"], ["standard-owned.cs"])

    def test_owned_evidence_is_rejected_if_later_changed_externally(self):
        task_id = self.seed_execution_task()
        self.execute(task_id, "standard", {**self.quick_result(), "outcome": "partial"}, {"owned.cs": "class Feature {}"})
        (self.repo / "owned.cs").write_text("class ExternalRewrite {}")
        task, review = self.execute(task_id, "standard")
        self.assert_incomplete(task, review)

    def test_incomplete_acceptance_fix_retry_preserves_targeted_repair_mode(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id = self.seed_execution_task()
                first, review = self.execute(
                    task_id, mode, {**self.quick_result(), "outcome": "partial"},
                    {f"{mode}-repair.cs": "class Repair {}"}, acceptance_fix=True,
                )
                self.assert_incomplete(first, review)
                server.prepare_execution_request(task_id, False, flow_mode=mode)
                server.TASKS[task_id]["execution"]["status"] = "queued"
                self.assertTrue(server.TASKS[task_id]["execution"]["recheckBlockers"])
                # Recheck routing is covered independently; this test isolates
                # retaining the targeted repair mode after ordinary retry.
                with mock.patch.object(server, "recheck_execution_blockers", return_value=True):
                    completed, _ = self.execute(task_id, mode)
                self.assertEqual(completed["execution"]["mode"], "acceptance_fix")
                self.assertEqual(completed["stage"], "verify")

    def test_reverted_implementation_cannot_be_completion_evidence(self):
        task_id = self.seed_execution_task()
        self.execute(task_id, "standard", {**self.quick_result(), "outcome": "partial"}, {"owned.cs": "class Feature {}"})
        (self.repo / "owned.cs").unlink()
        task, review = self.execute(task_id, "standard")
        self.assert_incomplete(task, review)

    def test_configuration_resources_and_real_deletions_count_as_implementation(self):
        for path in ("settings.json", "Assets/Feature.prefab", "ProjectSettings/ProjectVersion.txt"):
            with self.subTest(path=path):
                task, _ = self.execute(self.seed_execution_task(), "fast", writes={path: "configuration"})
                self.assertEqual(task["stage"], "verify")
        (self.repo / "obsolete.cs").write_text("class Obsolete {}")
        controller_helpers.run(["git", "add", "obsolete.cs"], self.repo)
        controller_helpers.run(["git", "commit", "-m", "obsolete source baseline"], self.repo)
        task_id = self.seed_execution_task()

        def delete(*_args, **_kwargs):
            (self.repo / "obsolete.cs").unlink()
            return {**self.quick_result(), "changed_files": ["obsolete.cs"]}, "delete-thread"

        with mock.patch.object(server, "run_app_server_structured", side_effect=delete):
            server.quick_execution_job(task_id, "")
        self.assertEqual(server.get_task_copy(task_id)["stage"], "verify")

    def test_logs_and_named_text_reports_cannot_replace_implementation(self):
        task_id = self.seed_execution_task()
        for path in (
            "acceptance.log", "README.txt", "CHANGELOG.txt", "LICENSE", "NOTICE.txt", "AGENTS.txt",
            "report-2026-09-20.txt", "test_results.txt", "验收报告.txt",
        ):
            with self.subTest(path=path):
                task = server.get_task_copy(task_id)
                task["execution"].update(taskChangedFiles=[path], taskChangedFileFingerprints={path: "changed"})
                blockers = server.execution_completion_blockers(task, self.quick_result(), {path: "changed"}, [path])
                self.assertTrue(any("仅有文档改动" in item for item in blockers))

    def test_text_configuration_and_application_html_remain_implementation(self):
        task_id = self.seed_execution_task()
        for path in ("ProjectSettings/ProjectVersion.txt", "Assets/Resources/levels.txt", "index.html", "pages/feature.html"):
            with self.subTest(path=path):
                task = server.get_task_copy(task_id)
                task["paths"]["htmlRelative"] = "plan-preview.html"
                task["execution"].update(taskChangedFiles=[path], taskChangedFileFingerprints={path: "changed"})
                self.assertEqual(server.execution_completion_blockers(task, self.quick_result(), {path: "changed"}, [path]), [])
        task = server.get_task_copy(task_id)
        task["paths"]["htmlRelative"] = "plan-preview.html"
        for path in ("plan-preview.html", "docs/guide.html"):
            with self.subTest(path=path):
                self.assertTrue(server.execution_path_is_documentation(task, path))

    def test_blocked_plan_prevents_worker_and_review_only_execution(self):
        task_id = self.seed_execution_task()
        server.TASKS[task_id]["plan"]["result"] = {"blocking_issues": ["Unresolved behavior"]}
        with mock.patch.object(server, "run_implementation") as implementation, mock.patch.object(server, "run_app_server_structured") as fast:
            for function, options in ((server.execution_job, {}), (server.execution_job, {"retry_review_only": True}), (server.quick_execution_job, {})):
                with self.subTest(function=function, options=options), self.assertRaises(server.WorkflowError):
                    function(task_id, "", **options)
        implementation.assert_not_called()
        fast.assert_not_called()

    def test_schemas_require_explicit_outcome_and_blockers(self):
        for name in ("execution", "acceptance-fix"):
            schema = json.loads((server.SCHEMA_ROOT / f"{name}.schema.json").read_text())
            self.assertIn("outcome", schema["required"])
            self.assertIn("blockers", schema["required"])
            self.assertEqual(schema["properties"]["outcome"]["enum"], ["completed", "ready_for_verification", "blocked", "partial"])
            self.assertIn("issues", schema["required"])


if __name__ == "__main__":
    unittest.main()
