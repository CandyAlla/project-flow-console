import copy
import unittest

from integrations.feishu_multica.contracts import (
    result_summary, validate_conflict, validate_prd,
)
from integrations.feishu_multica.prompts import conflict_prompt, prd_prompt


URL = "https://example.feishu.cn/wiki/PrdOne"
URL2 = "https://example.feishu.cn/wiki/PrdTwo"
SOURCE = {"source_url": "https://example.feishu.cn/wiki/Base?table=tblOne&view=vewOne",
          "table_id": "tblOne", "view_id": "vewOne"}


def first_result():
    return {
        "schema_version": 1, "review_id": "batch-1", "version": "2.6.0", "stage": "conflict",
        "table_complete": True, "query": dict(SOURCE),
        "code_baselines": [{"repository": "puzzle-game/Pawdoku", "ref": "feature/2.6.0",
                            "sha": "a" * 40, "applicability": "Android/iOS 前序行为"}],
        "requirements": [
            {"record_id": "recOne", "title": "需求一", "prd_urls": [URL, URL2], "status": "read"},
            {"record_id": "recTwo", "title": "需求二", "prd_urls": [URL], "status": "read"}],
        "documents": [
            {"url": URL, "record_ids": ["recOne", "recTwo"], "status": "read", "revision": 12, "limitations": []},
            {"url": URL2, "record_ids": ["recOne"], "status": "read", "revision": 3, "limitations": []}],
        "findings": [{"id": "C1", "category": "事实冲突", "record_ids": ["recOne", "recTwo"],
                      "document_urls": [URL]}],
        "limitations": [], "summary": "两项规则在同一场景存在冲突。",
    }


def second_result():
    first = first_result()
    return {
        "schema_version": 1, "review_id": "batch-1", "version": "2.6.0", "stage": "prd",
        "code_baselines": copy.deepcopy(first["code_baselines"]),
        "requirement_results": [{"record_id": "recOne", "status": "reviewed"},
                                {"record_id": "recTwo", "status": "reviewed"}],
        "document_results": [{"url": URL, "status": "reviewed"}, {"url": URL2, "status": "reviewed"}],
        "findings": [{"id": "Q1", "category": "事实冲突", "record_ids": ["recOne", "recTwo"],
                      "document_urls": [URL], "source_finding_ids": ["C1"]}],
        "comments": [{"finding_id": "Q1", "document_url": URL, "status": "posted",
                      "comment_id": "7717236343432023307", "reason": ""}],
        "limitations": [], "summary": "已审核全部两份 PRD，冲突问题已评论。",
    }


