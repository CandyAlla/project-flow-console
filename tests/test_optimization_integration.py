"""Independent regressions for multi-round incremental rechecks and external waits."""
import copy
import json
import unittest
from unittest import mock

import blocker_recovery
import recovery_inputs
import test_blocker_recovery_transport as transport
import test_controller as controller
import test_incremental_recheck as incremental
import test_progressive_recovery_flow as progressive

server = controller.server


class OptimizationIntegrationTests(unittest.TestCase):
    def fixture(self, cls):
        fixture = cls(methodName="runTest")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        if hasattr(fixture, "tearDown"):
            self.addCleanup(fixture.tearDown)
        return fixture

    def test_first_recheck_records_dependencies_for_the_next_incremental_round(self):
        fixture = self.fixture(progressive.ProgressiveRecoveryFlowTests)
        task_id = fixture.seed()
        task = server.TASKS[task_id]
        task["execution"]["recheckBlockers"] = True

        def report(*args, **kwargs):
            current = server.TASKS[task_id]["execution"]["blockerRecheck"]
            return {"summary": "The two existing defects need their approved fixes",
                    "can_continue": True, "checks": [
                        {"id": issue["id"], "status": "actionable",
                         "finding": issue["finding"], "evidence": ["current failed command receipt"],
                         "next_action": "Repair the approved local behavior"}
                        for issue in current.get("modelBlockers", current["blockers"])],
                    "rule_contract_digest": server.task_rules.current_digest(task)}, None

        with mock.patch.object(server, "run_codex_structured", side_effect=report):
            server._recheck_execution_blockers_once(task_id, "")
        snapshots = server.TASKS[task_id]["execution"]["blockerRecheck"]["dispatch"]["issueEvidence"]
        self.assertEqual({value["check_id"] for value in snapshots.values()}, {"a", "b"})

    def test_retained_issues_are_not_new_again_on_the_following_round(self):
        fixture = self.fixture(incremental.IncrementalRecheckTests)
        previous = fixture.previous()
        (fixture.root / "check-7").write_text("new code\n")
        fixture.context["code_digest"] = "changed"
        dispatch, retained = fixture.dispatch(previous)
        self.assertEqual(len(retained), 29)
        dispatch["reusedIssues"] = [{key: value for key, value in item.items() if key != "issue"}
                                    | {"issueId": identity} for identity, item in retained.items()]
        dispatch["issues"] = [item for item in dispatch["issues"] if item["issueId"] not in retained]
        previous["dispatch"] = dispatch
        _, unchanged = fixture.dispatch(previous)
        self.assertEqual(len(unchanged), 30, "retained items remain known on later rounds")

    def test_server_dispatches_only_changed_dependency_and_preserves_open_ledger_across_rounds(self):
        fixture = self.fixture(progressive.ProgressiveRecoveryFlowTests)
        task_id = fixture.seed()
        task = server.TASKS[task_id]
        task["execution"]["recheckBlockers"] = True
        identity = {name: server.blocker_recovery.recovery_issue_identity.check_identity(name, name + " path")
                    for name in ("a", "b")}
        dispatched = []

        def report(*args, **kwargs):
            current = server.TASKS[task_id]["execution"]["blockerRecheck"]
            selected = current["modelBlockers"]
            dispatched.append({"ids": [item["id"] for item in selected], "prompt": args[2][-1],
                               "blockers": copy.deepcopy(current["blockers"])})
            return {"summary": "a remains repairable; b still needs an external fixture",
                    "can_continue": all(item["id"] != identity["b"] for item in selected),
                    "checks": [{"id": item["id"],
                                "status": "open" if item["id"] == identity["b"] else "actionable",
                                "finding": item["finding"], "evidence": ["current dependency inspection"],
                                "next_action": "Supply external fixture" if item["id"] == identity["b"]
                                               else "Repair approved local behavior"}
                               for item in selected],
                    "rule_contract_digest": server.task_rules.current_digest(task)}, None

        with mock.patch.object(server, "run_codex_structured", side_effect=report) as model:
            self.assertFalse(server._recheck_execution_blockers_once(task_id, ""))
            self.assertEqual(set(dispatched[0]["ids"]), set(identity.values()))
            first = copy.deepcopy(task["execution"]["blockerRecheck"])
            (fixture.repo / "a.cs").write_text("return partially_fixed;\n")
            self.assertFalse(server._recheck_execution_blockers_once(task_id, ""))
            self.assertEqual(dispatched[1]["ids"], [identity["a"]])
            supplied = dispatched[1]["prompt"].split("旧阻塞清单", 1)[1].split("\n", 1)[1]
            prompt_blockers, _ = json.JSONDecoder().raw_decode(supplied)
            self.assertEqual([item["id"] for item in prompt_blockers], [identity["a"]])
            for heading, collection, marker in (
                    ("服务端记录的检查缺口", None, "\n["),
                    ("当前服务端必需实施检查与原始账本证据", "required_implementation_checks", "\n{")):
                section = dispatched[1]["prompt"].split(heading, 1)[1]
                data, _ = json.JSONDecoder().raw_decode(section[section.index(marker) + 1:])
                rows = data[collection] if collection else data
                self.assertEqual([row["check_id"] for row in rows], ["a"])
            second = copy.deepcopy(task["execution"]["blockerRecheck"])
            self.assertEqual({item["id"] for item in second["blockers"]}, set(identity.values()))
            self.assertEqual([item["id"] for item in second["reportedResult"]["checks"]], [identity["a"]])
            self.assertEqual([item["id"] for item in second["retainedChecks"]], [identity["b"]])
            self.assertEqual({item["id"] for item in second["result"]["checks"]}, set(identity.values()))
            self.assertFalse(second["result"]["can_continue"])
            self.assertEqual(next(item for item in second["result"]["checks"] if item["id"] == identity["b"]),
                             next(item for item in first["result"]["checks"] if item["id"] == identity["b"]))
            # A later unrelated edit must not turn the retained b classification
            # into a new issue or erase it from the zero-model-call result.
            (fixture.repo / "unrelated.txt").write_text("unrelated work\n")
            self.assertFalse(server._recheck_execution_blockers_once(task_id, ""))
            self.assertEqual(model.call_count, 2)
        latest = task["execution"]["blockerRecheck"]
        self.assertEqual({item["id"] for item in latest["result"]["checks"]}, set(identity.values()))
        self.assertFalse(latest["result"]["can_continue"])
        self.assertEqual(len(latest["dispatch"]["reusedIssues"]), 2)
        self.assertEqual([row["status"] for row in task["execution"]["result"]["verification"]],
                         ["failed", "failed"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_transport_validates_incremental_payload_against_dispatched_subset(self):
        fixture = self.fixture(transport.BlockerRecoveryTransportTests)
        task_id, _ = fixture.seed_recheck()
        request = server.TASKS[task_id]["execution"]["blockerRecheck"]
        selected = copy.deepcopy(request["blockers"])
        request["blockers"].append({"id": "retained-external", "finding": "External fixture still missing"})
        request["modelBlockers"] = selected
        raw = fixture.payload()
        del raw["can_continue"]  # Transport recovery requires complete selected identities.
        result, _, _ = fixture.run_result(
            task_id, slot="blockerRecheck", schema_slot="blocker-recheck-v2", expected_mode="account",
            text=json.dumps(raw))
        self.assertEqual([item["id"] for item in result[0]["checks"]], ["EC-18"])
        self.assertEqual([item["id"] for item in request["blockers"]], ["EC-18", "retained-external"])
        # The smaller envelope must still reject an incomplete report for the
        # selected issue; retained issues are not a substitute for requested ones.
        request["modelBlockers"] = [{"id": "another-required-issue"}]
        with self.assertRaisesRegex(server.WorkflowError, "结构化结果校验失败"):
            fixture.run_result(task_id, slot="blockerRecheck", schema_slot="blocker-recheck-v2",
                               expected_mode="account", text=json.dumps(raw))

    def test_external_file_change_wakes_legacy_task_without_dependency_declarations(self):
        fixture = self.fixture(controller.ControllerTests)
        task_id = fixture.seed_execution_task()
        task = server.TASKS[task_id]
        material = fixture.root / "external-fixture.md"
        material.write_text("External export unavailable\n")
        task["source"] = {"type": "file", "filePath": str(material), "fileName": material.name}
        issue = {"id": "external", "status": "open", "finding": "Missing external export",
                 "next_action": "Supply the export", "evidence": []}
        task["execution"].update(recovery={"issues": [copy.deepcopy(issue)]},
            blockerRecheck={"status": "complete", "result": {"checks": [copy.deepcopy(issue)]},
                            "reportedResult": {"checks": [copy.deepcopy(issue)]}})
        before = server.execution_recheck_context(task, server.git_status(fixture.repo))
        server.hold_external_recovery(task, before)
        self.assertTrue(recovery_inputs.should_hold_external(task, before))
        material.write_text("New actual export: result 42\n")
        after = server.execution_recheck_context(task, server.git_status(fixture.repo))
        self.assertFalse(recovery_inputs.should_hold_external(task, after),
                         "new source bytes outside checkout must release the wait")


if __name__ == "__main__":
    unittest.main()
