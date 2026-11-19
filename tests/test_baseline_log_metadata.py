from __future__ import annotations

import copy
import unittest
import test_baseline_log_checks as fixtures


class BaselineLogMetadataTests(unittest.TestCase):
    setUp = fixtures.BaselineLogChecksTests.setUp
    tearDown = fixtures.BaselineLogChecksTests.tearDown
    git = fixtures.BaselineLogChecksTests.git
    write = fixtures.BaselineLogChecksTests.write
    fingerprint = fixtures.BaselineLogChecksTests.fingerprint
    classify = fixtures.BaselineLogChecksTests.classify

    def use_error(self, reason):
        script = fixtures.SCANNER.replace("updated 不是带时区的 ISO 时间", reason)
        self.write(fixtures.baseline.SCANNER, script)
        self.git("add", fixtures.baseline.SCANNER)
        self.git("commit", "-qm", "scanner metadata fixture")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()

    def test_missing_keys_and_unknown_state_are_observed_baseline_not_reported_pass(self):
        for reason in ("缺少字段 keys", "缺少字段 type", "缺少字段 modules", "缺少字段 platforms",
                       "缺少字段 state", "type 无效", "state 无效，按未知处理"):
            with self.subTest(reason=reason):
                self.use_error(reason)
                before = copy.deepcopy(self.result)
                assessment = self.classify()
                self.assertIsNotNone(assessment)
                self.assertEqual(assessment["errors"], [self.old + ": " + reason])
                self.assertEqual(assessment["affected_paths"], [self.old])
                self.assertEqual(self.result, before)

    def test_same_metadata_error_in_own_log_is_still_blocking(self):
        self.use_error("缺少字段 keys")
        self.write(self.own, "current feature invalid")
        self.task["execution"]["taskChangedFileFingerprints"][self.own] = self.fingerprint(self.own)
        self.assertIsNone(self.classify())

    def test_unknown_error_is_not_accepted_as_metadata(self):
        self.use_error("C# 编译失败")
        self.assertIsNone(self.classify())

    def test_changed_unrelated_file_cannot_be_reclassified(self):
        self.use_error("state 无效，按未知处理")
        self.write(self.old, "changed invalid")
        self.assertIsNone(self.classify())

    def test_gameplay_scan_and_case_logs_do_not_require_repository_log_repairs(self):
        for instruction in (
            "保留每次选档的价格来源，不再要求所有入口扫描普通缓存。",
            "所有用例记录执行人、时间、候选提交/包、输入、操作、实际日志及通过/失败/未执行。",
        ):
            with self.subTest(instruction=instruction):
                self.task["plan"]["result"]["acceptance"] = [instruction]
                self.assertFalse(fixtures.baseline.scope_requires_global_logs(self.task))
                self.assertIsNotNone(self.classify())

    def test_explicit_repository_log_requirement_still_blocks(self):
        for instruction in ("所有日志扫描必须通过", "修复全部任务日志", "全库日志扫描必须完整通过",
                            "repository-wide scan must pass"):
            with self.subTest(instruction=instruction):
                self.task["plan"]["result"]["acceptance"] = [instruction]
                self.assertTrue(fixtures.baseline.scope_requires_global_logs(self.task))
                self.assertIsNone(self.classify())
