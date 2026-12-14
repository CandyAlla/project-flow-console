"""Actual runner recovery retains original findings and limits a supplement."""
import copy
import json
import unittest
from unittest import mock

import read_only_report_recovery as recovery
import recheck_evidence
import test_structured_output_recovery as fixture
import test_review_obligations_transport as review_fixture

server = fixture.server


class ReadOnlyReportRecoveryTests(unittest.TestCase):
    setUp = fixture.StructuredOutputRecoveryTests.setUp
    seed = fixture.StructuredOutputRecoveryTests.seed
    report = fixture.StructuredOutputRecoveryTests.report
    cli = fixture.StructuredOutputRecoveryTests.cli

    def test_only_missing_blocker_is_supplemented_and_negative_stays(self):
        self.seed()
        kept = {}
        def first():
            report = self.report()
            kept.update(copy.deepcopy(report['checks'][0]))
            report['checks'] = report['checks'][:1]
            return report
        def second():
            return {'checks': self.report()['checks'][1:]}
        with self.cli([first, second]):
            self.assertFalse(server.recheck_execution_blockers(self.task_id, ''))
        self.assertEqual(len(self.calls), 2)
        recheck = server.TASKS[self.task_id]['execution']['blockerRecheck']
        self.assertEqual(recheck['reportedResult']['checks'][0], kept)
        self.assertEqual(len(recheck['reportedResult']['checks']), 2)
        self.assertFalse(recheck['reportedResult']['can_continue'])
        self.assertEqual(len(recheck['run']['reportRecovery']['missing']['checks']), 1)
        self.assertIn('只补查', self.calls[1][-1])
        restored = recovery.recovered_artifact(recheck['run'], server.task_dir(self.task_id))
        self.assertEqual(restored[0], recheck['reportedResult'])
        self.assertTrue(server.director_check_recovery._original_report(
            self.task_id, recheck, server.task_dir(self.task_id)))
        from pathlib import Path
        Path(recheck['run']['reportRecovery']['outputPath']).write_text('{"checks":[]}')
        self.assertIsNone(recovery.recovered_artifact(recheck['run'], server.task_dir(self.task_id)))

    def test_supplement_cannot_replace_an_already_reported_item(self):
        self.seed()
        def first():
            report = self.report()
            report['checks'] = report['checks'][:1]
            return report
        def second():
            return {'checks': self.report()['checks'][:1]}
        with self.cli([first, second]), self.assertRaises(server.ExecutionServiceError) as caught:
            server.recheck_execution_blockers(self.task_id, '')
        self.assertTrue(caught.exception.local_recovery_exhausted)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(server.TASKS[self.task_id]['verification']['approved'])

    def test_punctuation_correction_retains_original_run_and_rejects_changed_fact(self):
        self.seed()
        report = None
        def first():
            nonlocal report
            report = self.report()
            return json.dumps(report).replace(', "summary"', ' "summary"', 1)
        with self.cli([first, lambda: report], tools=lambda index: index == 0):
            self.assertFalse(server.recheck_execution_blockers(self.task_id, ''))
        run = server.TASKS[self.task_id]['execution']['blockerRecheck']['run']
        self.assertEqual(run['reportRecovery']['status'], 'validated')
        self.assertEqual(run['reportRecovery']['sourceRunId'], run['runId'])
        self.assertNotEqual(run['runId'], run['reportRecovery']['run']['runId'])
        self.assertEqual(run['reportRecovery']['run']['toolCompletions'], 0)
        self.assertEqual(recovery.recovered_artifact(run, server.task_dir(self.task_id))[0], report)

    def test_failed_supplement_keeps_new_negative_candidate(self):
        self.seed()
        def first():
            report = self.report()
            report['checks'] = report['checks'][:1]
            return report
        def second():
            return {'checks': [], 'verification': [{
                'check_id': 'additional', 'scope': 'new defect', 'check': 'New observed failure',
                'status': 'failed', 'command': 'git diff --check', 'result': 'Additional negative',
                'evidence': 'must survive failed supplement', 'supersedes': []}]}
        with self.cli([first, second]), self.assertRaises(server.ExecutionServiceError):
            server.recheck_execution_blockers(self.task_id, '')
        pending = server.recheck_rejections.pending_checks(server.TASKS[self.task_id]['execution'])
        self.assertIn('Additional negative', json.dumps(pending))

    def test_missing_tools_in_supplement_still_preserves_new_negative(self):
        self.seed()
        def first():
            report = self.report()
            report['checks'] = report['checks'][:1]
            return report
        def second():
            report = self.report()
            row = report['checks'][1]
            row['finding'] = 'NEW_UNVERIFIED_DEFECT_WITHOUT_TOOLS'
            return None, {'checks':[row]}
        with self.cli([first, second], tools=lambda index:index == 0), self.assertRaises(server.ExecutionServiceError):
            server.recheck_execution_blockers(self.task_id, '')
        pending = server.recheck_rejections.pending_checks(server.TASKS[self.task_id]['execution'])
        self.assertIn('NEW_UNVERIFIED_DEFECT_WITHOUT_TOOLS', json.dumps(pending))
        self.assertFalse(server.TASKS[self.task_id]['verification']['approved'])

    def test_conflicting_supplement_sources_cannot_mask_negative(self):
        self.seed()
        def first():
            report = self.report()
            report['checks'] = report['checks'][:1]
            return report
        def second():
            row = copy.deepcopy(self.report()['checks'][1])
            row.update(status='resolved', next_action='')
            positive = {'checks':[row]}
            negative = copy.deepcopy(positive)
            negative['checks'][0].update(status='open', next_action='Investigate', finding='SECOND_SOURCE_NEGATIVE')
            return positive, negative
        with self.cli([first, second]), self.assertRaises(server.ExecutionServiceError):
            server.recheck_execution_blockers(self.task_id, '')
        pending = server.recheck_rejections.pending_checks(server.TASKS[self.task_id]['execution'])
        self.assertIn('SECOND_SOURCE_NEGATIVE', json.dumps(pending))

    def test_budget_blocks_supplement_and_keeps_budget_wait_reason(self):
        self.seed()
        task = server.TASKS[self.task_id]
        server.task_usage.set_budget(task, 1)
        def first():
            report = self.report()
            report['checks'] = report['checks'][:1]
            return report
        with self.cli([first]), self.assertRaises(server.ExecutionServiceError) as caught:
            server.recheck_execution_blockers(self.task_id, '')
        self.assertEqual(len(self.calls), 1)
        server.schedule_execution_transport_retry(task, caught.exception)
        self.assertEqual(task['execution']['automaticRecovery']['stopReason'], 'token_budget')


    def test_cancel_or_changed_code_during_supplement_cannot_publish(self):
        for change in ('cancel', 'source'):
            with self.subTest(change=change):
                self.seed()
                self.calls.clear()
                def first():
                    report = self.report()
                    report['checks'] = report['checks'][:1]
                    return report
                def after(index):
                    if index == 1:
                        if change == 'cancel':
                            server.CANCEL_REQUESTED.add(self.task_id)
                        else:
                            (self.repo / 'a.cs').write_text('changed during supplementation')
                with self.cli([first, lambda: {'checks':self.report()['checks'][1:]}], after=after), self.assertRaises(server.ExecutionServiceError):
                    server.recheck_execution_blockers(self.task_id, '')
                server.CANCEL_REQUESTED.discard(self.task_id)
                self.assertFalse(server.TASKS[self.task_id]['verification']['approved'])
                self.assertNotEqual(server.TASKS[self.task_id]['execution']['blockerRecheck']['status'], 'complete')


