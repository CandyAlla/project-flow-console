from __future__ import annotations
import importlib.util
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('evaluation_runner',ROOT/'scripts/evaluate_workflow.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)

class SharedContextFreezeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.batch = self.root / 'batch'
        self.context = self.root / 'instructions.md'
        self.context.write_text('Shared collaboration instructions.\n')
        source = self.root / 'cases'
        manifest = {'01': {}}
        for name, content in {'requirements.md': 'Review requirement', 'plan.md': 'Review plan',
                              'module.py': 'VALUE = 1\n'}.items():
            path = source / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(content)
            manifest['01'][name] = {'path': name, 'sha256': runner.sha(path)}
        runner.write_json(source / 'manifest.json', manifest)
        gold = self.root / 'gold.json'
        runner.write_json(gold, {'cases': [{'case_id': '01', 'expected_defects': []}]})
        self.args = SimpleNamespace(cases=source, gold=gold, batch=self.batch, idle_timeout=30,
                                    hard_timeout=60, shared_context=[self.context])
        self.server = SimpleNamespace()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.dict(sys.modules, {'server': self.server}))
        stack.enter_context(mock.patch.object(runner, 'connection_snapshot', return_value={'connection_id': 'fixed'}))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def prepare(self):
        runner.prepare(self.args)
        return runner.read_json(self.batch / 'batch.json')

    def test_freezes_only_declared_instruction_text_with_hashes(self):
        frozen = self.prepare()
        declared = frozen['shared_context'][0]
        self.assertEqual(declared['path'], str(self.context))
        self.assertEqual(declared['sha256'], runner.sha(self.context))
        self.assertEqual(declared['size_bytes'], self.context.stat().st_size)
        self.assertEqual((self.batch / declared['frozen_path']).read_bytes(), self.context.read_bytes())
        runner.check_frozen(self.batch, frozen, self.server)
        for content in (frozen['common_skill'], frozen['checkout_agents']):
            self.assertIn(str(self.context), content)
            self.assertIn(declared['sha256'], content)
            self.assertIn('not task facts', content)
            self.assertIn('memory retrieval', content)
            self.assertIn('higher-priority', content)
            self.assertIn('not full environment isolation', content)
        self.assertNotIn('test_workflow_evaluation_runner.py', frozen['engine_sha256'])

    def test_changed_or_missing_original_or_snapshot_is_rejected(self):
        frozen = self.prepare()
        snapshot = self.batch / frozen['shared_context'][0]['frozen_path']
        for path in (self.context, snapshot):
            for mutation in ('change', 'remove'):
                with self.subTest(path=path.name, mutation=mutation):
                    original = path.read_bytes()
                    if mutation == 'change':
                        path.write_text('Changed shared instructions')
                    else:
                        path.unlink()
                    with self.assertRaisesRegex(ValueError, 'Shared context'):
                        runner.check_frozen(self.batch, frozen, self.server)
                    path.write_bytes(original)

    def test_rejects_unknown_non_instruction_and_unbounded_inputs_before_freezing(self):
        too_large = self.root / 'large.md'
        too_large.write_bytes(b'x' * (64 * 1024 + 1))
        binary = self.root / 'binary.md'
        binary.write_bytes(b'\xff\x00')
        config = self.root / 'config.toml'
        config.write_text('secret = "not instruction material"')
        link = self.root / 'link.md'
        link.symlink_to(self.context)
        invalid = [[self.root / 'missing.md'], [Path('relative.md')], [self.root], [too_large], [binary],
                   [config], [link], [self.context, self.context], [self.context] * 5]
        for paths in invalid:
            with self.subTest(paths=paths):
                self.args.shared_context = paths
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertFalse((self.batch / 'batch.json').exists())
                self.assertFalse((self.batch / 'shared-context').exists())

    def test_shared_skill_and_checkout_instructions_are_frozen(self):
        frozen = self.prepare()
        for field in ('common_skill', 'checkout_agents'):
            changed = {**frozen, field: frozen[field] + '\nChanged'}
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'instruction'):
                runner.check_frozen(self.batch, changed, self.server)

    def test_empty_context_retains_default_skill_and_legacy_freeze_support(self):
        self.args.shared_context = []
        frozen = self.prepare()
        self.assertEqual(frozen['common_skill'], runner.COMMON_SKILL)
        self.assertFalse(frozen.get('checkout_agents'))
        self.assertEqual(frozen.get('shared_context', []), [])
        frozen.pop('shared_context', None)
        runner.check_frozen(self.batch, frozen, self.server)

