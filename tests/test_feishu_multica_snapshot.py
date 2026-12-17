from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from integrations.feishu_multica.snapshot import read_snapshot, verify_snapshot


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {'lark_command':['lark-cli'], 'base_token':'baseOne',
                       'table_id':'tblOne','view_id':'vewOne',
                       'source_url':'https://example.feishu.cn/wiki/Source?table=tblOne&view=vewOne'}
        self.calls = []
        self.filter = {'logic':'and','conditions':[['类型','disjoint',['BUG','iOSBUG']]]}
        self.fields = [{'name':'文本','type':'text'}, {'name':'PRD','type':'text'},
                       {'name':'所属版本','type':'select','multiple':False}]
        self.pages = [[self.row('recOne')]]
        self.revisions = [123]
        self.manifest_change = None

    def row(self, identity, prd='[A](https://example.feishu.cn/wiki/PrdOne)'):
        return {'record_id':identity,'文本':'Requirement '+identity,'所属版本':['2.4.0'],'PRD':prd}

    def execute(self, argv, operation, cwd=None):
        self.calls.append((argv, operation, cwd))
        if 'whoami' in argv:
            return {'appId':'cli_aa672929cb781c01','identity':'bot','available':True}
        if '+field-list' in argv:
            return {'ok':True,'identity':'bot','data':{'fields':self.fields}}
        if '+view-get-filter' in argv:
            return {'ok':True,'identity':'bot','data':{'filter':self.filter}}
        page_no = len([x for x in self.calls if '+record-list' in x[0]])-1
        rows = self.pages[page_no]
        output = Path(cwd) / argv[argv.index('--output')+1]
        output.write_text(''.join(json.dumps(row,ensure_ascii=False)+'\n' for row in rows))
        offset = int(argv[argv.index('--offset')+1])
        result={'format':'ndjson','base_token':'baseOne','table_id':'tblOne',
                'rev':self.revisions[min(page_no,len(self.revisions)-1)],'records_count':len(rows),
                'record_file_size_bytes':output.stat().st_size,'has_more':page_no+1<len(self.pages),
                'next_offset':offset+len(rows)}
        if self.manifest_change:
            self.manifest_change(result,output)
        return result

    def read(self):
        return read_snapshot(self.config,'2.4.0',self.root,self.execute)

    def test_multilink_pages_preserve_filter_and_exact_version(self):
        self.pages=[[self.row('recOne', '[A](https://example.feishu.cn/wiki/PrdOne) [B](https://example.feishu.cn/docx/PrdTwo?from=copy)')],
                    [self.row('recTwo',None)]]
        snapshot=self.read()
        self.assertTrue(snapshot['table_complete'])
        self.assertEqual(2,len(snapshot['requirements']))
        self.assertEqual(2,len(snapshot['requirements'][0]['prd_urls']))
        self.assertEqual([],snapshot['requirements'][1]['prd_urls'])
        self.assertIsNone(snapshot['requirements'][1]['raw_prd'])
        self.assertEqual(self.pages[1][0],snapshot['requirements'][1]['raw_record'])
        for argv,_,_ in self.calls:
            self.assertEqual(['lark-cli','--profile','Puzzle-robot'],argv[:3])
            self.assertEqual('bot',argv[argv.index('--as')+1])
            if '+record-list' in argv:
                merged=json.loads(argv[argv.index('--filter-json')+1])
                self.assertEqual([*self.filter['conditions'],['所属版本','intersects',['2.4.0']]],merged['conditions'])
                self.assertIn('--view-id',argv)
        self.assertEqual([0,1],[p['offset'] for p in snapshot['pages']])

    def test_no_view_filter_is_an_explicit_empty_conjunction(self):
        self.filter=None
        self.pages=[[]]
        snapshot=self.read()
        self.assertEqual([],snapshot['requirements'])
        self.assertTrue(snapshot['table_complete'])
        self.assertEqual({'logic':'and','conditions':[]},snapshot['query']['view_filter'])

    def test_or_nested_and_malformed_filter_never_get_replaced(self):
        cases=[{'logic':'or','conditions':[['类型','empty']]},
               {'logic':'and','conditions':[{'logic':'or','conditions':[]}]},
               {'logic':'and','conditions':[['类型','intersects']]},
               {'logic':'and','conditions':[],'unknown':'x'}]
        for value in cases:
            with self.subTest(filter=value):
                self.filter=value
                self.calls=[]
                with self.assertRaises(ValueError): self.read()
                self.assertFalse(any('+record-list' in c[0] for c in self.calls))

    def test_missing_page_count_and_offset_gap_are_rejected(self):
        for mutation in (lambda m,p:m.update(records_count=2),
                         lambda m,p:m.update(has_more=True,next_offset=3),
                         lambda m,p:m.update(has_more=True,next_offset=0),
                         lambda m,p:p.unlink()):
            with self.subTest(mutation=mutation):
                self.calls=[];self.manifest_change=mutation
                with self.assertRaises(ValueError): self.read()

    def test_rev_drift_duplicate_rows_and_wrong_version_fail(self):
        self.pages=[[self.row('recOne')],[self.row('recTwo')]]
        self.revisions=[123,124]
        with self.assertRaisesRegex(ValueError,'revision changed'): self.read()
        self.calls=[];self.revisions=[123,123];self.pages[1]=[self.row('recOne')]
        with self.assertRaisesRegex(ValueError,'duplicate record'): self.read()
        self.calls=[];self.pages=[[self.row('recOne')]]
        self.pages[0][0]['所属版本']=['2.5.0']
        with self.assertRaisesRegex(ValueError,'exact requested version'): self.read()

    def test_unsafe_file_and_size_limit_fail(self):
        outside=self.root/'outside.ndjson';outside.write_text('{}\n')
        def symlink(_m,p):
            p.unlink();p.symlink_to(outside)
        def huge(_m,p):
            with p.open('wb') as f: f.truncate(10*1024*1024+1)
        for mutation in (symlink,huge):
            self.calls=[];self.manifest_change=mutation
            with self.assertRaises(ValueError): self.read()

    def test_changed_schema_and_wrong_bot_stop_before_records(self):
        self.fields[-1]['multiple']=True
        with self.assertRaisesRegex(ValueError,'schema changed'): self.read()
        self.assertFalse(any('+record-list' in c[0] for c in self.calls))
        self.config['expected_reader_app_id']='different'
        with self.assertRaisesRegex(ValueError,'wrong or unavailable'): self.read()

    def test_missing_projected_cell_is_not_mistaken_for_empty(self):
        del self.pages[0][0]['PRD']
        with self.assertRaisesRegex(ValueError,'invalid record object'): self.read()

    def test_unsupported_url_is_preserved_for_explicit_failure_coverage(self):
        self.pages=[[self.row('recOne','https://feishu.cn.evil.test/wiki/PrdOne')]]
        snapshot=self.read()
        self.assertEqual(['https://feishu.cn.evil.test/wiki/PrdOne'],snapshot['requirements'][0]['prd_urls'])
        self.assertFalse(snapshot['requirements'][0]['unparsed_prd'])
        self.assertEqual(self.pages[0][0]['PRD'],snapshot['requirements'][0]['raw_prd'])

    def test_mixed_http_and_https_keeps_explicit_scope_limitation(self):
        self.pages=[[self.row('recOne','https://example.com/wiki/One http://example.com/wiki/Two')]]
        snapshot=self.read()
        row=snapshot['requirements'][0]
        self.assertEqual(['https://example.com/wiki/One'],row['prd_urls'])
        self.assertTrue(row['unparsed_prd'])
        self.assertEqual(['http://example.com/wiki/Two'],row['unparsed_references'])
        result={'version':'2.4.0','table_complete':True,'query':deepcopy(snapshot['query']),
                'requirements':deepcopy(snapshot['requirements']),'limitations':[]}
        with self.assertRaisesRegex(ValueError,'limitation was lost'): verify_snapshot(result,snapshot)
        result['limitations']=snapshot['limitations']
        result['requirements'][0]['status']='read'
        with self.assertRaisesRegex(ValueError,'fully read'): verify_snapshot(result,snapshot)
        result['requirements'][0]['status']='partial'
        verify_snapshot(result,snapshot)

    def test_empty_filter_without_logic_uses_default_and(self):
        self.filter={'conditions':[]}
        snapshot=self.read()
        self.assertEqual('and',snapshot['query']['combined_filter']['logic'])

    def test_verify_detects_omitted_record_link_changed_title_and_inflation(self):
        self.pages=[[self.row('recOne'),self.row('recTwo')]]
        snapshot=self.read()
        result={'version':'2.4.0','table_complete':True,'query':deepcopy(snapshot['query']),
                'requirements':deepcopy(snapshot['requirements'])}
        self.assertIs(result,verify_snapshot(result,snapshot))
        mutations=[lambda x:x['requirements'].pop(),
                   lambda x:x['requirements'][0]['prd_urls'].clear(),
                   lambda x:x['requirements'][0].update(title='changed'),
                   lambda x:x.update(table_complete=False),
                   lambda x:x.update(version='2.5.0')]
        for mutation in mutations:
            candidate=deepcopy(result);mutation(candidate)
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):
                verify_snapshot(candidate,snapshot)


if __name__=='__main__':
    unittest.main()
