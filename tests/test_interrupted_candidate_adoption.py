"""Explicit candidate adoption preserves failed checks and rejects moving inputs."""
import copy
import json
import unittest
from unittest import mock

import test_controller as controller

server = controller.server


class InterruptedCandidateAdoptionTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    def seed(self):
        self.repo = self.repo.resolve()
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        (self.repo / 'candidate.cs').write_text('class Candidate {}\n')
        (self.repo / 'unselected.cs').write_text('class Separate {}\n')
        task.update(activeJob=None, jobState='idle', stage='execute')
        task['plan']['approved'] = True
        task['execution'].update(
            status='needs_attention', phase='implementation',
            taskChangedFiles=[], taskChangedFileFingerprints={},
            taskMixedChangedFiles=['candidate.cs', 'unselected.cs'],
            taskUnattributedChangedFiles=['candidate.cs', 'unselected.cs'],
            result=self.quick_result(),
            completionBlockers=['Original failed check'],
            writeOwnershipHistory=[{'version': 1, 'attemptId': 'interrupted-attempt',
                'runId': 'interrupted', 'worktree': str(self.repo),
                'startedAt': '2020-01-01T10:00:00+00:00', 'receipts': {}, 'events': []}])
        task['execution']['result']['verification'] = [{'check': 'original', 'status': 'failed'}]
        task['knowledgeUsage'] = {'runs': [
            {'id': 'interrupted', 'stage': 'execution', 'status': 'failed', 'outputApplied': False,
             'cwd': str(self.repo), 'createdAt': '2020-01-01T10:00:00+00:00',
             'updatedAt': '2020-01-01T10:30:00+00:00', 'error': '快速执行达到 30 分钟绝对上限'},
            {'id': 'completed', 'stage': 'execution', 'status': 'completed', 'outputApplied': True,
             'cwd': str(self.repo), 'createdAt': '2020-01-01T10:31:00+00:00',
             'updatedAt': '2020-01-01T10:40:00+00:00'}]}
        payload = {'confirmCandidateScope': True, 'paths': ['candidate.cs'],
            'expectedSnapshot': server.worktree_change_snapshot(self.repo),
            'expectedBasis': server.execution_recheck_context(task, server.git_status(self.repo)),
            'note': 'Adopt the reviewed current candidate; no claim of original authorship.',
            'evidence': 'Independent scope review of candidate.cs at this exact fingerprint.'}
        return task_id, payload

    def test_persists_only_selected_ownership_without_clearing_gates(self):
        task_id, payload = self.seed()
        before = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server, 'get_task_copy', side_effect=server.get_task_state_copy):
            result = server.adopt_interrupted_candidate(task_id, payload)
        self.assertEqual(result['execution']['taskChangedFiles'], ['candidate.cs'])
        self.assertEqual(result['execution']['taskMixedChangedFiles'], ['unselected.cs'])
        self.assertEqual(result['execution']['taskUnattributedChangedFiles'], ['unselected.cs'])
        for key in ('result', 'review', 'completionBlockers', 'status', 'phase'):
            self.assertEqual(result['execution'].get(key), before['execution'].get(key))
        for key in ('verification', 'git', 'stage'):
            self.assertEqual(result[key], before[key])
        saved = json.loads(server.task_file(task_id).read_text())
        record = saved['execution']['writeOwnershipAdoptions'][-1]
        self.assertEqual(record['basis'], payload['expectedBasis'])
        self.assertEqual(record['paths'], ['candidate.cs'])
        self.assertEqual(server.worktree_change_snapshot(self.repo), payload['expectedSnapshot'])

    def test_requires_explicit_selection_and_current_basis(self):
        for mutation in ('confirmation', 'basis', 'snapshot'):
            with self.subTest(mutation=mutation):
                task_id, payload = self.seed()
                if mutation == 'confirmation':
                    payload['confirmCandidateScope'] = False
                elif mutation == 'basis':
                    payload['expectedBasis']['plan_digest'] = 'old'
                else:
                    payload['expectedSnapshot']['unselected.cs'] = '0' * 64
                before = copy.deepcopy(server.TASKS[task_id])
                with self.assertRaises(server.WorkflowError):
                    server.adopt_interrupted_candidate(task_id, payload)
                self.assertEqual(server.TASKS[task_id], before)

    def test_rejects_active_checkout_and_change_during_observation(self):
        task_id, payload = self.seed()
        before = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server, 'checkout_execution_owner', return_value='other-task'):
            with self.assertRaises(server.WorkflowError):
                server.adopt_interrupted_candidate(task_id, payload)
        self.assertEqual(server.TASKS[task_id], before)
        moved = {**payload['expectedSnapshot'], 'unselected.cs': 'f' * 64}
        with mock.patch.object(server, 'worktree_change_snapshot',
                               side_effect=[payload['expectedSnapshot'], moved]):
            with self.assertRaises(server.WorkflowError):
                server.adopt_interrupted_candidate(task_id, payload)
        self.assertEqual(server.TASKS[task_id], before)


if __name__ == '__main__':
    unittest.main()