class RunnerEvidenceTests(unittest.TestCase):
    def test_blind_log_metadata_is_removed_without_erasing_domain_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            batch=Path(directory)
            runner.write_json(batch/'batch.json',{'schedule':[{'run_id':'r-a','task_id':'01','arm':'standard','blind_id':'p-a'}]})
            runner.write_json(batch/'runs/r-a/record.json',{'status':'valid'})
            runner.write_json(batch/'runs/r-a/report.json',{'verdict':'needs_fix','summary':'Check the deadline','findings':[]})
            runner.write_json(batch/'runs/r-a/tool-evidence.json',[{'command':'python3 -B probe.py','exit_code':1,'status':'failed',
                'aggregated_output':'2026-11-02 16:12:50.038 xcodebuild[123:456] warning\nxcrun_db-AB12\n2026-11-01 00:00:00 expired=False expected=True'}])
            (batch/'inputs/01').mkdir(parents=True)
            runner.blind(type('Args',(),{'batch':batch})())
            observed=runner.read_json(batch/'blind/p-a.json')['tool_observations'][0]
            self.assertEqual(observed['exit_code'],1)
            self.assertEqual(observed['status'],'failed')
            self.assertIn('<timestamp> xcodebuild[<process>] warning',observed['aggregated_output'])
            self.assertIn('2026-11-01 00:00:00 expired=False expected=True',observed['aggregated_output'])
            self.assertNotIn('16:12:50',observed['aggregated_output'])
            self.assertNotIn('AB12',observed['aggregated_output'])

    def test_blind_projection_removes_treatment_metadata_but_keeps_claims_and_unknowns(self):
        with tempfile.TemporaryDirectory() as directory:
            batch=Path(directory)
            runner.write_json(batch/'batch.json',{'schedule':[{'run_id':'r-a','task_id':'01','arm':'challenge','blind_id':'p-z'}]})
            runner.write_json(batch/'runs/r-a/record.json',{'status':'valid','usage':{'input_tokens':99},'wall_seconds':12})
            runner.write_json(batch/'runs/r-a/report.json',{'verdict':'pass','summary':'Scope examined','findings':[],
                'verification_gaps':['Remote persistence unverified'],
                'challenge':{'checks':[{'requirement':'R','expected':'E','counterexample':'X','observation':'Observed','evidence_refs':['module.py:1']}],
                             'limitations':['No remote access']}})
            (batch/'inputs/01').mkdir(parents=True)
            (batch/'inputs/01/module.py').write_text('VALUE = 1\n')
            runner.write_json(batch/'gold-frozen.json',{'secret':'never in blind packet'})
            runner.blind(type('Args',(),{'batch':batch})())
            value=runner.read_json(batch/'blind/p-z.json')
            self.assertNotIn('challenge',value)
            for name in ('arm','usage','wall_seconds','model','run_id'):
                self.assertNotIn(name,value)
            self.assertEqual(value['verification_gaps'],['Remote persistence unverified','No remote access'])
            self.assertNotIn('observations',value)
            self.assertNotIn('limits',value)
            self.assertIn('module.py:1',value['summary'])
            self.assertFalse((batch/'blind/gold-frozen.json').exists())
            self.assertEqual(runner.read_json(batch/'blind-key.json')['p-z']['arm'],'challenge')

    def test_failed_attempt_is_not_blinded_as_a_clean_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            batch=Path(directory)
            runner.write_json(batch/'batch.json',{'schedule':[{'run_id':'r-b','task_id':'01','arm':'standard','blind_id':'p-x'}]})
            runner.write_json(batch/'runs/r-b/record.json',{'status':'failed'})
            (batch/'inputs/01').mkdir(parents=True)
            runner.blind(type('Args',(),{'batch':batch})())
            value=runner.read_json(batch/'blind/p-x.json')
            self.assertFalse(value['report_valid'])
            self.assertIsNone(value['verdict'])

    def test_legacy_batch_without_context_can_still_blind_and_score(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            batch = Path(directory)
            runner.write_json(batch / 'gold-frozen.json', {'legacy': True})
            runner.write_json(batch / 'scoring-gold.json', {'01': {'required_defects': [], 'pending_checks': []}})
            runner.write_json(batch / 'batch.json', {
                'schedule': [{'run_id': 'r-a', 'task_id': '01', 'arm': 'standard', 'blind_id': 'p-a'}],
                'gold_sha256': runner.sha(batch / 'gold-frozen.json'),
                'scoring_gold_sha256': runner.sha(batch / 'scoring-gold.json'),
                'frozen_at': 'legacy', 'inputs': {}, 'connection': {}, 'scope': 'legacy', 'not_evaluated': []})
            runner.write_json(batch / 'runs/r-a/record.json', {
                'run_id': 'r-a', 'task_id': '01', 'arm': 'standard', 'attempt': 1, 'status': 'failed',
                'findings': [], 'verification_gaps': [], 'wall_seconds': None, 'usage': {}})
            (batch / 'inputs/01').mkdir(parents=True)
            judgments = batch / 'judgments.json'
            runner.write_json(judgments, [])
            args = SimpleNamespace(batch=batch, adjudications=judgments)
            runner.blind(args)
            runner.score(args)
            self.assertTrue((batch / 'summary.json').is_file())
            self.assertFalse(runner.read_json(batch / 'blind/p-a.json')['report_valid'])

class RunAttemptEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.batch = Path(self.directory.name) / 'batch'
        self.args = SimpleNamespace(batch=self.batch, run_id='r-1')
        entry = {'run_id': 'r-1', 'task_id': '01', 'arm': 'standard', 'attempt': 1, 'blind_id': 'p-1'}
        frozen = {'schedule': [entry], 'inputs': {'01': {}}, 'common_skill': runner.COMMON_SKILL,
                  'hard_timeout_seconds': 60, 'idle_timeout_seconds': 30, 'connection': {'connection_id': 'fixed'}}
        for name, content in {'requirements.md': 'Requirement', 'plan.md': 'Plan', 'module.py': 'VALUE = 1\n'}.items():
            path = self.batch / 'inputs/01' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            frozen['inputs']['01'][name] = runner.sha(path)
        runner.write_json(self.batch / 'batch.json', frozen)
        self.dest = self.batch / 'runs/r-1'
        self.server = SimpleNamespace(
            TASKS={}, ACTIVE_PROCESSES={}, record_codex_event=mock.Mock(return_value=None),
            codex_process_spec=mock.Mock(side_effect=lambda argv, **kwargs: (list(argv), {'SECRET': 'not-for-artifacts'})),
            apply_project_profile=mock.Mock(), stop_codex_process=mock.Mock(),
            safe_log=lambda value, limit: str(value)[:limit],
            run_review=mock.Mock(return_value={'verdict': 'pass', 'findings': [], 'verification_gaps': []}),
        )
        self.server.structured_output_path = mock.Mock(
            side_effect=lambda identity, operation: self.server.RUNTIME_BASE / identity / (operation + '-actual.json'))
        self.original_hooks = (self.server.record_codex_event, self.server.codex_process_spec,
                               self.server.structured_output_path)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.dict(sys.modules, {'server': self.server}))
        self.check_frozen = self.stack.enter_context(mock.patch.object(runner, 'check_frozen'))
        self.commands = self.stack.enter_context(mock.patch.object(runner, 'command'))
        self.stack.enter_context(mock.patch.object(runner, 'seed_task', side_effect=self.seed_task))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def seed_task(self, server, repo, *args):
        self.repo = repo
        server.TASKS['isolated-task'] = {'execution': {'logs': []}}
        return 'isolated-task'

    def assert_hooks_restored(self):
        self.assertEqual((self.server.record_codex_event, self.server.codex_process_spec,
                          self.server.structured_output_path), self.original_hooks)

    def record(self):
        return runner.read_json(self.dest / 'record.json')

    def write_partial_output(self, task_id):
        output = self.server.structured_output_path(task_id, 'review')
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text('partial raw output')
        self.server.record_codex_event(task_id, 'execution', {
            'type': 'turn.completed', 'usage': {'input_tokens': 12, 'cached_input_tokens': 0, 'output_tokens': 3}}, 'review')

    def enable_shared_context(self):
        context = Path(self.directory.name).resolve() / 'global-instructions.md'
        context.write_text('Shared instructions only.\n')
        frozen = runner.read_json(self.batch / 'batch.json')
        frozen['shared_context'] = runner.freeze_shared_context(self.batch, [context])
        frozen['common_skill'], frozen['checkout_agents'] = runner.shared_instructions(frozen['shared_context'])
        runner.write_json(self.batch / 'batch.json', frozen)
        self.check_frozen.side_effect = lambda batch, manifest, server: runner.check_shared_context(batch, manifest)
        return context, frozen

    def test_context_preflight_failure_is_preserved_and_stops_batch(self):
        context, frozen = self.enable_shared_context()
        context.unlink()
        self.assertEqual(runner.run_one(self.args), 2)
        record = self.record()
        self.assertEqual(record['status'], 'invalid')
        self.assertEqual(record['original_status'], 'failed')
        self.assertFalse(record['conditions_unchanged'])
        self.assertFalse(record['shared_context_unchanged'])
        self.assertIsNone(record['wall_seconds'])
        self.assertFalse(record['model_call_started'])
        self.assertIsNone(record['shared_context_before'][0]['original_sha256'])
        self.server.run_review.assert_not_called()
        with mock.patch.object(runner.subprocess, 'run') as child:
            with self.assertRaisesRegex(RuntimeError, 'Frozen conditions changed'):
                runner.run_batch(self.args)
        child.assert_not_called()

    def test_context_change_during_failed_review_preserves_failure_and_usage(self):
        context, frozen = self.enable_shared_context()
        def fail(task_id, **kwargs):
            self.write_partial_output(task_id)
            context.write_text('Changed during execution.\n')
            raise RuntimeError('transport failed')
        self.server.run_review.side_effect = fail
        self.assertEqual(runner.run_one(self.args), 2)
        record = self.record()
        self.assertEqual(record['status'], 'invalid')
        self.assertEqual(record['original_status'], 'failed')
        self.assertFalse(record['shared_context_unchanged'])
        self.assertNotEqual(record['shared_context_before'], record['shared_context_after'])
        self.assertEqual(record['usage']['input_tokens_known_sum'], 12)
        self.assertEqual((self.dest / 'raw-output.json').read_text(), 'partial raw output')
        self.assertEqual(record['error'], 'transport failed')

    def test_both_arms_receive_identical_shared_instructions_and_prompt_prefix(self):
        context, frozen = self.enable_shared_context()
        frozen['schedule'].append({**frozen['schedule'][0], 'run_id': 'r-2', 'arm': 'challenge', 'blind_id': 'p-2'})
        runner.write_json(self.batch / 'batch.json', frozen)
        received = []
        def review(task_id, **kwargs):
            skill = (self.repo / 'Doc/Skills/code-review/SKILL.md').read_text()
            agents = (self.repo / 'AGENTS.md').read_text()
            received.append((skill, agents))
            self.server.codex_process_spec(['codex', 'exec', '--json', skill + '\nReview request.'], mode='fixed')
            return {'verdict': 'pass', 'findings': [], 'verification_gaps': []}
        self.server.run_review.side_effect = review
        for run_id in ('r-1', 'r-2'):
            self.assertEqual(runner.run_one(SimpleNamespace(batch=self.batch, run_id=run_id)), 0)
        self.assertEqual(received[0], received[1])
        records = [runner.read_json(self.batch / 'runs' / identity / 'record.json') for identity in ('r-1', 'r-2')]
        self.assertEqual(records[0]['instruction_sha256'], records[1]['instruction_sha256'])
        self.assertEqual(records[0]['prompt_sha256'], records[1]['prompt_sha256'])
        self.assertEqual(records[0]['shared_context_before'], records[1]['shared_context_before'])
        self.assertTrue(records[0]['instructions_unchanged'])
        self.assertIn('AGENTS.md', records[0]['instruction_sha256'])

    def test_changed_checkout_instructions_invalidate_completed_report(self):
        self.enable_shared_context()
        def review(task_id, **kwargs):
            (self.repo / 'AGENTS.md').write_text('Unexpected instruction change')
            return {'verdict': 'pass', 'findings': [], 'verification_gaps': []}
        self.server.run_review.side_effect = review
        self.assertEqual(runner.run_one(self.args), 2)
        record = self.record()
        self.assertEqual(record['status'], 'invalid')
        self.assertEqual(record['original_status'], 'valid')
        self.assertFalse(record['instructions_unchanged'])
        self.assertFalse(record['conditions_unchanged'])
        self.assertTrue((self.dest / 'report.json').exists())

    def test_freeze_covers_measurement_module_profile_and_runtime_contract(self):
        digests = runner.engine_hashes()
        for relative in ('workflow_evaluation.py', 'profiles/example.json',
                         'skills/project-flow-setup/references/task-runtime-contract.md'):
            self.assertEqual(digests[relative], runner.sha(ROOT / relative))

    def test_existing_progress_or_record_is_not_overwritten_or_replayed(self):
        for name in ('progress.json', 'record.json'):
            with self.subTest(name=name):
                path = self.dest / name
                runner.write_json(path, {'original': 'keep'})
                with self.assertRaisesRegex(ValueError, 'already started or recorded'):
                    runner.run_one(self.args)
                self.assertEqual(runner.read_json(path), {'original': 'keep'})
                path.unlink()
        self.server.run_review.assert_not_called()

    def test_setup_failure_records_unknown_review_time_and_usage(self):
        self.commands.side_effect = RuntimeError('git setup failed')
        self.assertEqual(runner.run_one(self.args), 2)
        record = self.record()
        self.assertEqual(record['status'], 'failed')
        self.assertEqual(record['error_type'], 'RuntimeError')
        self.assertIsNone(record['wall_seconds'])
        self.assertIsNone(record['usage']['input_tokens'])
        self.assertGreaterEqual(record['total_attempt_wall_seconds'], 0)
        self.assertTrue(record['temporary_repository_removed'])
        self.server.run_review.assert_not_called()
        self.assert_hooks_restored()

    def test_setup_interrupt_is_recorded_before_propagating(self):
        self.commands.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            runner.run_one(self.args)
        record = self.record()
        self.assertEqual(record['status'], 'failed')
        self.assertTrue(record['interrupted'])
        self.assertIsNone(record['wall_seconds'])
        self.assertGreaterEqual(record['total_attempt_wall_seconds'], 0)
        self.assert_hooks_restored()

    def test_review_failure_retains_actual_output_without_success_metadata(self):
        def fail(task_id, **kwargs):
            self.write_partial_output(task_id)
            raise RuntimeError('transport failed')
        self.server.run_review.side_effect = fail
        self.assertEqual(runner.run_one(self.args), 2)
        record = self.record()
        self.assertEqual(record['status'], 'failed')
        self.assertIsNone(record['controller_run'])
        self.assertEqual((self.dest / 'raw-output.json').read_text(), 'partial raw output')
        self.assertIsNone(record['usage']['input_tokens'])
        self.assertFalse(record['usage']['usage_complete'])
        self.assertEqual(record['usage']['input_tokens_known_sum'], 12)
        self.assertEqual(record['usage']['cached_input_tokens_known_sum'], 0)
        self.assertIsNotNone(record['wall_seconds'])
        self.assertFalse(Path(record['checkout_path']).exists())
        self.original_hooks[2].assert_called_once_with('isolated-task', 'review')
        self.assert_hooks_restored()

    def test_review_interrupt_stops_only_its_process_and_keeps_evidence(self):
        process = mock.Mock()
        unrelated_process = mock.Mock()
        def interrupt(task_id, **kwargs):
            self.write_partial_output(task_id)
            self.server.ACTIVE_PROCESSES.update({task_id: process, 'unrelated': unrelated_process})
            raise KeyboardInterrupt()
        self.server.run_review.side_effect = interrupt
        with self.assertRaises(KeyboardInterrupt):
            runner.run_one(self.args)
        record = self.record()
        self.assertTrue(record['interrupted'])
        self.assertEqual(record['error_type'], 'KeyboardInterrupt')
        self.assertIsNone(record['usage']['output_tokens'])
        self.assertEqual(record['usage']['output_tokens_known_sum'], 3)
        self.assertIsNotNone(record['wall_seconds'])
        self.server.stop_codex_process.assert_called_once_with(process)
        process.wait.assert_called_once_with(timeout=5)
        self.assertEqual(self.server.ACTIVE_PROCESSES, {'unrelated': unrelated_process})
        self.assertTrue((self.dest / 'raw-output.json').is_file())
        self.assert_hooks_restored()

    def test_completed_usage_then_failed_stream_is_only_a_known_partial_sum(self):
        def fail(task_id, **kwargs):
            self.write_partial_output(task_id)
            self.server.record_codex_event(task_id, 'execution', {'type': 'turn.failed', 'error': {'message': 'failed'}}, 'review')
            raise RuntimeError('stream failed')
        self.server.run_review.side_effect = fail
        self.assertEqual(runner.run_one(self.args), 2)
        usage = self.record()['usage']
        self.assertFalse(usage['usage_complete'])
        self.assertIsNone(usage['input_tokens'])
        self.assertIsNone(usage['output_tokens'])
        self.assertEqual(usage['input_tokens_known_sum'], 12)
        self.assertEqual(usage['output_tokens_known_sum'], 3)
        self.assertIn('runner_failed', usage['incomplete_reasons'])

    def test_timeout_keeps_status_partial_usage_and_raw_output(self):
        def timeout(task_id, **kwargs):
            self.write_partial_output(task_id)
            error = RuntimeError('review timed out')
            error.code = 'timeout'
            raise error
        self.server.run_review.side_effect = timeout
        self.assertEqual(runner.run_one(self.args), 2)
        record = self.record()
        self.assertEqual(record['status'], 'timeout')
        self.assertIsNone(record['usage']['output_tokens'])
        self.assertEqual(record['usage']['output_tokens_known_sum'], 3)
        self.assertIn('runner_timeout', record['usage']['incomplete_reasons'])
        self.assertTrue((self.dest / 'raw-output.json').is_file())
        self.assert_hooks_restored()

    def test_success_keeps_only_final_prompt_and_restores_hooks(self):
        def review(task_id, **kwargs):
            prompt = 'The final review prompt\nwith output schema.'
            argv, environment = self.server.codex_process_spec(['codex', 'exec', '--json', prompt], mode='fixed')
            self.assertEqual(argv[-1], prompt)
            self.assertEqual(environment['PYTHONDONTWRITEBYTECODE'], '1')
            return {'verdict': 'pass', 'findings': [], 'verification_gaps': []}
        self.server.run_review.side_effect = review
        self.assertEqual(runner.run_one(self.args), 0)
        record = self.record()
        self.assertEqual(record['status'], 'valid')
        self.assertTrue(record['model_call_started'])
        self.assertEqual(record['prompt_sha256'], runner.sha(self.dest / 'prompt.txt'))
        self.assertEqual((self.dest / 'prompt.txt').read_text(), 'The final review prompt\nwith output schema.')
        self.assertNotIn('not-for-artifacts', json.dumps(record))
        self.assert_hooks_restored()

    def test_input_disappearance_does_not_erase_attempt_record(self):
        def review(task_id, **kwargs):
            (self.repo / 'module.py').unlink()
            return {'verdict': 'pass', 'findings': [], 'verification_gaps': []}
        self.server.run_review.side_effect = review
        self.assertEqual(runner.run_one(self.args), 2)
        record = self.record()
        self.assertEqual(record['status'], 'invalid')
        self.assertFalse(record['input_unchanged'])
        self.assertIsNone(record['input_after_sha256']['module.py'])
        self.assertTrue(record['finalization_errors'])
        self.assert_hooks_restored()

    def test_batch_does_not_continue_after_recorded_interrupt(self):
        runner.write_json(self.dest / 'record.json', {'status': 'failed', 'interrupted': True, 'conditions_unchanged': True})
        with mock.patch.object(runner.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                runner.run_batch(self.args)
        run.assert_not_called()


if __name__=='__main__':unittest.main()
