from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL_DIR = Path(__file__).resolve().parents[1]
SETUP_SCRIPT = TOOL_DIR / "skills/project-flow-setup/scripts/configure_project.py"


class ProjectSkillSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="project-skill-setup-")
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        (self.repo / "README.md").write_text("fixture\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("-c", "user.name=Skill Test", "-c", "user.email=skill@example.test", "commit", "-m", "fixture")
        self.profiles = self.root / "profiles"
        self.managed = self.root / "managed"

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        result = subprocess.run(["git", *args], cwd=self.repo, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def write_skill(self, relative="Doc/Skills/fixture-execution/SKILL.md", content="fixture rule"):
        target = self.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def setup(self, *args):
        before = self.git("status", "--porcelain")
        result = subprocess.run([
            sys.executable, str(SETUP_SCRIPT), str(self.repo), "--id", "skill-fixture",
            "--profiles-dir", str(self.profiles), "--managed-root", str(self.managed),
            "--no-default-skills", "--dry-run", *args,
        ], text=True, capture_output=True)
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertFalse(self.profiles.exists())
        self.assertFalse(self.managed.exists())
        return result

    def profile(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.JSONDecoder().raw_decode(result.stdout)[0]

    def test_project_source_flag_binds_a_relative_file_and_prints_resolution(self):
        target = self.write_skill()
        relative = target.relative_to(self.repo).as_posix()
        result = self.setup("--execution-skill", "fixture-execution", "--project-skill-source", f"fixture-execution={relative}")
        profile = self.profile(result)
        self.assertEqual(profile["skillSources"], {"fixture-execution": {"scope": "project", "path": relative}})
        self.assertEqual(profile["skills"]["execution"], ["fixture-execution"])
        self.assertIn("Skill execution/fixture-execution: resolved", result.stdout)
        self.assertIn(str(target), result.stdout)

    def test_shared_source_flag_explicitly_binds_an_external_git_source(self):
        shared_repo = self.root / "shared-library"
        (shared_repo / ".git").mkdir(parents=True)
        target = shared_repo / "fixture-review/SKILL.md"
        target.parent.mkdir()
        target.write_text("intentionally shared", encoding="utf-8")
        result = self.setup("--review-skill", "fixture-review", "--shared-skill-source", f"fixture-review={target}")
        profile = self.profile(result)
        self.assertEqual(profile["skillSources"], {"fixture-review": {"scope": "shared", "path": str(target)}})
        self.assertIn("Skill review/fixture-review: resolved", result.stdout)

    def test_conflict_is_visible_until_project_source_explicitly_selects_one(self):
        self.write_skill(content="first")
        target = self.write_skill("Docs/Skills/fixture-execution/SKILL.md", "second")
        conflicted = self.setup("--execution-skill", "fixture-execution")
        profile = self.profile(conflicted)
        self.assertEqual(profile["skills"]["execution"], ["fixture-execution"])
        self.assertIn("Skill execution/fixture-execution: conflict", conflicted.stdout)
        self.assertIn("Skill execution/fixture-execution: conflict", conflicted.stderr)
        selected = self.setup("--execution-skill", "fixture-execution", "--project-skill-source", "fixture-execution=Docs/Skills/fixture-execution/SKILL.md")
        self.profile(selected)
        self.assertIn("Skill execution/fixture-execution: resolved", selected.stdout)
        self.assertIn(str(target), selected.stdout)
        self.assertNotIn("Skill execution/fixture-execution: conflict", selected.stderr)

    def test_invalid_and_duplicate_source_flags_fail_without_writing(self):
        cases = [
            ("--shared-skill-source", "fixture-review=relative/SKILL.md"),
            ("--project-skill-source", "fixture-review=/absolute/SKILL.md"),
            ("--project-skill-source", "fixture-review=../foreign/SKILL.md"),
            ("--project-skill-source", "fixture-review"),
            ("--project-skill-source", "fixture-review=Doc/Skills/review/SKILL.md", "--shared-skill-source", f"fixture-review={self.root}/SKILL.md"),
        ]
        for flags in cases:
            with self.subTest(flags=flags):
                result = self.setup(*flags)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("project-flow-setup:", result.stderr)


if __name__ == "__main__":
    unittest.main()