class ReviewReportSupplementTests(unittest.TestCase):
    setUp = review_fixture.ReviewObligationsCliTests.setUp
    tearDown = review_fixture.ReviewObligationsCliTests.tearDown
    quick_result = review_fixture.ReviewObligationsCliTests.quick_result
    previous = review_fixture.ReviewObligationsCliTests.previous
    response = review_fixture.ReviewObligationsCliTests.response
    cli = fixture.StructuredOutputRecoveryTests.cli

    def test_missing_one_review_obligation_is_completed_with_delta(self):
        previous = self.previous()
        second = copy.deepcopy(previous['findings'][0])
        second.update(title='A separate defect', detail='A different trigger must be reviewed')
        previous['findings'].append(second)
        self.task['execution']['review'] = previous
        kept = {}
        def first():
            report = self.response()
            report['finding_resolutions'] = report['finding_resolutions'][:1]
            kept.update(copy.deepcopy(report['finding_resolutions'][0]))
            return report
        def second_report():
            return {'finding_resolutions':self.response()['finding_resolutions'][1:]}
        with self.cli([first, second_report]):
            report = server.run_review(self.task_id, {}, changed_files=['feature.cs'])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(report['finding_resolutions'][0], kept)
        self.assertEqual(len(report['finding_resolutions']), 2)
        self.assertEqual(server.task_rules.review_binding(self.task, report), [])
        self.assertFalse(self.task['verification']['approved'])


