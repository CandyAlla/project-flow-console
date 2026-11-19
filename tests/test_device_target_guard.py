from __future__ import annotations

import copy
from pathlib import Path
import unittest

import device_automation as automation
import test_device_automation as fixture


TARGET = {"description": "仅检查 [1.17.0] 回流残局清档实验卡片的三个按钮。",
          "requiredTexts": ["回流残局清档", "A / Off", "B / Reset", "C / Easier"],
          "forbiddenTargets": ["排行榜跨期合并", "初始道具", "Hint提醒等待时间"]}
FACTS = "回流残局清档卡片显示 A / Off、B / Reset、C / Easier 三个按钮，文字完整。"


class DeviceTargetGuardTests(unittest.TestCase):
    setUp = fixture.DeviceAutomationTests.setUp
    run_case = fixture.DeviceAutomationTests.run_case

    def scoped_case(self):
        return {**copy.deepcopy(self.case), "automation": {
            "readiness": "ready", "missingPrerequisites": [], "target": copy.deepcopy(TARGET)}}

    def finish(self, **changes):
        return fixture.action("finish", observed=FACTS,
            target_assertions=[{"observation_index": 1,
                "visible_texts": TARGET["requiredTexts"], "observed": FACTS}], **changes)

    def test_correct_target_and_current_screenshot_can_pass(self):
        result = self.run_case([fixture.action(), self.finish()], case=self.scoped_case())
        self.assertEqual(result["status"], "passed")
        row = result["cases"][0]
        self.assertNotIn("verdict_guard", row)
        self.assertTrue(Path(row["observations"][-1]["path"]).is_file())

    def test_other_cards_may_be_visible_without_poisoning_target_verdict(self):
        finish = self.finish()
        finish["observed"] = FACTS + " 下方同屏还有初始道具卡片。"
        result = self.run_case([fixture.action(), finish], case=self.scoped_case())
        self.assertEqual(result["status"], "passed")

    def test_actual_wrong_card_failure_is_routed_to_review(self):
        finish = self.finish(status="failed", reason="排行榜跨期合并的 B / Combined 按钮溢出。")
        result = self.run_case([fixture.action(), finish], case=self.scoped_case())
        row = result["cases"][0]
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["verdict_guard"], "target_unconfirmed")
        self.assertIn("范围外", row["reason"])

    def test_wrong_button_failure_without_its_card_name_cannot_borrow_target_labels(self):
        finish = self.finish(status="failed", reason="B / Combined 被拆行并溢出。")
        result = self.run_case([fixture.action(), finish], case=self.scoped_case())
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("失败说明", result["cases"][0]["reason"])

    def test_generic_assertion_cannot_claim_the_target_just_by_listing_its_labels(self):
        finish = self.finish(status="failed", reason="回流残局清档的按钮溢出。")
        finish["observed"] += " 回流残局清档的按钮溢出。"
        finish["target_assertions"][0]["observed"] = "另一个按钮溢出，已确认失败。"
        result = self.run_case([fixture.action(), finish], case=self.scoped_case())
        self.assertEqual(result["status"], "needs_review")

    def test_target_named_failure_without_observed_discrepancy_still_needs_review(self):
        finish = self.finish(status="failed", reason="回流残局清档的 C / Easier 按钮超出边框。")
        result = self.run_case([fixture.action(), finish], case=self.scoped_case())
        self.assertEqual(result["status"], "needs_review")

    def test_actual_target_discrepancy_quoted_from_current_observation_can_fail(self):
        discrepancy = "回流残局清档的 C / Easier 按钮超出边框。"
        facts = "回流残局清档中可见 A / Off、B / Reset、C / Easier。" + discrepancy
        finish = self.finish(status="failed", reason=discrepancy)
        finish["observed"] = facts + " 下方另有初始道具卡片。"
        finish["target_assertions"][0]["observed"] = facts
        result = self.run_case([fixture.action(), finish], case=self.scoped_case())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["cases"][0]["reason"], discrepancy)

    def test_target_only_appears_in_an_old_frame_cannot_support_current_failure(self):
        finish = self.finish(status="failed", reason="按钮溢出。")
        finish["observed"] = "当前只显示排行榜跨期合并卡片。"
        finish["target_assertions"][0]["observation_index"] = 0
        result = self.run_case([fixture.action(observed=FACTS), finish], case=self.scoped_case())
        self.assertEqual(result["status"], "needs_review")

    def test_missing_fabricated_or_inconsistent_target_refs_cannot_pass_or_fail(self):
        for status in ("passed", "failed"):
            for alteration in ("missing", "nonexistent", "unobserved_text", "wrong_target"):
                finish = self.finish(status=status)
                if alteration == "missing":
                    finish["target_assertions"] = []
                elif alteration == "nonexistent":
                    finish["target_assertions"][0]["observation_index"] = 99
                elif alteration == "unobserved_text":
                    finish["observed"] = "当前仅显示 Debug 标题，没有目标卡片。"
                else:
                    finish["target_assertions"][0]["observed"] = "排行榜跨期合并显示 B / Combined。"
                with self.subTest(status=status, alteration=alteration):
                    result = self.run_case([fixture.action(), finish], case=self.scoped_case())
                    self.assertEqual(result["status"], "needs_review")

    def test_identity_missing_or_target_not_foreground_cannot_confirm_failure(self):
        case = self.scoped_case()
        case["automation"]["target"]["requiredTexts"] = []
        result = self.run_case([fixture.action(), self.finish(status="failed")], case=case)
        self.assertEqual(result["status"], "needs_review")

    def test_explicit_empty_target_cannot_bypass_guard(self):
        case = self.scoped_case()
        case["automation"]["target"] = {}
        result = self.run_case([fixture.action(), self.finish(status="failed")], case=case)
        self.assertEqual(result["status"], "needs_review")
        self.wire.app_states = [4, 4, 4, 2]
        self.wire.app_state_calls = 0
        result = self.run_case([fixture.action(), self.finish(status="failed")], case=self.scoped_case())
        self.assertEqual(result["status"], "needs_review")

    def test_missing_image_or_unavailable_observation_rejects_target_evidence(self):
        record = {"app_state": 4, "observations": [{"index": 1, "path": str(self.directory / "missing.png"), "observed": FACTS}]}
        finish = automation.validate_action(self.finish(status="failed"), 100, 200)
        self.assertTrue(automation._target_evidence_error(finish, self.scoped_case(), record))
        record["observations"][0]["visual_unavailable"] = True
        self.assertTrue(automation._target_evidence_error(finish, self.scoped_case(), record))

    def test_unscoped_legacy_failure_keeps_its_original_contract(self):
        result = self.run_case([fixture.action(), fixture.action("finish", status="failed", reason="Legacy defect")])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["cases"][0]["reason"], "Legacy defect")

    def test_target_schema_rejects_extra_fields_negative_indexes_and_nontext(self):
        for assertion in ({"observation_index": -1, "visible_texts": [], "observed": ""},
                          {"observation_index": True, "visible_texts": [], "observed": ""},
                          {"observation_index": 1, "visible_texts": [True], "observed": ""},
                          {"observation_index": 1, "visible_texts": [], "observed": "", "shell": "x"}):
            with self.subTest(assertion=assertion), self.assertRaises(automation.DeviceAutomationError):
                automation.validate_action(fixture.action(target_assertions=[assertion]), 100, 200)


if __name__ == "__main__":
    unittest.main()
