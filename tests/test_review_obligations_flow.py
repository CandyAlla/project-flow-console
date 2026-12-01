"""Exercise actual controller Review handoff with isolated Git and model I/O."""
import copy
import unittest
from unittest import mock

import review_obligations
import test_challenge_review_flow as fixture
import test_review_recovery_ui as ui_fixture

server = fixture.server


class ReviewObligationsFlowTests(unittest.TestCase):
    setUp = fixture.ChallengeReviewFlowTests.setUp
    tearDown = fixture.ChallengeReviewFlowTests.tearDown
    quick_result = fixture.ChallengeReviewFlowTests.quick_result

    def previous(self):
        return {"verdict": "needs_fix", "findings": [{"severity": "P2", "title": "Debug mutates state",
            "file": "panel.cs", "line": 1, "detail": "Reading the panel changes player state."}], "summary": "Repair panel"}

    def prepare_panel(self, *, owned=True):
        before = server.worktree_change_snapshot(self.repo)
        (self.repo / "panel.cs").write_text("class Panel { public bool ReadOnly => true; }\n")
        if owned:
            server.record_task_change_delta(self.task, before, server.worktree_change_snapshot(self.repo),
                                            reported_files=["panel.cs"])

    def response(self, status="resolved"):
        request = self.task["execution"]["reviewObligationRequest"]
        return {"verdict": "pass", "summary": "Scoped source checked; device pending", "findings": [],
                "verification_gaps": ["Device and upgrades pending"],
                "finding_resolution_digest": request["request_digest"],
                "finding_resolutions": [{"finding_id": item["finding_id"], "status": status,
                    "detail": "The original read path is now read-only.", "evidence_refs": ["panel.cs:1"]}
                    for item in request["obligations"]]}

    def run_review(self, respond=None, previous=None):
        def model(*args, **kwargs):
            return (respond() if respond else self.response()), "independent-review"
        with mock.patch.object(server, "run_codex_structured", side_effect=model) as runner:
            result = server.run_review(self.task_id, previous if previous is not None else self.previous(),
                                       changed_files=["feature.cs"])
        return result, runner.call_args.args[2][-1]

    def test_existing_owned_finding_path_is_included_even_if_repair_did_not_touch_it(self):
        self.prepare_panel()
        report, prompt = self.run_review()
        whitelist = prompt.split("这是本轮实施增量的严格审查白名单：")[1].split("只审查这些文件")[0]
        self.assertIn("- panel.cs", whitelist)
        self.assertEqual(server.task_rules.review_binding(self.task, report), [])
        self.assertEqual(self.task["execution"]["reviewObligations"]["raw"], report)
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])

    def test_foreign_file_stays_outside_whitelist_and_uncovered_finding_prevents_pass(self):
        self.prepare_panel(owned=False)
        report, prompt = self.run_review(lambda: self.response("needs_review"))
        whitelist = prompt.split("这是本轮实施增量的严格审查白名单：")[1].split("只审查这些文件")[0]
        self.assertNotIn("- panel.cs", whitelist)
        self.assertTrue(server.task_rules.review_binding(self.task, report))
        self.task["execution"]["review"] = report
        view = review_obligations.view(self.task)
        self.assertTrue(view["requires_review"])
        self.assertEqual(view["items"][0]["title"], "Debug mutates state")

    def test_retry_empty_pass_still_carries_original_finding_until_covered(self):
        self.prepare_panel()
        rejected, _ = self.run_review(lambda: {"verdict": "pass", "summary": "Only some files checked", "findings": []})
        self.assertTrue(server.task_rules.review_binding(self.task, rejected))
        self.task["execution"].update(review=rejected, previousReview=rejected)
        report, prompt = self.run_review(previous=rejected)
        self.assertIn("Debug mutates state", prompt)
        self.assertEqual(len(report["finding_resolutions"]), 1)
        self.assertEqual(server.task_rules.review_binding(self.task, report), [])

    def test_full_scope_review_keeps_original_finding_without_narrowing_to_it(self):
        self.prepare_panel()
        self.task["execution"]["review"] = self.previous()
        report, prompt = self.run_review(previous={})
        self.assertNotIn("这是定向复核", prompt)
        self.assertIn("Debug mutates state", prompt)
        self.assertEqual(len(report["finding_resolutions"]), 1)
        self.assertEqual(server.task_rules.review_binding(self.task, report), [])

    def test_malformed_prior_finding_survives_empty_pass_retries(self):
        previous = self.previous()
        previous["findings"][0].pop("detail")
        report, _ = self.run_review(previous=previous)
        for retry in range(2):
            self.assertTrue(server.task_rules.review_binding(self.task, report))
            self.task["execution"]["review"] = report
            report, prompt = self.run_review(previous={})
            self.assertIn("无法识别", prompt)
        self.assertTrue(server.task_rules.review_binding(self.task, report))

    def test_removing_an_added_file_keeps_targeted_review_without_write_ownership(self):
        self.prepare_panel()
        before = server.worktree_change_snapshot(self.repo)
        (self.repo / "panel.cs").unlink()
        server.record_task_change_delta(self.task, before, server.worktree_change_snapshot(self.repo),
                                        reported_files=["panel.cs"])
        report, prompt = self.run_review()
        whitelist = prompt.split("这是本轮实施增量的严格审查白名单：")[1].split("只审查这些文件")[0]
        self.assertIn("- panel.cs", whitelist)
        self.assertNotIn("panel.cs", self.task["execution"]["taskChangedFiles"])
        self.assertEqual(server.task_rules.review_binding(self.task, report), [])

    def test_prior_finding_cannot_expand_scope_to_symlink_or_directory(self):
        for path in ("alias.cs", "Doc", "../outside.cs"):
            with self.subTest(path=path):
                if path == "alias.cs":
                    (self.repo / path).symlink_to(self.repo / "feature.cs")
                previous = self.previous()
                previous["findings"][0]["file"] = path
                _, prompt = self.run_review(lambda: self.response("needs_review"), previous)
                whitelist = prompt.split("这是本轮实施增量的严格审查白名单：")[1].split("只审查这些文件")[0]
                self.assertNotIn("- " + path, whitelist)

    def test_ignored_foreign_file_is_not_treated_as_clean_review_scope(self):
        (self.repo / ".gitignore").write_text("panel.cs\n")
        self.prepare_panel(owned=False)
        report, prompt = self.run_review(lambda: self.response("needs_review"))
        whitelist = prompt.split("这是本轮实施增量的严格审查白名单：")[1].split("只审查这些文件")[0]
        self.assertNotIn("- panel.cs", whitelist)
        self.assertTrue(server.task_rules.review_binding(self.task, report))

    def test_missing_finding_file_created_ignored_during_review_invalidates_closure(self):
        (self.repo / ".gitignore").write_text("panel.cs\n")
        def changed():
            report = self.response()
            (self.repo / "panel.cs").write_text("foreign state changes during review\n")
            return report
        report, _ = self.run_review(changed)
        self.assertTrue(any("版本已变化" in error for error in server.task_rules.review_binding(self.task, report)))

    def test_source_change_during_review_rejects_closure_even_with_exact_request_digest(self):
        self.prepare_panel()
        def changed():
            report = self.response()
            (self.repo / "feature.cs").write_text("class Feature { public bool Eligible => false; }\n")
            return report
        report, _ = self.run_review(changed)
        errors = server.task_rules.review_binding(self.task, report)
        self.assertTrue(any("版本已变化" in error for error in errors), errors)

    def test_coverage_errors_route_to_review_retry_without_sending_implementation(self):
        self.prepare_panel()
        report, _ = self.run_review(lambda: self.response("needs_review"))
        e = self.task["execution"]
        e.update(review=report, status="needs_attention", phase="review", reviewStatus="complete",
                 reviewBindingErrors=server.task_rules.review_binding(self.task, report), flowMode="standard")
        server.arm_automatic_recovery(e, continuous=True)
        with mock.patch.object(server, "automatic_recovery_authorized", return_value=True):
            self.assertTrue(server.automatic_rule_review_recovery_eligible(self.task))
            self.assertFalse(server.automatic_review_recovery_eligible(self.task))
            self.assertTrue(server.should_retry_review_only(self.task, "", False))