class ConflictContractTests(unittest.TestCase):
    def validate(self, value):
        return validate_conflict(value, "batch-1", "2.6.0", SOURCE)

    def test_shared_document_and_multilink_coverage(self):
        data = first_result()
        validated = self.validate(data)
        self.assertTrue(validated["_bridge_validation"]["coverage_complete"])
        self.assertNotIn("_bridge_validation", data)
        self.assertEqual(validated["_bridge_validation"]["requirements"], 2)

    def test_missing_second_prd_or_shared_owner_is_rejected(self):
        for mutate in [lambda x: x["documents"].pop(),
                       lambda x: x["documents"][0]["record_ids"].pop()]:
            data = first_result()
            mutate(data)
            with self.assertRaises(ValueError):
                self.validate(data)

    def test_identity_query_duplicate_and_boolean_number_rejected(self):
        mutations = [lambda x: x.update(review_id="other"), lambda x: x.update(version="2.4.0"),
                     lambda x: x["query"].update(view_id="another"),
                     lambda x: x["requirements"].append(copy.deepcopy(x["requirements"][0])),
                     lambda x: x.update(schema_version=True), lambda x: x.update(table_complete=1),
                     lambda x: x["code_baselines"][0].update(sha="a" * 8),
                     lambda x: x["documents"][0].update(revision=True)]
        for mutate in mutations:
            data = first_result()
            mutate(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.validate(data)

    def test_partial_source_is_valid_but_never_complete(self):
        data = first_result()
        data.update(table_complete=False, limitations=["后续页未读取"])
        self.assertFalse(self.validate(data)["_bridge_validation"]["coverage_complete"])
        data = first_result()
        data["documents"][0].update(status="partial", limitations=["内嵌数值表未读取"])
        for row in data["requirements"]:
            row["status"] = "partial"
        self.assertFalse(self.validate(data)["_bridge_validation"]["coverage_complete"])
        data["requirements"][0]["status"] = "read"
        with self.assertRaises(ValueError):
            self.validate(data)

    def test_unknown_code_and_missing_prd_remain_coverage_gaps(self):
        data = first_result()
        data["code_baselines"] = []
        data["limitations"] = ["适用代码基线待核实"]
        self.assertFalse(self.validate(data)["_bridge_validation"]["coverage_complete"])
        data = first_result()
        data["requirements"].append({"record_id": "recThree", "title": "漏填", "prd_urls": [], "status": "missing_prd"})
        validated = self.validate(data)
        self.assertFalse(validated["_bridge_validation"]["coverage_complete"])
        self.assertIn("缺 PRD 1", result_summary(validated))

    def test_blank_source_title_is_preserved_instead_of_dropping_the_record(self):
        data = first_result()
        data["requirements"][0]["title"] = ""
        self.assertEqual(self.validate(data)["requirements"][0]["title"], "")


class PrdContractTests(unittest.TestCase):
    def validate(self, value, first=None):
        return validate_prd(value, first or first_result())

    def test_valid_result_tracks_coverage_separately_from_comments(self):
        data = second_result()
        data["comments"][0].update(status="unknown", comment_id=None, reason="响应超时，未重发")
        validated = self.validate(data)
        self.assertTrue(validated["_bridge_validation"]["coverage_complete"])
        self.assertIn("回执不确定 1", result_summary(validated))
        self.assertNotIn("_bridge_validation", data)

    def test_missing_records_docs_baseline_drift_or_old_conflict_loss_rejected(self):
        mutations = [lambda x: x["requirement_results"].pop(),
                     lambda x: x["document_results"].pop(),
                     lambda x: x["code_baselines"][0].update(sha="b" * 40),
                     lambda x: x["findings"][0].update(source_finding_ids=[]),
                     lambda x: x["findings"][0].update(record_ids=["recOne"])]
        for mutate in mutations:
            data = second_result()
            mutate(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.validate(data)

    def test_fake_or_missing_receipt_and_foreign_target_rejected(self):
        mutations = [lambda x: x["comments"][0].update(comment_id=None),
                     lambda x: x["comments"][0].update(comment_id=True),
                     lambda x: x["comments"][0].update(document_url=URL2),
                     lambda x: x["comments"].clear(),
                     lambda x: x["comments"][0].update(status="unknown", reason="")]
        for mutate in mutations:
            data = second_result()
            mutate(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.validate(data)

    def test_no_duplicate_comment_receipts_or_conflict_mapping(self):
        data = second_result()
        other = copy.deepcopy(data["findings"][0])
        other.update(id="Q2", source_finding_ids=[])
        data["findings"].append(other)
        data["comments"].append(dict(data["comments"][0], finding_id="Q2"))
        with self.assertRaises(ValueError):
            self.validate(data)
        data["comments"][1]["comment_id"] = "7717236343432023308"
        self.validate(data)
        data["findings"][1]["source_finding_ids"] = ["C1"]
        with self.assertRaises(ValueError):
            self.validate(data)

    def test_partial_documents_cannot_claim_full_requirement_review(self):
        data = second_result()
        data["document_results"][0].update(status="partial", limitations=["内嵌表未读"])
        with self.assertRaises(ValueError):
            self.validate(data)
        for row in data["requirement_results"]:
            row["status"] = "partial"
        validated = self.validate(data)
        self.assertFalse(validated["_bridge_validation"]["coverage_complete"])

    def test_empty_success_cannot_masquerade_as_full_batch(self):
        first = first_result()
        first.update(requirements=[], documents=[], findings=[])
        second = second_result()
        second.update(requirement_results=[], document_results=[], findings=[], comments=[])
        validated = self.validate(second, first)
        self.assertFalse(validated["_bridge_validation"]["coverage_complete"])

    def test_malformed_schema_and_baseline_types_raise_valueerror(self):
        for value in [None, [], "done", {"schema_version": 1}]:
            with self.assertRaises(ValueError):
                self.validate(value)
        data = second_result()
        data["code_baselines"] = "same"
        with self.assertRaises(ValueError):
            self.validate(data)

    def test_agent_supplied_coverage_flag_cannot_override_validation(self):
        data = second_result()
        data["_bridge_validation"] = {"coverage_complete": True}
        data["limitations"] = ["仍有关键资料缺口"]
        self.assertFalse(self.validate(data)["_bridge_validation"]["coverage_complete"])

    def test_stage_two_reading_does_not_erase_stage_one_conflict_gaps(self):
        first = first_result()
        first["documents"][0].update(status="partial", limitations=["内嵌表未读"])
        for row in first["requirements"]:
            row["status"] = "partial"
        validated = self.validate(second_result(), first)
        self.assertFalse(validated["_bridge_validation"]["coverage_complete"])
        self.assertIn("第一阶段仍有未完整核验", result_summary(validated))


class PromptContractTests(unittest.TestCase):
    def test_prompts_include_real_batch_identity_and_handoff(self):
        first = conflict_prompt("batch-1", "2.6.0", SOURCE)
        second = prd_prompt("batch-1", "2.6.0", SOURCE, "bridge-conflict-result.json")
        for value, stage in [(first, "conflict"), (second, "prd")]:
            self.assertIn('"review_id": "batch-1"', value)
            self.assertIn('"version": "2.6.0"', value)
            self.assertIn(f'"stage": "{stage}"', value)
            self.assertIn("BRIDGE_RESULT_V1", value)
        self.assertIn("~/prd-reviews/pawdoku-batch-comments", second)
        self.assertIn("source_finding_ids", second)
        self.assertIn("不能替代第二阶段审核", second)

    def test_attachment_filename_rejects_traversal(self):
        for filename in ["../result.json", "/tmp/result.json", "a\\b.json", ".", ""]:
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                prd_prompt("batch-1", "2.6.0", SOURCE, filename)


if __name__ == "__main__":
    unittest.main()