class AppReviewReportRecoveryTests(unittest.TestCase):
    setUp = fixture.AppStructuredOutputRecoveryTests.setUp
    tearDown = fixture.AppStructuredOutputRecoveryTests.tearDown
    seed_execution_task = fixture.AppStructuredOutputRecoveryTests.seed_execution_task
    configure_connections = fixture.AppStructuredOutputRecoveryTests.configure_connections
    seed_app = fixture.AppStructuredOutputRecoveryTests.seed_app
    item = fixture.AppStructuredOutputRecoveryTests.item
    command = fixture.AppStructuredOutputRecoveryTests.command
    message = fixture.AppStructuredOutputRecoveryTests.message
    completion = fixture.AppStructuredOutputRecoveryTests.completion
    run_review = fixture.AppStructuredOutputRecoveryTests.run_review
    cli = fixture.StructuredOutputRecoveryTests.cli

    def test_app_report_can_receive_one_cli_delta_without_replacing_original_run(self):
        self.task_id = self.seed_app()
        self.calls = []
        task = server.TASKS[self.task_id]
        finding = {'severity':'P2','title':'Original defect','detail':'Original trigger','file':'feature.cs','line':1}
        request = server.review_obligations.request({'verdict':'needs_fix','findings':[finding]}, {'head':'test'})
        task['execution']['reviewObligationRequest'] = request
        raw = {'verdict':'pass','summary':'Partial','findings':[],'verification_gaps':[],
               'finding_resolution_digest':request['request_digest'],'finding_resolutions':[]}
        delta = {'finding_resolutions':[{'finding_id':request['obligations'][0]['finding_id'],
                  'status':'resolved','detail':'Actual source checked','evidence_refs':['feature.cs:1']}]}
        with self.cli([delta]):
            report, thread = self.run_review(self.task_id, json.dumps(raw))
        self.assertEqual(report['finding_resolutions'], delta['finding_resolutions'])
        self.assertEqual(len(self.calls), 1)
        run = task['execution']['lastCodexRun']
        self.assertEqual(run['transport'], 'app-server')
        self.assertEqual(run['reportRecovery']['run']['sessionSlot'], 'reportSupplement')
        self.assertNotEqual(run['runId'], run['reportRecovery']['run']['runId'])


class ReportRepairSafetyTests(unittest.TestCase):
    def test_failed_supplement_keeps_child_origin_after_supersedes_is_rejected(self):
        raw = {'check_id':'new','scope':'current','status':'failed','supersedes':['old'],
               'command':'git diff --check','evidence':'failure','result':'still failing'}
        child = {'runId':'child','sessionSlot':'reportSupplement','finishedAt':'now','toolCompletions':1,
                 'commandExecutions':[{'command':'git diff --check','exitCode':1}]}
        run = {'runId':'original','sessionSlot':'blockerRecheck','finishedAt':'before','toolCompletions':1,
               'commandExecutions':[], 'reportRecovery':{'kind':'reportSupplement','status':'validated',
                 'run':child,'addedVerification':[raw],'originalVerification':[]}}
        adopted = recheck_evidence.partition_updates({}, {'verification':[raw]}, run)['verified'][0]
        self.assertEqual(adopted['supersedes'], [])
        self.assertEqual(recheck_evidence.verification_row_origin(run, adopted)['runId'], 'child')

    def test_punctuation_repair_cannot_rewrite_negative_fact(self):
        schema = {'type':'object', 'properties': {'finding': {'type':'string'}, 'status': {'type':'string'}},
                  'required':['finding','status'], 'additionalProperties':False}
        raw = '{"finding":"Real failure" "status":"open"}'
        record = recovery.format_record(raw, schema, 'missing comma')
        self.assertTrue(record)
        recovery.syntax.validate_correction(record, {'finding':'Real failure','status':'open'})
        with self.assertRaises(ValueError):
            recovery.syntax.validate_correction(record, {'finding':'All passed','status':'resolved'})

    def test_missing_business_fact_is_not_a_format_repair(self):
        schema = {'type':'object', 'properties':{'status':{'type':'string'}}, 'required':['status']}
        self.assertIsNone(recovery.format_record('{}', schema, 'missing status'))


if __name__ == '__main__':
    unittest.main()
