from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import unittest
from unittest import mock

import codex_cli
import task_manager_analysis as analysis


class VersionAnalysisCodexDiscoveryTests(unittest.TestCase):
    @contextmanager
    def installed(self, *executables: Path, override: str = ""):
        """Expose only the chosen installs, retaining the real candidate scanner."""
        files = set(executables)
        directories = {parent for path in files for parent in path.parents}
        entries: dict[Path, list[Path]] = {}
        for path in files | directories:
            if path != path.parent:
                entries.setdefault(path.parent, []).append(path)

        def iterdir(path):
            if path not in directories:
                raise FileNotFoundError(str(path))
            return iter(entries.get(path, ()))

        with mock.patch.dict(os.environ, {codex_cli.CODEX_BIN_ENV: override}), \
                mock.patch.object(codex_cli.shutil, "which", return_value=None), \
                mock.patch.object(Path, "is_file", lambda path: path in files), \
                mock.patch.object(Path, "is_dir", lambda path: path in directories), \
                mock.patch.object(Path, "is_symlink", return_value=False), \
                mock.patch.object(Path, "iterdir", iterdir), \
                mock.patch.object(codex_cli.os, "access", side_effect=lambda path, mode: Path(path) in files):
            yield

    def test_analysis_finds_nested_app_cli_without_path(self):
        # A future nested layout must be found in both system and user apps.
        for applications in (Path("/Applications"), Path.home() / "Applications"):
            for app in ("ChatGPT.app", "Codex.app"):
                executable = applications / app / "Contents/Frameworks/CodexRuntime.app/Contents/MacOS/codex"
                with self.subTest(executable=executable), self.installed(executable):
                    self.assertEqual(analysis._model_executable(), str(executable))

    def test_analysis_finds_cli_install_directories_without_path(self):
        directories = [Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
        directories.extend(Path.home() / directory / "bin" for directory in (".local", ".npm-global", ".volta"))
        for directory in directories:
            executable = directory / "codex"
            with self.subTest(executable=executable), self.installed(executable):
                self.assertEqual(analysis._model_executable(), str(executable))

    def test_analysis_prefers_explicit_override_to_installed_app(self):
        override = Path("/custom/codex")
        bundled = Path("/Applications/ChatGPT.app/Contents/Resources/codex")
        with self.installed(override, bundled, override=str(override)):
            self.assertEqual(analysis._model_executable(), str(override))

    def test_analysis_reports_missing_cli_when_no_install_exists(self):
        with self.installed():
            with self.assertRaisesRegex(analysis.AnalysisError, "未找到本机 Codex CLI"):
                analysis._model_executable()


if __name__ == "__main__":
    unittest.main()
