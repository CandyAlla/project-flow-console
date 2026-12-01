"""Actual runner schemas reject a pass that omits pending finding coverage."""
import json
import unittest
from unittest import mock

import test_review_obligations_flow as flow
import test_structured_output_recovery as transport

server = flow.server


class ReviewObligationsCliTests(unittest.TestCase):
    tearDown = flow.ReviewObligationsFlowTests.tearDown
    quick_result = flow.ReviewObligationsFlowTests.quick_result
    previous = flow.ReviewObligationsFlowTests.previous
    response = flow.ReviewObligationsFlowTests.response
    cli = transport.StructuredOutputRecoveryTests.cli

    def setUp(self):
        flow.ReviewObligationsFlowTests.setUp(self)
        self.calls = []
        patch = mock.patch.object(server, "shared_memory_context", return_value="")
        patch.start()
        self.addCleanup(patch.stop)

    def test_cli_rejection_and_fresh_review_preserve_and_close_original_obligation(self):
        self.task["execution"]["review"] = self.previous()
        missing = {"verdict": "pass", "summary": "Omitted the old finding", "findings": [], "verification_gaps": []}
        with self.cli([missing, self.response]):
            with self.assertRaises(server.ExecutionServiceError) as caught:
                server.run_review(self.task_id, {}, changed_files=["feature.cs"])
            self.assertEqual(caught.exception.code, "structured_output")
            self.assertEqual(len(self.task["execution"]["reviewObligationRequest"]["obligations"]), 1)
            report = server.run_review(self.task_id, {}, changed_files=["feature.cs"])
        self.assertEqual(server.task_rules.review_binding(self.task, report), [])
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(self.task["verification"]["approved"])


class ReviewObligationsAppTests(unittest.TestCase):
    setUp = transport.AppStructuredOutputRecoveryTests.setUp
    tearDown = transport.AppStructuredOutputRecoveryTests.tearDown
    seed_execution_task = transport.AppStructuredOutputRecoveryTests.seed_execution_task
    configure_connections = transport.AppStructuredOutputRecoveryTests.configure_connections
    seed_app = transport.AppStructuredOutputRecoveryTests.seed_app
    item = transport.AppStructuredOutputRecoveryTests.item
    command = transport.AppStructuredOutputRecoveryTests.command
    message = transport.AppStructuredOutputRecoveryTests.message
    completion = transport.AppStructuredOutputRecoveryTests.completion
    run_review = transport.AppStructuredOutputRecoveryTests.run_review

    def test_app_runner_requires_coverage_fields_for_pending_findings(self):
        task_id = self.seed_app()
        task = server.TASKS[task_id]
        request = server.review_obligations.request(flow.ReviewObligationsFlowTests.previous(self), {"head": "test"})
        task["execution"]["reviewObligationRequest"] = request
        report = {"verdict": "pass", "summary": "Omitted original finding", "findings": [], "verification_gaps": []}
        with self.assertRaises(server.ExecutionServiceError) as caught:
            self.run_review(task_id, json.dumps(report))
        self.assertEqual(caught.exception.code, "structured_output")
        self.assertEqual(task["execution"]["reviewObligationRequest"], request)


if __name__ == "__main__":
    unittest.main()
