"""Exact-task maintenance through authenticated controller APIs; no raw task writes."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import server

OUT = Path(__file__).resolve().parent
TASK = 'a708e124-d77d-4310-b298-399660397a4d'
BASE = 'http://127.0.0.1:4318'
PATH = '/api/projects/pawdoku/tasks/' + TASK
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(path, token=None, body=None):
    headers = {'X-Requirement-Flow-Token': token} if token else {}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(BASE + path, headers=headers,
        data=None if body is None else json.dumps(body, ensure_ascii=False).encode())
    with OPENER.open(req, timeout=60) as response:
        return json.load(response)


def status(task):
    execution = task['execution']
    return {'id': TASK, 'updatedAt': task.get('updatedAt'), 'stage': task['stage'],
        'activeJob': task.get('activeJob'), 'jobState': task.get('jobState'),
        'status': execution['status'], 'phase': execution.get('phase'),
        'counts': (execution.get('checkResults') or {}).get('counts'),
        'blockers': execution.get('completionBlockers'), 'error': execution.get('error'),
        'review': (execution.get('review') or {}).get('verdict'),
        'ownedCount': len(execution.get('taskChangedFiles') or []),
        'automaticStatus': (execution.get('automaticRecovery') or {}).get('status'),
        'verificationApproved': (task.get('verification') or {}).get('approved'),
        'committed': (task.get('git') or {}).get('committed'),
        'lastLogs': (execution.get('logs') or [])[-2:]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['status', 'restart-idle', 'adopt', 'resume', 'stop-own-recheck'])
    args = parser.parse_args()
    health = request('/api/projects/pawdoku/health')
    token = health['token']
    if args.action == 'restart-idle':
        tasks = request('/api/projects/pawdoku/tasks', token)
        scheduler = tasks.get('scheduler') or {}
        if (any(t.get('activeJob') or t.get('jobState') in ['running', 'queued'] for t in tasks['tasks'])
                or scheduler.get('runningJobs') or scheduler.get('queuedJobs')):
            raise SystemExit('Worker has active work; not restarting')
        request('/api/projects/pawdoku/shutdown', token, {})
        time.sleep(2)
        health = request('/api/projects/pawdoku/health')
        print(json.dumps({'restarted': True, 'adoptionCapability':
            health.get('capabilities', {}).get('explicitInterruptedCandidateAdoption')}))
        return
    task = request(PATH, token)['task']
    if args.action == 'stop-own-recheck':
        automatic = task['execution'].get('automaticRecovery') or {}
        if (task.get('activeJob') != 'execution' or task['execution'].get('phase') != 'blocker_recheck'
                or '本次控制台已通过显式候选采用接口登记41个文件' not in automatic.get('feedback', '')):
            raise SystemExit('Not this maintenance run; refusing to stop')
        task = request(PATH + '/cancel', token, {})['task']
    elif args.action == 'adopt':
        if not health.get('capabilities', {}).get('explicitInterruptedCandidateAdoption'):
            raise SystemExit('Running worker lacks candidate adoption capability')
        review_path = OUT / 'independent-current-candidate-scope-review.json'
        review = json.loads(review_path.read_text())
        worktree = Path(task['worktree']['path'])
        snapshot = server.worktree_change_snapshot(worktree)
        expected = {row['path']: row['ownership_fingerprint'] for row in review['files']}
        if snapshot != expected or review['task_id'] != TASK or review['findings']:
            raise SystemExit('Candidate differs from reviewed file set or has unresolved scope findings')
        basis = server.execution_recheck_context(task, server.git_status(worktree))
        if basis['head'] != review['head']:
            raise SystemExit('Reviewed HEAD changed')
        if hashlib.sha256(server.approved_plan.context(task)['body'].encode()).hexdigest() != review['approved_plan']['sha256']:
            raise SystemExit('Approved plan changed')
        body = {'confirmCandidateScope': True, 'paths': sorted(expected),
            'expectedSnapshot': expected, 'expectedBasis': basis,
            'note': '用户要求修复本任务阻塞；独立核对批准范围后明确采用这41个当前候选文件，不追认首轮作者，不自动提交或批准验收。',
            'evidence': str(review_path) + '; sha256=' + hashlib.sha256(review_path.read_bytes()).hexdigest()}
        (OUT / 'adoption-request.json').write_text(json.dumps(body, ensure_ascii=False, indent=2) + '\n')
        task = request(PATH + '/execution/adopt-interrupted-candidate', token, body)['task']
    elif args.action == 'resume':
        if task.get('activeJob') or task['stage'] != 'execute':
            raise SystemExit('Task is active or has already left execution; no duplicate resume')
        if len(task['execution'].get('taskChangedFiles') or []) != 41:
            raise SystemExit('Reviewed candidate has not been adopted')
        feedback = (
            '其余全库历史日志格式错误不属于本任务，不阻塞本任务，另行维护。\n'
            '用户授权处理当前阻塞。本次控制台已使用显式候选采用接口登记41个文件，'
            'writeOwnershipAdoptions保留原混合归属、当前指纹和独立范围审查依据；这不是首轮作者回执。'
            '独立范围审查材料：' + str(OUT / 'independent-current-candidate-scope-review.json') + '。'
            '请先读取服务端本轮实际生成的baseline_log_assessment，按精确CK-L20-MAINTENANCE身份核对历史日志归属；'
            '原扫描failed及40份历史日志131条错误保持，不修改其他任务日志。'
            '重新计算实际净改动和检查门禁，只处理尚未解决的问题；已有当前有效的8项通过检查不重复运行。'
            '当前候选采用没有改变任何验证结果，请按原批准范围完成必要核实并继续标准独立Review。'
            '没有实际业务缺陷时不重复改写业务文件。编译、Unity、真机、SDK、Firebase、覆盖升级仍由用户验收；'
            '不Commit/Push/Merge，不批准人工验收。完成实施与独立Review后停止在原验收或待提交阶段。')
        task = request(PATH + '/execute', token, {'mode': 'standard', 'recheckBlockers': True,
            'forceRecheck': True, 'feedback': feedback})['task']
    (OUT / ('task-' + args.action + '-latest.json')).write_text(json.dumps(task, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(status(task), ensure_ascii=False))


if __name__ == '__main__':
    main()
