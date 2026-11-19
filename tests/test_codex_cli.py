from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import codex_cli


class CodexDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="codex-discovery-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / "ChatGPT.app"
        self.old = self.bundle / "Contents/Resources/codex"
        self.new = self.bundle / "Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
        env = mock.patch.dict(os.environ, {codex_cli.CODEX_BIN_ENV: ""})
        env.start()
        self.addCleanup(env.stop)
        which = mock.patch.object(codex_cli.shutil, "which", return_value=None)
        which.start()
        self.addCleanup(which.stop)

    def executable(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        return path

    def test_update_from_old_to_nested_bundle_is_discovered_without_path(self) -> None:
        self.executable(self.old)
        self.assertIn(self.old, codex_cli.discover_candidates((self.old,)))
        self.old.unlink()
        self.executable(self.new)
        candidates = codex_cli.discover_candidates((self.old,))
        self.assertIn(self.new, candidates)
        self.assertFalse(self.old.exists())

    def test_future_layout_is_discovered_without_a_hardcoded_relative_path(self) -> None:
        moved = self.executable(self.bundle / "Contents/Frameworks/Runtime/v2/Tools/codex")
        self.assertIn(moved, codex_cli.discover_candidates((self.old,)))

    def test_large_resource_directory_does_not_starve_codex_runtime_subtree(self) -> None:
        resources = self.old.parent
        moved = self.executable(resources / "codex-runtime/CodexRuntime.app/Contents/MacOS/codex")
        for index in range(610):
            (resources / f"language-{index:04d}.lproj").mkdir()
        self.assertIn(moved, codex_cli.discover_candidates((self.old,)))

    def test_override_path_and_fallback_priority_and_deduplication(self) -> None:
        override = self.root / "custom-codex"
        path_cli = self.root / "path-codex"
        self.executable(self.new)
        with mock.patch.dict(os.environ, {codex_cli.CODEX_BIN_ENV: str(override)}), \
                mock.patch.object(codex_cli.shutil, "which", return_value=str(path_cli)):
            values = codex_cli.discover_candidates((path_cli, self.new, self.old))
        self.assertEqual(values[:3], [override, path_cli, self.new])
        self.assertEqual(values.count(self.new), 1)
        self.assertEqual(values.count(path_cli), 1)

    def test_scan_ignores_non_executable_files_and_unrelated_bundles(self) -> None:
        self.new.parent.mkdir(parents=True)
        self.new.write_text("not executable")
        unrelated = self.executable(self.root / "Other.app/Contents/Resources/codex")
        values = codex_cli.discover_candidates((self.old,))
        self.assertNotIn(self.new, values)
        self.assertNotIn(unrelated, values)

    def test_scan_does_not_follow_directory_symlinks(self) -> None:
        outside = self.executable(self.root / "outside/codex")
        resources = self.old.parent
        resources.mkdir(parents=True)
        (resources / "linked-runtime").symlink_to(outside.parent, target_is_directory=True)
        self.assertEqual(codex_cli.discover_candidates((self.old,)), [self.old])

    def test_search_has_depth_and_directory_limits(self) -> None:
        deep = self.executable(self.bundle / "Contents/one/two/three/codex")
        with mock.patch.object(codex_cli, "MAX_BUNDLE_DEPTH", 1):
            self.assertNotIn(deep, codex_cli.discover_candidates((self.old,)))
        with mock.patch.object(codex_cli, "MAX_BUNDLE_DIRECTORIES", 1):
            self.assertNotIn(deep, codex_cli.discover_candidates((self.old,)))


if __name__ == "__main__":
    unittest.main()
