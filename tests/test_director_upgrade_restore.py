import copy
import json
from pathlib import Path
import tempfile
import unittest

import baseline_log_checks
import blocker_recovery
import director_check_recovery as recovery
import execution_transport
import recovery_issue_identity
import save_upgrade_checks


class RestoreLocalUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name).resolve() / "task-abc"
        self.directory.mkdir()
        self.path = self.directory / "blocker-recheck-123.json"
        self.scope = "固定起点到当前候选"
        self.id = recovery_issue_identity.check_identity("CK-risk", self.scope)
        self.original = {"check_id": "CK-risk", "scope": self.scope, "status": "failed",
                         "command": "python3 -B Tools/check_save_upgrade_risks.py --base HEAD --json"}
        case = {"title": "旧包覆盖升级", "required": True, "precondition": "隔离旧包、候选包、旧存档副本。",
                "steps": ["直接跳版本升级候选，验证存档。", "从副本经中间版本连续升级，再验证。"],
                "expected": "进度和盘面保持。", "failure_signals": ["关号改变"]}
        basis = {"worktree": "/tmp/worktree", "head": "a" * 40, "code_digest": "code", "plan_digest": "plan",
                 "attachment_digest": ""}
        assessment = {"kind": save_upgrade_checks.KIND, "route": "verification", "task_id": self.directory.name,
                      "basis": basis, "checks": [{**self.original, "base_ref": "HEAD", "base": "a" * 40,
                       "signature": baseline_log_checks._signature(self.original)}],
                      "manual_cases": save_upgrade_checks._upgrade_cases({"manual_cases": [case]})}
        self.report = {"can_continue": True, "summary": "设备升级仍需实测",
                       "checks": [{"id": self.id, "status": "pending_verification"}]}
        self.path.write_text(json.dumps(self.report, ensure_ascii=False))
        self.issue = {"id": self.id, "status": "open", "evidence": ["原失败"]}
        self.task = {"id": self.directory.name, "directorRequirementId": "req", "activeJob": "execution", "execution": {
            "automaticRecovery": {"generation": "active", "status": "checking"},
            "directorCheckRecovery": {"attempted": True, "basis": "local", "issues": [self.id],
                                      "generation": "active", "runId": "run"},
            "blockerRecheck": {"status": "complete", "baseline": basis,
                "reportedResult": self.report, "result": {"can_continue": False, "checks": [copy.deepcopy(self.issue)]},
                "run": {"outputPath": str(self.path), "sessionSlot": "blockerRecheck", "runId": "run", "finishedAt": "time"}},
            "checkResults": {"basis": basis}, "result": {"manual_cases": [case], "verification": [self.original]},
            "saveUpgradeAssessment": assessment}}
        self.row = {**self.original, "recovery_issue_id": self.id,
                    "source": "observed", "route": "verification", "reason_category": "pending_acceptance",
                    "freshness": {"status": "current"}, "evidence": ["实际重跑 exit 2"],
                    "next_action": "完成实际升级"}

    def restore(self, task=None, rows=None):
        issues = [copy.deepcopy(self.issue)]
        recovery.restore_pending_upgrade(task or self.task, issues, rows if rows is not None else [self.row],
                                         source_dir=self.directory)
        return issues[0]

    def test_reclassifies_pending_from_actual_report_without_approving(self):
        result = self.restore()
        self.assertEqual(result["status"], "pending_verification")
        self.assertEqual(result["evidence"], ["原失败", "实际重跑 exit 2"])
        self.assertEqual(self.task["execution"]["result"]["verification"][0]["status"], "failed")

    def test_changed_report_content_or_file_is_rejected(self):
        for what in ["saved", "artifact", "location", "duplicate"]:
            with self.subTest(what=what):
                task = copy.deepcopy(self.task)
                self.path.write_text(json.dumps(self.report))
                recheck = task["execution"]["blockerRecheck"]
                if what == "saved":
                    recheck["reportedResult"]["summary"] = "改写过的报告"
                elif what == "artifact":
                    self.path.write_text(json.dumps({**self.report, "checks": []}))
                elif what == "duplicate":
                    recheck["reportedResult"]["checks"] *= 2
                    self.path.write_text(json.dumps(recheck["reportedResult"]))
                else:
                    path = self.directory.parent / self.path.name
                    path.write_bytes(self.path.read_bytes())
                    recheck["run"]["outputPath"] = str(path)
                self.assertEqual(self.restore(task)["status"], "open")

    def test_missing_routing_flag_remains_traceable_to_the_current_raw_report(self):
        recheck = self.task["execution"]["blockerRecheck"]
        self.report["verification"] = None
        self.report["checks"][0].update(
            finding="必须实测覆盖升级", evidence=["本轮扫描回执"], next_action="完成实际升级",
            title="覆盖升级", plain_finding="仍需实测",
        )
        recheck["blockers"] = [{"id": self.id}]
        schema = blocker_recovery.schema_for_recheck(blocker_recovery._RECHECK_SCHEMA, native=True)
        self.path.with_suffix(".schema.json").write_text(json.dumps(schema))
        raw = {name: value for name, value in self.report.items() if name != "can_continue"}
        self.path.write_text(json.dumps(raw))
        self.assertEqual(self.restore()["status"], "pending_verification")
        self.path.write_text(json.dumps({**raw, "summary": "不同结论"}))
        self.assertEqual(self.restore()["status"], "open")

    def test_format_repair_receipt_is_replayed_against_original_schema_and_report(self):
        recheck = self.task["execution"]["blockerRecheck"]
        self.report["checks"][0].update(
            finding="必须实测覆盖升级", evidence=["本轮扫描回执"], next_action="完成实际升级",
        )
        recheck["blockers"] = [{"id": self.id}]
        schema = json.loads((Path(blocker_recovery.__file__).parent / "schemas/blocker-recheck-v2.schema.json").read_text())
        schema_content = json.dumps(schema)
        schema_path = self.path.with_suffix(".schema.json")
        schema_path.write_text(schema_content)
        wrapped = copy.deepcopy(self.report)
        wrapped["checks"][0]["evidence_note"] = ""
        raw = "[" + json.dumps(wrapped) + ",]"
        self.path.write_text(raw)
        payload, _, repairs = execution_transport.read_only_report(raw, schema, "blockerRecheck", blockers=recheck["blockers"])
        self.assertEqual(payload, self.report)
        recheck["run"]["reportRepair"] = execution_transport.report_repair_receipt(
            recheck["run"]["runId"], "输出文件", raw, schema_content, repairs)
        self.assertEqual(self.restore()["status"], "pending_verification")
        self.path.write_text(raw + "\n")
        self.assertEqual(self.restore()["status"], "open")
        self.path.write_text(raw)
        schema_path.write_text(schema_content + "\n")
        self.assertEqual(self.restore()["status"], "open")

    def test_current_row_must_uniquely_cover_the_exact_original_scope(self):
        for rows in [[{**self.row, "freshness": {"status": "stale"}}],
                     [{**self.row, "scope": "相同检查 ID 的另一范围"}],
                     [self.row, self.row], [{**self.row, "source": "reported"}]]:
            with self.subTest(rows=rows):
                self.assertEqual(self.restore(rows=rows)["status"], "open")
        self.task["execution"]["result"]["verification"].append(copy.deepcopy(self.original))
        self.assertEqual(self.restore()["status"], "open")

    def test_no_local_attempt_or_fresh_server_assessment_leaves_blocker(self):
        for which in ["not_directed", "old_generation", "previous_run", "no_claim", "not_attempted", "wrong_issue", "consumed", "new_basis",
                      "no_scan", "different_task", "new_command", "no_required_case"]:
            with self.subTest(which=which):
                task = copy.deepcopy(self.task)
                ex = task["execution"]
                if which == "not_directed":
                    task["activeJob"] = None
                elif which == "old_generation":
                    ex["automaticRecovery"]["generation"] = "new"
                elif which == "previous_run":
                    ex["directorCheckRecovery"]["runId"] = "older"
                elif which == "no_claim":
                    ex.pop("directorCheckRecovery")
                elif which == "not_attempted":
                    ex["directorCheckRecovery"]["attempted"] = False
                elif which == "wrong_issue":
                    ex["directorCheckRecovery"]["issues"] = ["another"]
                elif which == "consumed":
                    ex["blockerRecheck"]["consumedAt"] = "later"
                elif which == "new_basis":
                    ex["blockerRecheck"]["baseline"] = {**ex["blockerRecheck"]["baseline"], "code_digest": "changed"}
                elif which == "no_scan":
                    ex.pop("saveUpgradeAssessment")
                elif which == "different_task":
                    ex["saveUpgradeAssessment"]["task_id"] = "other"
                elif which == "new_command":
                    ex["result"]["verification"][0]["command"] += " --head HEAD"
                else:
                    ex["result"]["manual_cases"] = []
                self.assertEqual(self.restore(task)["status"], "open")
