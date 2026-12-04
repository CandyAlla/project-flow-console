import copy
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid
from unittest.mock import patch

from director_store import DirectorStore
import task_manager
import task_manager_analysis as analysis
import task_manager_http
from tests.test_task_manager_routes import FakeHandler, SOURCE


class DirectorDecisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = task_manager.manager_root(self.base)
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"enabled":true}')
        repo = self.base / "repo"
        subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
        self.profile = {"id": "sample", "repoRoot": str(repo)}
        self.store = DirectorStore(self.root)
        source = copy.deepcopy(SOURCE)
        source["rows"] += [{"key": "rec2", "values": {"title": "B", "version": "1.0"}},
                           {"key": "rec3", "values": {"title": "C", "version": "1.0"}}]
        catalog = self.store.manager.connect_source("sample", source, {"title": "title", "version": "version"}, {})
        self.a, self.b, self.c = [row["id"] for row in catalog["requirements"]]
        self.topic = {"id": "sequence", "title": "共用入口", "discussionStage": "first",
                      "scenario": "仅 iOS 玩家第一次返回主界面时看到入口。",
                      "requirementIds": [self.a, self.b], "decisions": ["入口怎么显示？", "退出后做什么？", "何时启用？"],
                      "decisionOptions": [{"decisionIndex": 0, "options": [
                          {"label": "分别展示", "consequence": "给每个模式各一个入口。"},
                          {"label": "合并展示", "consequence": "同时显示模式名称。"}], "recommendedIndex": 0}]}
        self.run = {"runId": str(uuid.uuid4()), "projectId": "sample", "version": "1.0", "createdAt": "2026-11-30",
                    "status": "partial", "codeContext": {"repoRoot": str(repo)}, "documents": [],
                    "scope": analysis._material(catalog, "1.0")[1],
                    "report": {"decisionBrief": {"agenda": [self.topic]}, "findings": [], "questions": []}}
        self.service = analysis.AnalysisService(self.root, self.base)
        self.service._persist(self.run)
        factory = patch("task_manager_analysis.get_service", return_value=self.service)
        factory.start()
        self.addCleanup(factory.stop)

    def call(self, endpoint, payload=None, *, authorized=True):
        handler = FakeHandler("/api/task-manager/director/" + endpoint, payload, authorized)
        task_manager_http.handle(handler, runtime_base=self.base, method="POST" if payload is not None else "GET",
                                 mode="hub", token="test", projects=lambda: [self.profile], task_lookup=None)
        return handler

    def publish(self, answers, revision="", **changes):
        return self.call("decisions", {"projectId": "sample", "version": "1.0", "runId": self.run["runId"],
                                       "answers": answers, "expectedRevision": revision, **changes})

    def saved(self):
        return self.call("resolutions?projectId=sample&version=1.0").result["publication"]

    def test_publish_restores_scoped_user_choices_and_revokes_a_pending_claim(self):
        self.assertEqual(self.saved(), {"runId": "", "revision": "", "answers": {}})
        self.store.configure("sample", "1.0", enabled=True)
        self.store.select("sample", "1.0", self.a, True)
        catalog_revision = self.store.manager.state("sample")["revision"]
        claim = self.store.claim("sample", "1.0", self.a, expected_revision=catalog_revision)
        answers = {"sequence:0": {"choice": "option-1", "note": "Hidden old custom draft"},
                   "sequence:1": {"choice": "custom", "note": "  退出后只保留累计时长。  "},
                   "sequence:2": {"choice": "defer"}}
        result = self.publish(answers)
        self.assertEqual(result.status, 200, result.result)
        saved = self.saved()
        self.assertEqual(saved, result.result["publication"])
        self.assertEqual(saved["runId"], self.run["runId"])
        self.assertTrue(saved["revision"])
        self.assertEqual(saved["answers"]["sequence:0"], {
            "title": "共用入口", "question": "入口怎么显示？", "choice": "option-1", "note": "",
            "scenario": "仅 iOS 玩家第一次返回主界面时看到入口。",
            "answer": "合并展示", "consequence": "同时显示模式名称。", "requirementIds": [self.a, self.b]})
        self.assertEqual(saved["answers"]["sequence:1"]["answer"], "退出后只保留累计时长。")
        self.assertEqual(saved["answers"]["sequence:2"]["answer"], "暂不决定")
        self.assertEqual(DirectorStore(self.root).publication("sample", "2.0")["answers"], {})
        self.assertEqual(self.store.publication("another-project", "1.0")["answers"], {})
        self.assertFalse(self.store.still_authorized("sample", "1.0", self.a, claim["token"], expected_revision=catalog_revision))

    def test_replacement_withdrawal_and_stale_edit_do_not_resurrect_decisions(self):
        first = self.publish({"sequence:1": {"choice": "custom", "note": "先试一周。"}}).result["publication"]
        second = self.publish({"sequence:0": {"choice": "option-0"}}, first["revision"]).result["publication"]
        self.assertEqual(set(second["answers"]), {"sequence:0"})
        self.assertEqual(self.publish({}, first["revision"]).status, 409)
        self.assertEqual(self.saved(), second)
        cleared = self.publish({}, second["revision"]).result["publication"]
        self.assertEqual(cleared["answers"], {})
        self.assertNotEqual(cleared["revision"], second["revision"])
        self.assertEqual(self.publish({"sequence:2": {"choice": "defer"}}, revision="").status, 409)
        self.assertEqual(self.saved(), cleared)

    def test_rejects_stale_reports_and_untrusted_payloads_without_partial_publication(self):
        first = self.publish({"sequence:2": {"choice": "defer"}}).result["publication"]
        revision = first["revision"]
        for invalid in [None, {"unknown:0": {"choice": "defer"}}, {"sequence:0": {"choice": "option-2"}},
                        {"sequence:1": {"choice": "custom", "note": "  "}},
                        {"sequence:0": {"choice": "option-1", "requirementIds": [self.c]}},
                        {"sequence:0": {"choice": "option-0"}, "sequence:1": {"choice": "option-0"}}]:
            with self.subTest(invalid=invalid):
                self.assertEqual(self.publish(invalid, revision).status, 400)
        self.assertEqual(self.publish({}, revision, runId=str(uuid.uuid4())).status, 409)
        self.assertEqual(self.call("decisions", {}, authorized=False).status, 403)
        self.run.update(status="completed", staleReasons=["需求已经变化"])
        self.service._persist(self.run)
        self.assertEqual(self.publish({}, revision).status, 409)
        self.run.update(staleReasons=[], status="cancelled")
        self.service._persist(self.run)
        self.assertEqual(self.publish({}, revision).status, 409)
        newer = {**self.run, "runId": str(uuid.uuid4()), "createdAt": "2026-12-01", "status": "completed"}
        self.service._persist(newer)
        self.run.update(status="completed")
        self.service._persist(self.run)
        self.assertEqual(self.publish({}, revision).status, 409)
        self.assertEqual(self.saved(), first)
        self.assertEqual(self.publish({}, revision, runId=newer["runId"]).status, 200)

    def test_option_index_from_an_open_tab_cannot_select_a_rewritten_option(self):
        def read_digest():
            handler = FakeHandler("/api/task-manager/analysis?project=sample&version=1.0&runId=" + self.run["runId"])
            task_manager_http.handle(handler, runtime_base=self.base, method="GET", mode="hub", token="test",
                                     projects=lambda: [self.profile], task_lookup=None)
            self.assertEqual(handler.status, 200)
            return handler.result["analysis"]["decisionDigest"]

        original = read_digest()
        self.topic["decisionOptions"][0]["options"].reverse()
        self.service._persist(self.run)
        answers = {"sequence:0": {"choice": "option-0"}}
        self.assertEqual(self.publish(answers, decisionDigest=original).status, 409)
        self.assertEqual(self.saved()["answers"], {})
        current = read_digest()
        self.assertNotEqual(original, current)
        reply = self.publish(answers, decisionDigest=current)
        self.assertEqual(reply.result["publication"]["answers"]["sequence:0"]["answer"], "合并展示")

    def test_legacy_questions_keep_the_original_question_scope(self):
        report = self.run["report"]
        del report["decisionBrief"]
        report.update(findings=[{"id": "f1", "title": "两项共享实现", "explanation": "主线和生存模式使用同一存储。",
                                 "requirementIds": [self.a, self.b]},
                                {"id": "f2", "title": "另一个交叉", "requirementIds": [self.b, self.c]}],
                      questions=[{"question": "仅需求 B 会怎样？", "requirementIds": [self.b]}])
        self.service._persist(self.run)
        custom = {"choice": "custom", "note": "维持 B 规则"}
        different = self.publish({"f1:0": custom, "f2:0": {"choice": "defer"}})
        self.assertEqual(different.status, 400)
        self.assertIn("仅需求 B 会怎样？", different.result["error"])
        self.assertEqual(self.saved()["answers"], {})
        identical = self.publish({"f1:0": custom, "f2:0": custom})
        self.assertEqual(identical.status, 200, identical.result)
        first, second = (identical.result["publication"]["answers"][key] for key in ("f1:0", "f2:0"))
        self.assertEqual(first["scenario"], "主线和生存模式使用同一存储。")
        self.assertEqual(second["scenario"], "")
        self.assertEqual([second["question"], second["answer"], second["requirementIds"]], ["仅需求 B 会怎样？", "维持 B 规则", [self.b]])

    def test_scheduling_choice_freezes_only_confirmed_findings_for_the_exact_scope(self):
        finding = {"id": "f", "kind": "code_overlap", "certainty": "confirmed", "requirementIds": [self.a, self.b],
                   "title": "共用序列化入口", "explanation": "两条需求会改同一个读写方法。", "impact": "一起核对兼容性", "recommendation": "建议先写 A"}
        self.run["report"]["findings"] = [finding, {**finding, "id": "weak", "certainty": "inferred"},
                                         {**finding, "id": "other", "requirementIds": [self.a, self.c]}]
        self.service._persist(self.run)
        data = {"projectId": "sample", "version": "1.0", "choice": "serial", "orderIds": [self.b, self.a],
                "requirementIds": [self.b, self.a], "runId": self.run["runId"]}
        result = self.call("resolve", data)
        self.assertEqual(result.status, 200, result.result)
        choice = result.result["resolutions"][0]
        self.assertEqual(choice["findings"], [{
            "kind": "code_overlap", "title": "共用序列化入口", "explanation": "两条需求会改同一个读写方法。", "impact": "一起核对兼容性"}])
        self.assertEqual((choice["runId"], choice["orderIds"]), (self.run["runId"], [self.b, self.a]))
        self.assertEqual(self.call("resolve", {**data, "runId": str(uuid.uuid4())}).status, 404)
        self.assertEqual(self.call("resolve", {**data, "requirementIds": [self.b, self.c]}).status, 409)
        del data["runId"]
        legacy = self.call("resolve", {**data, "choice": "parallel"})
        self.assertEqual(legacy.status, 200)
        self.assertEqual(legacy.result["resolutions"][0]["findings"], [])
        self.assertEqual(legacy.result["resolutions"][0]["runId"], "")

    def test_confirmation_is_scoped_to_the_clicked_finding_and_rejects_changed_evidence(self):
        from director_decisions import decision_digest, covers_finding
        first = {"id": "f1", "kind": "code_overlap", "certainty": "confirmed", "requirementIds": [self.a, self.b],
                 "title": "共享入口", "explanation": "实现同一方法", "impact": "需交接代码",
                 "evidence": [{"kind": "code", "sourceId": "entry.py", "quote": "def enter():"}]}
        second = {**first, "id": "f2", "kind": "rule_conflict", "title": "另一条规则不兼容"}
        report = self.run["report"]
        report["findings"] = [first, second]
        self.service._persist(self.run)
        payload = {"projectId": "sample", "version": "1.0", "runId": self.run["runId"], "requirementIds": [self.b, self.a],
                   "choice": "parallel", "findingId": "f1", "decisionDigest": decision_digest(report)}
        saved = self.call("resolve", payload).result["resolutions"][0]
        self.assertTrue(covers_finding(saved, first))
        self.assertFalse(covers_finding(saved, second))
        saved = self.call("resolve", {**payload, "findingId": "f2"}).result["resolutions"][0]
        self.assertTrue(all(covers_finding(saved, finding) for finding in report["findings"]))
        first["evidence"] = [{**first["evidence"][0], "quote": "def restart():"}]
        self.service._persist(self.run)
        self.assertFalse(covers_finding(saved, first))
        self.assertEqual(self.call("resolve", payload).status, 409)

    def test_saved_hold_can_be_released_from_original_report_after_its_finding_disappears(self):
        finding = {"kind": "rule_conflict", "certainty": "confirmed", "requirementIds": [self.a, self.b],
                   "title": "写入竞争", "explanation": "A 和 B 在同一节点写入数据。"}
        self.run["report"]["findings"] = [finding, {**finding, "requirementIds": [self.a, self.c]}]
        self.service._persist(self.run)
        data = {"projectId": "sample", "version": "1.0", "choice": "hold", "requirementIds": [self.a, self.b],
                "runId": self.run["runId"]}
        self.assertEqual(self.call("resolve", data).status, 200)
        self.run["staleReasons"] = ["代码基准发生变化"]
        self.service._persist(self.run)
        self.service._persist({**self.run, "createdAt": "2026-12-01", "runId": str(uuid.uuid4()), "staleReasons": [],
                               "report": {"findings": [], "questions": []}})
        self.assertEqual(self.call("resolve", {**data, "requirementIds": [self.a, self.c]}).status, 409)
        release = self.call("resolve", {**data, "choice": "parallel"})
        self.assertEqual(release.status, 200, release.result)
        choice = release.result["resolutions"][0]
        self.assertEqual((choice["choice"], choice["runId"]), ("parallel", self.run["runId"]))
        self.assertEqual(choice["findings"][0]["title"], "写入竞争")
