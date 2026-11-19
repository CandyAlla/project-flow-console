"""Real subprocess progress across the old fixed deadline, plus real idle/hard stops."""
import json
import sys
import unittest
from unittest import mock

import test_codex_execution_recovery as fixture

server = fixture.server


class RepairProgressTimeoutTests(unittest.TestCase):
    setUp = fixture.CodexExecutionRecoveryTests.setUp
    tearDown = fixture.CodexExecutionRecoveryTests.tearDown
    seed_execution_task = fixture.CodexExecutionRecoveryTests.seed_execution_task
    quick_result = fixture.CodexExecutionRecoveryTests.quick_result
    payload = fixture.CodexExecutionRecoveryTests.payload

    def run_process(self, ticks, delay, idle_sleep, hard):
        task_id = self.seed_execution_task()
        result = self.payload()
        result['collaboration'] = None
        script = "\n".join([
            "import json,time",
            f"for i in range({ticks}):",
            " print(json.dumps({'type':'item.completed','item':{'id':str(i),'type':'command_execution','command':'observed progress','exit_code':0}}),flush=True)",
            f" time.sleep({delay})",
            f"time.sleep({idle_sleep})",
            "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':" + repr(json.dumps(result)) + "}}),flush=True)",
            "print(json.dumps({'type':'turn.completed','usage':{'output_tokens':100}}),flush=True)",
        ])
        with mock.patch.object(server, 'CODEX_BIN', '/test/codex'), \
                mock.patch.object(server, 'ACCEPTANCE_FIX_HARD_TIMEOUT_SECONDS', hard), \
                mock.patch.object(server, 'codex_process_spec', return_value=([sys.executable, '-u', '-c', script], None)), \
                mock.patch.object(server.codex_connections, 'background_execution_options', return_value={
                    'structuredOutput':'schema', 'multiAgent':False}):
            return server.run_implementation(task_id, 'Only the current authorized repair.',
                                             timeout_seconds=1, timeout_label='定向返修')[0]

    def test_actual_progress_survives_the_old_fixed_deadline(self):
        self.assertEqual(self.run_process(5, .4, 0, 5)['summary'], self.payload()['summary'])

    def test_no_progress_still_stops(self):
        with self.assertRaisesRegex(server.ExecutionServiceError, '没有新进展'):
            self.run_process(1, 0, 5, 10)

    def test_progress_cannot_exceed_the_hard_cap(self):
        with self.assertRaisesRegex(server.ExecutionServiceError, '绝对上限'):
            self.run_process(30, .2, 0, 2)


if __name__ == '__main__':
    unittest.main()
