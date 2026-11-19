from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import project_skills


class ProjectSkillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="project-skills-")
        self.root = Path(self.temp.name).resolve()
        self.projects = [self.root / name for name in ("arrows", "pawdoku", "console")]
        for project in self.projects:
            (project / ".git").mkdir(parents=True)
        self.repo = self.projects[2]
        self.personal = self.root / "personal" / "skills"
        self.personal.mkdir(parents=True)
        self.profile = {"repoRoot": str(self.repo), "skills": {"execution": ["workmission"]}}

    def tearDown(self):
        self.temp.cleanup()

    def write_skill(self, root, content="current", name="workmission", directory="Doc/Skills"):
        target = root / directory / name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def resolve(self, **kwargs):
        return project_skills.resolve_stage(self.profile, "execution", personal_roots=[self.personal], **kwargs)

    def test_three_projects_with_same_name_resolve_to_current_repo(self):
        targets = [self.write_skill(project, project.name) for project in self.projects]
        (self.personal / "workmission").symlink_to(targets[0].parent, target_is_directory=True)
        row = self.resolve()[0]
        self.assertEqual(row["status"], "resolved")
        self.assertEqual(row["path"], str(targets[2]))
        self.assertEqual(row["origin"], "repository")
        self.assertEqual(row["scope"], "project")
        self.assertEqual(row["sha256"], hashlib.sha256(b"console").hexdigest())

    def test_worktree_source_wins_and_does_not_fall_back_to_main(self):
        self.write_skill(self.repo, "main")
        worktree = self.root / "checkout"
        worktree.mkdir()
        (worktree / ".git").write_text("gitdir: somewhere", encoding="utf-8")
        self.assertEqual(self.resolve(worktree=worktree)[0]["status"], "unresolved")
        target = self.write_skill(worktree, "worktree", directory=".agents/skills")
        row = self.resolve(worktree=worktree)[0]
        self.assertEqual((row["path"], row["origin"]), (str(target), "worktree"))
        self.assertNotEqual(row["sha256"], hashlib.sha256(b"main").hexdigest())

    def test_global_alias_back_to_main_is_not_a_worktree_fallback(self):
        target = self.write_skill(self.repo)
        (self.personal / "workmission").symlink_to(target.parent, target_is_directory=True)
        worktree = self.root / "checkout"
        worktree.mkdir()
        self.assertEqual(self.resolve(worktree=worktree)[0]["status"], "rejected")
        self.assertEqual(self.resolve()[0]["status"], "resolved")

    def test_foreign_global_symlink_is_rejected_without_reading_content(self):
        target = self.write_skill(self.projects[0], "foreign")
        (self.personal / "workmission").symlink_to(target.parent, target_is_directory=True)
        with patch.object(Path, "open", side_effect=AssertionError("must not read foreign file")):
            row = self.resolve()[0]
        self.assertEqual(row["status"], "rejected")
        self.assertEqual(row["sha256"], "")
        self.assertIn(str(self.projects[0]), row["reason"])

    def test_project_escape_blocks_a_valid_personal_fallback(self):
        foreign = self.write_skill(self.projects[0])
        alias = self.repo / "Doc/Skills/workmission"
        alias.parent.mkdir(parents=True)
        alias.symlink_to(foreign.parent, target_is_directory=True)
        self.write_skill(self.personal, "shared", directory="")
        row = self.resolve()[0]
        self.assertEqual(row["status"], "rejected")
        self.assertIn("越出", row["reason"])

    def test_project_symlink_into_nested_git_repo_is_rejected(self):
        nested = self.repo / "vendor"
        (nested / ".git").mkdir(parents=True)
        foreign = self.write_skill(nested)
        alias = self.repo / "Doc/Skills/workmission"
        alias.parent.mkdir(parents=True)
        alias.symlink_to(foreign.parent, target_is_directory=True)
        self.assertEqual(self.resolve()[0]["status"], "rejected")

    def test_distinct_project_candidates_conflict_even_if_contents_match(self):
        first = self.write_skill(self.repo)
        second = self.write_skill(self.repo, directory="Docs/Skills")
        self.write_skill(self.personal, "shared", directory="")
        row = self.resolve()[0]
        self.assertEqual(row["status"], "conflict")
        self.assertEqual(row["path"], "")
        self.assertIn(str(first), row["reason"])
        self.assertIn(str(second), row["reason"])

    def test_project_aliases_to_the_same_file_are_not_conflicts(self):
        target = self.write_skill(self.repo)
        alias = self.repo / ".codex/skills/workmission"
        alias.parent.mkdir(parents=True)
        alias.symlink_to(target.parent, target_is_directory=True)
        self.assertEqual(self.resolve()[0]["path"], str(target))

    def test_explicit_project_source_selects_conflict_and_rebinds_to_worktree(self):
        self.write_skill(self.repo)
        self.write_skill(self.repo, "explicit main", directory="Docs/Skills")
        self.profile["skillSources"] = {"workmission": {"path": "Docs/Skills/workmission/SKILL.md", "scope": "project"}}
        self.assertEqual(self.resolve()[0]["origin"], "explicit")
        worktree = self.root / "checkout"
        target = self.write_skill(worktree, "explicit checkout", directory="Docs/Skills")
        row = self.resolve(worktree=worktree)[0]
        self.assertEqual(row["path"], str(target))
        self.assertEqual(row["sha256"], hashlib.sha256(b"explicit checkout").hexdigest())

    def test_explicit_shared_source_can_intentionally_select_foreign_repo(self):
        foreign = self.write_skill(self.projects[0], "declared shared")
        self.write_skill(self.repo)
        self.profile["skillSources"] = {"workmission": {"path": str(foreign), "scope": "shared"}}
        row = self.resolve()[0]
        self.assertEqual((row["status"], row["path"], row["scope"], row["origin"]),
                         ("resolved", str(foreign), "shared", "explicit"))

    def test_explicit_missing_source_does_not_fall_back(self):
        self.write_skill(self.repo)
        self.profile["skillSources"] = {"workmission": {"path": "missing/SKILL.md", "scope": "project"}}
        row = self.resolve()[0]
        self.assertEqual((row["status"], row["path"], row["sha256"]), ("unresolved", "", ""))

    def test_explicit_and_project_sources_do_not_inspect_personal_roots(self):
        target = self.write_skill(self.repo)
        broken_root = self.root / "loop"
        broken_root.symlink_to(broken_root)
        for sources in (None, {"workmission": {"path": "Doc/Skills/workmission/SKILL.md", "scope": "project"}}):
            with self.subTest(sources=sources):
                self.profile["skillSources"] = sources
                rows = project_skills.resolve_stage(self.profile, "execution", personal_roots=[broken_root])
                self.assertEqual(rows[0]["path"], str(target))

    def test_shared_files_outside_git_are_resolved_and_distinct_files_conflict(self):
        target = self.write_skill(self.personal, "shared", directory="")
        row = self.resolve()[0]
        self.assertEqual((row["path"], row["scope"], row["origin"]), (str(target), "shared", "personal"))
        other = self.root / "another-shared"
        self.write_skill(other, "shared", directory="")
        rows = project_skills.resolve_stage(self.profile, "execution", personal_roots=[self.personal, other])
        self.assertEqual(rows[0]["status"], "conflict")

    def test_default_roots_include_codex_home_and_deduplicate_aliases(self):
        target = self.write_skill(self.personal, "shared", directory="")
        fake_home = self.root / "home"
        (fake_home / ".codex").mkdir(parents=True)
        (fake_home / ".codex/skills").symlink_to(self.personal, target_is_directory=True)
        with patch.dict(os.environ, {"CODEX_HOME": str(self.personal.parent)}), patch.object(Path, "home", return_value=fake_home):
            rows = project_skills.resolve_stage(self.profile, "execution")
        self.assertEqual(rows[0]["path"], str(target))

    def test_resolution_is_deterministic_and_hash_changes_with_content(self):
        target = self.write_skill(self.repo, "one")
        before = self.resolve()
        self.assertEqual(before, self.resolve())
        target.write_text("two", encoding="utf-8")
        after = self.resolve()
        self.assertNotEqual(before[0]["sha256"], after[0]["sha256"])
        self.assertNotIn("timestamp", after[0])

    def test_legacy_arrays_deduplicate_in_order_and_other_stage_is_not_resolved(self):
        self.write_skill(self.repo)
        self.profile["skills"] = {"execution": ["workmission", "workmission", "unknown"], "review": ["missing-review"]}
        rows = self.resolve()
        self.assertEqual([row["name"] for row in rows], ["workmission", "unknown"])
        self.assertEqual([row["status"] for row in rows], ["resolved", "unresolved"])
        self.assertEqual(project_skills.resolve_stage(self.profile, "plan", personal_roots=[]), [])

    def test_prompt_uses_resolved_file_and_never_name_only_invocation(self):
        target = self.write_skill(self.repo)
        self.profile["skills"]["execution"].append("missing")
        prompt = project_skills.format_prompt(self.resolve())
        self.assertIn(str(target), prompt)
        self.assertIn(hashlib.sha256(b"current").hexdigest(), prompt)
        self.assertIn("不得执行该 Skill", prompt)
        self.assertIn("不代表该 Skill 已被读取", prompt)
        self.assertNotIn("$workmission", prompt)
        self.assertNotIn("$missing", prompt)

    def test_non_regular_file_and_symlink_cycle_are_rejected(self):
        target = self.repo / "Doc/Skills/workmission/SKILL.md"
        target.mkdir(parents=True)
        self.assertEqual(self.resolve()[0]["status"], "rejected")
        target.rmdir()
        target.symlink_to(target)
        self.assertEqual(self.resolve()[0]["status"], "rejected")

    def test_validate_config_is_syntax_only_and_does_not_mutate(self):
        value = {"workmission": {"path": "Docs//Skills/workmission/SKILL.md", "scope": "project"}}
        result = project_skills.validate_config(value)
        self.assertEqual(result["workmission"]["path"], "Docs/Skills/workmission/SKILL.md")
        self.assertEqual(value["workmission"]["path"], "Docs//Skills/workmission/SKILL.md")
        self.assertEqual(project_skills.validate_config(None), {})
        self.assertEqual(project_skills.validate_config({}), {})

    def test_invalid_explicit_sources_are_rejected(self):
        invalid = [[], False, "workmission", {"../escape": {"path": "x/SKILL.md", "scope": "project"}}]
        entries = [None, {}, {"path": "x/SKILL.md"}, {"path": "x/SKILL.md", "scope": "global"},
                   {"path": "x/SKILL.md", "scope": "shared"}, {"path": "/x/SKILL.md", "scope": "project"},
                   {"path": "../x/SKILL.md", "scope": "project"}, {"path": "~/.codex/x/SKILL.md", "scope": "project"},
                   {"path": "x/OTHER.md", "scope": "project"}, {"path": "x\\SKILL.md", "scope": "project"},
                   {"path": "x\n/SKILL.md", "scope": "project"}, {"path": 3, "scope": "project"},
                   {"path": "x/SKILL.md", "scope": "project", "command": "anything"}]
        invalid.extend({"workmission": entry} for entry in entries)
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(project_skills.SkillConfigError):
                project_skills.validate_config(value)


if __name__ == "__main__":
    unittest.main()
