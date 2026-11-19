"""An old jq display can request a fixed scanner, never execute shell or erase a failure."""
from __future__ import annotations

import copy
import shlex
import unittest
from unittest import mock

import check_specs
import verification_results
import test_baseline_log_checks as fixtures


class LogProjectionTests(unittest.TestCase):
    setUp = fixtures.BaselineLogChecksTests.setUp
    tearDown = fixtures.BaselineLogChecksTests.tearDown
    git = fixtures.BaselineLogChecksTests.git
    write = fixtures.BaselineLogChecksTests.write
    fingerprint = fixtures.BaselineLogChecksTests.fingerprint
    classify = fixtures.BaselineLogChecksTests.classify

    def pipeline(self, query='current feature'):
        projection = '{total_errors:(.errors|length),task_errors:[.errors[]|select(contains("current-task"))],task_results:[.results[]|select(.id=="current-task")|.id]}'
        scanner = 'python3 -B ' + fixtures.baseline.SCANNER + ' --scope task --query ' + shlex.quote(query) + ' --format json'
        return 'set -o pipefail; ' + scanner + ' | jq ' + shlex.quote(projection)

    def test_exact_projection_rechecks_fixed_scanner_and_preserves_failed_record(self):
        self.check['command'] = self.pipeline()
        original = copy.deepcopy((self.task, self.result, self.context))
        with mock.patch.object(fixtures.baseline, '_run', wraps=fixtures.baseline._run) as runner:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertTrue(fixtures.baseline.matches(self.check, assessment, self.context))
        self.assertEqual(assessment['checks'][0]['spec'], {
            'type': 'maintenance_log_scan', 'args': {'scope': 'task', 'query': 'current feature'}})
        self.assertEqual((self.task, self.result, self.context), original)
        self.assertEqual(self.check['status'], 'failed')
        for call in runner.call_args_list:
            self.assertNotIn('jq', call.args[0])
            self.assertNotIn('|', call.args[0])
            self.assertNotIn('set', call.args[0])

    def test_pipeline_and_other_query_keep_independent_failure_signatures(self):
        self.check['command'] = self.pipeline()
        second = {**self.check, 'command': 'python3 -B ' + fixtures.baseline.SCANNER + ' --query feature --format json > /private/tmp/unused-scan.json'}
        self.result['verification'].append(second)
        assessment = self.classify()
        self.assertEqual(len(assessment['checks']), 2)
        self.assertNotEqual(assessment['checks'][0]['signature'], assessment['checks'][1]['signature'])
        self.assertTrue(all(fixtures.baseline.matches(row, assessment, self.context) for row in self.result['verification']))
        self.assertFalse(verification_results._same_check(self.check, second))
        self.assertTrue(all(row['status'] == 'failed' for row in self.result['verification']))

    def test_assertions_other_shell_shapes_and_non_json_never_request_a_scan(self):
        valid = self.pipeline()
        commands = [
            valid.replace('set -o pipefail; ', ''), valid.replace('pipefail;', 'pipefail &&'),
            valid.replace(' | jq ', ' | jq -e '), valid + '; true', valid + ' | cat',
            valid.replace(' --format json', ''), valid.replace(' --format json', ' --format text'),
            valid.replace(' | jq ', ' > /tmp/unused | jq '),
            valid.replace('|.id]}', '|.id]} | halt_error(1)'),
            valid.replace('contains("current-task")', 'error("current-task")'),
            valid.replace('select(.id=="current-task")', 'select(.id==env.TASK)'),
            valid.replace('Tools/Docs/search_maintenance_logs.py', 'Tools/check_business.py'),
            'set -o pipefail; python3 -B ' + fixtures.baseline.SCANNER + " --format json | jq '.errors | length == 0'",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.check['command'] = command
                with mock.patch.object(fixtures.baseline, '_report') as scanner:
                    self.assertIsNone(self.classify())
                    scanner.assert_not_called()

    def test_projection_does_not_waive_task_error_unknown_ownership_or_changed_baseline(self):
        self.check['command'] = self.pipeline()
        self.write(self.own, 'current feature invalid')
        self.task['execution']['taskChangedFileFingerprints'][self.own] = self.fingerprint(self.own)
        self.assertIsNone(self.classify())
        self.write(self.own, 'current feature valid')
        self.task['execution']['taskChangedFileFingerprints'].pop(self.own)
        self.assertIsNone(self.classify())
        self.task['execution']['taskChangedFileFingerprints'][self.own] = self.fingerprint(self.own)
        self.write(self.old, 'other changed baseline invalid')
        self.assertIsNone(self.classify())
        self.write(self.old, 'old task invalid')
        self.check['command'] = self.pipeline('missing query')
        self.assertIsNone(self.classify())


if __name__ == '__main__':
    unittest.main()
