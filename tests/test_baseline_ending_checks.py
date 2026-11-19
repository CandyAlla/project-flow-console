from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import baseline_ending_checks as baseline

BINARY = 'Assets/Res/FolderMode/UI/PVP/Animation/anim_PVP_Emoji/anim_PVP_Emoji.skel.bytes'
TAIL = 'Assets/Scripts/MainGame/Runtime/GameController.cs'
SCANNER_FIXTURE = '''from pathlib import Path
import subprocess
root=Path(__file__).resolve().parents[1]
binary=(root/"%s").read_bytes()
for name in ['Cool','Speed','ThumbsUp','Idea','Cheer','Determined']:
    assert bytes([len(name)+1])+name.encode() in binary, name
    idle='1_'+name
    assert bytes([len(idle)+1])+idle.encode() in binary, idle
assert (root/"%s").read_text() == 'valid', 'post-idle business assertion'
for key in range(1,7):
    result=subprocess.run(['rg','-l',f'LEVELENDING_REVIEW_DESC_{key}','Assets/Res'],cwd=root,capture_output=True,text=True)
    assert result.returncode == 0
''' % (BINARY, TAIL)


class BaselineEndingChecksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pfc-ending-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for path in baseline.INPUT_PATHS:
            self.write(path, 'valid')
        self.write('ProjectSettings/ProjectVersion.txt', 'm_EditorVersion: fixture\n')
        self.write('.gitignore', 'Library/\nAssets/ignored/\n')
        self.write('Assets/Res/localization.txt', '\n'.join(f'LEVELENDING_REVIEW_DESC_{n}' for n in range(1,7)))
        for index, path in enumerate(('Core/OpeningPrefillEligibility.cs', 'Core/OpeningPrefillSelector.cs', 'Runtime/OpeningPrefillAttemptState.cs')):
            self.write('Assets/Scripts/MainGame/' + path + '.meta', f'guid: {index+1:032x}\n')
        (self.root / BINARY).write_bytes(b''.join(bytes([len(name)+1])+name.encode() for name in ('Cool','Speed','ThumbsUp','Idea','Cheer','Determined')))
        self.write(baseline.SCANNER, SCANNER_FIXTURE)
        self.write(baseline.PREFILL, '# placeholder')
        for args in (('init','-q'),('config','user.name','Fixture'),('config','user.email','fixture@example.invalid'),('add','.'),('commit','-qm','baseline')):
            self.git(*args)
        head = self.git('rev-parse','HEAD').strip()
        self.patch('BASELINE', head)
        self.patch('HUB', self.root / 'hub')
        prefill = f'''from pathlib import Path
import subprocess
root=Path(__file__).resolve().parents[1]
assert (root/{baseline.PREFILL_OWNER!r}).read_text() == 'prefill feature', 'prefill failed'
assert subprocess.check_output(['git','show',{head + ':' + TAIL!r}],cwd=root,text=True) == 'valid'
'''
        self.write(baseline.PREFILL, prefill)
        self.patch('TRUSTED_SCANNER_SHA256', {hashlib.sha256(SCANNER_FIXTURE.encode()).hexdigest()})
        self.patch('TRUSTED_PREFILL_SHA256', {hashlib.sha256(prefill.encode()).hexdigest()})
        self.write(baseline.PREFILL_OWNER, 'prefill feature')
        self.check = {'check_id':'level_ending_review_static', 'scope':'结算规则、Prefab引用及后续断言',
                      'status':'failed', 'command':'python3 -B ' + baseline.SCANNER, 'result':'1_Cool missing'}
        self.result = {'verification':[self.check], 'changed_files':[baseline.PREFILL_OWNER, baseline.PREFILL]}
        self.task = {'id':'isolated-prefill', 'title':'主线预填海獭', 'worktree':{'path':str(self.root)},
                     'plan':{'approved':True,'markdown':'# Plan\n## 范围\n增加预填。\n',
                             'result':{'delivery_kind':'implementation','scope':['增加预填'], 'acceptance':['验证预填资格']}},
                     'userInputHistory':[{'role':'user','time':'2026-10-28T10:00:00Z','note':'不用管动画，就用现在的海獭出现的动画就行'}],
                     'execution':{'taskChangedFiles':list(self.result['changed_files']),
                                  'taskChangedFileFingerprints':{p:self.fingerprint(p) for p in self.result['changed_files']}}}
        self.context = {'worktree':str(self.root),'head':head,'code_digest':'code-v1','plan_digest':'plan-v1','attachment_digest':''}

    def patch(self, name, value):
        patcher=mock.patch.object(baseline,name,value);patcher.start();self.addCleanup(patcher.stop)

    def write(self,path,content):
        target=self.root/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_text(content)

    def git(self,*args):
        return subprocess.check_output(['git',*args],cwd=self.root,text=True,stderr=subprocess.DEVNULL)

    def fingerprint(self,path):
        target=self.root/path
        return hashlib.sha256(str(target.lstat().st_mode).encode()+target.read_bytes()).hexdigest()

    def classify(self):
        return baseline.classify(self.task,self.result,self.context)

    def merged_prefill_profile(self):
        self.git('commit','--allow-empty','-qm','incoming AB baseline fixture')
        revision=self.git('rev-parse','HEAD').strip()
        self.context['head']=revision
        path='Assets/Scripts/GameFoundation/ABTest/ABTestMgr.Pawdoku.cs'
        argv=['git','show',revision+':'+path]
        source=(self.root/baseline.PREFILL).read_text()
        source+=f"assert subprocess.check_output({argv!r},cwd=root,text=True) == 'valid', 'incoming AB sequence changed'\n"
        self.write(baseline.PREFILL,source)
        digest=hashlib.sha256(source.encode()).hexdigest()
        self.patch('TRUSTED_PREFILL_SHA256',{digest})
        self.patch('PREFILL_EXTRA_BASELINES',{digest:((revision,path),)})
        self.task['execution']['taskChangedFileFingerprints'][baseline.PREFILL]=self.fingerprint(baseline.PREFILL)
        return argv

    def test_real_readonly_diagnostic_reaches_end_and_keeps_six_failures(self):
        before=copy.deepcopy((self.task,self.result,self.context))
        git_before=self.git('status','--porcelain=v1')
        assessment=self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment['observations']['original']['exit_code'],1)
        self.assertEqual(assessment['observations']['diagnostic'],{'complete':True,'error':None,'idle_failures':list(baseline.IDLES),'exit_code':1})
        self.assertEqual(assessment['observations']['prefill']['exit_code'],0)
        self.assertTrue(baseline.matches(self.check,assessment,self.context))
        self.assertTrue(baseline.current_inputs_match(assessment,self.root))
        self.assertEqual((self.task,self.result,self.context),before)
        self.assertEqual(self.git('status','--porcelain=v1'),git_before)

    def test_merged_profile_observes_exact_new_baseline_and_preserves_failures(self):
        argv=self.merged_prefill_profile()
        original=copy.deepcopy((self.task,self.result))
        manifest=baseline._manifest(self.root)
        self.assertIn(json.dumps(argv),manifest['commands'])
        self.assertEqual(manifest['commands'][json.dumps(argv)],hashlib.sha256(b'valid').hexdigest())
        assessment=self.classify();self.assertIsNotNone(assessment)
        self.assertEqual(assessment['observations']['prefill']['exit_code'],0)
        self.assertEqual(assessment['observations']['diagnostic']['exit_code'],1)
        self.assertEqual((self.task,self.result),original)
        self.assertTrue(baseline.current_inputs_match(assessment,self.root))

    def test_merged_profile_rejects_other_revisions_paths_flags_and_shell_text(self):
        argv=self.merged_prefill_profile()
        self.assertEqual(baseline._command(argv,self.root)[1:],argv[1:])
        revision=argv[2].split(':')[0]
        for invalid in (['git','show','HEAD:'+baseline.PREFILL_OWNER],
                        ['git','show','f'*40+':Assets/Scripts/GameFoundation/ABTest/ABTestMgr.Pawdoku.cs'],
                        ['git','show',revision+':'+TAIL],
                        ['git','show',argv[2],'--output=/tmp/out'],
                        ['git','show',argv[2]+'; touch /tmp/out']):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                baseline._command(invalid,self.root)

    def test_original_profile_does_not_require_or_allow_incoming_commit(self):
        self.assertEqual(baseline._extra_baselines(self.root),())
        incoming='e52b39fb20df1b792cc7ae7ccd6ddc4d88ec8f79:Assets/Scripts/GameFoundation/ABTest/ABTestMgr.Pawdoku.cs'
        with self.assertRaises(ValueError):
            baseline._command(['git','show',incoming],self.root)
        manifest=baseline._manifest(self.root)
        self.assertFalse(any(incoming in key for key in manifest['commands']))
        self.assertIsNotNone(self.classify())

    def test_merged_profile_without_new_baseline_manifest_cannot_grant_notice(self):
        argv=self.merged_prefill_profile()
        original=baseline._manifest
        def incomplete(root):
            value=original(root)
            value['commands'].pop(json.dumps(argv))
            return value
        with mock.patch.object(baseline,'_manifest',side_effect=incomplete):
            self.assertIsNone(self.classify())
        assessment=self.classify();self.assertIsNotNone(assessment)
        with mock.patch.object(baseline,'PREFILL_EXTRA_BASELINES',{}):
            self.assertFalse(baseline.current_inputs_match(assessment,self.root))
            self.assertIsNone(self.classify())

    def test_merged_profile_still_blocks_actual_business_failure(self):
        self.merged_prefill_profile()
        self.write(TAIL,'new business failure after idle checks')
        self.assertIsNone(self.classify())
        self.write(TAIL,'valid')
        self.write(baseline.PREFILL_OWNER,'new prefill eligibility failure')
        self.task['execution']['taskChangedFileFingerprints'][baseline.PREFILL_OWNER]=self.fingerprint(baseline.PREFILL_OWNER)
        self.assertIsNone(self.classify())

    def test_post_idle_business_failure_still_blocks(self):
        self.write(TAIL,'broken business assertion')
        self.assertIsNone(self.classify())

    def test_post_idle_exception_still_blocks_even_when_all_six_idles_known(self):
        source=SCANNER_FIXTURE + "raise ValueError('new failure after all old assertions')\n"
        self.write(baseline.SCANNER,source)
        self.patch('TRUSTED_SCANNER_SHA256',{hashlib.sha256(source.encode()).hexdigest()})
        self.assertIsNone(self.classify())

    def test_unreached_assertion_is_not_a_completed_diagnostic(self):
        source=SCANNER_FIXTURE + "\nif False:\n    assert False, 'unexecuted contract'\n"
        self.write(baseline.SCANNER,source)
        self.patch('TRUSTED_SCANNER_SHA256',{hashlib.sha256(source.encode()).hexdigest()})
        self.assertIsNone(self.classify())

    def test_each_assert_has_unique_site_even_on_the_same_source_line(self):
        source=SCANNER_FIXTURE + "\ndef partial():\n    assert True; return; assert False\npartial()\n"
        self.write(baseline.SCANNER,source)
        self.patch('TRUSTED_SCANNER_SHA256',{hashlib.sha256(source.encode()).hexdigest()})
        self.assertIsNone(self.classify())
        source=SCANNER_FIXTURE + "\nassert True; assert True\n"
        self.write(baseline.SCANNER,source)
        self.patch('TRUSTED_SCANNER_SHA256',{hashlib.sha256(source.encode()).hexdigest()})
        self.assertIsNotNone(self.classify())

    def test_old_runner_receipt_cannot_match_or_remain_fresh(self):
        assessment=self.classify();self.assertIsNotNone(assessment)
        old={**assessment,'runner_sha256':'old-line-trace-runner'}
        self.assertFalse(baseline.matches(self.check,old,self.context))
        self.assertFalse(baseline.current_inputs_match(old,self.root))
        missing=copy.deepcopy(assessment);missing.pop('runner_sha256')
        self.assertFalse(baseline.matches(self.check,missing,self.context))
        with mock.patch.object(baseline,'_RUNNER',baseline._RUNNER+'\n# new reviewed runner version\n'):
            self.assertFalse(baseline.matches(self.check,assessment,self.context))
            self.assertFalse(baseline.current_inputs_match(assessment,self.root))

    def test_prefill_actual_failure_still_blocks(self):
        self.write(baseline.PREFILL_OWNER,'broken prefill')
        self.task['execution']['taskChangedFileFingerprints'][baseline.PREFILL_OWNER]=self.fingerprint(baseline.PREFILL_OWNER)
        self.assertIsNone(self.classify())

    def test_unknown_hash_or_duplicate_idle_transform_cannot_run(self):
        with mock.patch.object(baseline,'_observe') as observe:
            self.write(baseline.SCANNER,SCANNER_FIXTURE+'# unknown edit\n')
            self.assertIsNone(self.classify());observe.assert_not_called()
        source=SCANNER_FIXTURE+'\n'+baseline.IDLE_ASSERT+'\n'
        self.write(baseline.SCANNER,source)
        self.patch('TRUSTED_SCANNER_SHA256',{hashlib.sha256(source.encode()).hexdigest()})
        self.assertIsNone(self.classify())

    def test_exact_command_scope_and_row_identity(self):
        original=copy.deepcopy(self.check)
        for changes in ({'command':'python3 '+baseline.SCANNER+' > /tmp/out'}, {'command':'python3 '+baseline.SCANNER+' --output out'},
                        {'command':'python '+baseline.SCANNER},{'command':'python3 other.py'}, {'scope':'business compile'},
                        {'spec':None},{'check_id':'other'}, {'status':'passed'}):
            with self.subTest(changes=changes):
                self.check.clear();self.check.update(original);self.check.update(changes)
                with mock.patch.object(baseline,'_observe') as observe:
                    self.assertIsNone(self.classify());observe.assert_not_called()
        self.check.clear();self.check.update(original)
        other={**original,'scope':'business compile'}
        second={**original,'scope':'结算规则、Prefab引用及快照版本断言'}
        self.result['verification'] += [other,second]
        assessment=self.classify();self.assertIsNotNone(assessment)
        self.assertEqual(len(assessment['checks']),2)
        self.assertFalse(baseline.matches(other,assessment,self.context))
        self.assertTrue(baseline.matches(second,assessment,self.context))
        self.assertFalse(baseline.matches({**original,'result':'new failure'},assessment,self.context))
        self.assertEqual([row['status'] for row in self.result['verification']],['failed']*3)

    def test_real_user_decision_required_and_plan_scope_not_inferred(self):
        for change in ('no_input','unapproved','other_scope','model_only','unreadable_plan'):
            with self.subTest(change=change):
                task=copy.deepcopy(self.task)
                if change=='no_input': task['userInputHistory']=[]
                elif change=='unapproved': task['plan']['approved']=False
                elif change=='other_scope': task['title']='结算动画修复'
                elif change=='model_only': task['userInputHistory']=[];task['execution']['result']={'summary':'用户已确认复用现有海獭出现动画'}
                else: task['plan']['finalPath']=str(self.root/'missing.md')
                self.assertTrue(baseline.scope_requires_ending_assets(task))

    def test_known_static_scope_components_reorder_without_covering_runtime(self):
        scopes=('结算规则、Prefab引用、Spine idle 和快照断言',
                'Spine idle / 快照版本断言， Prefab 引用；结算规则',
                ' prefab 引用 及结算规则以及后续断言',
                '结算规则|PREFAB引用|快照断言')
        self.result['verification']=[{**self.check,'scope':scope} for scope in scopes]
        assessment=self.classify();self.assertIsNotNone(assessment)
        self.assertEqual([item['scope'] for item in assessment['checks']],list(scopes))
        for check in self.result['verification']:
            self.assertTrue(baseline.matches(check,assessment,self.context))
        for scope in ('结算规则、Prefab引用、runtime', '结算规则、Prefab引用、Android',
                      '结算规则、Prefab引用、iOS', '结算规则、Prefab引用、编译',
                      '结算规则、Prefab引用、未知断言', '结算规则、Prefab引用、', 'Spine idle'):
            with self.subTest(scope=scope):
                self.result['verification']=[{**self.check,'scope':scope}]
                with mock.patch.object(baseline,'_observe') as observe:
                    self.assertIsNone(self.classify());observe.assert_not_called()

    def test_later_or_mixed_animation_repair_revokes_old_exclusion(self):
        for note in ('把结算 idle 缺失也修好','全套结算验证必须通过','补齐 1_Cool 等动画',
                     '沿用现有海獭出现动画，但六个 idle 也必须补齐',
                     '沿用现在的海獭出现动画但六个idle也必须补齐',
                     '不改预填动画但必须修复结算idle缺失', '补齐1_Cool等六个名字',
                     '所有自动检查必须通过'):
            with self.subTest(note=note):
                task=copy.deepcopy(self.task)
                task['userInputHistory'].append({'role':'user','time':'2026-10-28T11:00:00Z','note':note})
                self.assertTrue(baseline.scope_requires_ending_assets(task))
                with mock.patch.object(baseline,'_observe') as observe:
                    self.assertIsNone(baseline.classify(task,self.result,self.context))
                    observe.assert_not_called()
                plan_task=copy.deepcopy(self.task)
                plan_task['plan']['result']['acceptance'].append(note)
                self.assertTrue(baseline.scope_requires_ending_assets(plan_task))
                with mock.patch.object(baseline,'_observe') as observe:
                    self.assertIsNone(baseline.classify(plan_task,self.result,self.context))
                    observe.assert_not_called()
        self.task['userInputHistory'].append({'role':'user','time':'2026-10-28T12:00:00Z','note':'核实既有检查器与索引修正，继续原批准预填范围'})
        self.assertFalse(baseline.scope_requires_ending_assets(self.task))

    def test_protected_head_change_or_task_ownership_round_scope_blocks(self):
        protected=baseline.PROTECTED[0]
        self.write(protected,'changed presentation')
        self.assertIsNone(self.classify())
        self.write(protected,'valid')
        for field in ('taskChangedFiles','taskMixedChangedFiles','roundChangedFiles'):
            with self.subTest(field=field):
                task=copy.deepcopy(self.task);task['execution'].setdefault(field,[]).append(protected)
                self.assertIsNone(baseline.classify(task,self.result,self.context))
        self.assertIsNone(baseline.classify(self.task,self.result,self.context,[protected]))

    def test_missing_or_stale_prefill_ownership_is_not_delivery(self):
        for change in ('missing','mixed','fingerprint'):
            with self.subTest(change=change):
                task=copy.deepcopy(self.task)
                if change=='missing':task['execution']['taskChangedFiles']=[]
                elif change=='mixed':task['execution']['taskMixedChangedFiles']=[baseline.PREFILL_OWNER]
                else:task['execution']['taskChangedFileFingerprints'][baseline.PREFILL_OWNER]='stale'
                self.assertIsNone(baseline.classify(task,self.result,self.context))

    def test_ignored_meta_added_changed_or_deleted_invalidates_display(self):
        assessment=self.classify();self.assertIsNotNone(assessment)
        self.write('Assets/ignored/duplicate.meta','guid: '+ '1'*32+'\n')
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))
        (self.root/'Assets/ignored/duplicate.meta').unlink()
        self.assertTrue(baseline.current_inputs_match(assessment,self.root))
        path='Assets/Scripts/MainGame/Core/OpeningPrefillEligibility.cs.meta'
        self.write(path,'guid: '+'9'*32+'\n')
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))
        (self.root/path).unlink()
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))

    def test_external_package_inputs_and_new_embedded_candidate_invalidate(self):
        package=self.root/'hub/fixture/Unity.app/Contents/Resources/PackageManager/BuiltInPackages/com.unity.ugui'
        package.mkdir(parents=True)
        (package/'package.json').write_text('{"version":"1"}')
        image=package/'Runtime/UGUI/UI/Core/Image.cs.meta';image.parent.mkdir(parents=True);image.write_text('guid: '+ 'c'*32)
        assessment=self.classify();self.assertIsNotNone(assessment)
        image.write_text('guid: '+ 'd'*32)
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))
        image.write_text('guid: '+ 'c'*32)
        (self.root/'Packages/com.unity.ugui').mkdir()
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))

    def test_valid_cache_replaces_builtin_and_reobserves_without_branch_false_blocker(self):
        resolver = '''
import json, re
def resolve_ugui_package(root):
    embedded=root/'Packages/com.unity.ugui'
    locked=json.loads((root/'Packages/packages-lock.json').read_text())['dependencies']['com.unity.ugui']
    matches=[p for p in sorted((root/'Library/PackageCache').glob('com.unity.ugui@*'))
             if json.loads((p/'package.json').read_text()).get('version') == locked['version']]
    if not matches and not embedded.exists() and locked.get('source') == 'builtin':
        editor=re.search(r'^m_EditorVersion: ([^\\s/\\\\]+)$',(root/'ProjectSettings/ProjectVersion.txt').read_text(),re.M)
        assert editor, 'missing project Unity editor version'
        matches=[root/'hub'/editor[1]/'Unity.app/Contents/Resources/PackageManager/BuiltInPackages/com.unity.ugui']
    assert len(matches)==1
    assert json.loads((matches[0]/'package.json').read_text())['version']==locked['version']
    return matches[0]
resolve_ugui_package(root)
'''
        source=SCANNER_FIXTURE+resolver
        self.write(baseline.SCANNER,source)
        self.patch('TRUSTED_SCANNER_SHA256',{hashlib.sha256(source.encode()).hexdigest()})
        self.write('Packages/packages-lock.json',json.dumps({'dependencies':{'com.unity.ugui':{'version':'1','source':'builtin'}}}))
        package='hub/fixture/Unity.app/Contents/Resources/PackageManager/BuiltInPackages/com.unity.ugui/package.json'
        self.write(package,'{"version":"1"}')
        self.git('add','Packages/packages-lock.json');self.git('commit','-qm','fixture package lock')
        self.context['head']=self.git('rev-parse','HEAD').strip()
        assessment=self.classify();self.assertIsNotNone(assessment)
        self.write('Library/PackageCache/com.unity.ugui@1/package.json','{"version":"1"}')
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))
        fresh=self.classify();self.assertIsNotNone(fresh)
        self.assertTrue(baseline.current_inputs_match(fresh,self.root))
        self.assertEqual(fresh['observations']['diagnostic']['exit_code'],1)
        self.write('Library/PackageCache/com.unity.ugui@1/package.json','invalid JSON')
        self.assertIsNone(self.classify())

    def test_localization_contents_and_ignore_config_are_bound(self):
        assessment=self.classify();self.assertIsNotNone(assessment)
        self.write('Assets/Res/localization.txt','\n'.join(f'LEVELENDING_REVIEW_DESC_{n}' for n in range(1,7))+'\nchanged translation')
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))
        assessment=self.classify();self.assertIsNotNone(assessment)
        self.write('.ignore','ignored-other/\n')
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))

    def test_parallel_search_file_order_does_not_invalidate_identical_inputs(self):
        self.write('Assets/Res/other-language.txt', '\n'.join(f'LEVELENDING_REVIEW_DESC_{n}' for n in range(1,7)))
        original=baseline.subprocess.run
        calls=0
        def reordered(argv, *args, **kwargs):
            nonlocal calls
            result=original(argv,*args,**kwargs)
            if Path(argv[0]).name=='rg':
                calls+=1
                lines=result.stdout.splitlines(keepends=True)
                result.stdout=b''.join(sorted(lines,reverse=bool(calls%2)))
            return result
        with mock.patch.object(baseline.subprocess,'run',side_effect=reordered):
            self.assertIsNotNone(self.classify())

    def test_unknown_input_read_write_or_subprocess_fails_closed(self):
        for tail in ("(root/'not-bound.txt').read_text()", "(root/'forbidden.txt').write_text('bad')", "subprocess.run(['touch','forbidden'])"):
            with self.subTest(tail=tail):
                source=SCANNER_FIXTURE+'\n'+tail+'\n'
                self.write(baseline.SCANNER,source)
                self.write('not-bound.txt','unknown')
                self.patch('TRUSTED_SCANNER_SHA256',{hashlib.sha256(source.encode()).hexdigest()})
                self.assertIsNone(self.classify())
                self.assertFalse((self.root/'forbidden.txt').exists())
                self.assertFalse((self.root/'forbidden').exists())

    def test_context_changes_never_match_old_observation(self):
        assessment=self.classify();self.assertIsNotNone(assessment)
        for key in baseline.logs.BASIS_KEYS:
            with self.subTest(key=key):
                self.assertFalse(baseline.matches(self.check,assessment,{**self.context,key:'changed'}))
        self.git('commit','--allow-empty','-qm','new head')
        self.assertIsNone(self.classify())

    def test_linked_assets_are_rejected_even_if_ignored(self):
        (self.root/'Assets/ignored').mkdir()
        (self.root/'Assets/ignored/external.meta').symlink_to(self.root/'Assets/Res/localization.txt')
        self.assertIsNone(self.classify())


if __name__=='__main__':
    unittest.main()
