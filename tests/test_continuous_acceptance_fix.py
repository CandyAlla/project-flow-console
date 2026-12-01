"""Explicit acceptance repair uses the real continuous job and Review route.

Only external model responses and the global process lease are substituted.
Completed tasks, cancellation and stale replies retain the real controller guards.
"""
from __future__ import annotations

import contextlib
import copy
from pathlib import Path
import unittest
from unittest import mock

import test_controller as controller
import test_execution_continuation as fixtures


server = fixtures.server


class ContinuousAcceptanceFixTests(unittest.TestCase):
    for _name in (
        "setUp", "tearDown", "seed_execution_task", "quick_result", "write",
        "seed_log_baseline", "failed_log_result", "paired_failed_result",
        "assert_failed_unchanged", "seed_case", "implementation_result",
        "classification", "services", "drain", "old_log", "own_log",
        "code_path", "scanner_path",
    ):
        locals()[_name] = getattr(fixtures.ExecutionContinuationTests, _name)
    log_text = staticmethod(fixtures.ExecutionContinuationTests.log_text)
    feedback_image_payload = controller.ControllerTests.feedback_image_payload

    feedback = "The repaired timer still fails after returning from the background"

    def seed_acceptance(self, mode="standard", *, bugfix=False):
        task_id = self.seed_case(mode=mode)
        original = self.implementation_result(finding="", outcome="completed")
        original["summary"] = "Original implementation and Review completed"
        original["manual_cases"] = original["manual_cases"][:2]
        original["verification"] = [{
            "check_id": "original.static", "scope": "original implementation",
            "check": "Original source check", "command": "inspect original source",
            "status": "passed", "evidence": "Original source inspection passed",
            "result": "Original behavior matches the approved plan",
        }]
        original["acceptance_logs"] = [{"name": "Original evidence", "expected": "original complete"}]
        with server.mutate_task(task_id) as task:
            task["stage"] = "bugfix" if bugfix else "verify"
            task["maxStageIndex"] = server.STAGE_INDEX["verify"]
            if bugfix:
                task["bugfix"].update(status="verify", description="Timer recovery", history=[])
            task["execution"].update({
                "status": "complete", "phase": "complete", "mode": "standard",
                "result": copy.deepcopy(original),
                "review": {"verdict": "pass", "summary": "Original independent Review", "findings": []},
            })
            task["verification"] = {"approved": False, "checks": [True, True], "note": "Prior cases checked", "revision": 8}
        attachments = server.persist_feedback_images(task_id,
            server.decode_feedback_images([self.feedback_image_payload()]), "acceptance-fix")
        return task_id, original, attachments

    def prepare_repair(self, task_id, mode, attachments):
        task = server.get_task_copy(task_id)
        self.assertTrue(server.should_run_acceptance_fix(task, self.feedback, False, bool(attachments)))
        server.ensure_flow_action_allowed(task, "execute", acceptance_fix=True)
        server.prepare_execution_request(task_id, False, acceptance_fix=True,
            feedback=self.feedback, attachments=attachments,
            verification_checks=[False, True], flow_mode=mode)
        prepared = server.get_task_copy(task_id)
        self.assertEqual(prepared["execution"]["automaticRecovery"]["policy"], "until_review_v1")
        self.assertTrue(prepared["execution"]["automaticRecovery"]["enabled"])
        return prepared

    def launch_repair(self, task_id, mode, attachments, calls):
        if mode == "fast":
            target = lambda: server.quick_execution_job(task_id, self.feedback, True, attachments)
        else:
            target = lambda: server.execution_job(task_id, self.feedback, False, True, attachments)
        server.launch_job(task_id, "execution", target)
        self.drain(calls)
        return server.get_task_copy(task_id)

    def repair_result(self, original):
        result = self.implementation_result(finding="", outcome="completed")
        result["summary"] = "Timer recovery repaired"
        result["manual_cases"] = [copy.deepcopy(original["manual_cases"][0])]
        return result

    def check_explicit_repair(self, mode, *, bugfix=False):
        task_id, original, attachments = self.seed_acceptance(mode, bugfix=bugfix)
        repaired = self.repair_result(original)
        phases = []

        def implement(*args, **kwargs):
            phases.append("implementation")
            self.assertEqual(kwargs["attachments"], attachments)
            prompt = args[2] if mode == "fast" else args[1]
            self.assertIn(self.feedback, prompt)
            self.write(self.code_path, "class Feature { public bool TimerResumed => true; }\n")
            return copy.deepcopy(repaired), "acceptance-repair-thread"

        def review(*_args, **_kwargs):
            phases.append("review")
            current = server.get_task_copy(task_id)
            self.assertEqual(current["stage"], "bugfix" if bugfix else "execute")
            self.assertNotEqual(current["execution"]["status"], "complete")
            return {"verdict": "pass", "findings": []}

        prepared = self.prepare_repair(task_id, mode, attachments)
        self.assertEqual(prepared["execution"]["result"], original)
        self.assertEqual(prepared["verification"]["checks"], [False, True])
        with self.services(implementation=implement,
                classification=AssertionError("A completed targeted repair needs no blocker classification"),
                review=review) as calls:
            task = self.launch_repair(task_id, mode, attachments, calls)

        self.assertEqual(phases, ["implementation", "review"], task["execution"].get("error"))
        self.assertEqual(prepared["stage"], "bugfix" if bugfix else "execute")
        self.assertEqual(task["stage"], "bugfix" if bugfix else "verify")
        if bugfix:
            self.assertEqual(task["bugfix"]["status"], "verify")
        self.assertEqual(task["execution"]["status"], "complete")
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        self.assertEqual(task["execution"]["feedback"], self.feedback)
        self.assertEqual(task["execution"]["attachments"], attachments)
        self.assertTrue(all(Path(item["path"]).is_file() for item in attachments))
        result = task["execution"]["result"]
        self.assertEqual(result["summary"], repaired["summary"])
        self.assertEqual(result["manual_cases"][1], original["manual_cases"][1])
        self.assertIn(original["acceptance_logs"][0], result["acceptance_logs"])
        old_check = next(item for item in result["verification"] if item.get("check_id") == "original.static")
        self.assertEqual({key: old_check[key] for key in original["verification"][0]}, original["verification"][0])
        self.assertEqual(task["verification"]["checks"], [False, True])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        calls["fast" if mode == "fast" else "standard"].assert_called_once()
        calls["standard" if mode == "fast" else "fast"].assert_not_called()
        calls["review"].assert_called_once()

    def test_standard_explicit_acceptance_repair_reaches_independent_review(self):
        self.check_explicit_repair("standard")

    def test_fast_explicit_acceptance_repair_reaches_independent_review(self):
        self.check_explicit_repair("fast")

    def test_bugfix_acceptance_repair_preserves_the_bugfix_cycle(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                self.check_explicit_repair(mode, bugfix=True)

    def test_no_new_request_never_reopens_finished_or_stopped_tasks(self):
        task_id, _, _ = self.seed_acceptance()
        baseline = server.get_task_copy(task_id)
        for variant in ("verify", "completed", "paused", "cancelled", "archived", "committed"):
            with self.subTest(variant=variant):
                server.CANCEL_REQUESTED.clear()
                server.AUTO_RECOVERY_OBSERVATIONS.clear()
                task = copy.deepcopy(baseline)
                task["execution"].update(mode="acceptance_fix", feedback=self.feedback)
                # Old continuous state is not a new acceptance-repair request.
                server.arm_automatic_recovery(task["execution"], self.feedback, continuous=True)
                if variant != "verify":
                    task["stage"] = "execute"
                if variant not in {"verify", "completed"}:
                    task["execution"].update(status="needs_attention", phase="implementation",
                        completionBlockers=["Prior feedback needs source inspection"])
                if variant == "paused":
                    task["execution"]["automaticRecovery"].update(enabled=False, status="paused")
                elif variant == "cancelled":
                    server.CANCEL_REQUESTED.add(task_id)
                elif variant == "archived":
                    task["archivedAt"] = server.now_iso()
                elif variant == "committed":
                    task["git"]["committed"] = True
                server.TASKS[task_id] = task
                before = server.get_task_copy(task_id)
                with self.services(implementation=AssertionError("No new request"),
                        classification=AssertionError("No new request"),
                        review=AssertionError("No new request")) as calls, \
                        mock.patch.object(server, "launch_job") as launch:
                    for _ in range(2):
                        server.poll_automatic_execution_recovery()
                    server.run_automatic_execution_recovery(task_id)
                launch.assert_not_called()
                for key in ("standard", "fast", "model", "review"):
                    calls[key].assert_not_called()
                self.assertEqual(server.get_task_copy(task_id), before)
        server.CANCEL_REQUESTED.clear()

    def test_cancel_after_explicit_prepare_prevents_worker_start(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id, original, attachments = self.seed_acceptance(mode)
                self.prepare_repair(task_id, mode, attachments)

                def cancel_before_slot(*_args):
                    server.cancel_task(task_id)
                    return contextlib.nullcontext()

                with self.services(implementation=AssertionError("Cancelled before implementation"),
                        classification=AssertionError("Cancelled before classification"),
                        review=AssertionError("Cancelled before Review")) as calls, \
                        mock.patch.object(server, "global_job_slot", side_effect=cancel_before_slot):
                    task = self.launch_repair(task_id, mode, attachments, calls)
                self.assertEqual(task["execution"]["result"], original)
                self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
                self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])
                self.assertNotEqual(task["execution"]["status"], "complete")
                self.assertEqual(task["verification"]["checks"], [False, True])
                for key in ("standard", "fast", "model", "review"):
                    calls[key].assert_not_called()

    def test_cancel_rejects_late_implementation_and_review_results(self):
        for mode in ("standard", "fast"):
            for late_phase in ("implementation", "review"):
                with self.subTest(mode=mode, late_phase=late_phase):
                    task_id, original, attachments = self.seed_acceptance(mode)
                    result = self.repair_result(original)
                    self.prepare_repair(task_id, mode, attachments)

                    def implement(*_args, **_kwargs):
                        self.write(self.code_path, "class Feature { public bool TimerResumed => true; }\n")
                        if late_phase == "implementation":
                            server.cancel_task(task_id)
                        return copy.deepcopy(result), "late-acceptance-repair"

                    def review(*_args, **_kwargs):
                        server.cancel_task(task_id)
                        return {"verdict": "pass", "findings": []}

                    with self.services(implementation=implement,
                            classification=AssertionError("A stopped repair cannot continue"), review=review) as calls:
                        task = self.launch_repair(task_id, mode, attachments, calls)
                        for _ in range(2):
                            server.poll_automatic_execution_recovery()
                            self.drain(calls)
                        task = server.get_task_copy(task_id)
                    calls["fast" if mode == "fast" else "standard"].assert_called_once()
                    self.assertEqual(calls["review"].call_count, int(late_phase == "review"))
                    self.assertEqual(task["stage"], "execute")
                    self.assertNotEqual(task["execution"]["status"], "complete")
                    self.assertNotEqual((task["execution"].get("review") or {}).get("verdict"), "pass")
                    self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
                    self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])
                    self.assertEqual(task["execution"]["feedback"], self.feedback)
                    self.assertEqual(task["execution"]["attachments"], attachments)
                    self.assertEqual(task["verification"]["checks"], [False, True])
                    self.assertFalse(task["verification"]["approved"])
                    self.assertFalse(task["git"]["committed"])
                    if late_phase == "implementation":
                        self.assertEqual(task["execution"]["result"], original)
                    else:
                        self.assertEqual(task["execution"]["result"]["summary"], result["summary"])


if __name__ == "__main__":
    unittest.main()