class ReviewObligationsUiTests(unittest.TestCase):
    evaluate = ui_fixture.ReviewRecoveryUiTests.evaluate
    task = ui_fixture.ReviewRecoveryUiTests.task
    run_ui = ui_fixture.ReviewRecoveryUiTests.run_ui

    @classmethod
    def setUpClass(cls):
        ui_fixture.ReviewRecoveryUiTests.setUpClass()
        cls.functions = ui_fixture.ReviewRecoveryUiTests.functions

    def test_partial_review_has_warning_and_keeps_device_acceptance_visible(self):
        task = self.task()
        task["execution"].update(review={"verdict": "pass", "summary": "Subset checked", "findings": [],
            "verification_gaps": ["设备升级待验"]}, reviewBindingErrors=["有旧问题未覆盖"],
            reviewObligationsView={"requires_review": True, "scope": "Independent source only", "legacy": False,
                "items": [{"title": "Panel <missing>", "file": "panel.cs", "status": "unverified",
                           "detail": "未覆盖", "evidence_refs": []}]})
        html = self.run_ui("reviewPanel(task.execution.review)", task)
        self.assertIn("待补齐独立审查", html)
        self.assertIn("Panel &lt;missing&gt;", html)
        self.assertIn("设备升级待验", html)
        self.assertNotIn('callout ok', html)


if __name__ == "__main__":
    unittest.main()
