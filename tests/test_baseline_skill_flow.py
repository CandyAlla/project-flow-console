from __future__ import annotations

import copy
import hashlib
import textwrap
import unittest
from unittest import mock

import test_baseline_log_flow as log_flow
import test_controller as controller


server = controller.server


class BaselineSkillFlowTests(unittest.TestCase):
    """Run independent log and skill baseline observations through the gates."""

    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result
    write = log_flow.BaselineLogFlowTests.write
    log_text = staticmethod(log_flow.BaselineLogFlowTests.log_text)
    seed_log_baseline = log_flow.BaselineLogFlowTests.seed_log_baseline
    failed_log_result = log_flow.BaselineLogFlowTests.failed_log_result
    execute = log_flow.BaselineLogFlowTests.execute
    old_log = log_flow.BaselineLogFlowTests.old_log
    own_log = log_flow.BaselineLogFlowTests.own_log
    code_path = log_flow.BaselineLogFlowTests.code_path
    scanner_path = log_flow.BaselineLogFlowTests.scanner_path
    skill_scanner_path = "Doc/Skills/skill-health-check/scripts/check_skill_health.py"

    def seed_skill_inputs(self):
        checker = textwrap.dedent('''\
            import argparse
            from pathlib import Path

            parser = argparse.ArgumentParser()
            parser.add_argument('--project-root', required=True)
            parser.add_argument('--strict', action='store_true')
            args = parser.parse_args()
            root = Path(args.project_root).resolve()
            shared = root / 'Doc/Skills'
            names = sorted(path.name for path in shared.iterdir()
                           if path.is_dir() and (path / 'SKILL.md').is_file())
            warnings, okay = [], []
            for tool, prefix in [('codex', '.agents'), ('claude', '.claude'), ('cursor', '.cursor')]:
                for name in names:
                    link = root / prefix / 'skills' / name
                    if link.is_symlink() and link.resolve() == shared / name:
                        okay.append(f'[OK] {tool}: {name}: linked to shared source')
                    elif link.exists():
                        warnings.append(f'[WARN] {tool}: {name}: path is not a symlink')
                    else:
                        warnings.append(f'[WARN] {tool}: {name}: not linked')
            for path in sorted(shared.rglob('*')):
                if path.name == '__pycache__':
                    warnings.append(f'[WARN] generated: Cache directory: {path.relative_to(shared)}')
                elif path.suffix == '.pyc':
                    warnings.append(f'[WARN] generated: Generated file: {path.relative_to(shared)}')
            for line in warnings + okay:
                print(line)
            print(f'\\nSummary: errors=0 warnings={len(warnings)} ok={len(okay)}')
            raise SystemExit(1 if args.strict and warnings else 0)
        ''')
        self.write(self.skill_scanner_path, checker)
        self.write("Doc/Skills/unrelated-skill/SKILL.md", "# Existing unrelated skill\n")
        self.write(".cursor/skills/unrelated-skill/SKILL.md", "# Existing Cursor copy\n")
        self.write(".gitignore", "__pycache__/\n*.pyc\n")
        # The controller fixture also supplies the workflow skills. Only the
        # historical Cursor copy should trigger the synthetic scanner.
        for tool in (".agents", ".claude", ".cursor"):
            directory = self.repo / tool / "skills"
            directory.mkdir(parents=True, exist_ok=True)
            for manifest in (self.repo / "Doc/Skills").glob("*/SKILL.md"):
                name = manifest.parent.name
                if tool == ".cursor" and name == "unrelated-skill":
                    continue
                link = directory / name
                if not link.is_symlink():
                    link.symlink_to("../../Doc/Skills/" + name)
        controller.run(["git", "add", "Doc/Skills", ".agents/skills", ".claude/skills", ".cursor/skills", ".gitignore"], self.repo)
        controller.run(["git", "commit", "--allow-empty", "-m", "existing skill health baseline"], self.repo)
        # Production accepts only a reviewed checker. This independent fixture
        # checker is trusted only inside this test, while HEAD and input checks
        # continue to run against real Git and files.
        trusted = mock.patch.object(server.baseline_skill_checks, "TRUSTED_SCANNER_SHA256", {hashlib.sha256(checker.encode()).hexdigest()})
        trusted.start()
        self.addCleanup(trusted.stop)

    def seed_skill_baseline(self):
        task_id = self.seed_log_baseline()
        self.seed_skill_inputs()
        with (self.repo / "plan.md").open("a", encoding="utf-8") as handle:
            handle.write("\n## 已确认范围\n技能治理不构成继续实施、Review 或人工验收的硬门禁；相关历史警告另行维护。\n")
        return task_id

    def combined_result(self, *, include_log=True):
        result = self.failed_log_result() if include_log else self.quick_result()
        result["changed_files"] = [self.code_path, self.own_log]
        result["verification"].append({
            "check_id": "experiment.skills-health", "check": "技能健康检查",
            "scope": "repository skill health",
            "command": "python3 -B Doc/Skills/skill-health-check/scripts/check_skill_health.py --project-root . --strict",
            "evidence": "exit 1: errors=0 warnings=1; pre-existing Cursor skill copy",
            "status": "failed", "result": "Strict health check has baseline warnings", "supersedes": [],
        })
        return result

    def assert_failed_records(self, task, *, include_log=True):
        failed = {item.get("check_id") for item in task["execution"]["result"]["verification"]
                  if item.get("status") == "failed"}
        self.assertIn("experiment.skills-health", failed)
        if include_log:
            self.assertIn("experiment.maintenance-log-search", failed)

    def test_both_assessments_reach_manual_verification_without_erasing_either_failure(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id = self.seed_skill_baseline()
                before = server.worktree_change_snapshot(self.repo)

                task, review = self.execute(task_id, mode, self.combined_result())

                self.assertEqual(task["stage"], "verify")
                self.assertEqual(task["execution"]["status"], "complete")
                self.assertEqual(task["execution"]["completionBlockers"], [])
                self.assertEqual(task["execution"]["baselineLogAssessment"]["kind"], "unrelated_maintenance_log_baseline")
                self.assertEqual(task["execution"]["baselineSkillAssessment"]["kind"], "unrelated_skill_health_baseline")
                self.assertEqual(task["execution"]["baselineSkillAssessment"]["affected_paths"],
                                 [".cursor/skills/unrelated-skill"])
                self.assert_failed_records(task)
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])
                self.assertEqual(server.worktree_change_snapshot(self.repo), before)
                context = server.baseline_log_review_context(task)
                self.assertIn("unrelated_maintenance_log_baseline", context)
                self.assertIn("unrelated_skill_health_baseline", context)
                if mode == "standard":
                    review.assert_called_once()
                else:
                    review.assert_not_called()

    def test_skill_assessment_does_not_require_or_invent_a_log_failure(self):
        task_id = self.seed_skill_baseline()

        task, _ = self.execute(task_id, payload=self.combined_result(include_log=False))

        self.assertEqual(task["stage"], "verify")
        self.assertIn("baselineSkillAssessment", task["execution"])
        self.assertNotIn("baselineLogAssessment", task["execution"])
        self.assert_failed_records(task, include_log=False)
        self.assertFalse(task["verification"]["approved"])

    def test_unrelated_baselines_do_not_waive_a_compile_failure(self):
        task_id = self.seed_skill_baseline()
        result = self.combined_result()
        result["verification"].append({"check": "Unity 编译", "status": "failed", "result": "CS0103"})

        task, review = self.execute(task_id, payload=result)

        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertEqual(task["execution"]["completionBlockers"], ["自动检查未通过：Unity 编译"])
        self.assertIn("baselineLogAssessment", task["execution"])
        self.assertIn("baselineSkillAssessment", task["execution"])
        self.assert_failed_records(task)
        self.assertFalse(task["verification"]["approved"])
        review.assert_not_called()

    def test_manual_approval_requires_cases_and_preserves_both_failed_results(self):
        task_id = self.seed_skill_baseline()
        task, _ = self.execute(task_id, payload=self.combined_result())
        self.assertEqual(task["stage"], "verify")
        original = copy.deepcopy(task["execution"]["result"]["verification"])

        with self.assertRaisesRegex(server.WorkflowError, "P0 / 必测"):
            server.approve_manual_verification(task_id, [False], "Device verification is still pending")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])

        server.approve_manual_verification(task_id, [True], "All required device cases completed")

        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "commit")
        self.assertTrue(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(task["execution"]["result"]["verification"], original)
        self.assert_failed_records(task)

    def test_get_and_review_drop_only_the_assessment_whose_check_changed(self):
        for changed_id, absent, retained in (
            ("experiment.skills-health", "baselineSkillAssessment", "baselineLogAssessment"),
            ("experiment.maintenance-log-search", "baselineLogAssessment", "baselineSkillAssessment"),
        ):
            with self.subTest(changed_id=changed_id):
                task_id = self.seed_skill_baseline()
                task, _ = self.execute(task_id, payload=self.combined_result())
                self.assertEqual(task["stage"], "verify")
                with mock.patch.object(server.baseline_log_checks, "classify", side_effect=AssertionError("GET must not scan logs")), \
                        mock.patch.object(server.baseline_skill_checks, "classify", side_effect=AssertionError("GET must not scan skills")):
                    current = server.get_task_copy(task_id)
                    self.assertIn(absent, current["execution"])
                    self.assertIn(retained, current["execution"])
                    self.assertTrue(server.baseline_log_review_context(current))
                    check = next(item for item in server.TASKS[task_id]["execution"]["result"]["verification"]
                                 if item.get("check_id") == changed_id)
                    check["evidence"] = "New failure observation after original assessment"
                    original = copy.deepcopy(server.TASKS[task_id])
                    stored = server.task_file(task_id).read_bytes()

                    visible = server.get_task_copy(task_id)

                    self.assertNotIn(absent, visible["execution"])
                    self.assertIn(retained, visible["execution"])
                    review_context = server.baseline_log_review_context(original)
                    self.assertNotIn(original["execution"][absent]["kind"], review_context)
                    self.assertIn(original["execution"][retained]["kind"], review_context)
                    self.assertEqual(server.TASKS[task_id], original)
                    self.assertEqual(server.task_file(task_id).read_bytes(), stored)
                    self.assert_failed_records(visible)

    def test_source_change_invalidates_both_cached_assessments_for_get_and_review(self):
        task_id = self.seed_skill_baseline()
        task, _ = self.execute(task_id, payload=self.combined_result())
        self.assertEqual(task["stage"], "verify")
        original = copy.deepcopy(server.TASKS[task_id])
        self.write(self.code_path, "class ChangedAfterAssessment {}\n")

        with mock.patch.object(server.baseline_log_checks, "classify", side_effect=AssertionError("No scanning from GET")), \
                mock.patch.object(server.baseline_skill_checks, "classify", side_effect=AssertionError("No scanning from GET")):
            visible = server.get_task_copy(task_id)
            self.assertNotIn("baselineLogAssessment", visible["execution"])
            self.assertNotIn("baselineSkillAssessment", visible["execution"])
            self.assertEqual(server.baseline_log_review_context(original), "")
            self.assertEqual(server.TASKS[task_id], original)
            self.assert_failed_records(visible)

    def test_approval_reobserves_skill_checker_and_rejects_a_changed_checker(self):
        task_id = self.seed_skill_baseline()
        task, _ = self.execute(task_id, payload=self.combined_result())
        self.assertEqual(task["stage"], "verify")
        original = copy.deepcopy(task["execution"]["result"]["verification"])
        checker = self.repo / self.skill_scanner_path
        checker.write_text(checker.read_text(encoding="utf-8") + "\n# Changed after assessment\n", encoding="utf-8")

        with self.assertRaisesRegex(server.WorkflowError, "未解决的实施问题或失败检查"):
            server.approve_manual_verification(task_id, [True], "Cannot rely on old checker assessment")

        current = server.get_task_copy(task_id)
        self.assertFalse(current["verification"]["approved"])
        self.assertEqual(current["execution"]["result"]["verification"], original)
        self.assert_failed_records(current)

    def test_same_check_id_with_different_scope_does_not_receive_baseline_display_index(self):
        task_id = self.seed_skill_baseline()
        task, _ = self.execute(task_id, payload=self.combined_result())
        self.assertEqual(task["stage"], "verify")
        checks = server.TASKS[task_id]["execution"]["result"]["verification"]
        skill_index = next(index for index, item in enumerate(checks)
                           if item.get("check_id") == "experiment.skills-health")
        checks.append({**copy.deepcopy(checks[skill_index]), "scope": "iOS runtime compilation",
                       "command": "Unity -batchmode", "evidence": "exit 1: CS0103", "result": "Compilation failed"})
        other_index = len(checks) - 1
        original = copy.deepcopy(server.TASKS[task_id])

        visible = server.get_task_copy(task_id)

        assessment = visible["execution"]["baselineSkillAssessment"]
        self.assertEqual(assessment["verification_indexes"], [skill_index])
        self.assertNotIn(other_index, assessment["verification_indexes"])
        self.assertEqual(visible["execution"]["result"]["verification"][other_index]["status"], "failed")
        self.assertEqual(server.TASKS[task_id], original)
        self.assertFalse(visible["verification"]["approved"])

    def test_ignored_cache_change_invalidates_skill_display_without_running_checker(self):
        task_id = self.seed_skill_baseline()
        task, _ = self.execute(task_id, payload=self.combined_result())
        self.assertEqual(task["stage"], "verify")
        original = copy.deepcopy(server.TASKS[task_id])
        before = server.git_status(self.repo)
        self.write("Doc/Skills/unrelated-skill/__pycache__/new.cpython.pyc", "not executable fixture cache")
        self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])

        with mock.patch.object(server.baseline_skill_checks, "_scan", side_effect=AssertionError("GET must not execute checker")), \
                mock.patch.object(server.baseline_skill_checks, "classify", side_effect=AssertionError("GET must use input fingerprint only")):
            visible = server.get_task_copy(task_id)
            self.assertNotIn("baselineSkillAssessment", visible["execution"])
            self.assertIn("baselineLogAssessment", visible["execution"])
            review_context = server.baseline_log_review_context(original)
            self.assertNotIn("unrelated_skill_health_baseline", review_context)
            self.assertIn("unrelated_maintenance_log_baseline", review_context)
            self.assertEqual(server.TASKS[task_id], original)
            self.assert_failed_records(visible)


if __name__ == "__main__":
    unittest.main()
