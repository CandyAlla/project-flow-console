from __future__ import annotations

import hashlib
from pathlib import Path
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class ProjectSkillIntegrationTests(unittest.TestCase):
    def setUp(self):
        controller.ControllerTests.setUp(self)
        self.profile = {}
        self.chains = {stage: [] for stage in ("discussion", "plan", "execution", "acceptanceFix", "review")}
        for patcher in (
            mock.patch.object(server, "PROJECT_PROFILE", self.profile),
            mock.patch.object(server, "REPO_ROOT", self.repo),
            mock.patch.object(server, "SKILL_CHAINS", self.chains),
            mock.patch.object(server, "shared_memory_context", return_value=""),
            mock.patch.object(server.project_skills, "_default_personal_roots", return_value=[]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task

    def write_skill(self, root: Path, name: str, content: str):
        path = root / "Doc/Skills" / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path.resolve()

    def legacy_profile(self):
        docs = self.root / "docs"
        return {
            "schemaVersion": 1, "id": "sample", "name": "Sample",
            "workspaceRoot": str(self.root), "repoRoot": str(self.repo),
            "docsRoot": str(docs), "worktreesRoot": str(self.root / "worktrees"),
            "htmlTaskRoot": str(docs / "tasks"), "defaultBaseBranch": "main",
            "worktreeNamePrefix": "Sample", "planRelativeDir": "Docs/plans",
            "projectFacts": ["README.md"], "skills": {"execution": ["fixture-execution"]},
            "verification": {"sources": ["test output"], "policy": "Local tests only."},
            "memory": {"enabled": False}, "port": 4320,
        }

    def test_existing_profile_without_sources_keeps_stage_array_and_resolves_project_file(self):
        target = self.write_skill(self.repo, "fixture-execution", "legacy profile rules")
        original = self.legacy_profile()
        validated = server.validate_project_profile(original)
        self.assertNotIn("skillSources", original)
        self.assertEqual(validated["skillSources"], {})
        self.assertEqual(validated["skills"]["execution"], ["fixture-execution"])
        with mock.patch.object(server, "PROJECT_PROFILE", validated), mock.patch.object(server, "SKILL_CHAINS", validated["skills"]):
            rows = server.skill_resolution("execution")
        self.assertEqual(rows[0]["path"], str(target))
        self.assertEqual(rows[0]["status"], "resolved")

    def test_imported_planning_uses_imported_worktree_not_main_skill(self):
        self.write_skill(self.repo, "fixture-plan", "main checkout instructions")
        checkout = self.root / "imported"
        controller.run(["git", "worktree", "add", "-b", "fixture-imported", str(checkout)], self.repo)
        target = self.write_skill(checkout, "fixture-plan", "imported checkout instructions")
        self.chains["plan"] = ["fixture-plan"]
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["worktree"].update(path=str(checkout), branch="fixture-imported", status="legacy", imported=True)

        context = server.planning_code_context(task)
        prompt = server.skill_chain_text("plan", task)

        self.assertEqual(context["cwd"], str(checkout.resolve()))
        self.assertIn(str(target), prompt)
        self.assertNotIn(str((self.repo / "Doc/Skills/fixture-plan/SKILL.md").resolve()), prompt)
        stored = server.get_task_copy(task_id)["skillResolution"]["plan"][0]
        self.assertEqual(stored["sha256"], hashlib.sha256(b"imported checkout instructions").hexdigest())

    def test_legacy_bound_execution_worktree_never_falls_back_to_main(self):
        self.write_skill(self.repo, "fixture-rule", "main checkout")
        task = {"worktree": {"status": "legacy", "path": str(self.root / "missing-checkout")}}
        for stage in ("execution", "acceptanceFix", "review"):
            with self.subTest(stage=stage):
                self.chains[stage] = ["fixture-rule"]
                rows = server.skill_resolution(stage, task)
                self.assertEqual(rows[0]["status"], "unresolved")
                with self.assertRaisesRegex(server.WorkflowError, "本阶段 Skill 来源"):
                    server.skill_chain_text(stage, task)

    def test_missing_unrelated_review_does_not_block_execution_or_discussion(self):
        target = self.write_skill(self.repo, "fixture-rule", "current stage")
        self.chains.update(execution=["fixture-rule"], discussion=["fixture-rule"], review=["missing-fixture-review"])
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        for stage in ("execution", "discussion"):
            with self.subTest(stage=stage):
                self.assertIn(str(target), server.skill_chain_text(stage, task))
        self.assertEqual(server.skill_resolution("review", task)[0]["status"], "unresolved")
        with self.assertRaisesRegex(server.WorkflowError, "missing-fixture-review"):
            server.skill_chain_text("review", task)

    def test_conflicting_execution_sources_block_without_marking_them_prepared(self):
        self.write_skill(self.repo, "fixture-rule", "first")
        second = self.repo / "Docs/Skills/fixture-rule/SKILL.md"
        second.parent.mkdir(parents=True)
        second.write_text("second", encoding="utf-8")
        self.chains["execution"] = ["fixture-rule"]
        task_id = self.seed_execution_task()
        self.assertEqual(server.skill_resolution("execution", server.TASKS[task_id])[0]["status"], "conflict")
        with self.assertRaisesRegex(server.WorkflowError, "多个不同"):
            server.execution_prompt(server.TASKS[task_id], "")
        self.assertNotIn("execution", server.TASKS[task_id].get("skillResolution", {}))

    def test_acceptance_fix_and_postcommit_bugfix_prompts_require_the_repair_source(self):
        self.chains["acceptanceFix"] = ["missing-fixture-repair"]
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["bugfix"].update(status="running", description="Reproduce the reported problem")
        for build in (lambda: server.acceptance_fix_prompt(task, "repair"), lambda: server.bugfix_execution_prompt(task, "repair")):
            with self.subTest(build=build), self.assertRaisesRegex(server.WorkflowError, "missing-fixture-repair"):
                build()

    def test_fast_and_standard_repair_paths_do_not_launch_an_agent_with_missing_source(self):
        self.chains["acceptanceFix"] = ["missing-fixture-repair"]
        for worker in (server.execution_job, server.quick_execution_job):
            for bugfix in (False, True):
                with self.subTest(worker=worker.__name__, bugfix=bugfix):
                    task_id = self.seed_execution_task()
                    if bugfix:
                        server.TASKS[task_id].update(stage="bugfix")
                        server.TASKS[task_id]["bugfix"].update(status="running", description="Reported after commit")
                    with mock.patch.object(server, "recheck_execution_blockers", return_value=True), \
                            mock.patch.object(server, "resume_rechecked_verification", return_value=False), \
                            mock.patch.object(server, "run_implementation") as standard, \
                            mock.patch.object(server, "run_app_server_structured") as fast, \
                            mock.patch.object(server, "run_review") as review:
                        with self.assertRaisesRegex(server.WorkflowError, "missing-fixture-repair"):
                            worker(task_id, "repair", acceptance_fix=not bugfix)
                    standard.assert_not_called()
                    fast.assert_not_called()
                    review.assert_not_called()

    def test_execution_resume_command_carries_refreshed_exact_source_and_hash(self):
        target = self.write_skill(self.repo, "fixture-execution", "first instructions")
        self.chains["execution"] = ["fixture-execution"]
        task_id = self.seed_execution_task()
        server.execution_prompt(server.TASKS[task_id], "")
        target.write_text("updated instructions", encoding="utf-8")
        prompt = server.execution_prompt(server.TASKS[task_id], "continue")
        with mock.patch.object(server, "run_codex_structured", return_value=({}, "prior-thread")) as runner:
            server.run_implementation(task_id, prompt, "prior-thread")
        command = runner.call_args.args[2]
        self.assertIn("resume", command)
        self.assertEqual(command[-2], "prior-thread")
        self.assertIn(str(target), command[-1])
        self.assertIn(hashlib.sha256(b"updated instructions").hexdigest(), command[-1])
        self.assertNotIn(hashlib.sha256(b"first instructions").hexdigest(), command[-1])
        self.assertNotIn("$fixture-execution", command[-1])


if __name__ == "__main__":
    unittest.main()
