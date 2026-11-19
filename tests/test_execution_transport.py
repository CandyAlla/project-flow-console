"""Only trusted service errors may schedule transport retries."""
import unittest
from unittest import mock
import test_controller as controller
import execution_transport

server = controller.server


class ExecutionTransportTests(unittest.TestCase):
    def test_known_service_error_codes_and_non_service_failures(self):
        for message, expected in [
            ('stream disconnected before completion: unexpected status 503', 'transient_service'),
            ('HTTP 502 Bad Gateway', 'transient_service'), ('HTTP status 429', 'rate_limited'),
            ('Codex App Server 请求超时：turn/start', 'timeout'),
            ('connection reset by peer', 'disconnected'),
            ('assertion failed at line 503', None), ('HTTP 401 Unauthorized', None),
            ('HTTP 403 Forbidden', None), ('检查 failed；需要补充配置', None),
            ('结果校验失败：缺少工具调用', None), ('用户已停止当前任务。', None),
        ]:
            with self.subTest(message=message):
                self.assertEqual(execution_transport.service_error_code(message), expected)
                error = server.execution_service_error(message)
                self.assertEqual(isinstance(error, server.ExecutionServiceError), expected is not None)

    def test_rpc_timeout_becomes_typed_service_error(self):
        client = server.AppServerClient('unused-test-cli')
        with mock.patch.object(client, '_send'), mock.patch.object(server.threading.Event, 'wait', return_value=False):
            with self.assertRaises(server.ExecutionServiceError) as caught:
                client._request('turn/start', {}, timeout=1)
        self.assertEqual(caught.exception.code, 'timeout')
        self.assertFalse(client._pending)

    def test_rpc_503_is_typed_but_thread_not_found_preserves_normal_rpc_error(self):
        for message, error_type in [('HTTP 503 Service Unavailable', server.ExecutionServiceError),
                                    ('thread not found', server.AppServerRPCError)]:
            client = server.AppServerClient('unused-test-cli')
            def deliver(payload):
                pending = client._pending.pop(payload['id'])
                pending['response'] = {'error': {'message': message}}
                pending['event'].set()
            with mock.patch.object(client, '_send', side_effect=deliver):
                with self.assertRaises(error_type):
                    client._request('thread/resume', {}, timeout=1)
