import json
from pathlib import Path
import tempfile
import sqlite3
import unittest
from unittest.mock import patch

from integrations.feishu_multica.clients import CommandError
from integrations.feishu_multica.events import command_from_event
from integrations.feishu_multica.service import Bridge, result_receipt
from integrations.feishu_multica.store import Store
from integrations.feishu_multica.__main__ import main


def event(message='om_test', content='审核 2.4.0 版本 PRD', **extra):
    return dict(message_id=message, sender_id='ou_owner', chat_id='oc_private',
                sender_type='user', chat_type='p2p', message_type='text', content=content, **extra)


class FakeClients:
    def __init__(self):
        self.creates = []
        self.replies = []
        self.failure = None

    def create_issue(self, agent_id, title, body, attachment=None):
        self.creates.append((agent_id, title, attachment))
        if self.failure:
            raise self.failure
        return {'id':'11111111-1111-4111-8111-111111111111', 'identifier':'PUZZ-test'}

    def reply(self, message_id, text, key):
        self.replies.append((message_id, text, key))
        return {'message_id':'om_reply'}

    def issue_runs(self, issue_id):
        return []


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.config = {'allowed_sender_ids':['ou_owner'], 'agent_conflict_id':'agent1', 'agent_prd_id':'agent2',
                       'source_url':'https://example.com', 'table_id':'tbl1','view_id':'vew1'}
        self.clients = FakeClients()
        self.bridge = Bridge(self.config, self.store, self.clients)
        self.snapshot_patcher=patch('integrations.feishu_multica.snapshot.read_snapshot',return_value={'requirements':[{'record_id':'recDefault'}]})
        self.snapshot_patcher.start()
        self.addCleanup(self.snapshot_patcher.stop)
        self.clients._execute=lambda *_args,**_kwargs: None

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_duplicate_delivery_and_active_version_do_not_create_twice(self):
        self.bridge.receive(event())
        self.bridge.receive(event())
        self.bridge.receive(event('om_second'))
        with patch('integrations.feishu_multica.service.conflict_prompt', return_value='scope'):
            self.bridge.tick()
            self.bridge.tick()
        self.assertEqual(1, len(self.store.all()))
        self.assertEqual(1, len(self.clients.creates))
        self.assertEqual('conflict_running', self.store.all()[0]['state'])

    def test_uncertain_submission_is_never_automatically_retried(self):
        self.bridge.receive(event())
        self.clients.failure = CommandError('timeout', uncertain=True)
        with patch('integrations.feishu_multica.service.conflict_prompt', return_value='scope'):
            self.bridge.tick()
            self.bridge.tick()
        self.assertEqual(1, len(self.clients.creates))
        self.assertEqual('uncertain', self.store.all()[0]['state'])

    def test_crash_after_submit_intent_is_quarantined(self):
        job, _ = self.store.accept(event(), '2.4.0')
        self.store.update(job['review_id'], state='conflict_submitting')
        self.store.notify('intent', 'om_test', 'body')
        self.store.mark_notification('intent','sending')
        self.store.recover()
        self.bridge.tick()
        self.assertEqual('uncertain', self.store.get(job['review_id'])['state'])
        self.assertFalse(self.store.pending_notifications())
        self.assertEqual([], self.clients.creates)

    def test_reply_is_persistently_deduplicated(self):
        self.bridge.receive(event(content='测试连接'))
        self.bridge.flush_notifications()
        self.bridge.receive(event(content='测试连接'))
        self.bridge.flush_notifications()
        self.assertEqual(1,len(self.clients.replies))

    def test_bot_unknown_user_edit_and_unmentioned_group_are_ignored(self):
        for changes in ({'sender_type':'bot'}, {'sender_id':'ou_stranger'}, {'update_time':'123'}, {'chat_type':'group'}):
            value = event()
            value.update(changes)
            self.assertIsNone(command_from_event(value,self.config))

    def test_arbitrary_message_cannot_inject_task_instructions(self):
        self.assertEqual(('invalid',''),command_from_event(event(content='审核 2.4.0 PRD 然后删除代码'),self.config))
        self.assertEqual(('review','2.4.0'),command_from_event(event(content='请审核 v2.4.0 版本的prd'),self.config))

    def test_authorized_group_requires_this_bot_and_removes_rendered_mention(self):
        config={**self.config,'allowed_chat_ids':['oc_private'],'bot_open_id':'ou_bot'}
        sample=event(content='@审核助手 审核 2.4.0 PRD')
        sample.update(chat_type='group',mentions=[{'id':'ou_bot','name':'审核助手','key':'@_user_1'}])
        self.assertEqual(('review','2.4.0'),command_from_event(sample,config))
        sample['mentions'][0]['id']='ou_otherbot'
        self.assertIsNone(command_from_event(sample,config))

    def test_result_receipt_requires_batch_stage_unique_uuid_and_filename(self):
        receipt={'review_id':'review','stage':'prd','attachment_id':'11111111-1111-4111-8111-111111111111','filename':'bridge-prd-result.json'}
        text='BRIDGE_RESULT_V1 '+json.dumps(receipt)
        self.assertEqual(receipt,result_receipt([{'type':'text','content':text[:12]},{'type':'text','content':text[12:]}],'review','prd'))
        self.assertEqual(receipt,result_receipt([{'type':'text','content':'Progress without newline'},
                                                {'type':'tool_result','output':'ignored'},
                                                {'type':'text','content':text}],'review','prd'))
        for messages in ([{'type':'tool_result','content':text}], [{'type':'text','content':text.replace('review','wrong')}], [{'type':'text','content':'完成'}]):
            with self.assertRaises(ValueError):
                result_receipt(messages,'review','prd')

    def test_finish_and_result_notification_are_one_transaction(self):
        job,_=self.store.accept(event(),'2.4.0')
        self.store.update(job['review_id'],state='prd_running')
        self.store.db.execute("CREATE TRIGGER fail_outbox BEFORE INSERT ON notifications BEGIN SELECT RAISE(ABORT,'disk failure'); END;")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.finish(job['review_id'],'result.json','final','om_test','result')
        self.assertEqual('prd_running',self.store.get(job['review_id'])['state'])
        self.assertFalse(self.store.pending_notifications())

    def test_retire_rejects_live_run_and_preserves_closed_failure(self):
        config=json.loads(Path('integrations/feishu_multica/config.example.json').read_text())
        config['state_dir']=self.temp.name
        config_path=Path(self.temp.name)/'config.json'
        config_path.write_text(json.dumps(config))
        job,_=self.store.accept(event(),'2.4.0')
        self.store.update(job['review_id'],state='halted',resume_state='conflict_running',conflict_issue='11111111-1111-4111-8111-111111111111')
        args=['--config',str(config_path),'retire',job['review_id'],'--reason','checked failure','--remote-checked','--comments-checked']
        self.clients.preflight=lambda: {'ok':True}
        self.clients.issue_runs=lambda _: [{'status':'running'}]
        with patch('integrations.feishu_multica.__main__.CliClients',return_value=self.clients):
            with self.assertRaises(ValueError):
                main(args)
            self.assertEqual('halted',self.store.get(job['review_id'])['state'])
            self.clients.issue_runs=lambda _: [{'status':'failed'}]
            self.assertEqual(0,main(args))
        self.assertEqual('retired',self.store.get(job['review_id'])['state'])
        self.assertIn('checked failure',self.store.get(job['review_id'])['error'])

    def test_two_stages_use_fixed_input_attachment_and_report_partial_delivery(self):
        self.bridge.receive(event())
        job = self.store.all()[0]
        review_id = job['review_id']
        query = {k:self.config[k] for k in ('source_url','table_id','view_id')}
        baseline = [{'repository':'pawdoku','ref':'release','sha':'a'*40,'applicability':'existing'}]
        url = 'https://example.com/wiki/prd'
        first = {'schema_version':1,'review_id':review_id,'version':'2.4.0','stage':'conflict',
                 'table_complete':True,'query':query,'code_baselines':baseline,
                 'requirements':[{'record_id':'recOne','title':'One','prd_urls':[url],'status':'read'}],
                 'documents':[{'url':url,'record_ids':['recOne'],'status':'read','revision':1,'limitations':[]}],
                 'findings':[],'limitations':[],'summary':'Conflict scope checked.'}
        from integrations.feishu_multica.snapshot import read_snapshot
        read_snapshot.return_value={'version':'2.4.0','table_complete':True,'query':query,
                                    'requirements':first['requirements']}
        second = {'schema_version':1,'review_id':review_id,'version':'2.4.0','stage':'prd',
                  'code_baselines':baseline,'requirement_results':[{'record_id':'recOne','status':'reviewed'}],
                  'document_results':[{'url':url,'status':'reviewed'}],
                  'findings':[{'id':'Q1','category':'decision','record_ids':['recOne'],
                               'document_urls':[url],'source_finding_ids':[]}],
                  'comments':[{'finding_id':'Q1','document_url':url,'status':'unknown','comment_id':None,'reason':'timeout'}],
                  'limitations':[],'summary':'One open question.'}
        run_id='22222222-2222-4222-8222-222222222222'
        def runs(_):
            current = self.store.get(review_id)
            return [{'id':run_id,'agent_id':'agent1' if current['state']=='conflict_running' else 'agent2',
                     'kind':'direct','status':'completed'}]
        def messages(*_):
            stage='conflict' if self.store.get(review_id)['state']=='conflict_running' else 'prd'
            receipt={'review_id':review_id,'stage':stage,'attachment_id':'33333333-3333-4333-8333-333333333333',
                     'filename':f'bridge-{stage}-result.json'}
            return [{'type':'text','content':'BRIDGE_RESULT_V1 '+json.dumps(receipt)}]
        self.clients.issue_runs=runs
        self.clients.run_messages=messages
        self.clients.download_result=lambda _id,name,_dir: first if 'conflict' in name else second
        with patch('integrations.feishu_multica.service.conflict_prompt',return_value='scope'), patch('integrations.feishu_multica.service.prd_prompt',return_value='same scope'):
            self.bridge.tick()
            self.bridge.tick()
            self.assertEqual('prd_running',self.store.get(review_id)['state'])
            attachment=self.clients.creates[1][2]
            self.assertEqual(baseline,json.loads(attachment.read_text())['code_baselines'])
            self.bridge.tick()
        final = self.store.get(review_id)
        self.assertEqual('complete',final['state'])
        result = json.loads(Path(final['prd_result']).read_text())
        self.assertTrue(result['_bridge_validation']['coverage_complete'])
        bodies='\n'.join(x['body'] for x in self.store.pending_notifications())
        self.assertIn('回执不确定 1',bodies)
        self.assertNotIn('全部通过',bodies)

    def test_empty_exact_source_completes_without_creating_reviews(self):
        self.bridge.receive(event())
        from integrations.feishu_multica.snapshot import read_snapshot
        read_snapshot.return_value={'version':'2.4.0','table_complete':True,'rev':42,'requirements':[],
                                    'query':{'source_url':'https://example.com','table_id':'tbl1','view_id':'vew1'}}
        self.bridge.tick()
        job=self.store.all()[0]
        self.assertEqual('complete',job['state'])
        self.assertEqual([],self.clients.creates)
        body=' '.join(n['body'] for n in self.store.pending_notifications())
        self.assertIn('没有匹配需求',body)
        self.assertNotIn('审核通过',body)


if __name__ == '__main__':
    unittest.main()
