"""Narrow, authenticated recovery of the user-selected L20 task."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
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
    with OPENER.open(req, timeout=45) as response:
        return json.load(response)


def save(name, value):
    (OUT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def compact(task):
    e = task['execution']
    return {'id': task['id'], 'stage': task['stage'], 'activeJob': task.get('activeJob'),
        'updatedAt': task.get('updatedAt'), 'status': e['status'], 'phase': e.get('phase'),
        'counts': (e.get('checkResults') or {}).get('counts'),
        'completionBlockers': e.get('completionBlockers'),
        'review': (e.get('review') or {}).get('verdict'),
        'error': e.get('error'), 'owned': len(e.get('taskChangedFiles') or []),
        'mixed': len(e.get('taskMixedChangedFiles') or []),
        'automatic': (e.get('automaticRecovery') or {}).get('status'),
        'verificationApproved': task.get('verification', {}).get('approved'),
        'committed': task.get('git', {}).get('committed'),
        'logs': (e.get('logs') or [])[-3:]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['status', 'adopt', 'verify'])
    args = parser.parse_args()
    health = request('/api/projects/pawdoku/health')
    token = health['token']
    task = request(PATH, token)['task']
    if args.action == 'adopt':
        review_path = OUT / 'scope-review.json'
        review = json.loads(review_path.read_text())
        if review['task_id'] != TASK or review['findings']:
            raise SystemExit('Scope review missing or has findings')
        snapshot = server.worktree_change_snapshot(Path(task['worktree']['path']))
        if snapshot != review['full_worktree_snapshot']:
            raise SystemExit('Candidate changed since independent scope review')
        paths = [row['path'] for row in review['files']]
        if set(paths) != set(task['execution'].get('taskMixedChangedFiles') or []):
            raise SystemExit('Reviewed set differs from current mixed files')
        if not set(paths).issubset(task['execution'].get('taskUnattributedChangedFiles') or []):
            raise SystemExit('Candidate ownership state changed')
        body = {'confirmCandidateScope': True, 'paths': paths, 'expectedSnapshot': snapshot,
            'expectedBasis': server.execution_recheck_context(task, server.git_status(Path(task['worktree']['path']))),
            'note': '用户要求解决本任务阻塞。采用独立范围审查确认的当前21项修复候选；保留中断和旧失败记录，不声称重建作者回执，不修改检查或Review结论。',
            'evidence': str(review_path) + ' sha256=' + hashlib.sha256(review_path.read_bytes()).hexdigest()}
        save('adoption-request.json', body)
        save('before-adoption.json', task)
        task = request(PATH + '/execution/adopt-interrupted-candidate', token, body)['task']
        save('after-adoption.json', task)
    elif args.action == 'verify':
        if task.get('activeJob'):
            raise SystemExit('Task already active')
        choices = task['execution'].get('recoveryChoices') or {}
        save('recovery-choices.json', choices)
        if not any(row.get('id') == 'verify' for row in choices.get('options', [])):
            raise SystemExit('Current task does not expose verify recovery')
        body = {'recoveryChoice': {'id': 'verify', 'revision': choices['revision']},
                'feedback': (OUT / 'feedback.txt').read_text()}
        save('verify-request.json', body)
        task = request(PATH + '/execute', token, body)['task']
    save('latest.json', task)
    print(json.dumps(compact(task), ensure_ascii=False))


if __name__ == '__main__':
    main()
