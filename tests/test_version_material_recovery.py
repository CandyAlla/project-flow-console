import copy
import threading
import unittest
from unittest import mock

import director_analysis_evidence as evidence
import director_scheduler
import task_manager_analysis as analysis
import test_task_manager_analysis as fixture


class VersionMaterialsTests(unittest.TestCase):
    setUp = fixture.AnalysisLifecycleTests.setUp
    make_service = fixture.AnalysisLifecycleTests.make_service
    git = fixture.AnalysisLifecycleTests.git
    wait = fixture.AnalysisLifecycleTests.wait

    def start(self, **options):
        return self.service.start(self.config, self.state, "1.18.0", **options)

    def wait_for_materials(self, **options):
        self.service.reader = mock.Mock(side_effect=analysis.AnalysisError("文档不可读"))
        self.service.model = mock.Mock(side_effect=fixture.report)
        run = self.wait(self.start(**options)["runId"])
        self.assertEqual(run["status"], "waiting_materials", run["error"])
        self.assertEqual(run["coverage"]["failedDocumentIds"], ["D001"])
        self.service.model.assert_not_called()
        return run

    def test_wait_releases_slot_survives_restart_and_only_current_explicit_action_runs(self):
        run = self.wait_for_materials()
        self.assertEqual(self.service.counts(), {"runningJobs": 0, "queuedJobs": 0})
        self.service = self.make_service()
        with mock.patch.object(director_scheduler, "dispatch_baseline", return_value=(self.config, "unused")), \
                mock.patch.object(self.service, "start", side_effect=AssertionError("自动重启")):
            result = director_scheduler._planning(self.service, self.config, self.state, "1.18.0", lambda: True)
        self.assertEqual(result, (None, run["error"], run["runId"]))
        self.service.reader = mock.Mock(side_effect=AssertionError("不应再次读取"))
        current = self.wait(self.start(material_run_id=run["runId"], material_action="table_code")["runId"])
        self.assertEqual(current["status"], "partial", current["error"])
        self.assertEqual(current["materialResolution"]["sourceRunId"], run["runId"])
        self.assertEqual(current["coverage"]["failedDocumentIds"], ["D001"])
        self.service.reader.assert_not_called()
        with self.assertRaises(analysis.AnalysisError):
            self.start(material_run_id=run["runId"], material_action="table_code")

    def test_reread_then_late_choice_cannot_override_it(self):
        run = self.wait_for_materials()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.service.reader = lambda url, context: (entered.set(), release.wait(2), fixture.material(url))[-1]
        started = self.start(material_run_id=run["runId"], material_action="reread")
        self.assertTrue(entered.wait(2))
        with self.assertRaises(analysis.AnalysisError):
            self.start(material_run_id=run["runId"], material_action="table_code")
        release.set()
        current = self.wait(started["runId"])
        self.assertEqual(current["status"], "completed", current["error"])
        self.assertEqual(current["coverage"]["readDocuments"], 1)
        self.assertEqual(self.service.model.call_count, 1)

    def test_source_or_code_drift_prevents_authorized_omission(self):
        run = self.wait_for_materials()
        self.state["requirements"][0]["prdUrl"] += "changed"
        with self.assertRaises(analysis.AnalysisError):
            self.start(material_run_id=run["runId"], material_action="table_code")
        self.state["requirements"][0]["prdUrl"] = fixture.URL
        (self.repo / "code.py").write_text("VALUE = 2\n")
        current = self.wait(self.start(material_run_id=run["runId"], material_action="table_code")["runId"])
        self.assertEqual(current["status"], "error")
        self.assertIn("基准已变化", current["error"])
        self.service.model.assert_not_called()

    def test_frozen_recovery_after_restart_keeps_its_original_commit_if_version_head_advances(self):
        self.config["dispatchBranch"] = "main"
        commit = self.git("rev-parse", "HEAD").decode().strip()
        run = self.wait_for_materials(dispatch_commit=commit)
        (self.repo / "code.py").write_text("VALUE = 2\n")
        self.git("add", "code.py")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Advance")
        self.service = self.make_service()
        current = self.wait(self.start(material_run_id=run["runId"], material_action="table_code")["runId"])
        self.assertEqual(current["status"], "partial", current["error"])
        self.assertEqual(current["codeContext"]["commit"], commit)
        self.assertEqual(current["report"]["requirementReviews"][0]["evidence"][1]["quote"], "VALUE = 1")

    def test_hosting_enabled_while_waiting_can_pin_the_same_clean_source(self):
        run = self.wait_for_materials()
        commit = self.git("rev-parse", "HEAD").decode().strip()
        self.config["dispatchBranch"] = "main"
        current = self.wait(self.start(dispatch_commit=commit, material_run_id=run["runId"], material_action="table_code")["runId"])
        self.assertEqual(current["status"], "partial", current["error"])
        self.assertEqual(current["codeContext"]["dispatchCommit"], commit)

    def test_no_url_still_uses_requirement_description(self):
        self.state["requirements"][0]["prdUrl"] = ""
        self.service.reader = mock.Mock(side_effect=AssertionError())
        run = self.wait(self.start()["runId"])
        self.assertEqual(run["status"], "partial", run["error"])
        self.assertIsNotNone(run["report"])
        self.service.reader.assert_not_called()

    def test_frozen_requirement_references_use_current_body_and_blob_without_other_decisions(self):
        self.config["dispatchBranch"] = "main"
        commit = self.git("rev-parse", "HEAD").decode().strip()
        def cited_report(requirements, documents, *args):
            result = fixture.report(requirements)
            result["requirementReviews"][0]["evidence"].append(
                {"kind": "document", "sourceId": "D001", "lineStart": 0, "lineEnd": 0, "quote": "A complete product rule."})
            return result
        self.service.model = cited_report
        run = self.wait(self.start(dispatch_commit=commit)["runId"])
        self.assertEqual(run["status"], "completed", run["error"])
        public = self.service.get("sample", "1.18.0", self.state, self.config)
        # Route through the director's real selection of a frozen report, including its public document view.
        with mock.patch.object(director_scheduler, "dispatch_baseline", return_value=(self.config, commit)):
            report, _, _ = director_scheduler._planning(self.service, self.config, self.state, "1.18.0", lambda: True)
        handoff = report["_requirementEvidence"][fixture.FIRST]
        t = {"directorAnalysisEvidence": handoff, "directorRequirementId": fixture.FIRST, "title": "First",
             "source": {"type": "link", "url": fixture.URL}, "worktree": {"dispatchCommit": commit},
             "sourceRead": {"status": "ready", "snapshot": run["documents"][0]}}
        ctx = {"mode": "dispatch_commit", "head": commit}
        prompt = lambda task=t, context=ctx: evidence.discussion_prompt(task, context, "sample", self.repo)
        self.assertIn("VALUE = 1", prompt())
        self.assertIn("A complete product rule.", prompt())
        self.assertNotIn("需核对实现", prompt())
        self.assertEqual(prompt({**t, "directorRequirementId": fixture.SECOND}), "")
        self.assertEqual(prompt(t, {**ctx, "head": "a" * 40}), "")
        self.assertEqual(prompt({**t, "sourceRead": {**t["sourceRead"], "snapshot": {**run["documents"][0], "body": "changed"}}}), "")
        corrupt = copy.deepcopy(t)
        code = next(r for r in corrupt["directorAnalysisEvidence"]["references"] if r["kind"] == "code")
        for key, value in [("lineStart", 9), ("fileDigest", "a" * 64), ("quote", "VALUE = 2"), ("sourceId", "../code.py")]:
            before = code[key]
            code[key] = value
            self.assertNotIn('"kind": "code"', prompt(corrupt))
            code[key] = before
        unrelated = copy.deepcopy(public)
        unrelated["documents"][0]["requirementIds"] = [fixture.SECOND]
        self.assertFalse(evidence.requirement_handoffs(unrelated))
        self.assertFalse(evidence.requirement_handoffs({**public, "stale": True}))
        for missing in ("url", "references", "sourceDigest", "runId"):
            old = copy.deepcopy(t)
            del old["directorAnalysisEvidence"][missing]
            self.assertEqual(prompt(old), "", missing)
        for bad in (None, [], {"kind": "code"}, {"kind": "document", "sourceId": "D001", "quote": "x"},
                    {"kind": "code", "sourceId": "code.py", "quote": "VALUE = 1", "lineStart": 1, "lineEnd": 1}):
            old = copy.deepcopy(t)
            old["directorAnalysisEvidence"]["references"] = [bad]
            self.assertEqual(prompt(old), "", bad)
        incomplete = copy.deepcopy(public)
        incomplete["report"]["requirementReviews"][0]["evidence"][:1] = [{"kind": "document"}, {"sourceId": None}, {}]
        self.assertEqual(evidence.requirement_handoffs(incomplete), {fixture.FIRST: handoff})

