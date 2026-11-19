"""Desktop-service tool discovery regressions; no real task or service writes."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import baseline_ending_checks as baseline
import test_baseline_ending_checks as fixtures


class EndingExecutableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pfc-ending-executable-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.tool = self.root/'reviewed-rg'
        self.tool.write_text('#!/bin/sh\nexit 0\n')
        self.tool.chmod(0o755)

    def test_missing_path_uses_only_validated_fixed_fallback(self):
        with mock.patch.object(baseline.shutil,'which',return_value=None), \
             mock.patch.object(baseline,'TOOL_FALLBACKS',{'rg':(self.tool,),'git':()}):
            argv=baseline._command(['rg','-l','LEVELENDING_REVIEW_DESC_1','Assets/Res'],self.root)
        self.assertEqual(argv,[str(self.tool),'-l','LEVELENDING_REVIEW_DESC_1','Assets/Res',
                               '--no-config','--no-ignore-parent','--no-ignore-global'])
        self.assertNotEqual(argv[0],str(Path.cwd()))

    def test_valid_path_preferred_and_symlink_resolves_to_executable(self):
        link=self.root/'rg-link';link.symlink_to(self.tool)
        with mock.patch.object(baseline.shutil,'which',return_value=str(link)), \
             mock.patch.object(baseline,'TOOL_FALLBACKS',{'rg':(), 'git':()}):
            self.assertEqual(baseline._executable('rg'),str(self.tool))

    def test_invalid_path_hit_is_not_executable_and_can_fall_back(self):
        nonexec=self.root/'not-executable';nonexec.write_text('not a program')
        for candidate in ('',None,str(self.root),str(nonexec),str(self.root/'missing'),'relative/rg'):
            with self.subTest(candidate=candidate), \
                 mock.patch.object(baseline.shutil,'which',return_value=candidate), \
                 mock.patch.object(baseline,'TOOL_FALLBACKS',{'rg':(self.tool,),'git':()}):
                self.assertEqual(baseline._executable('rg'),str(self.tool))

    def test_no_valid_tool_fails_explicitly_without_subprocess_or_directory_execution(self):
        nonexec=self.root/'not-executable';nonexec.write_text('not a program')
        for candidate in ('',None,str(self.root),str(nonexec),str(self.root/'missing'),'relative/rg'):
            with self.subTest(candidate=candidate), \
                 mock.patch.object(baseline.shutil,'which',return_value=candidate), \
                 mock.patch.object(baseline,'TOOL_FALLBACKS',{'rg':(self.root,nonexec,self.root/'missing'),'git':()}), \
                 mock.patch.object(baseline.subprocess,'run') as run:
                with self.assertRaisesRegex(ValueError,'tool is unavailable: rg'):
                    baseline._command(['rg','-l','LEVELENDING_REVIEW_DESC_1','Assets/Res'],self.root)
                run.assert_not_called()

    def test_fallback_does_not_expand_command_allowlist(self):
        for argv in (['sh','-c','echo forbidden'],['rg','--files'],['rg','-l','SECRET','Assets'],
                     ['rg','-l','LEVELENDING_REVIEW_DESC_1','/tmp'],
                     ['rg','-l','LEVELENDING_REVIEW_DESC_1','Assets/Res','--pre=malicious']):
            with self.subTest(argv=argv),mock.patch.object(baseline,'_executable') as resolve:
                with self.assertRaises(ValueError):
                    baseline._command(argv,self.root)
                resolve.assert_not_called()
        with self.assertRaisesRegex(ValueError,'Unknown checker tool'):
            baseline._executable('sh')

    def test_restricted_service_path_uses_real_fixed_rg_and_keeps_failure_gates(self):
        # Reuse the isolated Git/data setup, then run actual scanner children.
        try:
            available_rg=Path(baseline._executable('rg'))
        except ValueError:
            self.skipTest('This integration case requires an available rg executable')
        fixture=fixtures.BaselineEndingChecksTests(methodName='test_real_readonly_diagnostic_reaches_end_and_keeps_six_failures')
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        with mock.patch.dict(os.environ,{'PATH':'/usr/bin:/bin:/usr/sbin:/sbin'}), \
             mock.patch.object(baseline,'TOOL_FALLBACKS',{'rg':(available_rg,),'git':(Path('/usr/bin/git'),)}):
            self.assertIsNone(baseline.shutil.which('rg'))
            observed=fixture.classify()
            self.assertIsNotNone(observed)
            self.assertEqual(observed['observations']['original']['exit_code'],1)
            self.assertEqual(observed['observations']['diagnostic']['exit_code'],1)
            self.assertEqual(observed['observations']['prefill']['exit_code'],0)
            fixture.write('Assets/Scripts/MainGame/Runtime/GameController.cs','real new failure')
            self.assertIsNone(fixture.classify())
            with mock.patch.object(baseline,'TOOL_FALLBACKS',{'rg':(),'git':(Path('/usr/bin/git'),)}):
                self.assertIsNone(fixture.classify())


if __name__=='__main__':
    unittest.main()
